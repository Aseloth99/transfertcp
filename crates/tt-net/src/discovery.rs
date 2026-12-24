//! Finding the other computers: a UDP broadcast every few seconds, answers, goodbyes. Same packets as 1.x.

use serde::Serialize;
use serde_json::{Map, Value};
use std::collections::{HashMap, HashSet};
use std::io;
use std::net::{Ipv4Addr, SocketAddr, SocketAddrV4, UdpSocket};
use std::sync::atomic::{AtomicBool, AtomicU16, Ordering};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};
use tt_core::names::clean_display_name;
use tt_core::protocol::{Introduction, Message, MessageType, presence};
use tt_win::netif::interfaces;
use tt_win::sockets::udp_exclusive;

const INTERVAL: Duration = Duration::from_secs(5);
const OFFLINE_AFTER: Duration = Duration::from_secs(15);
const MAX_DEVICES: usize = 512;
const MAX_PER_IP: usize = 8;

/// Who we are right now (name and port can change while running).
pub type Whoami = Arc<dyn Fn() -> (Introduction, u16) + Send + Sync>;
/// Called with every changed device.
pub type Changed = Arc<dyn Fn(&Device) + Send + Sync>;

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct Device {
    pub ip: String,
    pub port: u16,
    pub name: String,
    pub hostname: String,
    pub fingerprint: Option<String>,
    pub online: bool,
    /// Added by address: it never times out by silence (the engine probes it).
    pub manual: bool,
}

impl Device {
    pub fn key(&self) -> String {
        format!("{}:{}", self.ip, self.port)
    }

    /// This device at this address: what was found out about the way does not count for another name there.
    pub fn way(&self) -> String {
        format!("{} {}", self.key(), self.fingerprint.as_deref().unwrap_or("").to_lowercase())
    }

    /// Outside this network, over a tunnel.
    pub fn remote(&self) -> bool {
        crate::remote::is_own_address(&self.ip)
    }
}

struct Seen {
    device: Device,
    at: Instant,
}

/// Which UDP ports to use. The app: 38521 and two spares; tests: their own range.
#[derive(Debug, Clone)]
pub struct Ports {
    pub main: u16,
    pub spares: Vec<u16>,
    /// Bind address; tests stay on the loopback.
    pub host: Ipv4Addr,
}

impl Default for Ports {
    fn default() -> Self {
        Self { main: 38521, spares: vec![38522, 38523], host: Ipv4Addr::UNSPECIFIED }
    }
}

pub struct Discovery {
    whoami: Whoami,
    changed: Changed,
    ports: Ports,
    instance_id: String,
    /// The port we listen on; 0 = not running.
    port: AtomicU16,
    running: AtomicBool,
    devices: Mutex<HashMap<String, Seen>>,
    blocked: Mutex<HashSet<String>>,
    /// Addresses that led to the device they name (`ways`).
    proven: Mutex<HashSet<String>>,
    own: Mutex<HashSet<String>>,
    wake: (Mutex<bool>, Condvar),
    socket: Mutex<Option<Arc<UdpSocket>>>,
    threads: Mutex<Vec<JoinHandle<()>>>,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

fn clean_fingerprint(value: Option<&str>) -> Option<String> {
    let text = value?.trim().to_lowercase();
    (!text.is_empty() && text.len() <= 128 && text.bytes().all(|b| b.is_ascii_hexdigit())).then_some(text)
}

fn port_of(data: &Map<String, Value>, key: &str) -> Option<u16> {
    data.get(key).and_then(Value::as_u64).and_then(|p| u16::try_from(p).ok()).filter(|p| *p > 0)
}

/// A device out of a discover / response packet.
fn describe(data: &Map<String, Value>, ip: &str) -> Option<Device> {
    let text = |key: &str| {
        let clean = clean_display_name(data.get(key).and_then(Value::as_str).unwrap_or(""));
        if clean.is_empty() { "Unknown".to_string() } else { clean }
    };
    Some(Device {
        ip: ip.into(),
        port: port_of(data, "port")?,
        name: text("device_name"),
        hostname: text("hostname"),
        fingerprint: clean_fingerprint(data.get("fingerprint").and_then(Value::as_str)),
        online: true,
        manual: false,
    })
}

impl Discovery {
    pub fn new(whoami: Whoami, changed: Changed, ports: Ports) -> Arc<Self> {
        Arc::new(Self {
            whoami,
            changed,
            ports,
            instance_id: crate::new_id(),
            port: AtomicU16::new(0),
            running: AtomicBool::new(false),
            devices: Mutex::default(),
            blocked: Mutex::default(), proven: Mutex::default(),
            own: Mutex::default(),
            wake: Default::default(),
            socket: Mutex::default(),
            threads: Mutex::default(),
        })
    }

    pub fn start(self: &Arc<Self>) -> io::Result<()> {
        if self.running.swap(true, Ordering::SeqCst) {
            return Ok(());
        }
        let mut last = io::Error::from(io::ErrorKind::AddrInUse);
        let mut opened = None;
        for port in std::iter::once(self.ports.main).chain(self.ports.spares.iter().copied()) {
            match udp_exclusive(self.ports.host, port) {
                Ok(socket) => {
                    opened = Some(socket);
                    break;
                }
                Err(e) => last = e,
            }
        }
        let Some(socket) = opened else {
            self.running.store(false, Ordering::SeqCst);
            return Err(last);
        };
        socket.set_read_timeout(Some(Duration::from_millis(200)))?;
        self.port.store(socket.local_addr()?.port(), Ordering::SeqCst);
        let socket = Arc::new(socket);
        *lock(&self.socket) = Some(socket.clone());
        let (listener, speaker) = (self.clone(), self.clone());
        let ears = socket.clone();
        *lock(&self.threads) = vec![
            thread::Builder::new().name("discovery-listen".into()).spawn(move || listener.listen(&ears))?,
            thread::Builder::new().name("discovery-speak".into()).spawn(move || speaker.speak(&socket))?,
        ];
        Ok(())
    }

    /// Says goodbye and stops.
    pub fn stop(&self) {
        if !self.running.swap(false, Ordering::SeqCst) {
            return;
        }
        self.wake_speaker();
        // The goodbye is the last word: an answer sent after it would bring us back into the others' lists.
        for thread in std::mem::take(&mut *lock(&self.threads)) {
            let _ = thread.join();
        }
        if let Some(socket) = lock(&self.socket).take() {
            let (me, port) = (self.whoami)();
            let bye = presence(MessageType::Goodbye, &me, port, &self.instance_id, None).body();
            let targets = self.targets();
            // Twice: a broadcast is easily lost on Wi-Fi.
            for round in 0..2 {
                if round > 0 {
                    thread::sleep(Duration::from_millis(40));
                }
                for target in &targets {
                    // Also to the spare ports: a second program there hears us only through our answers.
                    for port in std::iter::once(self.ports.main).chain(self.ports.spares.iter().copied()) {
                        let _ = socket.send_to(&bye, SocketAddrV4::new(*target, port));
                    }
                }
            }
        }
        self.port.store(0, Ordering::SeqCst);
    }

    /// Announces right now (refresh button, changed name or port).
    pub fn refresh(&self) {
        self.wake_speaker();
    }

    fn wake_speaker(&self) {
        *lock(&self.wake.0) = true;
        self.wake.1.notify_all();
    }

    pub fn devices(&self) -> Vec<Device> {
        lock(&self.devices).values().map(|s| s.device.clone()).collect()
    }

    pub fn find(&self, key: &str) -> Option<Device> {
        lock(&self.devices).get(key).map(|s| s.device.clone())
    }

    /// Hides a device until it is added again by hand.
    pub fn forget(&self, key: &str) {
        lock(&self.blocked).insert(key.into());
        if let Some(mut gone) = lock(&self.devices).remove(key) {
            gone.device.online = false;
            (self.changed)(&gone.device);
        }
    }

    pub fn restore(&self, key: &str) {
        lock(&self.blocked).remove(key);
        self.refresh();
    }

    /// A device added by address, or news from the engine's probe of one.
    pub fn put_manual(&self, device: Device) {
        lock(&self.blocked).remove(&device.key());
        self.store(Device { manual: true, ..device });
    }

    /// Every device once. A paired one can be in this network and at the end of a tunnel at the same time: the straight way
    /// is the better one, but while the tunnel stands it is only taken when it has led to that very device (`set_proven`).
    /// Anybody can call out a name here, and a firewall can let the call through and nothing else.
    pub fn ways(&self) -> Vec<Device> {
        let mut all = self.devices();
        let proven = lock(&self.proven);
        let same = |a: &Device, b: &Device| a.fingerprint.is_some() && a.fingerprint == b.fingerprint;
        let paired: Vec<Device> = all.iter().filter(|d| d.remote()).cloned().collect();
        all.retain(|d| d.remote() || match paired.iter().find(|p| same(p, d)) {
            Some(p) => d.online && (!p.online || proven.contains(&d.way())),
            None => true,
        });
        let here: Vec<Device> = all.iter().filter(|d| d.online && !d.remote()).cloned().collect();
        all.retain(|d| !d.remote() || !here.iter().any(|h| same(h, d)));
        all
    }

    /// Whether this way (`Device::way`) led to the device it names; true when that is news.
    pub fn set_proven(&self, way: &str, proven: bool) -> bool {
        let mut all = lock(&self.proven);
        if proven { all.insert(way.into()) } else { all.remove(way) }
    }

    /// A paired device outside this network (`remote.rs` knows whether it is there).
    pub fn put_remote(&self, device: Device) {
        self.store(device);
    }

    pub fn drop_remote(&self, key: &str) {
        lock(&self.blocked).remove(key);
        if let Some(mut gone) = lock(&self.devices).remove(key) {
            gone.device.online = false;
            (self.changed)(&gone.device);
        }
    }

    fn store(&self, device: Device) {
        let key = device.key();
        if lock(&self.blocked).contains(&key) {
            return;
        }
        let news = {
            let mut devices = lock(&self.devices);
            if !devices.contains_key(&key) {
                let same_ip = devices.values().filter(|s| s.device.ip == device.ip).count();
                if devices.len() >= MAX_DEVICES || same_ip >= MAX_PER_IP {
                    return;
                }
            }
            let old = devices.get(&key).map(|s| s.device.clone());
            let device = Device {
                manual: device.manual || old.as_ref().is_some_and(|o| o.manual),
                fingerprint: device.fingerprint.or_else(|| old.as_ref()?.fingerprint.clone()),
                ..device
            };
            devices.insert(key, Seen { device: device.clone(), at: Instant::now() });
            (old.as_ref() != Some(&device)).then_some(device)
        };
        if let Some(device) = news {
            (self.changed)(&device);
        }
    }

    fn mark_offline(&self, key: &str) {
        let gone = lock(&self.devices).get_mut(key).filter(|s| s.device.online).map(|s| {
            s.device.online = false;
            s.device.clone()
        });
        if let Some(device) = gone {
            (self.changed)(&device);
        }
    }

    fn targets(&self) -> Vec<Ipv4Addr> {
        if self.ports.host.is_loopback() {
            return vec![self.ports.host];
        }
        let mut targets = vec![Ipv4Addr::BROADCAST];
        for target in interfaces().iter().filter_map(|i| i.broadcast()) {
            if !targets.contains(&target) {
                targets.push(target);
            }
        }
        targets
    }

    fn broadcast(&self, socket: &UdpSocket, packet: &[u8]) {
        let mine = self.port.load(Ordering::SeqCst);
        for target in self.targets() {
            let _ = socket.send_to(packet, SocketAddrV4::new(target, mine));
            if mine != self.ports.main {
                // The main port was taken here: those who have it answer to `discovery_port`, and those who had to take
                // another spare port hear us only if we speak to it.
                for port in std::iter::once(self.ports.main).chain(self.ports.spares.iter().copied()).filter(|p| *p != mine) {
                    let _ = socket.send_to(packet, SocketAddrV4::new(target, port));
                }
            }
        }
    }

    fn announce(&self, socket: &UdpSocket) {
        *lock(&self.own) = interfaces().into_iter().map(|i| i.ip.to_string()).collect();
        let (me, port) = (self.whoami)();
        let mine = self.port.load(Ordering::SeqCst);
        self.broadcast(socket, &presence(MessageType::Discover, &me, port, &self.instance_id, Some(mine)).body());
    }

    fn speak(&self, socket: &UdpSocket) {
        self.announce(socket);
        thread::sleep(Duration::from_millis(150));
        while self.running.load(Ordering::SeqCst) {
            self.announce(socket);
            let woken = lock(&self.wake.0);
            let (mut woken, _) = self.wake.1.wait_timeout_while(woken, INTERVAL, |w| !*w).unwrap_or_else(PoisonError::into_inner);
            *woken = false;
            drop(woken);
            let silent: Vec<String> = lock(&self.devices)
                .iter()
                .filter(|(_, s)| s.device.online && !s.device.manual && !s.device.remote() && s.at.elapsed() > OFFLINE_AFTER)
                .map(|(key, _)| key.clone())
                .collect();
            for key in silent {
                self.mark_offline(&key);
            }
        }
    }

    fn is_self(&self, data: &Map<String, Value>, ip: &str) -> bool {
        let text = |key: &str| data.get(key).and_then(Value::as_str);
        if text("instance_id") == Some(&self.instance_id) {
            return true;
        }
        if self.ports.host.is_loopback() {
            return false; // tests: everybody has the same address and id
        }
        let (me, _) = (self.whoami)();
        lock(&self.own).contains(ip)
            || text("fingerprint") == Some(&me.fingerprint)
            || (text("hostname") == Some(&me.hostname) && text("device_name") == Some(&me.device_name))
    }

    fn listen(&self, socket: &UdpSocket) {
        let mut buffer = [0u8; 4096];
        while self.running.load(Ordering::SeqCst) {
            let (len, from) = match socket.recv_from(&mut buffer) {
                Ok(got) => got,
                Err(e) if matches!(e.kind(), io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock) => continue,
                Err(_) => {
                    thread::sleep(Duration::from_millis(20));
                    continue;
                }
            };
            let SocketAddr::V4(from) = from else { continue };
            // no other computer calls from there; the addresses of paired devices are not to be claimed by a program here
            if from.ip().is_loopback() && !self.ports.host.is_loopback() {
                continue;
            }
            let Some(message) = Message::decode(&buffer[..len]) else { continue };
            let ip = from.ip().to_string();
            if self.is_self(&message.data, &ip) {
                continue;
            }
            match message.kind {
                Some(MessageType::Discover) => {
                    self.answer(socket, &message.data, from);
                    if let Some(device) = describe(&message.data, &ip) {
                        self.store(device);
                    }
                }
                Some(MessageType::DiscoverResponse) => {
                    if let Some(device) = describe(&message.data, &ip) {
                        self.store(device);
                    }
                }
                Some(MessageType::Goodbye) => {
                    if let Some(port) = port_of(&message.data, "port") {
                        self.mark_offline(&format!("{ip}:{port}"));
                    }
                }
                _ => {}
            }
        }
    }

    fn answer(&self, socket: &UdpSocket, data: &Map<String, Value>, from: SocketAddrV4) {
        let (me, port) = (self.whoami)();
        let mine = self.port.load(Ordering::SeqCst);
        let packet = presence(MessageType::DiscoverResponse, &me, port, &self.instance_id, Some(mine)).body();
        let reply_port = port_of(data, "discovery_port").unwrap_or(mine);
        let _ = socket.send_to(&packet, SocketAddrV4::new(*from.ip(), reply_port));
        if from.port() > 1024 && from.port() != reply_port {
            let _ = socket.send_to(&packet, from);
        }
    }

    /// One question to the network from a port of its own (command line, adding by address). `enough` ends it early.
    /// `farewell`: this computer cannot receive now, so it does not stay in the others' lists.
    pub fn scan(&self, limit: Duration, unicast: &[Ipv4Addr], broadcast: bool, farewell: bool, enough: impl FnMut(&Device) -> bool) -> io::Result<Vec<Device>> {
        self.scan_until(limit, unicast, broadcast, farewell, enough, || false)
    }

    /// `scan` that also ends when `stop` holds.
    pub fn scan_until(&self, limit: Duration, unicast: &[Ipv4Addr], broadcast: bool, farewell: bool, mut enough: impl FnMut(&Device) -> bool, stop: impl Fn() -> bool) -> io::Result<Vec<Device>> {
        let socket = udp_exclusive(self.ports.host, 0)?;
        socket.set_read_timeout(Some(Duration::from_millis(100)))?;
        let (me, port) = (self.whoami)();
        let reply_port = socket.local_addr()?.port();
        let packet = presence(MessageType::Discover, &me, port, &self.instance_id, Some(reply_port)).body();
        let mut targets = if broadcast { self.targets() } else { Vec::new() };
        targets.extend(unicast.iter().filter(|ip| !targets.contains(ip)).copied().collect::<Vec<_>>());
        let send = |packet: &[u8]| {
            for target in &targets {
                for port in std::iter::once(self.ports.main).chain(self.ports.spares.iter().copied()) {
                    let _ = socket.send_to(packet, SocketAddrV4::new(*target, port));
                }
            }
        };
        let begun = Instant::now();
        send(&packet);
        let mut again = true;
        let mut found: Vec<Device> = Vec::new();
        let mut buffer = [0u8; 4096];
        while begun.elapsed() < limit && !stop() {
            if again && begun.elapsed() >= Duration::from_millis(150) {
                send(&packet); // a single packet gets lost on Wi-Fi
                again = false;
            }
            let Ok((len, SocketAddr::V4(from))) = socket.recv_from(&mut buffer) else { continue };
            let Some(message) = Message::decode(&buffer[..len]).filter(|m| m.kind == Some(MessageType::DiscoverResponse)) else { continue };
            let ip = from.ip().to_string();
            if message.text("instance_id") == Some(&self.instance_id) || (!self.ports.host.is_loopback() && message.text("fingerprint") == Some(&me.fingerprint)) {
                continue;
            }
            let Some(device) = describe(&message.data, &ip) else { continue };
            if found.iter().any(|d| d.key() == device.key()) || found.len() >= MAX_DEVICES {
                continue;
            }
            let done = enough(&device);
            found.push(device);
            if done {
                break;
            }
        }
        if farewell {
            send(&presence(MessageType::Goodbye, &me, port, &self.instance_id, None).body());
        }
        Ok(found)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn device(name: &str, port: u16, ports: Ports) -> Arc<Discovery> {
        let me = Introduction { device_name: name.into(), hostname: name.into(), fingerprint: "ab".into() };
        Discovery::new(Arc::new(move || (me.clone(), port)), Arc::new(|_| {}), ports)
    }

    fn until(limit: Duration, mut done: impl FnMut() -> bool) -> bool {
        let begun = Instant::now();
        while begun.elapsed() < limit {
            if done() {
                return true;
            }
            thread::sleep(Duration::from_millis(20));
        }
        false
    }

    #[test]
    fn two_devices_see_each_other_and_say_goodbye() {
        let ports = Ports { main: 39649, spares: vec![39650], host: Ipv4Addr::LOCALHOST };
        let (a, b) = (device("A", 1001, ports.clone()), device("B", 1002, ports));
        a.start().unwrap();
        b.start().unwrap(); // takes the spare port
        let sees = |d: &Discovery, key: &str, online| d.find(key).is_some_and(|x| x.online == online);
        assert!(until(Duration::from_secs(5), || sees(&a, "127.0.0.1:1002", true) && sees(&b, "127.0.0.1:1001", true)));
        let c = device("C", 1003, a.ports.clone());
        let found = c.scan(Duration::from_secs(2), &[], true, true, |d| d.name == "B").unwrap();
        assert!(found.iter().any(|d| d.name == "B" && d.port == 1002));
        a.forget("127.0.0.1:1002");
        thread::sleep(Duration::from_millis(100));
        assert!(a.find("127.0.0.1:1002").is_none());
        a.stop();
        assert!(until(Duration::from_secs(2), || sees(&b, "127.0.0.1:1001", false)));
        b.stop();
    }

    #[test]
    fn two_on_spare_ports_see_each_other() {
        let here = Ipv4Addr::new(127, 0, 0, 3); // apart from the other tests
        let ports = Ports { main: 39648, spares: vec![39649, 39650], host: here };
        let _taken = udp_exclusive(here, 39648).unwrap(); // another program has the main port and does not answer
        let (a, b) = (device("A", 1001, ports.clone()), device("B", 1002, ports));
        a.start().unwrap();
        b.start().unwrap();
        let sees = |d: &Discovery, port: u16| d.devices().iter().any(|x| x.online && x.port == port);
        assert!(until(Duration::from_secs(5), || sees(&a, 1002) && sees(&b, 1001)));
        a.stop();
        b.stop();
    }

    #[test]
    fn nothing_is_said_after_the_goodbye() {
        let here = Ipv4Addr::new(127, 0, 0, 2); // apart from the other tests
        let ports = Ports { main: 39649, spares: vec![39650], host: here };
        let a = device("A", 1001, ports);
        a.start().unwrap();
        let ear = udp_exclusive(here, 39650).unwrap();
        ear.set_read_timeout(Some(Duration::from_millis(150))).unwrap();
        let me = Introduction { device_name: "B".into(), hostname: "B".into(), fingerprint: "cd".into() };
        let question = presence(MessageType::Discover, &me, 1002, "b", Some(39650)).body();
        // somebody asks all the time, also while it stops
        let stopped = AtomicBool::new(false);
        let last = thread::scope(|s| {
            let asker = s.spawn(|| {
                for _ in 0..200 {
                    let _ = ear.send_to(&question, SocketAddrV4::new(here, 39649));
                    thread::sleep(Duration::from_millis(3));
                }
            });
            let (ear, stopped) = (&ear, &stopped);
            let hearer = s.spawn(move || {
                let (mut last, mut buffer) = (None, [0u8; 4096]);
                loop {
                    match ear.recv_from(&mut buffer) {
                        Ok((len, _)) => last = Message::decode(&buffer[..len]).and_then(|m| m.kind).or(last),
                        Err(_) if asker.is_finished() && stopped.load(Ordering::SeqCst) => return last,
                        Err(_) => {}
                    }
                }
            });
            thread::sleep(Duration::from_millis(150));
            a.stop();
            stopped.store(true, Ordering::SeqCst);
            hearer.join().unwrap()
        });
        assert_eq!(last, Some(MessageType::Goodbye));
    }

    #[test]
    fn hostile_packets_make_no_odd_devices() {
        let of = |json: Value| describe(json.as_object().unwrap(), "10.0.0.1");
        assert!(of(serde_json::json!({"device_name": "a", "port": 0})).is_none());
        assert!(of(serde_json::json!({"device_name": "a", "port": 70000})).is_none());
        let d = of(serde_json::json!({"device_name": "<b>\u{202e}x", "hostname": 5, "port": 9, "fingerprint": "zz"})).unwrap();
        assert_eq!((d.name.as_str(), d.hostname.as_str(), d.fingerprint), ("bx", "Unknown", None));
    }
}
