//! One incoming file, from the accepted request to its final name.

use crate::job::{Job, lock};
use crate::partfile::{Writer, discard, finalize, part_path, resume_point, safe_target};
use crate::shared::{Event, Shared};
use crate::wire::{Breaker, Wire, WireError};
use std::collections::HashMap;
use std::io;
use std::path::Path;
use std::sync::{Arc, Condvar, Mutex, PoisonError};
use std::time::{Duration, Instant};
use tt_core::admission::{Peer, TARGET_ESCAPE};
use tt_core::errors::{BUSY, ReceiveError};
use tt_core::names::target_components;
use tt_core::protocol::{
    Feature, Features, FileInfo, MAX_CHUNK, MessageType, chunk_ack, control, file_info_ack, file_info_reject, transfer_complete_ack, transfer_error,
};
use tt_core::sync::{Stamp, Written, may_replace};
use tt_core::transfer::{Direction, SpeedMeter, Status, Transfer};

const PIECE_ENCRYPTED: u64 = 256 * 1024;
const RESERVE: u64 = 1024 * 1024;
const TAKE_OVER: Duration = Duration::from_secs(10);
const COMPLETE_WAIT: Duration = Duration::from_secs(60);
const PROGRESS: Duration = Duration::from_millis(200);
const STEP: Duration = Duration::from_millis(250);
/// Messages without a meaning here (ping, late pause) that are skipped before it counts as nonsense.
const MAX_STRAY: u32 = 50;

/// May the connection carry another request?
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum After {
    Next,
    Close,
}

struct Live {
    sender: String,
    transfer_id: String,
    breaker: Breaker,
    token: u64,
}

/// Who is writing which `.part` right now: two connections must never write the same one.
#[derive(Default)]
pub struct LiveParts {
    inner: Mutex<(u64, HashMap<String, Live>)>,
    freed: Condvar,
}

pub struct Claim<'a> {
    parts: &'a LiveParts,
    key: String,
    token: u64,
}

impl LiveParts {
    /// The same transfer over a new connection takes over from a dead one; anybody else is refused.
    fn claim(&self, part: &Path, sender: &str, transfer_id: &str, breaker: Breaker) -> Option<Claim<'_>> {
        let key = part.to_string_lossy().to_lowercase();
        let until = Instant::now() + TAKE_OVER;
        let mut inner = lock(&self.inner);
        while let Some(old) = inner.1.get(&key) {
            if old.sender != sender || old.transfer_id != transfer_id || Instant::now() >= until {
                return None;
            }
            old.breaker.trip();
            inner = self.freed.wait_timeout(inner, STEP).unwrap_or_else(PoisonError::into_inner).0;
        }
        inner.0 += 1;
        let token = inner.0;
        inner.1.insert(key.clone(), Live { sender: sender.into(), transfer_id: transfer_id.into(), breaker, token });
        Some(Claim { parts: self, key, token })
    }
}

impl Drop for Claim<'_> {
    fn drop(&mut self) {
        let mut inner = lock(&self.parts.inner);
        if inner.1.get(&self.key).is_some_and(|l| l.token == self.token) {
            inner.1.remove(&self.key);
        }
        self.parts.freed.notify_all();
    }
}

/// The card's id: a sender chooses its transfer ids itself, so they are kept apart by who sent them.
pub fn receive_id(peer: &Peer, transfer_id: &str) -> String {
    let (a, b) = peer.origin();
    format!("r{}-{transfer_id}", &crate::identity::cert_sha256(format!("{a}|{b}").as_bytes())[..10])
}

pub fn stamp_of(path: &Path) -> Option<Stamp> {
    let meta = path.metadata().ok().filter(|m| m.is_file())?;
    Some(Stamp { size: meta.len(), mtime_ns: mtime_ns(&meta) })
}

pub fn mtime_ns(meta: &std::fs::Metadata) -> i64 {
    meta.modified()
        .ok()
        .and_then(|at| match at.duration_since(std::time::UNIX_EPOCH) {
            Ok(after) => i64::try_from(after.as_nanos()).ok(),
            Err(before) => i64::try_from(before.duration().as_nanos()).ok().map(|n| -n),
        })
        .unwrap_or(0)
}

fn set_mtime(path: &Path, mtime_ns: i64) -> io::Result<()> {
    let age = Duration::from_nanos(mtime_ns.unsigned_abs());
    let at = if mtime_ns >= 0 { std::time::UNIX_EPOCH.checked_add(age) } else { std::time::UNIX_EPOCH.checked_sub(age) };
    let at = at.ok_or(io::ErrorKind::InvalidInput)?;
    std::fs::OpenOptions::new().write(true).open(path)?.set_modified(at)
}

/// "1,5 GB" the way 1.x wrote sizes in its refusals.
pub fn format_bytes(bytes: u64) -> String {
    let mut value = bytes as f64;
    for unit in ["B", "KB", "MB", "GB"] {
        if value < 1024.0 {
            return format!("{value:.2} {unit}");
        }
        value /= 1024.0;
    }
    format!("{value:.2} TB")
}

fn refuse(wire: &mut Wire, id: &str, reason: &str) -> After {
    log::warn!("refused: {reason}");
    if wire.send(&file_info_reject(id, reason)).is_ok() { After::Next } else { After::Close }
}

/// Receives one accepted file. `sync`: a folder sync's file (its journal decides what may be replaced).
pub fn receive_file(shared: &Arc<Shared>, wire: &mut Wire, peer: &Peer, features: &Features, info: &FileInfo, sync: bool) -> After {
    let settings = shared.settings();
    let id = &info.transfer_id;
    let components = target_components(info.relative_path.as_deref(), &info.filename);
    if let Err(e) = std::fs::create_dir_all(&settings.folder) {
        return refuse(wire, id, &ReceiveError::Disk(e).user_text());
    }
    let Some(target) = safe_target(&settings.folder, &components) else {
        return refuse(wire, id, TARGET_ESCAPE);
    };
    let part = part_path(&target);
    let (fingerprint, proof) = peer.origin();
    let sender = format!("{fingerprint}|{proof}");
    let Ok(breaker) = wire.breaker() else { return After::Close };
    let Some(_claim) = shared.parts.claim(&part, &sender, id, breaker) else {
        return refuse(wire, id, BUSY);
    };
    if let Some(dir) = target.parent()
        && let Err(e) = std::fs::create_dir_all(dir)
    {
        return refuse(wire, id, &ReceiveError::Disk(e).user_text());
    }
    let piece = if wire.is_encrypted() { PIECE_ENCRYPTED } else { settings.chunk as u64 };
    let resumed = if features.contains(&Feature::ResumeMeta) { resume_point(&part, info, &target, &sender, piece) } else { 0 };
    let missing = info.filesize - resumed;
    if let Some(free) = tt_win::files::free_space(&target)
        && missing > 0
        && missing + RESERVE > free + part.metadata().map_or(0, |m| m.len()).saturating_sub(resumed)
    {
        return refuse(wire, id, &format!("Diskte yeterli boş alan yok (gerekli: {}, boş: {}).", format_bytes(missing), format_bytes(free)));
    }
    let writer = match Writer::start(&part, info, &target, &sender, resumed, piece) {
        Ok(writer) => writer,
        Err(e) => return refuse(wire, id, &ReceiveError::Disk(e).user_text()),
    };

    let job = open_job(shared, peer, info, &target, sync);
    wire.set_stop(job.stop_check(&shared.closing));
    if wire.send(&file_info_ack(id, resumed / piece, resumed)).is_err() {
        job.finish(Status::Failed, Some(ReceiveError::Incomplete(resumed, info.filesize).user_text()));
        return settle(shared, &job, After::Close);
    }
    job.begin(resumed);
    let old_sender = features.is_empty();
    let result = take_bytes(shared, wire, &job, info, &writer, resumed).and_then(|()| complete(wire, old_sender)).and_then(|theirs| {
        let ours = writer.finish().map_err(ReceiveError::Disk)?;
        if theirs.as_deref().is_some_and(|t| t != ours) {
            return Err(ReceiveError::Integrity);
        }
        let place = put_in_place(shared, &part, &target, info, &sender, sync, settings.overwrite)?;
        Ok((place, ours, theirs.is_some()))
    });
    let after = match result {
        Ok((place, checksum, verified)) => {
            let told = wire.send(&transfer_complete_ack(id)).is_ok();
            job.update(|t| {
                t.path = place.to_string_lossy().into_owned();
                t.name = place.file_name().unwrap_or_default().to_string_lossy().into_owned();
                t.checksum = Some(checksum);
                t.verified = verified;
            });
            job.finish(Status::Completed, None);
            if told { After::Next } else { After::Close }
        }
        Err(error) => {
            log::warn!("receive: {error:?}");
            match &error {
                ReceiveError::Cancelled => {
                    if job.is_cancelled() {
                        wire.farewell(&control(MessageType::Cancel, id));
                    }
                    discard(&part);
                    job.finish(Status::Cancelled, None);
                }
                ReceiveError::Incomplete(..) | ReceiveError::NoCompletion | ReceiveError::Network(_) => {
                    // The connection is gone: the partial file waits for the sender's next try.
                    job.finish(Status::Failed, Some(error.user_text()));
                }
                _ => {
                    if matches!(error, ReceiveError::Integrity | ReceiveError::TooMuch(..)) {
                        discard(&part);
                    }
                    wire.farewell(&transfer_error(id, &error.wire_text(old_sender)));
                    job.finish(Status::Failed, Some(error.user_text()));
                }
            }
            After::Close
        }
    };
    settle(shared, &job, after)
}

/// The card of this transfer: the one of an earlier try goes on, a new one otherwise.
fn open_job(shared: &Arc<Shared>, peer: &Peer, info: &FileInfo, target: &Path, sync: bool) -> Arc<Job> {
    let id = receive_id(peer, &info.transfer_id);
    let name = target.file_name().unwrap_or_default().to_string_lossy().into_owned();
    let fill = |t: &mut Transfer| {
        t.device_name.clone_from(&peer.name);
        t.device_ip.clone_from(&peer.ip);
        t.relative_path.clone_from(&info.relative_path);
        t.folder_name.clone_from(&info.folder_name);
        t.folder_id.clone_from(&info.folder_id);
        t.folder_total = info.folder_total;
        t.batch_id.clone_from(&info.offer_id);
        t.sync = sync;
        t.size = info.filesize;
        t.path = target.to_string_lossy().into_owned();
        t.name.clone_from(&name);
        t.status = Status::Connecting;
    };
    let job = match shared.jobs.get(&id) {
        Some(job) => {
            job.reopen();
            job.update(fill);
            job
        }
        None => {
            let mut transfer = Transfer::new(id, Direction::Receive, String::new(), String::new(), info.filesize);
            fill(&mut transfer);
            shared.new_job(transfer)
        }
    };
    job.busy.store(true, std::sync::atomic::Ordering::SeqCst);
    job
}

fn settle(shared: &Arc<Shared>, job: &Arc<Job>, after: After) -> After {
    job.busy.store(false, std::sync::atomic::Ordering::SeqCst);
    let done = job.snapshot();
    shared.store.put_transfers([&done]);
    (shared.events)(Event::Finished(Box::new(done)));
    after
}

fn lost(error: WireError, got: u64, size: u64) -> ReceiveError {
    match error {
        WireError::Closed | WireError::Stopped => ReceiveError::Incomplete(got, size),
        other => ReceiveError::Network(other.into_io()),
    }
}

fn take_bytes(shared: &Shared, wire: &mut Wire, job: &Arc<Job>, info: &FileInfo, writer: &Writer, resumed: u64) -> Result<(), ReceiveError> {
    let (id, size) = (&info.transfer_id, info.filesize);
    let mut got = resumed;
    let mut told_pause = false;
    let mut stray = 0;
    let mut heard = Instant::now();
    let mut meter = SpeedMeter::new(Instant::now(), got);
    let mut shown = Instant::now();
    while got < size {
        if job.is_cancelled() {
            return Err(ReceiveError::Cancelled);
        }
        if writer.has_failed() {
            return Ok(()); // `finish` says why
        }
        // (the wire looks at this only while it waits, and bytes that keep coming leave nothing to wait for)
        if shared.is_closing() {
            return Err(lost(WireError::Stopped, got, size));
        }
        if told_pause && !job.wants_pause() {
            told_pause = false;
            wire.send(&control(MessageType::Resume, id)).map_err(|e| lost(e, got, size))?;
        }
        if !wire.has_data(STEP) {
            let quiet = !told_pause && !job.is_remote_paused();
            if quiet && heard.elapsed() > wire.timeout {
                return Err(ReceiveError::Network(io::ErrorKind::TimedOut.into()));
            }
            if !quiet {
                heard = Instant::now();
            }
            continue;
        }
        let had = got;
        let failed = |e: WireError| if job.is_cancelled() { ReceiveError::Cancelled } else { lost(e, had, size) };
        let message = wire.receive().map_err(failed)?;
        heard = Instant::now();
        match message.kind {
            Some(MessageType::ChunkData) => {}
            Some(MessageType::Cancel) => return Err(ReceiveError::Cancelled),
            Some(MessageType::Pause) => {
                job.set_remote_paused(true);
                continue;
            }
            Some(MessageType::Resume) => {
                job.set_remote_paused(false);
                meter = SpeedMeter::new(Instant::now(), got);
                continue;
            }
            Some(MessageType::TransferComplete) => return Err(ReceiveError::Incomplete(got, size)),
            _ => {
                stray += 1;
                if stray > MAX_STRAY {
                    return Err(ReceiveError::Network(io::ErrorKind::InvalidData.into()));
                }
                continue;
            }
        }
        let mut length = [0u8; 4];
        wire.read_exact(&mut length).map_err(failed)?;
        let length = u32::from_be_bytes(length) as usize;
        if length == 0 || length > MAX_CHUNK {
            return Err(ReceiveError::Network(io::ErrorKind::InvalidData.into()));
        }
        if got + length as u64 > size {
            return Err(ReceiveError::TooMuch(got + length as u64, size));
        }
        let mut chunk = writer.buffer();
        chunk.resize(length, 0);
        wire.read_exact(&mut chunk).map_err(failed)?;
        if !writer.push(chunk) {
            return Ok(());
        }
        got += length as u64;
        stray = 0;
        let pause = job.wants_pause();
        told_pause |= pause;
        let index = message.number("chunk_index").unwrap_or(0);
        wire.send(&chunk_ack(id, index, pause)).map_err(failed)?;
        if shown.elapsed() >= PROGRESS || got == size {
            shown = Instant::now();
            let speed = meter.update(shown, got);
            job.update(|t| (t.done, t.speed) = (got, if t.status == Status::Paused { 0.0 } else { speed }));
        }
        // The speed limit holds for receiving too: not reading slows the sender down.
        let limit = shared.settings().speed_limit;
        let wait = shared.limiter_in.take(length, limit);
        if got < size && !wait.is_zero() {
            shared.nap(wait, || job.is_cancelled() || job.wants_pause() || shared.settings().speed_limit != limit);
            heard = Instant::now();
        }
    }
    if told_pause {
        // The last chunk carried a pause: the sender would wait for ever before it says "complete".
        wire.send(&control(MessageType::Resume, id)).map_err(|e| lost(e, got, size))?;
    }
    Ok(())
}

/// Waits for the sender's "complete"; its checksum when it sent one.
fn complete(wire: &mut Wire, old_sender: bool) -> Result<Option<String>, ReceiveError> {
    let until = Instant::now() + COMPLETE_WAIT;
    wire.deadline = Some(until);
    let mut result = Err(ReceiveError::NoCompletion);
    for _ in 0..MAX_STRAY {
        match wire.receive() {
            Ok(m) if m.kind == Some(MessageType::TransferComplete) => {
                result = Ok(m.text("checksum").map(str::to_lowercase).filter(|c| c.len() == 64));
                break;
            }
            Ok(m) if m.kind == Some(MessageType::Cancel) => {
                result = Err(ReceiveError::Cancelled);
                break;
            }
            Ok(_) => {}
            Err(_) => break,
        }
    }
    wire.deadline = None;
    match result {
        Err(ReceiveError::NoCompletion) if old_sender => Ok(None), // 1.0 did not always say it
        other => other,
    }
}

fn put_in_place(shared: &Shared, part: &Path, target: &Path, info: &FileInfo, sender: &str, sync: bool, overwrite: bool) -> Result<std::path::PathBuf, ReceiveError> {
    let (Some(sync_id), Some(mtime), true) = (&info.sync_id, info.mtime_ns, sync) else {
        return finalize(part, target, overwrite).map_err(ReceiveError::Finalize);
    };
    let key = info.relative_path.as_deref().unwrap_or(&info.filename);
    let written = shared.store.written(sender, sync_id, key);
    let place = finalize(part, target, may_replace(written.as_ref(), stamp_of(target))).map_err(ReceiveError::Finalize)?;
    let _ = set_mtime(&place, mtime);
    if let Some(local) = stamp_of(&place) {
        let source = Stamp { size: info.filesize, mtime_ns: mtime };
        shared.store.put_written(sender, sync_id, key, &Written { source, local });
    }
    Ok(place)
}
