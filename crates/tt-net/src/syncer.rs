//! Folder sync, one way: a source folder and a device. New and changed files go over; nothing is ever deleted there.
//! Runs when something changes (after a quiet moment), when the device appears, and on request.

use crate::client::{Policy, Target};
use crate::job::lock;
use crate::receive::mtime_ns;
use crate::send::{FolderTag, Source, send, walk};
use crate::shared::{Event, Shared};
use notify::{RecommendedWatcher, RecursiveMode, Watcher};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::Ordering;
use std::sync::{Arc, Condvar, Mutex};
use std::thread;
use std::time::{Duration, Instant};
use tt_core::protocol::SyncEntry;
use tt_core::sync::{changed, is_skipped};
use tt_core::transfer::Status;

/// Programs write a file in several steps: wait until the folder was quiet this long …
const QUIET: Duration = Duration::from_secs(3);
/// … but a folder that never rests is sent too.
const LONGEST_WAIT: Duration = Duration::from_secs(30);
/// Changes the watcher missed (network drives) are found by looking.
const LOOK_AGAIN: Duration = Duration::from_secs(10 * 60);
const AFTER_FAILURE: Duration = Duration::from_secs(5 * 60);

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Pair {
    pub id: String,
    pub folder: PathBuf,
    /// Folder name on the other side.
    pub name: String,
    pub fingerprint: String,
    pub device: String,
    pub enabled: bool,
    #[serde(default)]
    pub last_run: Option<String>,
    #[serde(default)]
    pub last_error: Option<String>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum PairState {
    Off,
    UpToDate,
    /// Something changed and goes out soon.
    Soon,
    Running,
    DeviceAway,
    FolderMissing,
    Failed,
}

#[derive(Debug, Clone, Serialize)]
pub struct PairView {
    #[serde(flatten)]
    pub pair: Pair,
    pub state: PairState,
}

struct Live {
    pair: Pair,
    watcher: Option<RecommendedWatcher>,
    /// (first change, last change) not sent yet.
    dirty: Option<(Instant, Instant)>,
    due: Instant,
    /// Asked for by hand: everything is compared, not only what our own list says.
    full: bool,
    running: bool,
    away: bool,
}

type Find = Box<dyn Fn(&str) -> Option<Target> + Send + Sync>;

pub struct Syncer {
    shared: Arc<Shared>,
    /// Device id → where it is now; `None` = not in sight.
    find: Find,
    live: Mutex<HashMap<String, Live>>,
    wake: Condvar,
}

impl Syncer {
    pub fn new(shared: Arc<Shared>, find: Find) -> Arc<Self> {
        Arc::new(Self { shared, find, live: Mutex::default(), wake: Condvar::new() })
    }

    pub fn start(self: &Arc<Self>) -> std::io::Result<()> {
        for pair in self.shared.store.pairs() {
            self.put(pair);
        }
        let me = self.clone();
        thread::Builder::new().name("sync".into()).spawn(move || me.run()).map(|_| ())
    }

    pub fn pairs(&self) -> Vec<PairView> {
        let live = lock(&self.live);
        let mut views: Vec<PairView> = live.values().map(|l| PairView { pair: l.pair.clone(), state: state_of(l) }).collect();
        views.sort_by_key(|v| v.pair.name.to_lowercase());
        views
    }

    /// A new pair. The same folder to the same device is not added twice.
    pub fn add(self: &Arc<Self>, folder: &Path, fingerprint: &str, device: &str) -> Option<Pair> {
        let folder = std::path::absolute(folder).ok().filter(|f| f.is_dir())?;
        let own = folder.file_name().map_or_else(|| folder.to_string_lossy().replace([':', '\\', '/'], ""), |n| n.to_string_lossy().into_owned());
        let name = {
            let live = lock(&self.live);
            let there: Vec<&Pair> = live.values().map(|l| &l.pair).filter(|p| p.fingerprint == fingerprint).collect();
            if there.iter().any(|p| p.folder == folder) {
                return None;
            }
            // Two different folders called "Belgeler" stay apart over there.
            let free = |n: &String| !there.iter().any(|p| p.name.eq_ignore_ascii_case(n));
            std::iter::once(own.clone()).chain((2..).map(|i| format!("{own} ({i})"))).find(free)?
        };
        let pair = Pair {
            id: crate::new_id(), folder, name, fingerprint: fingerprint.into(), device: device.into(),
            enabled: true, last_run: None, last_error: None,
        };
        self.shared.store.put_pair(&pair.id, &pair);
        self.put(pair.clone());
        Some(pair)
    }

    pub fn remove(&self, id: &str) {
        lock(&self.live).remove(id);
        self.shared.store.drop_pair(id);
        self.shared.store.forget_sync(id);
        (self.shared.events)(Event::Sync);
    }

    pub fn set_enabled(self: &Arc<Self>, id: &str, enabled: bool) {
        let Some(mut pair) = lock(&self.live).get(id).map(|l| l.pair.clone()) else { return };
        pair.enabled = enabled;
        self.shared.store.put_pair(id, &pair);
        self.put(pair);
    }

    /// "Şimdi Eşitle".
    pub fn run_now(&self, id: &str) {
        if let Some(l) = lock(&self.live).get_mut(id) {
            (l.full, l.due) = (true, Instant::now());
        }
        self.wake.notify_all();
    }

    pub fn device_seen(&self, fingerprint: &str) {
        for l in lock(&self.live).values_mut().filter(|l| l.pair.fingerprint == fingerprint) {
            (l.away, l.due) = (false, Instant::now());
        }
        self.wake.notify_all();
    }

    fn put(self: &Arc<Self>, pair: Pair) {
        let watcher = if pair.enabled { self.watch(&pair) } else { None };
        let mut live = lock(&self.live);
        let running = live.get(&pair.id).is_some_and(|l| l.running);
        live.insert(pair.id.clone(), Live { pair, watcher, dirty: None, due: Instant::now(), full: false, running, away: false });
        drop(live);
        self.wake.notify_all();
        (self.shared.events)(Event::Sync);
    }

    fn watch(self: &Arc<Self>, pair: &Pair) -> Option<RecommendedWatcher> {
        let (me, id) = (Arc::downgrade(self), pair.id.clone());
        let heard = move |event: notify::Result<notify::Event>| {
            let Some(me) = me.upgrade() else { return };
            let counts = event.map_or(true, |e| {
                !e.kind.is_access() && (e.paths.is_empty() || e.paths.iter().any(|p| p.file_name().is_none_or(|n| !is_skipped(&n.to_string_lossy()))))
            });
            if counts && let Some(l) = lock(&me.live).get_mut(&id) {
                let now = Instant::now();
                let first = l.dirty.map_or(now, |(first, _)| first);
                l.dirty = Some((first, now));
                l.due = (now + QUIET).min(first + LONGEST_WAIT);
                me.wake.notify_all();
            }
        };
        let mut watcher = notify::recommended_watcher(heard).ok()?;
        match watcher.watch(&pair.folder, RecursiveMode::Recursive) {
            Ok(()) => Some(watcher),
            Err(e) => {
                log::warn!("folder cannot be watched: {e}");
                None
            }
        }
    }

    fn run(self: Arc<Self>) {
        while !self.shared.is_closing() {
            let now = Instant::now();
            let mut ready = Vec::new();
            {
                let mut live = lock(&self.live);
                for l in live.values_mut().filter(|l| l.pair.enabled && !l.running && l.due <= now) {
                    l.running = true;
                    l.dirty = None;
                    ready.push((l.pair.clone(), std::mem::take(&mut l.full), l.watcher.is_none()));
                }
                if ready.is_empty() {
                    let _ = self.wake.wait_timeout(live, Duration::from_millis(500));
                    continue;
                }
            }
            for (pair, full, blind) in ready {
                let me = self.clone();
                let work = move || {
                    let watcher = if blind { me.watch(&pair) } else { None };
                    let outcome = me.round(&pair, full);
                    me.after(&pair, outcome, watcher);
                };
                if let Err(e) = thread::Builder::new().name("sync-round".into()).spawn(work) {
                    log::error!("no thread for a sync: {e}");
                }
            }
        }
    }

    /// `Ok(true)` = sent something, `Ok(false)` = nothing to do.
    fn round(&self, pair: &Pair, full: bool) -> Result<bool, Trouble> {
        if !pair.folder.is_dir() {
            return Err(Trouble::FolderMissing);
        }
        let mut sources: Vec<Source> = Vec::new();
        let mut entries: Vec<SyncEntry> = Vec::new();
        for (path, relative) in walk(&pair.folder, is_skipped) {
            let Ok(meta) = path.metadata() else { continue };
            let relative = format!("{}/{relative}", pair.name);
            entries.push(SyncEntry { path: relative.clone(), size: meta.len(), mtime_ns: mtime_ns(&meta) });
            sources.push(Source {
                name: path.file_name().unwrap_or_default().to_string_lossy().into_owned(),
                path,
                size: meta.len(),
                mtime_ns: mtime_ns(&meta),
                relative: Some(relative),
                folder: None,
            });
        }
        if !full {
            let new = changed(&entries, &self.shared.store.sent_journal(&pair.id));
            let mut at = 0;
            let mut new = new.into_iter().peekable();
            sources.retain(|_| {
                let keep = new.next_if_eq(&at).is_some();
                at += 1;
                keep
            });
        }
        if sources.is_empty() {
            return Ok(false);
        }
        let target = (self.find)(&pair.fingerprint).ok_or(Trouble::Away)?;
        let tag = FolderTag { id: format!("{}_{}", pair.name, &crate::new_id()[..8]), name: pair.name.clone(), total: sources.len() as i64 };
        for source in &mut sources {
            source.folder = Some(tag.clone());
        }
        (self.shared.events)(Event::Sync);
        let jobs = send(&self.shared, &target, &sources, Some(&pair.id), &Policy::Window);
        while jobs.iter().any(|j| j.busy.load(Ordering::SeqCst)) {
            if self.shared.is_closing() {
                return Err(Trouble::Away);
            }
            thread::sleep(Duration::from_millis(250));
        }
        let bad = jobs.iter().find_map(|j| j.read(|t| (t.status == Status::Failed).then(|| t.error.clone().unwrap_or_default())));
        let cancelled = jobs.iter().any(|j| j.read(|t| t.status == Status::Cancelled));
        match bad {
            Some(error) => Err(Trouble::Failed(error)),
            None if cancelled => Err(Trouble::Failed("İptal edildi.".into())),
            None => Ok(true),
        }
    }

    fn after(self: &Arc<Self>, pair: &Pair, outcome: Result<bool, Trouble>, watcher: Option<RecommendedWatcher>) {
        let now = Instant::now();
        let saved = {
            let mut live = lock(&self.live);
            let Some(l) = live.get_mut(&pair.id) else { return }; // removed meanwhile
            l.running = false;
            if watcher.is_some() {
                l.watcher = watcher;
            }
            let next = match &outcome {
                Ok(_) => LOOK_AGAIN,
                Err(Trouble::Failed(_)) => AFTER_FAILURE,
                Err(_) => Duration::from_secs(60),
            };
            // A change during the round keeps its own time.
            l.due = l.dirty.map_or(now + next, |(first, last)| (last + QUIET).min(first + LONGEST_WAIT));
            l.away = matches!(outcome, Err(Trouble::Away));
            l.pair.last_error = match outcome {
                Ok(_) => None,
                Err(Trouble::Failed(e)) => Some(e),
                Err(Trouble::FolderMissing) => Some("Klasör bulunamadı.".into()),
                Err(Trouble::Away) => l.pair.last_error.take(),
            };
            if !l.away && l.pair.last_error.is_none() {
                l.pair.last_run = Some(chrono::Local::now().to_rfc3339());
            }
            l.pair.clone()
        };
        self.shared.store.put_pair(&saved.id, &saved);
        (self.shared.events)(Event::Sync);
    }
}

enum Trouble {
    Away,
    FolderMissing,
    Failed(String),
}

fn state_of(l: &Live) -> PairState {
    if !l.pair.enabled {
        PairState::Off
    } else if l.running {
        PairState::Running
    } else if !l.pair.folder.is_dir() {
        PairState::FolderMissing
    } else if l.away {
        PairState::DeviceAway
    } else if l.pair.last_error.is_some() {
        PairState::Failed
    } else if l.dirty.is_some() || l.full {
        PairState::Soon
    } else {
        PairState::UpToDate
    }
}
