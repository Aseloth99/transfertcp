//! Sending: collecting files, asking the receiver, and moving the bytes — with retries, a queue, and connections that
//! carry one file after another when the receiver can do that.

use crate::client::{ANSWER, Policy, Session, TRANSFER, Target, send_error};
use crate::identity::hex;
use crate::job::{Job, lock};
use crate::partfile::hash_exactly;
use crate::receive::mtime_ns;
use crate::shared::{Event, Shared};
use crate::wire::{StopCheck, WireError};
use aws_lc_rs::digest::{Context, SHA256};
use std::collections::{HashMap, HashSet, VecDeque};
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::sync::atomic::Ordering;
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel, sync_channel};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};
use tt_core::errors::SendError;
use tt_core::names::{offer_name, split_ext};
use tt_core::protocol::{
    Feature, FileInfo, Message, MessageType, OFFER_MAX_ITEMS, Offer, OfferItem, SYNC_MAX_FILES, SyncEntry, WINDOW_CHUNKS, chunk_data, control, file_info,
    offer, sync_query, transfer_complete,
};
use tt_core::sync::{Stamp, changed};
use tt_core::transfer::{Direction, SpeedMeter, Status, Transfer};

/// Waits before the next try after a broken connection.
const RETRY: [Duration; 4] = [Duration::from_secs(1), Duration::from_secs(5), Duration::from_secs(10), Duration::from_secs(30)];
/// A file that cannot be read (locked) does not hold up the others that long.
const RETRY_READ: usize = 2;
const STEP: Duration = Duration::from_millis(250);
const PROGRESS: Duration = Duration::from_millis(200);
/// The receiver closes a silent kept-open connection after 60 s; ours are not used that long.
const SESSION_IDLE: Duration = Duration::from_secs(30);
/// Something to hear for a receiver that waits while a long resumed part is being hashed.
const KEEP_ALIVE: Duration = Duration::from_secs(20);

// ------------------------------------------------------------------ collecting

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FolderTag {
    pub id: String,
    pub name: String,
    pub total: i64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Source {
    pub path: PathBuf,
    /// The name it gets on the other side.
    pub name: String,
    pub size: u64,
    pub mtime_ns: i64,
    /// `Folder/sub/file.txt` for files out of a folder.
    pub relative: Option<String>,
    pub folder: Option<FolderTag>,
}

/// Every file below `folder` as `(path, "sub/file.txt")`. Links are not followed (they may lead in circles).
pub fn walk(folder: &Path, skip: impl Fn(&str) -> bool + Copy) -> Vec<(PathBuf, String)> {
    let mut found = Vec::new();
    let mut open = vec![(folder.to_path_buf(), String::new())];
    while let Some((dir, prefix)) = open.pop() {
        let Ok(entries) = std::fs::read_dir(&dir) else {
            log::warn!("folder cannot be read: {}", dir.display());
            continue;
        };
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().into_owned();
            let Ok(kind) = entry.file_type() else { continue };
            if kind.is_symlink() || skip(&name) {
                continue;
            }
            let relative = if prefix.is_empty() { name } else { format!("{prefix}/{name}") };
            if kind.is_dir() {
                open.push((entry.path(), relative));
            } else if kind.is_file() {
                found.push((entry.path(), relative));
            }
        }
    }
    found.sort_by(|a, b| a.1.cmp(&b.1));
    found
}

fn stat(path: &Path) -> Option<(u64, i64)> {
    let meta = path.metadata().ok().filter(|m| m.is_file())?;
    Some((meta.len(), mtime_ns(&meta)))
}

/// Files and folders the user picked → everything to send. Two different things with the same name would overwrite each
/// other over there: the second one gets "name (1)".
pub fn gather(paths: &[PathBuf]) -> Vec<Source> {
    let mut sources = Vec::new();
    let mut taken: HashSet<String> = HashSet::new();
    let mut seen: HashSet<PathBuf> = HashSet::new();
    let mut free = |name: &str, folder: bool| {
        let (stem, ext) = if folder { (name, "") } else { split_ext(name) };
        let mut candidate = name.to_string();
        let mut n = 1;
        while !taken.insert(offer_name(&candidate, folder).to_lowercase()) {
            candidate = format!("{stem} ({n}){ext}");
            n += 1;
        }
        candidate
    };
    for path in paths {
        let path = std::path::absolute(path).unwrap_or_else(|_| path.clone());
        if !seen.insert(path.clone()) {
            continue;
        }
        if path.is_dir() {
            let files: Vec<_> = walk(&path, |_| false).into_iter().filter_map(|(p, rel)| stat(&p).map(|s| (p, rel, s))).collect();
            // A drive ("D:\") has no name of its own.
            let own = path.file_name().map_or_else(|| path.to_string_lossy().replace([':', '\\', '/'], ""), |n| n.to_string_lossy().into_owned());
            if files.is_empty() {
                continue;
            }
            let name = free(&own, true);
            let tag = FolderTag { id: format!("{name}_{}", &crate::new_id()[..8]), name: name.clone(), total: files.len() as i64 };
            sources.extend(files.into_iter().map(|(p, rel, (size, mtime_ns))| Source {
                name: p.file_name().unwrap_or_default().to_string_lossy().into_owned(),
                path: p,
                size,
                mtime_ns,
                relative: Some(format!("{name}/{rel}")),
                folder: Some(tag.clone()),
            }));
        } else if let Some((size, mtime_ns)) = stat(&path) {
            let name = free(&path.file_name().unwrap_or_default().to_string_lossy(), false);
            sources.push(Source { path, name, size, mtime_ns, relative: None, folder: None });
        }
    }
    sources
}

// ------------------------------------------------------------------ batches

/// Everything one offer covers: up to 5000 names (a folder is one name).
pub struct Batch {
    pub id: String,
    pub target: Target,
    pub policy: Policy,
    /// Id of the folder sync these files belong to.
    pub sync: Option<String>,
    all: Vec<Arc<Job>>,
    waiting: Mutex<VecDeque<Arc<Job>>>,
    offer_id: Mutex<Option<String>>,
}

fn top_name(t: &Transfer) -> (&str, bool) {
    match t.relative_path.as_deref() {
        Some(relative) => (relative.split('/').next().unwrap_or(relative), true),
        None => (&t.name, false),
    }
}

/// Makes the cards and puts everything in line. The jobs, in order.
pub fn send(shared: &Arc<Shared>, target: &Target, sources: &[Source], sync: Option<&str>, policy: &Policy) -> Vec<Arc<Job>> {
    let batch_id = crate::new_id();
    let transfers: Vec<Transfer> = sources
        .iter()
        .map(|s| {
            let mut t = Transfer::new(crate::new_id(), Direction::Send, s.path.to_string_lossy().into_owned(), s.name.clone(), s.size);
            t.device_name.clone_from(&target.name);
            (t.device_ip, t.device_port) = (target.ip.to_string(), target.port);
            t.relative_path.clone_from(&s.relative);
            if let Some(folder) = &s.folder {
                t.folder_name = Some(folder.name.clone());
                t.folder_id = Some(folder.id.clone());
                t.folder_total = Some(folder.total);
            }
            t.batch_id = Some(batch_id.clone());
            t.sync = sync.is_some();
            t.queued = true;
            t
        })
        .collect();
    shared.store.put_transfers(&transfers);
    if sync.is_none() && policy.goes_on() && let Some(fingerprint) = &target.fingerprint {
        shared.store.put_pending(fingerprint, &transfers);
    }
    let jobs: Vec<Arc<Job>> = transfers.into_iter().map(|t| shared.new_job(t)).collect();
    launch(shared, target, &jobs, sync, policy);
    jobs
}

/// Starts (or starts again) these jobs towards the target.
pub fn launch(shared: &Arc<Shared>, target: &Target, jobs: &[Arc<Job>], sync: Option<&str>, policy: &Policy) {
    let mut parts: Vec<Vec<Arc<Job>>> = vec![Vec::new()];
    let mut names: HashSet<(String, bool)> = HashSet::new();
    for job in jobs {
        job.busy.store(true, Ordering::SeqCst);
        let name = job.read(|t| {
            let (name, folder) = top_name(t);
            (name.to_string(), folder)
        });
        if !names.contains(&name) && names.len() == OFFER_MAX_ITEMS {
            names.clear();
            parts.push(Vec::new());
        }
        names.insert(name);
        if let Some(part) = parts.last_mut() {
            part.push(job.clone());
        }
    }
    for all in parts.into_iter().filter(|p| !p.is_empty()) {
        let batch = Batch {
            id: crate::new_id(),
            target: target.clone(),
            policy: policy.clone(),
            sync: sync.map(str::to_string),
            waiting: Mutex::new(all.iter().cloned().collect()),
            all,
            offer_id: Mutex::default(),
        };
        let shared = shared.clone();
        let spawned = thread::Builder::new().name("send".into()).spawn(move || batch.run(&shared));
        if let Err(e) = spawned {
            log::error!("no thread for a send: {e}");
        }
    }
}

/// Is it the network (then the other files of the batch need not try either)?
fn is_network(error: &SendError) -> bool {
    matches!(error, SendError::Connect(_) | SendError::Network(_) | SendError::Tls(_) | SendError::BadAnswer(_) | SendError::TrustUnavailable)
}

/// Refusals that hold for the whole batch.
fn is_final_for_all(error: &SendError) -> bool {
    matches!(
        error,
        SendError::Declined(_)
            | SendError::HandshakeRejected(_)
            | SendError::IdentityChanged
            | SendError::Identity(..)
            | SendError::EncryptionRequired
            | SendError::PinnedNotEncrypted
            | SendError::PlainDeclined
            | SendError::CertificateDeclined
    ) && !matches!(error, SendError::Declined(reason) if *reason == tt_core::admission::OUTSIDE_OFFER)
}

impl Batch {
    fn run(&self, shared: &Arc<Shared>) {
        let session = match self.ask(shared) {
            Ok(session) => session,
            Err(error) => return self.end_rest(shared, &error),
        };
        let workers = shared.settings().concurrent.min(lock(&self.waiting).len()).max(1);
        thread::scope(|scope| {
            for _ in 1..workers {
                scope.spawn(|| self.work(shared, None));
            }
            self.work(shared, session);
        });
    }

    /// Holds when nobody wants this batch any more.
    fn stop_check(&self, shared: &Shared) -> StopCheck {
        let (all, closing) = (self.all.clone(), shared.closing.clone());
        Arc::new(move || closing.load(Ordering::SeqCst) || all.iter().all(|j| j.is_cancelled()))
    }

    // ---- the offer

    /// Tells the receiver what is coming and waits for its yes. The connection stays open for the files if it can.
    fn ask(&self, shared: &Arc<Shared>) -> Result<Option<Session>, SendError> {
        let stop = self.stop_check(shared);
        for job in &self.all {
            job.update(|t| t.status = Status::Connecting);
        }
        let mut tries = 0;
        loop {
            let result = self.offer_once(shared, &stop);
            for job in &self.all {
                if job.read(|t| t.awaiting_acceptance) {
                    job.update(|t| t.awaiting_acceptance = false);
                }
            }
            match result {
                Err(e) if e.retryable() && tries < RETRY.len() => {
                    log::info!("offer, try {}: {e:?}", tries + 1);
                    if shared.nap(RETRY[tries], || stop()) {
                        return Err(SendError::Cancelled);
                    }
                    tries += 1;
                }
                other => return other,
            }
        }
    }

    fn offer_once(&self, shared: &Arc<Shared>, stop: &StopCheck) -> Result<Option<Session>, SendError> {
        let mut session = Session::open(shared, &self.target, &self.policy, stop)?;
        if !session.has(Feature::Offer) {
            self.skip_already_sent(shared);
            return Ok(Some(session)); // 1.0: the files go without an offer, the first one over this connection
        }
        let (message, offer_id) = self.offer_message();
        for job in &self.all {
            job.update(|t| (t.awaiting_acceptance, t.queued) = (true, false));
        }
        session.wire.send(&message).map_err(send_error)?;
        session.wire.timeout = ANSWER;
        let answer = match session.wire.receive() {
            Err(WireError::Stopped) => {
                session.wire.farewell(&control(MessageType::Cancel, &offer_id));
                session.wire.close();
                return Err(SendError::Cancelled);
            }
            other => other.map_err(send_error)?,
        };
        session.wire.timeout = TRANSFER;
        if answer.kind != Some(MessageType::OfferAck) {
            return Err(SendError::BadAnswer("offer"));
        }
        if !answer.flag("accepted").unwrap_or(false) {
            return Err(SendError::offer_refused(answer.text("reason")));
        }
        *lock(&self.offer_id) = Some(offer_id.clone());
        for job in &self.all {
            job.update(|t| (t.awaiting_acceptance, t.queued) = (false, true));
        }
        if !session.has(Feature::Session) {
            session.wire.close();
            self.skip_already_sent(shared);
            return Ok(None);
        }
        if self.sync.is_some() && session.has(Feature::Sync) {
            self.ask_missing(shared, &mut session, &offer_id)?;
        } else {
            self.skip_already_sent(shared);
        }
        session.used = Instant::now();
        Ok(Some(session))
    }

    fn offer_message(&self) -> (Message, String) {
        let offer_id = crate::new_id();
        let mut items: Vec<OfferItem> = Vec::new();
        let mut folders: HashMap<String, usize> = HashMap::new();
        for job in self.all.iter().filter(|j| !j.is_cancelled()) {
            let (name, folder, size) = job.update(|t| {
                if let Some((size, _)) = stat(Path::new(&t.path)) {
                    t.size = size; // it may have grown since it was picked
                }
                let (name, folder) = top_name(t);
                (offer_name(name, folder), folder, t.size)
            });
            match folders.get(&name).filter(|_| folder) {
                Some(&at) => {
                    items[at].size += size;
                    items[at].files += 1;
                }
                None => {
                    if folder {
                        folders.insert(name.clone(), items.len());
                    }
                    items.push(OfferItem { name, size, files: 1, folder });
                }
            }
        }
        let (total_files, total_bytes) = items.iter().fold((0, 0), |(f, b), i| (f + i.files, b + i.size));
        (offer(&Offer { offer_id: offer_id.clone(), items, total_files, total_bytes, sync: self.sync.is_some() }), offer_id)
    }

    // ---- folder sync: only what is missing

    fn entries(&self) -> Vec<SyncEntry> {
        self.all
            .iter()
            .map(|job| {
                job.read(|t| {
                    let (size, mtime_ns) = stat(Path::new(&t.path)).unwrap_or((t.size, 0));
                    SyncEntry { path: t.relative_path.clone().unwrap_or_else(|| t.name.clone()), size, mtime_ns }
                })
            })
            .collect()
    }

    fn ask_missing(&self, shared: &Arc<Shared>, session: &mut Session, offer_id: &str) -> Result<(), SendError> {
        let Some(sync_id) = &self.sync else { return Ok(()) };
        let entries = self.entries();
        let mut need = HashSet::new();
        for (part, files) in entries.chunks(SYNC_MAX_FILES).enumerate() {
            session.wire.send(&sync_query(offer_id, sync_id, files)).map_err(send_error)?;
            let answer = session.wire.receive().map_err(send_error)?;
            let list = answer.data.get("need").and_then(|n| n.as_array()).filter(|_| answer.kind == Some(MessageType::SyncAnswer));
            let list = list.ok_or(SendError::BadAnswer("sync"))?;
            need.extend(list.iter().filter_map(|i| i.as_u64()).map(|i| part * SYNC_MAX_FILES + i as usize));
        }
        self.keep_only(shared, &need, &entries);
        Ok(())
    }

    /// Receivers without the sync question (1.x): our own journal says what they have.
    fn skip_already_sent(&self, shared: &Arc<Shared>) {
        let Some(sync_id) = &self.sync else { return };
        let entries = self.entries();
        let need: HashSet<usize> = changed(&entries, &shared.store.sent_journal(sync_id)).into_iter().collect();
        self.keep_only(shared, &need, &entries);
    }

    fn keep_only(&self, shared: &Arc<Shared>, need: &HashSet<usize>, entries: &[SyncEntry]) {
        let mut waiting = lock(&self.waiting);
        waiting.clear();
        let mut there: Vec<usize> = Vec::new();
        for (i, job) in self.all.iter().enumerate() {
            if need.contains(&i) { waiting.push_back(job.clone()) } else { there.push(i) }
        }
        if there.is_empty() {
            return;
        }
        // Already there: no card, no history. All in one go, a folder can have a hundred thousand of them.
        if let Some(sync_id) = &self.sync {
            shared.store.put_sent(sync_id, there.iter().map(|&i| (entries[i].path.as_str(), Stamp { size: entries[i].size, mtime_ns: entries[i].mtime_ns })));
        }
        let ids: Vec<String> = there.iter().map(|&i| self.all[i].id.clone()).collect();
        shared.store.remove_history(&ids);
        // Whoever waits for these jobs goes on from here: everything about them is written by now.
        for &i in &there {
            self.all[i].busy.store(false, Ordering::SeqCst);
        }
        shared.jobs.remove(&ids);
        for id in ids {
            (shared.events)(Event::Job(id));
        }
    }

    // ---- the files

    /// The next file nobody paused; waits when only paused ones are left.
    fn next(&self, shared: &Shared) -> Option<Arc<Job>> {
        loop {
            {
                let mut waiting = lock(&self.waiting);
                if waiting.is_empty() || shared.is_closing() {
                    return None;
                }
                if let Some(at) = waiting.iter().position(|j| j.is_cancelled() || !j.wants_pause()) {
                    return waiting.remove(at);
                }
            }
            thread::sleep(STEP);
        }
    }

    fn work(&self, shared: &Arc<Shared>, mut session: Option<Session>) {
        while let Some(job) = self.next(shared) {
            let result = self.deliver(shared, &mut session, &job);
            let Err(error) = result else {
                self.settle(shared, &job, Status::Completed, None);
                continue;
            };
            if shared.is_closing() {
                break;
            }
            log::warn!("send: {error:?}");
            let all = is_network(&error) || is_final_for_all(&error);
            self.end(shared, &job, &error);
            if all {
                self.end_rest(shared, &error);
            }
        }
        if let Some(session) = session {
            session.wire.close();
        }
    }

    fn deliver(&self, shared: &Arc<Shared>, session: &mut Option<Session>, job: &Arc<Job>) -> Result<(), SendError> {
        let mut tries = 0;
        let mut spare = true;
        loop {
            let queued = || {
                job.update(|t| t.queued = true);
            };
            let gone = || job.is_cancelled() || shared.is_closing();
            let Some(turn) = shared.queue.wait(|| shared.settings().concurrent, gone, queued) else { return Err(SendError::Cancelled) };
            job.update(|t| (t.queued, t.status) = (false, Status::Connecting));
            let reused = session.is_some();
            let result = self.one_try(shared, session, job);
            drop(turn);
            let Err(error) = result else { return Ok(()) };
            let untouched = job.read(|t| t.done == t.resumed_from);
            if reused && spare && untouched && is_network(&error) {
                spare = false; // the kept-open connection had died meanwhile: that is not a failed try
                continue;
            }
            let limit = if is_network(&error) || error.is_busy() { RETRY.len() } else { RETRY_READ };
            if !error.retryable() || tries >= limit {
                return Err(error);
            }
            log::info!("try {}: {error:?}", tries + 1);
            job.update(|t| (t.retry, t.error, t.speed, t.status) = (tries as u32 + 1, Some(error.user_text()), 0.0, Status::Connecting));
            if shared.nap(RETRY[tries], || job.is_cancelled()) {
                return Err(SendError::Cancelled);
            }
            tries += 1;
        }
    }

    fn one_try(&self, shared: &Arc<Shared>, slot: &mut Option<Session>, job: &Arc<Job>) -> Result<(), SendError> {
        let stop = job.stop_check(&shared.closing);
        let kept = slot.take().filter(|s| s.used.elapsed() < SESSION_IDLE && s.still_fine(shared));
        let mut session = match kept {
            Some(session) => session,
            None => Session::open(shared, &self.target, &self.policy, &stop)?,
        };
        session.wire.set_stop(stop);
        let offer_id = lock(&self.offer_id).clone();
        let result = send_file(shared, &mut session, job, offer_id, self.sync.clone());
        if result.is_ok() && session.has(Feature::Session) {
            session.used = Instant::now();
            *slot = Some(session);
        } else {
            session.wire.close();
        }
        result
    }

    // ---- the end

    fn end(&self, shared: &Arc<Shared>, job: &Arc<Job>, error: &SendError) {
        let status = match error {
            SendError::Cancelled | SendError::CancelledByReceiver => Status::Cancelled,
            // Goes on by itself when the device is back.
            e if is_network(e) && self.policy.goes_on() && shared.settings().auto_resume && self.sync.is_none() && self.target.fingerprint.is_some() => {
                Status::Waiting
            }
            _ => Status::Failed,
        };
        if matches!(error, SendError::CancelledByReceiver) {
            job.update(|t| t.cancelled_by_receiver = true);
        }
        *lock(&job.failure) = Some(error.failure());
        let text = (!matches!(error, SendError::Cancelled)).then(|| error.user_text());
        self.settle(shared, job, status, text);
    }

    fn end_rest(&self, shared: &Arc<Shared>, error: &SendError) {
        if shared.is_closing() {
            return; // what is unfinished stays in the list of unfinished sends
        }
        let rest: Vec<Arc<Job>> = lock(&self.waiting).drain(..).collect();
        for job in rest {
            if job.is_cancelled() { self.end(shared, &job, &SendError::Cancelled) } else { self.end(shared, &job, error) }
        }
    }

    fn settle(&self, shared: &Arc<Shared>, job: &Arc<Job>, status: Status, error: Option<String>) {
        job.busy.store(false, Ordering::SeqCst);
        if status == Status::Waiting {
            job.update(|t| (t.status, t.error, t.speed, t.queued) = (Status::Waiting, error, 0.0, false));
        } else {
            job.finish(status, error);
            if self.sync.is_none() {
                shared.store.drop_pending(&job.id);
            }
        }
        let done = job.snapshot();
        shared.store.put_transfers([&done]);
        (shared.events)(Event::Finished(Box::new(done)));
    }
}

// ------------------------------------------------------------------ one file

/// Reads ahead and hashes. Small files are read on the spot, without a thread.
enum Chunks {
    Small { data: Option<Vec<u8>>, hash: String },
    Large { chunks: Receiver<io::Result<Vec<u8>>>, spare: Sender<Vec<u8>>, thread: JoinHandle<Option<String>> },
}

impl Chunks {
    fn new(mut file: File, start: u64, size: u64, piece: usize, stop: StopCheck) -> Result<Self, SendError> {
        let left = size - start;
        if left <= piece as u64 && start == 0 {
            let mut data = vec![0u8; left as usize];
            file.read_exact(&mut data).map_err(|e| if e.kind() == io::ErrorKind::UnexpectedEof { SendError::SourceChanged } else { SendError::Read(e) })?;
            let hash = crate::identity::cert_sha256(&data);
            return Ok(Self::Small { data: (left > 0).then_some(data), hash });
        }
        let (chunk_out, chunks) = sync_channel(2);
        let (spare, spare_in) = channel::<Vec<u8>>();
        let thread = thread::Builder::new().name("read".into()).spawn(move || {
            let mut hash = Context::new(&SHA256);
            let prefix = file.seek(SeekFrom::Start(0)).and_then(|_| hash_exactly(&mut file, &mut hash, start, || stop()));
            if let Err(e) = prefix {
                let _ = chunk_out.send(Err(e));
                return None;
            }
            let mut left = left;
            while left > 0 {
                let mut chunk = spare_in.try_recv().unwrap_or_default();
                chunk.resize(left.min(piece as u64) as usize, 0);
                if let Err(e) = file.read_exact(&mut chunk) {
                    let _ = chunk_out.send(Err(e));
                    return None;
                }
                hash.update(&chunk);
                left -= chunk.len() as u64;
                chunk_out.send(Ok(chunk)).ok()?;
            }
            Some(hex(hash.finish().as_ref()))
        });
        Ok(Self::Large { chunks, spare, thread: thread.map_err(SendError::Read)? })
    }

    /// The next chunk; `None` when it is not read yet.
    fn next(&mut self, wait: Duration) -> Result<Option<Vec<u8>>, SendError> {
        match self {
            Self::Small { data, .. } => Ok(data.take()),
            Self::Large { chunks, .. } => match chunks.recv_timeout(wait) {
                Ok(Ok(chunk)) => Ok(Some(chunk)),
                Ok(Err(e)) if e.kind() == io::ErrorKind::UnexpectedEof => Err(SendError::SourceChanged),
                Ok(Err(e)) => Err(SendError::Read(e)),
                Err(RecvTimeoutError::Timeout) => Ok(None),
                Err(RecvTimeoutError::Disconnected) => Err(SendError::SourceChanged),
            },
        }
    }

    fn give_back(&self, chunk: Vec<u8>) {
        if let Self::Large { spare, .. } = self {
            let _ = spare.send(chunk);
        }
    }

    fn small_checksum(&self) -> Option<String> {
        if let Self::Small { hash, .. } = self { Some(hash.clone()) } else { None }
    }

    fn checksum(self) -> Result<String, SendError> {
        match self {
            Self::Small { hash, .. } => Ok(hash),
            Self::Large { thread, .. } => thread.join().ok().flatten().ok_or(SendError::SourceChanged),
        }
    }
}

fn open_source(path: &Path) -> Result<(File, u64, i64), SendError> {
    let missing = |e: io::Error| if e.kind() == io::ErrorKind::NotFound { SendError::SourceMissing } else { SendError::Read(e) };
    let meta = path.metadata().map_err(missing)?;
    if !meta.is_file() {
        return Err(SendError::SourceNotFile);
    }
    let file = File::open(path).map_err(missing)?;
    let meta = file.metadata().map_err(SendError::Read)?;
    Ok((file, meta.len(), mtime_ns(&meta)))
}

struct Pump<'a> {
    session: &'a mut Session,
    job: &'a Arc<Job>,
    id: String,
    /// Sizes of the chunks on the way, oldest first.
    flying: VecDeque<u64>,
    acked: u64,
    told_pause: bool,
    confirmed: bool,
    heard: Instant,
}

impl Pump<'_> {
    fn fail(&mut self, error: WireError) -> SendError {
        if self.job.is_cancelled() {
            self.session.wire.farewell(&control(MessageType::Cancel, &self.id));
            return SendError::Cancelled;
        }
        if matches!(error, WireError::Io(_) | WireError::Closed)
            && let Some(reason) = self.last_words()
        {
            return reason;
        }
        send_error(error)
    }

    /// The receiver may have said why before it closed.
    fn last_words(&mut self) -> Option<SendError> {
        self.session.wire.deadline = Some(Instant::now() + Duration::from_millis(1500));
        loop {
            let message = self.session.wire.receive().ok()?;
            match message.kind {
                Some(MessageType::TransferError) => return Some(SendError::from_receiver(message.text("error"))),
                Some(MessageType::Cancel) => return Some(SendError::CancelledByReceiver),
                _ => {}
            }
        }
    }

    fn put(&mut self, message: &Message) -> Result<(), SendError> {
        self.session.wire.send(message).map_err(|e| self.fail(e))
    }

    /// Takes one message from the receiver if one comes within `limit`.
    fn hear(&mut self, limit: Duration) -> Result<bool, SendError> {
        if !self.session.wire.has_data(limit) {
            return Ok(false);
        }
        let message = self.session.wire.receive().map_err(|e| self.fail(e))?;
        self.heard = Instant::now();
        match message.kind {
            Some(MessageType::ChunkAck) => {
                let size = self.flying.pop_front().ok_or(SendError::BadAnswer("ack"))?;
                self.acked += size;
                if message.flag("pause_requested").unwrap_or(false) {
                    self.job.set_remote_paused(true);
                }
            }
            Some(MessageType::Pause) => self.job.set_remote_paused(true),
            Some(MessageType::Resume) => self.job.set_remote_paused(false),
            Some(MessageType::TransferCompleteAck) => {
                if !message.flag("success").unwrap_or(false) {
                    return Err(SendError::from_receiver(message.text("error")));
                }
                self.confirmed = true;
            }
            Some(MessageType::Cancel) => return Err(SendError::CancelledByReceiver),
            Some(MessageType::TransferError) => return Err(SendError::from_receiver(message.text("error"))),
            Some(MessageType::Ping | MessageType::Pong) => {}
            _ => return Err(SendError::BadAnswer("chunk")),
        }
        Ok(true)
    }

    fn check_cancel(&mut self) -> Result<(), SendError> {
        if self.job.is_cancelled() || self.session.wire.is_stopped() {
            return Err(self.fail(WireError::Stopped));
        }
        Ok(())
    }

    /// The user's pause button, told to the other side once.
    fn sync_pause(&mut self) -> Result<bool, SendError> {
        let wanted = self.job.wants_pause();
        if wanted != self.told_pause {
            self.put(&control(if wanted { MessageType::Pause } else { MessageType::Resume }, &self.id.clone()))?;
            self.told_pause = wanted;
        }
        let held = wanted || self.job.is_remote_paused();
        if held {
            self.heard = Instant::now();
        }
        Ok(held)
    }

    fn check_silence(&self, limit: Duration) -> Result<(), SendError> {
        if self.heard.elapsed() > limit { Err(SendError::Network(io::ErrorKind::TimedOut.into())) } else { Ok(()) }
    }
}

fn send_file(shared: &Arc<Shared>, session: &mut Session, job: &Arc<Job>, offer_id: Option<String>, sync_id: Option<String>) -> Result<(), SendError> {
    let t = job.snapshot();
    let (file, size, mtime) = open_source(Path::new(&t.path))?;
    job.update(|t| t.size = size);
    let relative = t.relative_path.clone();
    let info = FileInfo {
        transfer_id: t.id.clone(),
        filename: t.name.clone(),
        filesize: size,
        mtime_ns: Some(mtime),
        offer_id,
        relative_path: relative.clone(),
        folder_name: t.folder_name.clone(),
        folder_total: t.folder_total,
        folder_id: t.folder_id.clone(),
        sync_id: sync_id.clone().filter(|_| session.has(Feature::Sync)),
    };
    let start = announce(session, job, &info)?;

    let limit = shared.settings().speed_limit;
    let piece = if limit > 0 { session.piece.min(usize::try_from(limit / 4).unwrap_or(usize::MAX).max(64 * 1024)) } else { session.piece };
    let window = if session.has(Feature::Window) { WINDOW_CHUNKS } else { 1 };
    let mut chunks = Chunks::new(file, start.1, size, piece, job.stop_check(&shared.closing))?;
    let total = size.div_ceil(piece as u64);
    job.begin(start.1);
    let mut index = start.0;
    let mut unsent = size - start.1;
    let mut meter = SpeedMeter::new(Instant::now(), start.1);
    let mut shown = Instant::now();
    let mut spoke = Instant::now();
    let mut pump = Pump {
        id: t.id.clone(),
        job,
        flying: VecDeque::new(),
        acked: start.1,
        told_pause: false,
        confirmed: false,
        heard: Instant::now(),
        session,
    };
    // A file of one chunk: bytes and "complete" go out together, one wait less for each of thousands of small files.
    let single = window > 1 && start.1 == 0 && size > 0 && size <= piece as u64;
    let mut completed = None;
    let mut held = false;
    while unsent > 0 || !pump.flying.is_empty() {
        pump.check_cancel()?;
        let was_held = std::mem::replace(&mut held, pump.sync_pause()?);
        if was_held && !held {
            meter = SpeedMeter::new(Instant::now(), pump.acked);
        }
        let mut idle = true;
        if !held && unsent > 0 && pump.flying.len() < window {
            // Nothing on the way: wait for the disk; otherwise the acks matter as well.
            let patience = if pump.flying.is_empty() { STEP } else { Duration::from_millis(5) };
            if let Some(chunk) = chunks.next(patience)? {
                let limit = shared.settings().speed_limit;
                let pause = shared.limiter.take(chunk.len(), limit);
                // (another limit chosen meanwhile holds at once)
                if !pause.is_zero()
                    && shared.nap(pause, || job.is_cancelled() || shared.settings().speed_limit != limit)
                    && (job.is_cancelled() || shared.is_closing())
                {
                    return Err(pump.fail(WireError::Stopped));
                }
                // A "cancel" that came meanwhile must be read before writing: 1.x closes right after it, and a write
                // to a closed connection throws away what was not read yet.
                while pump.hear(Duration::ZERO)? {}
                let header = chunk_data(&pump.id, index, total).frame();
                let length = (chunk.len() as u32).to_be_bytes();
                let ending = if single { chunks.small_checksum() } else { None };
                let complete = ending.as_deref().map(|hash| transfer_complete(&pump.id, hash).frame()).unwrap_or_default();
                pump.session.wire.write_parts(&[&header, &length, &chunk, &complete]).map_err(|e| pump.fail(e))?;
                completed = ending;
                if pump.flying.is_empty() {
                    pump.heard = Instant::now();
                }
                spoke = Instant::now();
                pump.flying.push_back(chunk.len() as u64);
                unsent -= chunk.len() as u64;
                index += 1;
                chunks.give_back(chunk);
                idle = false;
            } else if pump.flying.is_empty() {
                // Still hashing the part the receiver has already.
                pump.heard = Instant::now();
                if spoke.elapsed() > KEEP_ALIVE && pump.session.has(Feature::Session) {
                    spoke = Instant::now();
                    pump.put(&Message::new(MessageType::Ping, serde_json::json!({})))?;
                }
            }
        }
        // Acks that are there already; when nothing else can be done, wait for one.
        let full = held || unsent == 0 || pump.flying.len() >= window;
        while pump.hear(if full && idle { STEP } else { Duration::ZERO })? {
            idle = false;
        }
        pump.check_silence(TRANSFER)?;
        if shown.elapsed() >= PROGRESS {
            shown = Instant::now();
            let (done, speed) = (pump.acked, meter.update(shown, pump.acked));
            job.update(|t| (t.done, t.speed) = (done, if t.status == Status::Paused { 0.0 } else { speed }));
        }
    }
    let acked = pump.acked;
    job.update(|t| t.done = acked);

    let checksum = match completed {
        Some(checksum) => checksum,
        None => {
            let checksum = chunks.checksum()?;
            let id = pump.id.clone();
            pump.put(&transfer_complete(&id, &checksum))?;
            checksum
        }
    };
    let must_confirm = pump.session.has(Feature::CompleteAck);
    pump.heard = Instant::now();
    while must_confirm && !pump.confirmed {
        pump.check_cancel()?;
        match pump.hear(STEP) {
            Ok(_) => {}
            Err(SendError::Network(_)) => return Err(SendError::NotConfirmed),
            Err(e) => return Err(e),
        }
        if pump.check_silence(TRANSFER).is_err() {
            return Err(SendError::NotConfirmed);
        }
    }
    let confirmed = pump.confirmed;
    job.update(|t| (t.checksum, t.verified) = (Some(checksum), confirmed));
    if let Some(sync_id) = &sync_id {
        shared.store.put_sent(sync_id, [(relative.as_deref().unwrap_or(&t.name), Stamp { size, mtime_ns: mtime })]);
    }
    Ok(())
}

/// Announces the file; `(chunk index, byte)` to start from.
fn announce(session: &mut Session, job: &Arc<Job>, info: &FileInfo) -> Result<(u64, u64), SendError> {
    let id = &info.transfer_id;
    let mut pump = Pump { id: id.clone(), job, flying: VecDeque::new(), acked: 0, told_pause: false, confirmed: false, heard: Instant::now(), session };
    pump.put(&file_info(info))?;
    let asked = Instant::now();
    while !pump.session.wire.has_data(STEP) {
        pump.check_cancel()?;
        if asked.elapsed() > ANSWER {
            return Err(SendError::Network(io::ErrorKind::TimedOut.into()));
        }
        if asked.elapsed() > Duration::from_millis(600) && !job.read(|t| t.awaiting_acceptance) {
            job.update(|t| t.awaiting_acceptance = true);
        }
    }
    let answer = pump.session.wire.receive().map_err(|e| pump.fail(e))?;
    match answer.kind {
        Some(MessageType::FileInfoAck) => {
            let at = (answer.number("resumed_from_chunk").unwrap_or(0), answer.number("resumed_bytes").unwrap_or(0));
            Ok(if at.1 <= info.filesize { at } else { (0, 0) })
        }
        Some(MessageType::FileInfoReject) => Err(SendError::from_receiver(answer.text("reason"))),
        Some(MessageType::TransferError) => Err(SendError::from_receiver(answer.text("error"))),
        Some(MessageType::Cancel) => Err(SendError::CancelledByReceiver),
        _ => Err(SendError::BadAnswer("file")),
    }
}
