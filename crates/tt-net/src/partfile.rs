//! A file on its way in: `<name>.part` beside `<name>.part.meta`, a thread that writes and hashes, and the final name.

use crate::identity::hex;
use crate::job::lock;
use aws_lc_rs::digest::{Context, SHA256};
use serde_json::{Value, json};
use std::collections::VecDeque;
use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, Mutex, PoisonError};
use std::thread::{self, JoinHandle};
use std::time::Duration;
use tt_core::errors::{OsKind, classify};
use tt_core::names::split_ext;
use tt_core::protocol::FileInfo;
use tt_win::files::rename_new;

const QUEUE_BYTES: usize = 24 * 1024 * 1024;
/// A flushed file goes to the disk in steps of this size: all of it at the end would hold up the whole computer, and the
/// card would stand at 100 % on a slow disk.
const FLUSH_EVERY: u64 = 128 * 1024 * 1024;
/// Files at least this big are flushed to the disk before the sender hears "done".
const FLUSH_FROM: u64 = 1024 * 1024;
/// Up to here a file is written on the connection's own thread: thousands of small files need no thread each.
const DIRECT_UP_TO: u64 = 1024 * 1024;

/// The target below `root`, or `None` when a link on the way leads out of it.
pub fn safe_target(root: &Path, components: &[String]) -> Option<PathBuf> {
    let base = root.canonicalize().ok()?;
    let mut path = root.to_path_buf();
    for part in components {
        path.push(part);
        if let Ok(real) = path.canonicalize()
            && !real.starts_with(&base)
        {
            return None;
        }
    }
    Some(path)
}

fn with_suffix(path: &Path, suffix: &str) -> PathBuf {
    let mut name = path.as_os_str().to_os_string();
    name.push(suffix);
    name.into()
}

pub fn part_path(target: &Path) -> PathBuf {
    with_suffix(target, ".part")
}

fn meta_path(part: &Path) -> PathBuf {
    with_suffix(part, ".meta")
}

/// `name (1).ext`, the first that is free.
pub fn unique(path: &Path) -> PathBuf {
    if !path.exists() {
        return path.to_path_buf();
    }
    let name = path.file_name().unwrap_or_default().to_string_lossy();
    let (stem, ext) = split_ext(&name);
    (1..).map(|n| path.with_file_name(format!("{stem} ({n}){ext}"))).find(|p| !p.exists()).unwrap_or_else(|| path.to_path_buf())
}

pub fn discard(part: &Path) {
    let _ = fs::remove_file(part);
    let _ = fs::remove_file(meta_path(part));
}

fn meta_of(info: &FileInfo, target: &Path, sender: &str) -> Value {
    json!({
        "v": 1, "transfer_id": info.transfer_id, "filename": target.file_name().unwrap_or_default().to_string_lossy(),
        "relative_path": info.relative_path.as_deref().unwrap_or(""), "filesize": info.filesize, "mtime_ns": info.mtime_ns, "sender": sender,
    })
}

/// How many bytes of an unfinished file can be kept: a whole number of pieces, and never all of it (so the sender always
/// has something left to send). 0 = start over.
pub fn resume_point(part: &Path, info: &FileInfo, target: &Path, sender: &str, piece: u64) -> u64 {
    let Ok(have) = fs::metadata(part).map(|m| m.len()) else { return 0 };
    let wanted = meta_of(info, target, sender);
    let stored: Option<Value> = fs::read(meta_path(part)).ok().and_then(|b| serde_json::from_slice(&b).ok());
    let matches = info.mtime_ns.is_some()
        && stored.is_some_and(|s| ["v", "filename", "relative_path", "filesize", "mtime_ns", "sender"].iter().all(|k| s.get(k) == wanted.get(k)));
    if !matches || have > info.filesize {
        return 0;
    }
    have.min(info.filesize.saturating_sub(1)) / piece * piece
}

/// Runs a disk action again while another program (antivirus, indexer) holds the file.
fn patiently<T>(times: u32, mut action: impl FnMut() -> io::Result<T>) -> io::Result<T> {
    let mut wait = 20;
    for _ in 1..times {
        match action() {
            Err(e) if matches!(classify(&e), Some(OsKind::Locked | OsKind::AccessDenied)) => thread::sleep(Duration::from_millis(wait)),
            other => return other,
        }
        wait = (wait * 2).min(500);
    }
    action()
}

#[derive(Default)]
struct Queue {
    waiting: VecDeque<Vec<u8>>,
    bytes: usize,
    spare: Vec<Vec<u8>>,
    failed: bool,
    ended: bool,
}

type Desk = Arc<(Mutex<Queue>, Condvar)>;

/// Writes and hashes. Big files on a thread of their own, so the network never waits for the disk (up to 24 MiB).
pub enum Writer {
    Direct(Mutex<Direct>),
    Threaded(Threaded),
}

pub struct Direct {
    file: File,
    hash: Context,
    at: u64,
    error: Option<io::Error>,
}

pub struct Threaded {
    desk: Desk,
    thread: Option<JoinHandle<io::Result<String>>>,
}

impl Writer {
    /// Opens the `.part`, keeps its first `resume` bytes. `piece`: a file within one piece can never be resumed, so it
    /// gets no `.meta`.
    pub fn start(part: &Path, info: &FileInfo, target: &Path, sender: &str, resume: u64, piece: u64) -> io::Result<Self> {
        let mut file = patiently(6, || OpenOptions::new().read(true).write(true).create(true).truncate(false).open(part))?;
        file.set_len(resume)?;
        if info.filesize > piece {
            fs::write(meta_path(part), meta_of(info, target, sender).to_string())?;
        }
        if info.filesize <= DIRECT_UP_TO && resume == 0 {
            return Ok(Self::Direct(Mutex::new(Direct { file, hash: Context::new(&SHA256), at: 0, error: None })));
        }
        let desk = Desk::default();
        let shared = desk.clone();
        let flush = info.filesize >= FLUSH_FROM;
        let thread = thread::Builder::new().name("disk".into()).spawn(move || {
            let result = write_all(&mut file, &shared, resume, flush);
            if result.is_err() {
                let mut queue = lock(&shared.0);
                queue.failed = true;
                queue.waiting.clear();
                queue.bytes = 0;
                shared.1.notify_all();
            }
            result
        })?;
        Ok(Self::Threaded(Threaded { desk, thread: Some(thread) }))
    }

    /// An empty buffer (a used one when there is one).
    pub fn buffer(&self) -> Vec<u8> {
        match self {
            Self::Direct(_) => Vec::new(),
            Self::Threaded(t) => lock(&t.desk.0).spare.pop().unwrap_or_default(),
        }
    }

    /// Hands over a chunk; waits while the disk is behind. False = the disk failed (see `finish`).
    pub fn push(&self, chunk: Vec<u8>) -> bool {
        match self {
            Self::Direct(direct) => {
                let mut d = lock(direct);
                let Direct { file, hash, at, error } = &mut *d;
                hash.update(&chunk);
                *error = write_at(file, *at, &chunk).err();
                *at += chunk.len() as u64;
                error.is_none()
            }
            Self::Threaded(t) => t.push(chunk),
        }
    }

    pub fn has_failed(&self) -> bool {
        match self {
            Self::Direct(direct) => lock(direct).error.is_some(),
            Self::Threaded(t) => lock(&t.desk.0).failed,
        }
    }

    /// Everything is on the disk: the SHA-256 of the whole file.
    pub fn finish(self) -> io::Result<String> {
        match self {
            Self::Direct(direct) => {
                let d = direct.into_inner().unwrap_or_else(PoisonError::into_inner);
                d.error.map_or_else(|| Ok(hex(d.hash.finish().as_ref())), Err)
            }
            Self::Threaded(mut t) => t.end(),
        }
    }
}

impl Threaded {

    fn push(&self, chunk: Vec<u8>) -> bool {
        let mut queue = lock(&self.desk.0);
        while !queue.failed && queue.bytes > 0 && queue.bytes + chunk.len() > QUEUE_BYTES {
            queue = self.desk.1.wait(queue).unwrap_or_else(PoisonError::into_inner);
        }
        if queue.failed {
            return false;
        }
        queue.bytes += chunk.len();
        queue.waiting.push_back(chunk);
        self.desk.1.notify_all();
        true
    }

    fn end(&mut self) -> io::Result<String> {
        lock(&self.desk.0).ended = true;
        self.desk.1.notify_all();
        match self.thread.take() {
            Some(thread) => thread.join().unwrap_or_else(|_| Err(io::Error::other("disk thread"))),
            None => Err(io::Error::other("already ended")),
        }
    }
}

impl Drop for Threaded {
    fn drop(&mut self) {
        if self.thread.is_some() {
            let _ = self.end();
        }
    }
}

fn write_at(file: &mut File, at: u64, chunk: &[u8]) -> io::Result<()> {
    patiently(5, || {
        file.seek(SeekFrom::Start(at))?;
        file.write_all(chunk)
    })
}

fn write_all(file: &mut File, desk: &Desk, resume: u64, flush: bool) -> io::Result<String> {
    let mut hash = Context::new(&SHA256);
    file.seek(SeekFrom::Start(0))?;
    hash_exactly(file, &mut hash, resume, || false)?;
    let mut at = resume;
    let mut flushed = resume;
    loop {
        let chunk = {
            let mut queue = lock(&desk.0);
            loop {
                if let Some(chunk) = queue.waiting.pop_front() {
                    break Some(chunk);
                }
                if queue.ended {
                    break None;
                }
                queue = desk.1.wait(queue).unwrap_or_else(PoisonError::into_inner);
            }
        };
        let Some(chunk) = chunk else { break };
        write_at(file, at, &chunk)?;
        hash.update(&chunk);
        at += chunk.len() as u64;
        if flush && at - flushed >= FLUSH_EVERY {
            file.sync_data()?;
            flushed = at;
        }
        let mut queue = lock(&desk.0);
        queue.bytes = queue.bytes.saturating_sub(chunk.len());
        if queue.spare.len() < 4 {
            queue.spare.push(chunk);
        }
        desk.1.notify_all();
    }
    if flush {
        file.sync_all()?;
    }
    Ok(hex(hash.finish().as_ref()))
}

/// Hashes the next `count` bytes; fails when the file ends early.
pub fn hash_exactly(file: &mut File, hash: &mut Context, count: u64, stop: impl Fn() -> bool) -> io::Result<()> {
    let mut left = count;
    let mut buffer = vec![0u8; if count > 0 { 1024 * 1024 } else { 0 }];
    while left > 0 {
        if stop() {
            return Err(io::ErrorKind::ConnectionAborted.into());
        }
        let step = usize::try_from(left).unwrap_or(usize::MAX).min(buffer.len());
        file.read_exact(&mut buffer[..step])?;
        hash.update(&buffer[..step]);
        left -= step as u64;
    }
    Ok(())
}

/// Gives the finished `.part` its name. `replace`: an existing file makes way, unless it stays locked — then, like
/// without `replace`, the new one gets a free name beside it.
pub fn finalize(part: &Path, target: &Path, replace: bool) -> io::Result<PathBuf> {
    let own = std::env::current_exe().ok().and_then(|p| p.canonicalize().ok());
    let is_me = own.is_some() && target.canonicalize().ok() == own;
    let target = if is_me {
        let name = target.file_name().unwrap_or_default().to_string_lossy();
        let (stem, ext) = split_ext(&name);
        target.with_file_name(format!("{stem}-gelen{ext}"))
    } else {
        target.to_path_buf()
    };
    if replace && !target.is_dir() && patiently(9, || fs::rename(part, &target)).is_ok() {
        let _ = fs::remove_file(meta_path(part));
        return Ok(target);
    }
    for _ in 0..50 {
        let free = unique(&target);
        match patiently(9, || rename_new(part, &free)) {
            Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {} // taken in between
            Err(e) => return Err(e),
            Ok(()) => {
                let _ = fs::remove_file(meta_path(part));
                return Ok(free);
            }
        }
    }
    Err(io::ErrorKind::AlreadyExists.into())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("tt_part_{name}_{}", crate::new_id()));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn info(size: u64) -> FileInfo {
        FileInfo { transfer_id: "t".into(), filename: "a.txt".into(), filesize: size, mtime_ns: Some(5), ..Default::default() }
    }

    #[test]
    fn written_resumed_and_named() {
        let dir = temp("w");
        let target = dir.join("a.txt");
        let part = part_path(&target);
        let data: Vec<u8> = (0..2_500_000u32).map(|i| (i % 251) as u8).collect();
        let info = info(data.len() as u64);
        let whole = hex(aws_lc_rs::digest::digest(&SHA256, &data).as_ref());

        let writer = Writer::start(&part, &info, &target, "s", 0, 1_000_000).unwrap();
        assert!(writer.push(data[..1_500_000].to_vec()));
        drop(writer); // the connection broke
        assert_eq!(resume_point(&part, &info, &target, "s", 1_000_000), 1_000_000);
        assert_eq!(resume_point(&part, &info, &target, "other", 1_000_000), 0);
        assert_eq!(resume_point(&part, &FileInfo { mtime_ns: Some(6), ..info.clone() }, &target, "s", 1_000_000), 0);

        let writer = Writer::start(&part, &info, &target, "s", 1_000_000, 1_000_000).unwrap();
        for chunk in data[1_000_000..].chunks(400_000) {
            let mut buffer = writer.buffer();
            buffer.clear();
            buffer.extend_from_slice(chunk);
            assert!(writer.push(buffer));
        }
        assert_eq!(writer.finish().unwrap(), whole);
        // A complete part never resumes at its very end.
        assert_eq!(resume_point(&part, &info, &target, "s", 1_000_000), 2_000_000);

        fs::write(&target, "eski").unwrap();
        assert_eq!(finalize(&part, &target, true).unwrap(), target);
        assert!(fs::read(&target).unwrap() == data);
        fs::write(&part, "yeni").unwrap();
        assert_eq!(finalize(&part, &target, false).unwrap(), dir.join("a (1).txt"));
        // A file somebody holds open is not lost: the new one goes beside it.
        {
            use std::os::windows::fs::OpenOptionsExt;
            let _lock = OpenOptions::new().read(true).share_mode(1).open(&target).unwrap();
            fs::write(&part, "yeni2").unwrap();
            assert_eq!(finalize(&part, &target, true).unwrap(), dir.join("a (2).txt"));
        }
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 3); // nothing left over
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn links_do_not_lead_out() {
        let (dir, outside) = (temp("in"), temp("out"));
        let ok = std::process::Command::new("cmd").args(["/c", "mklink", "/J"]).arg(dir.join("kapi")).arg(&outside).output().unwrap();
        assert!(ok.status.success());
        assert_eq!(safe_target(&dir, &["kapi".into(), "a.txt".into()]), None);
        assert_eq!(safe_target(&dir, &["yeni".into(), "a.txt".into()]), Some(dir.join("yeni").join("a.txt")));
        fs::remove_dir(dir.join("kapi")).unwrap();
        fs::remove_dir_all(dir).unwrap();
        fs::remove_dir_all(outside).unwrap();
    }
}
