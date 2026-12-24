//! What every part of the program shares: settings, identity, trust, jobs, storage, and the way events get out.

use crate::discovery::Ports;
use crate::identity::Identity;
use crate::job::{Job, Jobs, lock};
use crate::receive::LiveParts;
use crate::slots::Slots;
use crate::store::Store;
use crate::trust_store::TrustStore;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex, PoisonError, RwLock};
use std::time::{Duration, Instant};
use tt_core::admission::{Asker, Gate, Question};
use tt_core::config::{Config, download_folder};
use tt_core::protocol::Introduction;
use tt_core::transfer::Transfer;

/// The settings the network code needs, taken from the config whenever it changes.
#[derive(Debug, Clone)]
pub struct Settings {
    pub device_name: String,
    pub port: u16,
    pub folder: PathBuf,
    pub overwrite: bool,
    pub encrypt: bool,
    pub accept_anyone: bool,
    pub chunk: usize,
    pub concurrent: usize,
    /// Bytes per second for everything sent together; 0 = no limit.
    pub speed_limit: u64,
    pub auto_resume: bool,
    /// Paired devices outside this network are looked for.
    pub remote: bool,
}

impl Settings {
    pub fn from_config(config: &Config, paths: &Paths) -> Self {
        let name = tt_core::names::clean_display_name(&config.text("general", "device_name"));
        Self {
            device_name: if name.is_empty() { tt_win::hwid::hostname() } else { name },
            port: config.port(),
            folder: download_folder(&config.text("transfer", "download_folder"), &paths.downloads, &paths.home),
            overwrite: config.flag("transfer", "overwrite_existing"),
            encrypt: config.flag("advanced", "encryption_enabled"),
            accept_anyone: config.flag("advanced", "accept_from_anyone"),
            chunk: config.chunk_size(),
            concurrent: config.max_concurrent(),
            speed_limit: config.speed_limit(),
            auto_resume: config.flag("transfer", "auto_resume"),
            remote: config.flag("advanced", "remote_enabled"),
        }
    }
}

/// Where things live, and the network range. Tests use folders and ports of their own.
#[derive(Debug, Clone)]
pub struct Paths {
    pub data: PathBuf,
    pub downloads: PathBuf,
    pub home: PathBuf,
    pub ports: Ports,
    /// The device id; tests need several on one computer.
    pub fingerprint: String,
}

/// A trusted receiver answered with a new certificate, or another device has a known one's address.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CertQuestion {
    pub id: String,
    pub fingerprint: String,
    pub name: String,
    pub ip: String,
    pub cert: String,
    /// The known device that had this address until now (nothing is wrong with the certificate then).
    pub before: Option<String>,
}

#[derive(Clone)]
pub enum Event {
    /// Something about this job changed (ask `Jobs` for it).
    Job(String),
    /// A transfer ended (success or not).
    Finished(Box<Transfer>),
    Device(crate::discovery::Device),
    /// Somebody wants to send: show the question; `Question::is_open` turns false when it is over.
    Question(Arc<Question>),
    /// Show the question, answer with `Shared::answer_certificate`.
    Certificate(CertQuestion),
    Text { id: String, from: String, ip: String, text: String },
    /// The configured port was taken; we listen on this one.
    PortChanged(u16),
    Trust,
    /// The list of folder syncs or a state in it changed.
    Sync,
    /// Sharing with a browser: it began or ended, somebody came or left, its list changed.
    Web,
    /// A device outside this network or the pairing of one changed.
    Remote,
    /// A new device was paired; its name.
    Paired(String),
}

/// Returns true when the event reached somebody (a text must be shown before it is confirmed).
pub type Events = Arc<dyn Fn(Event) -> bool + Send + Sync>;

struct EventAsker(Events);

impl Asker for EventAsker {
    fn ask(&self, question: &Arc<Question>) -> bool {
        (self.0)(Event::Question(question.clone()))
    }
}

/// Answers and rests: `(fingerprint, cert)` → open question or a recent "no".
#[derive(Default)]
struct CertDesk {
    open: HashMap<String, (CertQuestion, Option<bool>)>,
    refused: HashMap<(String, String), Instant>,
}

pub struct Shared {
    pub paths: Paths,
    settings: RwLock<Arc<Settings>>,
    pub identity: Identity,
    pub trust: Arc<TrustStore>,
    pub gate: Gate,
    pub jobs: Jobs,
    pub store: Store,
    pub events: Events,
    pub closing: Arc<AtomicBool>,
    /// Port the listener really has; 0 = not listening.
    pub listening: std::sync::atomic::AtomicU16,
    pub slots: Slots,
    pub parts: LiveParts,
    pub limiter: Limiter,
    /// The same limit for what comes in.
    pub limiter_in: Limiter,
    pub queue: SendQueue,
    /// Device id of the last receiver whose identity was checked and found good (the command line reports it).
    pub receiver: Mutex<Option<String>>,
    certs: (Mutex<CertDesk>, Condvar),
}

impl Shared {
    pub fn new(paths: Paths, settings: Settings, events: Events) -> std::io::Result<Arc<Self>> {
        std::fs::create_dir_all(&paths.data)?;
        let trust = Arc::new(TrustStore::new(&paths.data));
        Ok(Arc::new(Self {
            identity: Identity::load_or_create(&paths.data.join("certs"))?,
            gate: Gate::new(trust.clone(), Arc::new(EventAsker(events.clone()))),
            trust,
            jobs: Jobs::default(),
            store: Store::open(&paths.data.join("transfertcp.db")),
            events,
            closing: Arc::default(),
            listening: Default::default(),
            slots: Slots::default(),
            parts: LiveParts::default(),
            limiter: Limiter::default(),
            limiter_in: Limiter::default(),
            queue: SendQueue::default(),
            receiver: Mutex::default(),
            certs: Default::default(),
            settings: RwLock::new(Arc::new(settings)),
            paths,
        }))
    }

    pub fn settings(&self) -> Arc<Settings> {
        self.settings.read().unwrap_or_else(PoisonError::into_inner).clone()
    }

    pub fn set_settings(&self, settings: Settings) {
        *self.settings.write().unwrap_or_else(PoisonError::into_inner) = Arc::new(settings);
        self.queue.wake();
    }

    pub fn me(&self) -> Introduction {
        Introduction {
            device_name: self.settings().device_name.clone(),
            hostname: tt_win::hwid::hostname(),
            fingerprint: self.paths.fingerprint.clone(),
        }
    }

    pub fn is_closing(&self) -> bool {
        self.closing.load(Ordering::SeqCst)
    }

    pub fn watcher(&self) -> crate::job::Watcher {
        let events = self.events.clone();
        Arc::new(move |id| {
            events(Event::Job(id.to_string()));
        })
    }

    pub fn new_job(&self, transfer: Transfer) -> Arc<Job> {
        let job = Job::new(transfer, self.watcher());
        self.jobs.add(job.clone());
        (self.events)(Event::Job(job.id.clone()));
        job
    }

    /// Sleeps in short steps; true = ended early because `stop` held or the program closes.
    pub fn nap(&self, time: Duration, stop: impl Fn() -> bool) -> bool {
        let until = Instant::now() + time;
        loop {
            if self.is_closing() || stop() {
                return true;
            }
            let left = until.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return false;
            }
            std::thread::sleep(left.min(Duration::from_millis(100)));
        }
    }

    // ---- changed certificates

    /// Asks the user whether the new certificate of a known receiver is fine (waits up to 30 minutes).
    pub fn ask_certificate(&self, fingerprint: &str, name: &str, ip: &str, cert: &str, stop: impl Fn() -> bool) -> bool {
        self.ask_sender(fingerprint, name, ip, cert, None, stop)
    }

    /// Asks whether the device that answers at a known one's address is the one the user means.
    pub fn ask_moved(&self, fingerprint: &str, name: &str, ip: &str, before: &str, stop: impl Fn() -> bool) -> bool {
        self.ask_sender(fingerprint, name, ip, &format!("ip {ip}"), Some(before.into()), stop)
    }

    fn ask_sender(&self, fingerprint: &str, name: &str, ip: &str, cert: &str, before: Option<String>, stop: impl Fn() -> bool) -> bool {
        let key = (fingerprint.to_string(), cert.to_string());
        let mut desk = lock(&self.certs.0);
        if desk.refused.get(&key).is_some_and(|at| at.elapsed() < Duration::from_secs(60)) {
            return false;
        }
        let same = desk.open.values().find(|(q, _)| q.fingerprint == fingerprint && q.cert == cert).map(|(q, _)| q.id.clone());
        let id = match same {
            Some(id) => id,
            None => {
                let id = crate::new_id();
                let question = CertQuestion { id: id.clone(), fingerprint: fingerprint.into(), name: name.into(), ip: ip.into(), cert: cert.into(), before };
                desk.open.insert(id.clone(), (question.clone(), None));
                drop(desk);
                let shown = (self.events)(Event::Certificate(question));
                desk = lock(&self.certs.0);
                if !shown && let Some(entry) = desk.open.get_mut(&id) {
                    entry.1 = Some(false);
                }
                id
            }
        };
        let until = Instant::now() + Duration::from_secs(30 * 60);
        loop {
            match desk.open.get(&id) {
                None => return !desk.refused.contains_key(&key), // another waiting thread took the answer away
                Some((_, Some(answer))) => {
                    let answer = *answer;
                    desk.open.remove(&id);
                    if !answer {
                        desk.refused.insert(key, Instant::now());
                    }
                    self.certs.1.notify_all();
                    return answer;
                }
                Some(_) if self.is_closing() || stop() || Instant::now() >= until => {
                    desk.open.remove(&id);
                    desk.refused.insert(key, Instant::now() - Duration::from_secs(55));
                    self.certs.1.notify_all();
                    return false;
                }
                Some(_) => {}
            }
            desk = self.certs.1.wait_timeout(desk, Duration::from_millis(250)).unwrap_or_else(PoisonError::into_inner).0;
        }
    }

    pub fn answer_certificate(&self, id: &str, accept: bool) {
        if let Some(entry) = lock(&self.certs.0).open.get_mut(id) {
            entry.1 = Some(accept);
        }
        self.certs.1.notify_all();
    }
}

/// One speed limit for everything that is being sent: the limit it counts with and when the next piece may go.
#[derive(Default)]
pub struct Limiter(Mutex<(u64, Option<Instant>)>);

impl Limiter {
    /// How long to wait before `bytes` more may go out.
    pub fn take(&self, bytes: usize, limit: u64) -> Duration {
        let mut state = lock(&self.0);
        if state.0 != limit {
            // What was reserved at the old speed no longer counts.
            *state = (limit, None);
        }
        if limit == 0 {
            return Duration::ZERO;
        }
        let next = &mut state.1;
        let now = Instant::now();
        let from = next.filter(|n| *n > now).unwrap_or(now);
        *next = Some(from + Duration::from_secs_f64(bytes as f64 / limit as f64));
        (from - now).min(Duration::from_secs(30))
    }
}

/// How many sends work at once; the others stand in line.
#[derive(Default)]
pub struct SendQueue {
    running: Mutex<usize>,
    changed: Condvar,
}

pub struct Turn<'a>(&'a SendQueue);

impl SendQueue {
    /// Waits for a free place; `None` when `stop` holds first.
    pub fn wait(&self, max: impl Fn() -> usize, stop: impl Fn() -> bool, waiting: impl FnOnce()) -> Option<Turn<'_>> {
        let mut running = lock(&self.running);
        let mut waiting = Some(waiting);
        while *running >= max() {
            if stop() {
                return None;
            }
            if let Some(tell) = waiting.take() {
                drop(running);
                tell();
                running = lock(&self.running);
                continue;
            }
            running = self.changed.wait_timeout(running, Duration::from_millis(250)).unwrap_or_else(PoisonError::into_inner).0;
        }
        *running += 1;
        Some(Turn(self))
    }

    pub fn wake(&self) {
        self.changed.notify_all();
    }
}

impl Drop for Turn<'_> {
    fn drop(&mut self) {
        *lock(&self.0.running) -= 1;
        self.0.changed.notify_all();
    }
}

/// Files nobody finished for a while (`.part` leftovers older than 30 days) are not kept forever.
pub fn is_stale(path: &Path, days: u64) -> bool {
    path.metadata().and_then(|m| m.modified()).is_ok_and(|at| at.elapsed().is_ok_and(|age| age > Duration::from_secs(days * 86_400)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_new_speed_limit_holds_at_once() {
        let limiter = Limiter::default();
        assert!(limiter.take(1 << 20, 40_000).is_zero());
        assert!(limiter.take(1 << 20, 40_000) > Duration::from_secs(20)); // the first megabyte takes 26 s
        assert!(limiter.take(1 << 20, 40_000_000).is_zero());
        let next = limiter.take(1 << 20, 40_000_000);
        assert!(next > Duration::from_millis(10) && next < Duration::from_millis(30));
        assert!(limiter.take(1 << 20, 0).is_zero());
    }
}
