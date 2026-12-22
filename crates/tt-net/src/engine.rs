//! One object the app works with: listening, devices, sending, going on by itself after a break, folder sync.

use crate::client::{Policy, Target, send_text};
use crate::discovery::{Device, Discovery};
use crate::job::{Job, lock};
use crate::send::{gather, launch, send};
use crate::server::Server;
use crate::shared::{Event, Events, Paths, Settings, Shared};
use crate::syncer::Syncer;
use crate::web::WebShare;
use std::collections::HashMap;
use std::io;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::path::PathBuf;
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex, Weak};
use std::thread;
use std::time::{Duration, Instant};
use tt_core::errors::SendError;
use tt_core::transfer::{Direction, Status, Transfer};
use tt_win::sockets::connect;

/// Where unfinished sends go, and the sends.
type Waiting = (Target, Vec<Arc<Job>>);

const PROBE_EVERY: Duration = Duration::from_secs(15);
/// A device in sight whose connections keep breaking: the pause before the next round on our own, and how many rounds.
const NEXT_ROUND: Duration = Duration::from_secs(30);
const ROUNDS: u32 = 6;

pub struct Engine {
    pub shared: Arc<Shared>,
    pub discovery: Arc<Discovery>,
    pub syncer: Arc<Syncer>,
    /// "Telefonla Paylaş"; off until the user starts it.
    pub web: Arc<WebShare>,
    server: Server,
    /// Waiting job → (rounds done, when the last one ended).
    rounds: Mutex<HashMap<String, (u32, Instant)>>,
    /// Devices in sight, by device id: finds the moment one appears.
    present: Mutex<HashMap<String, bool>>,
}

pub fn target_of(device: &Device) -> Option<Target> {
    Some(Target { ip: device.ip.parse().ok()?, port: device.port, name: device.name.clone(), fingerprint: device.fingerprint.clone() })
}

fn by_fingerprint(discovery: &Discovery, fingerprint: &str) -> Option<Target> {
    let devices = discovery.devices();
    devices.iter().find(|d| d.online && d.fingerprint.as_deref().is_some_and(|f| f.eq_ignore_ascii_case(fingerprint))).and_then(target_of)
}

impl Engine {
    pub fn new(paths: Paths, settings: Settings, events: Events) -> io::Result<Arc<Self>> {
        let shared = Shared::new(paths, settings, events)?;
        Ok(Arc::new_cyclic(|me: &Weak<Self>| {
            let (who, me) = (shared.clone(), me.clone());
            let changed = move |device: &Device| {
                if let Some(me) = me.upgrade() {
                    me.device_changed(device);
                }
            };
            let discovery = Discovery::new(Arc::new(move || (who.me(), who.listening.load(Ordering::SeqCst))), Arc::new(changed), shared.paths.ports.clone());
            let seen = discovery.clone();
            let syncer = Syncer::new(shared.clone(), Box::new(move |fingerprint| by_fingerprint(&seen, fingerprint)));
            Self { server: Server::new(shared.clone()), web: WebShare::new(shared.clone()), shared, discovery, syncer, rounds: Mutex::default(), present: Mutex::default() }
        }))
    }

    /// Listens, looks for devices, and puts the sends a previous run left behind back in the list. The port we got.
    pub fn start(self: &Arc<Self>, patience: Duration) -> io::Result<u16> {
        self.restore();
        let port = self.server.start(patience);
        self.discovery.start()?;
        self.syncer.start()?;
        let me = Arc::downgrade(self);
        thread::Builder::new().name("housekeeping".into()).spawn(move || {
            let mut probed = Instant::now();
            while let Some(me) = me.upgrade().filter(|m| !m.shared.is_closing()) {
                me.continue_waiting(None);
                if probed.elapsed() > PROBE_EVERY {
                    me.probe_manual();
                    probed = Instant::now();
                }
                drop(me);
                thread::sleep(Duration::from_secs(1));
            }
        })?;
        port
    }

    /// Says goodbye and lets the running transfers stop where they are (they go on next time).
    pub fn stop(&self) {
        self.shared.closing.store(true, Ordering::SeqCst);
        self.web.stop();
        self.discovery.stop();
        self.server.stop();
        let until = Instant::now() + Duration::from_secs(3);
        while Instant::now() < until && self.shared.jobs.all().iter().any(|j| j.busy.load(Ordering::SeqCst)) {
            thread::sleep(Duration::from_millis(50));
        }
    }

    /// Takes over changed settings at once; a new port moves the listener.
    pub fn apply(&self, settings: Settings) -> io::Result<()> {
        let old = self.shared.settings();
        let (port, name) = (settings.port != old.port, settings.device_name != old.device_name);
        self.shared.set_settings(settings);
        if port {
            self.server.start(Duration::ZERO)?;
        }
        if port || name {
            self.discovery.refresh();
        }
        Ok(())
    }

    // ---- devices

    fn device_changed(self: &Arc<Self>, device: &Device) {
        if device.online {
            self.shared.store.put_device(&device.ip, device.port, &device.name, &device.hostname);
        }
        (self.shared.events)(Event::Device(device.clone()));
        let Some(fingerprint) = device.fingerprint.as_deref() else { return };
        let appeared = lock(&self.present).insert(fingerprint.into(), device.online) != Some(device.online) && device.online;
        if appeared {
            self.syncer.device_seen(fingerprint);
            lock(&self.rounds).clear();
            self.continue_waiting(Some(fingerprint));
        }
    }

    /// Adds a device by its address: asks who it is, and if it does not say, tries the port.
    pub fn add_by_address(&self, ip: Ipv4Addr, port: u16) -> Option<Device> {
        let mut found = None;
        let answered = |d: &Device| d.ip == ip.to_string();
        let _ = self.discovery.scan(Duration::from_secs(2), &[ip], false, false, |d| {
            if answered(d) {
                found = Some(d.clone());
            }
            answered(d)
        });
        let device = found.or_else(|| {
            connect(SocketAddrV4::new(ip, port), Duration::from_secs(3)).ok()?;
            Some(Device { ip: ip.to_string(), port, name: ip.to_string(), hostname: String::new(), fingerprint: None, online: true, manual: true })
        })?;
        self.discovery.put_manual(device.clone());
        Some(Device { manual: true, ..device })
    }

    fn probe_manual(&self) {
        for device in self.discovery.devices().into_iter().filter(|d| d.manual) {
            let Ok(ip) = device.ip.parse() else { continue };
            let online = connect(SocketAddrV4::new(ip, device.port), Duration::from_millis(1500)).is_ok();
            if online != device.online {
                self.discovery.put_manual(Device { online, ..device });
            }
        }
    }

    // ---- sending

    pub fn send(&self, device: &Device, paths: &[PathBuf]) -> Vec<Arc<Job>> {
        let Some(target) = target_of(device) else { return Vec::new() };
        send(&self.shared, &target, &gather(paths), None, &Policy::Window)
    }

    /// Blocks until the other side confirmed the text.
    pub fn send_text(&self, device: &Device, text: &str) -> Result<(), SendError> {
        let target = target_of(device).ok_or(SendError::BadAnswer("address"))?;
        let id = crate::new_id();
        let closing = self.shared.closing.clone();
        let sent = send_text(&self.shared, &target, &Policy::Window, &id, text, &(Arc::new(move || closing.load(Ordering::SeqCst)) as _));
        let error = sent.as_ref().err().map(SendError::user_text);
        self.shared.store.put_text(&id, &device.ip, &device.name, "send", sent.is_ok(), error.as_deref(), text);
        sent
    }

    pub fn cancel(&self, id: &str) {
        let Some(job) = self.shared.jobs.get(id) else { return };
        job.cancel();
        if !job.busy.load(Ordering::SeqCst) && job.finish(Status::Cancelled, None) {
            self.shared.store.drop_pending(id);
            self.closed(&job);
        }
    }

    /// "Yeniden Dene" / "Devam Et": from the byte where it stopped.
    pub fn retry(&self, ids: &[String]) {
        let jobs = ids.iter().filter_map(|id| self.shared.jobs.get(id));
        self.go_on(jobs.filter(|j| j.read(|t| t.direction == Direction::Send && !t.sync)).collect());
    }

    fn closed(&self, job: &Job) {
        let done = job.snapshot();
        self.shared.store.put_transfers([&done]);
        (self.shared.events)(Event::Finished(Box::new(done)));
    }

    /// Starts these again, each device's together.
    fn go_on(&self, jobs: Vec<Arc<Job>>) {
        let known: HashMap<String, String> = self.shared.store.pending().into_iter().map(|(fingerprint, t)| (t.id, fingerprint)).collect();
        let mut groups: HashMap<(String, u16), Waiting> = HashMap::new();
        for job in jobs.into_iter().filter(|j| !j.busy.load(Ordering::SeqCst)) {
            let t = job.snapshot();
            let device = self.discovery.find(&format!("{}:{}", t.device_ip, t.device_port));
            let fingerprint = known.get(&t.id).cloned().or_else(|| device.and_then(|d| d.fingerprint));
            // It may have another address by now.
            let target = fingerprint.as_deref().and_then(|f| by_fingerprint(&self.discovery, f));
            let target = target.or_else(|| Some(Target { ip: t.device_ip.parse().ok()?, port: t.device_port, name: t.device_name.clone(), fingerprint }));
            let Some(target) = target else { continue };
            job.reopen();
            job.update(|t| (t.device_ip, t.device_port, t.queued) = (target.ip.to_string(), target.port, true));
            groups.entry((target.ip.to_string(), target.port)).or_insert_with(|| (target, Vec::new())).1.push(job);
        }
        for (target, jobs) in groups.into_values() {
            if let Some(fingerprint) = &target.fingerprint {
                let transfers: Vec<Transfer> = jobs.iter().map(|j| j.snapshot()).collect();
                self.shared.store.put_pending(fingerprint, &transfers);
            }
            launch(&self.shared, &target, &jobs, None, &Policy::Window);
        }
    }

    /// Sends whose device is in sight go on. `appeared`: this one just came, do not wait for the next round.
    fn continue_waiting(&self, appeared: Option<&str>) {
        let waiting: Vec<Arc<Job>> = self.shared.jobs.all().into_iter()
            .filter(|j| !j.busy.load(Ordering::SeqCst) && j.read(|t| t.status == Status::Waiting)).collect();
        if waiting.is_empty() || !self.shared.settings().auto_resume {
            return;
        }
        let known: HashMap<String, String> = self.shared.store.pending().into_iter().map(|(fingerprint, t)| (t.id, fingerprint)).collect();
        let now = Instant::now();
        let mut rounds = lock(&self.rounds);
        rounds.retain(|id, _| waiting.iter().any(|j| &j.id == id));
        let ready: Vec<Arc<Job>> = waiting.into_iter().filter(|job| {
            let Some(fingerprint) = known.get(&job.id) else { return false };
            if by_fingerprint(&self.discovery, fingerprint).is_none() {
                return false;
            }
            if appeared == Some(fingerprint.as_str()) {
                return true;
            }
            let entry = rounds.entry(job.id.clone()).or_insert((0, now));
            let due = entry.0 < ROUNDS && now.duration_since(entry.1) >= NEXT_ROUND;
            if due {
                *entry = (entry.0 + 1, now);
            }
            due
        }).collect();
        drop(rounds);
        if !ready.is_empty() {
            self.go_on(ready);
        }
    }

    /// What a previous run did not finish: back in the list, waiting for its device.
    fn restore(&self) {
        let pending = self.shared.store.pending();
        let auto = self.shared.settings().auto_resume;
        let ids: Vec<String> = pending.iter().map(|(_, t)| t.id.clone()).collect();
        self.shared.store.settle_history(if auto { &ids } else { &[] }, "Program kapandığı için tamamlanmadı.");
        for (_, mut t) in pending {
            if auto && self.shared.jobs.get(&t.id).is_none() {
                (t.status, t.speed, t.queued, t.awaiting_acceptance) = (Status::Waiting, 0.0, false, false);
                self.shared.new_job(t);
            } else if !auto {
                self.shared.store.drop_pending(&t.id);
            }
        }
    }
}
