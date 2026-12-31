//! Devices that are not in this network. They are paired once with a code; from then on both programs look for each other
//! over the internet and hold a tunnel (package link-kit). Such a device stands in the device list like any other, with an
//! address of its own on this computer's loopback (127.77.x.y): what is sent there comes out at the other program. On top
//! of the tunnel everything is as in the local network: the TLS session, the trust list, the questions.

use crate::discovery::{Device, Discovery};
use crate::identity::{cert_sha256, hex};
use crate::job::lock;
use crate::shared::{Event, Shared};
use chrono::Utc;
use link_kit::keys::{NoCode, Secret, Side, new_code, read_code, show_code};
use link_kit::link::{self, Env, Link, Pair, Road, State, Trouble};
use link_kit::meet::{self, Met};
use link_kit::relay::{Server, is_word};
use link_kit::rendezvous::{NTFY, Ntfy, Rendezvous};
use link_kit::tunnel::Papers;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::net::Ipv4Addr;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU16, Ordering};
use std::sync::{Arc, Mutex, mpsc};
use std::time::{Duration, Instant};
use tokio::runtime::{Handle, Runtime};
use tt_core::config::{put_aside, write_json};
use tt_core::names::clean_display_name;
use tt_core::trust::Update;

pub use link_kit::link::is_own_address;

/// The door's usual port on the device's own address; nothing else listens there.
const DOOR: u16 = 38619;
/// How long a code can be used: the other computer may be an hour's way off. Nobody finds it in that time: a few wrong
/// tries and it is over.
pub const CODE_LIVES: Duration = Duration::from_secs(24 * 3600);
/// The user's word is needed again for more than this.
const MOST: usize = 32;
/// Over our server when no direct way can be opened. It serves the site owner's devices only: they have its key.
const RELAY: &str = "wss://macik.com.tr/hubs/relay/v1";
/// Another relay for a test copy that keeps to the loopback (`ws://127.0.0.1:port/path`); nowhere else looked at.
const TEST_RELAY: &str = "TRANSFERTCP_TEST_RELAY";
/// And another board (`http://127.0.0.1:port`): the real one takes only so many notes a day, and those are the user's.
const TEST_BOARD: &str = "TRANSFERTCP_TEST_BOARD";
/// For the same test copy: once this file is there, a direct way opens.
const TEST_DIRECT: &str = "TRANSFERTCP_TEST_DIRECT";

/// Where the two sides find each other. Tests use a board in memory.
#[derive(Clone)]
pub struct Places {
    pub board: Arc<dyn Rendezvous>,
    pub stun: Vec<String>,
    pub relay: String,
    pub locals: fn() -> Vec<(Ipv4Addr, u8)>,
    pub host: Ipv4Addr,
    /// When a pair on the server looks for a direct way, and how long that has to hold.
    pub again: &'static [Duration],
    pub held: Duration,
}

impl Places {
    /// `host`: a test copy that keeps to the loopback looks for others only there.
    pub fn from_host(host: Ipv4Addr) -> Self {
        if host.is_loopback() {
            let relay = std::env::var(TEST_RELAY).ok().filter(|r| r.starts_with("ws://127.0.0.1:")).unwrap_or_default();
            let board = match std::env::var(TEST_BOARD) {
                Ok(b) if b.starts_with("http://127.0.0.1:") => Arc::new(Ntfy::new(&b, "TransferTCP")) as Arc<dyn Rendezvous>,
                _ => Self::default().board,
            };
            // with a relay to be tried there is no direct way, until the trial opens one
            let open = || vec![(Ipv4Addr::LOCALHOST, 8)];
            let locals: fn() -> Vec<(Ipv4Addr, u8)> = if relay.is_empty() { open } else { || if std::env::var_os(TEST_DIRECT).is_some_and(|f| std::path::Path::new(&f).exists()) { vec![(Ipv4Addr::LOCALHOST, 8)] } else { Vec::new() } };
            return Self { board, stun: Vec::new(), relay, locals, host, again: const { &[Duration::from_secs(3)] }, held: Duration::from_secs(5), ..Self::default() };
        }
        Self::default()
    }
}

impl Default for Places {
    fn default() -> Self {
        Self {
            board: Arc::new(Ntfy::new(NTFY, "TransferTCP")),
            stun: link_kit::stun::SERVERS.map(String::from).to_vec(),
            relay: RELAY.into(),
            locals: || tt_win::netif::interfaces().iter().filter(|i| !i.loopback).map(|i| (i.ip, i.prefix)).collect(),
            host: Ipv4Addr::UNSPECIFIED,
            again: link::AGAIN,
            held: link::HELD,
        }
    }
}

/// A paired device as it is on the disk (`remote_devices.json`).
#[derive(Clone, Serialize, Deserialize)]
struct Stored {
    fingerprint: String,
    name: String,
    #[serde(default)]
    hostname: String,
    address: Ipv4Addr,
    #[serde(default)]
    port: u16,
    side: Side,
    /// Protected with the Windows account, hex.
    secret: String,
    since: String,
    /// The user's own computer as well: the key of the way over the server goes there and may come from there. It says
    /// nothing about files; that is in the trust list.
    #[serde(default)]
    own: bool,
}

struct Kept {
    stored: Stored,
    link: Option<Link>,
    state: State,
    /// Counts the starts: a word from an earlier link is not for this one.
    turn: u64,
    /// Paired a moment ago, and never connected yet: the user is told when that does not work.
    new: bool,
    /// `stored.own`, where the link sees it.
    mine: Arc<AtomicBool>,
}

struct Pairing {
    id: u64,
    /// Ours to show; empty when the user typed the other one's.
    code: String,
    until: Instant,
    state: State,
    /// A key of the window's dictionary.
    error: Option<&'static str>,
    work: Option<tokio::task::JoinHandle<()>>,
}

pub struct Remote {
    shared: Arc<Shared>,
    discovery: Arc<Discovery>,
    env: Env,
    file: PathBuf,
    relay_file: PathBuf,
    /// One change of the relay's key at a time: the user may write one while another comes in.
    key_change: Mutex<()>,
    /// Begins with the first pair or code: who does not use this has no threads of it.
    rt: Mutex<Option<Runtime>>,
    kept: Mutex<Vec<Kept>>,
    /// The list is there but could not be read: it is not written over.
    unread: AtomicBool,
    pairing: Mutex<Option<Pairing>>,
    turns: std::sync::atomic::AtomicU64,
    port: Arc<AtomicU16>,
}

fn unhex(text: &str) -> Option<Vec<u8>> {
    (text.len().is_multiple_of(2) && text.is_ascii()).then(|| (0..text.len()).step_by(2).map(|i| u8::from_str_radix(&text[i..i + 2], 16).ok()).collect())?
}

fn trouble_key(t: Trouble) -> &'static str {
    match t {
        Trouble::Board => "remote_board",
        Trouble::Full => "remote_today",
        Trouble::Nobody => "remote_nobody",
        Trouble::Udp => "remote_udp",
        Trouble::OneWay => "remote_oneway",
        Trouble::UdpHere => "remote_udp_here",
        Trouble::UdpThere => "remote_udp_there",
        Trouble::Routers => "remote_routers",
        Trouble::RoutersHere => "remote_routers_here",
        Trouble::RoutersThere => "remote_routers_there",
        Trouble::Blocked => "remote_blocked",
        Trouble::Tunnel => "remote_tunnel",
        Trouble::WordHere => "relay_here",
        Trouble::WordThere => "relay_there",
        Trouble::WordWrong => "relay_wrong",
        Trouble::RelayOff => "relay_off",
        Trouble::RelayFull => "relay_full",
        Trouble::RelayBusy => "relay_busy",
        Trouble::RelayAlone => "relay_alone",
        Trouble::Wrong => "remote_wrong",
        Trouble::Burned => "remote_burned",
        Trouble::Broken => "remote_broken",
        Trouble::Many => "remote_many",
    }
}

/// What the other program said about itself at the first meeting.
struct Who {
    fingerprint: String,
    name: String,
    hostname: String,
    /// The key of the way over the server, if its user calls ours a computer of his own.
    relay: Option<String>,
}

fn who(words: &[u8]) -> Option<Who> {
    let v: Value = serde_json::from_slice(words).ok()?;
    let text = |k: &str| v.get(k).and_then(Value::as_str).unwrap_or("");
    let name = clean_display_name(text("name"));
    let hostname = clean_display_name(text("hostname"));
    Some(Who {
        fingerprint: Some(text("fingerprint").to_lowercase()).filter(|t| (16..=128).contains(&t.len()) && t.bytes().all(|b| b.is_ascii_hexdigit()))?,
        name: [name, hostname.clone(), "?".into()].into_iter().find(|n| !n.is_empty())?,
        hostname,
        relay: Some(text("relayKey")).filter(|k| is_word(k)).map(String::from),
    })
}

impl Remote {
    pub fn new(shared: Arc<Shared>, discovery: Arc<Discovery>, places: Places) -> Arc<Self> {
        let papers = Papers {
            crypto: Arc::new(rustls::crypto::aws_lc_rs::default_provider()),
            cert: shared.identity.cert.clone(),
            key: shared.identity.key.clone_key(),
        };
        let relay = Arc::new(Server::new(&places.relay, "TransferTCP"));
        let relay_file = shared.paths.data.join("remote_relay.json");
        match load_word(&relay_file) {
            KeyFile::Key(word) => relay.set_word(&word),
            KeyFile::Missing => {}
            // what the user took away does not come back by itself, and an unreadable one may be readable tomorrow
            KeyFile::Removed | KeyFile::Unreadable => relay.set_shut(true),
        }
        let env = Env { board: places.board, stun: places.stun, relay, udp: tt_win::sockets::udp_exclusive, locals: places.locals, host: places.host, papers, budget: Arc::default(), again: places.again, held: places.held };
        let file = shared.paths.data.join("remote_devices.json");
        let list = load(&file);
        let unread = AtomicBool::new(list.is_none());
        let kept = list.unwrap_or_default().into_iter().map(fresh).collect();
        Arc::new(Self { shared, discovery, env, file, relay_file, key_change: Mutex::default(), rt: Mutex::default(), kept: Mutex::new(kept), unread, pairing: Mutex::default(), turns: Default::default(), port: Arc::default() })
    }

    fn runtime(&self) -> std::io::Result<Handle> {
        let mut rt = lock(&self.rt);
        if rt.is_none() {
            *rt = Some(tokio::runtime::Builder::new_multi_thread().worker_threads(2).thread_name("link").enable_all().build()?);
        }
        Ok(rt.as_ref().expect("just made").handle().clone())
    }

    /// The devices stand in the list, away; with the setting on, we look for them.
    pub fn start(self: &Arc<Self>) {
        for k in lock(&self.kept).iter() {
            self.discovery.put_remote(device_of(&k.stored, false));
        }
        if self.shared.settings().remote {
            self.connect_all();
        }
    }

    fn connect_all(self: &Arc<Self>) {
        let all: Vec<String> = lock(&self.kept).iter().filter(|k| k.link.is_none()).map(|k| k.stored.fingerprint.clone()).collect();
        for fingerprint in all {
            self.connect(&fingerprint);
        }
    }

    fn connect(self: &Arc<Self>, fingerprint: &str) {
        let Ok(rt) = self.runtime() else { return };
        self.follow_port();
        let mut kept = lock(&self.kept);
        let Some(k) = kept.iter_mut().find(|k| k.stored.fingerprint == fingerprint) else { return };
        let secret = unhex(&k.stored.secret).and_then(|s| tt_win::dpapi::unprotect(&s)).and_then(|s| <[u8; 32]>::try_from(s).ok());
        let Some(secret) = secret else {
            log::warn!("remote: the key of {} cannot be read by this account", k.stored.name);
            return;
        };
        let turn = self.turns.fetch_add(1, Ordering::SeqCst) + 1;
        k.turn = turn;
        k.state = State::Waiting;
        let port = if k.stored.port == 0 { DOOR } else { k.stored.port };
        let (me, id) = (Arc::downgrade(self), fingerprint.to_string());
        let gift = Arc::new(move |key: String| if let Some(me) = me.upgrade() {
            me.key_came(&id, turn, &key);
        });
        let pair = Pair { secret: Secret(secret), side: k.stored.side, own: k.stored.address, port, mine: k.mine.clone(), gift };
        let (me, id) = (Arc::downgrade(self), fingerprint.to_string());
        let old = k.link.replace(Link::start(&rt, self.env.clone(), pair, self.port.clone(), move |state| {
            if let Some(me) = me.upgrade() {
                me.changed(&id, turn, state);
            }
        }));
        drop(kept);
        if let Some(old) = old {
            rt.spawn(old.stop());
        }
    }

    fn changed(&self, fingerprint: &str, turn: u64, state: State) {
        let mut unreached = None;
        let (device, moved) = {
            let mut kept = lock(&self.kept);
            let Some(k) = kept.iter_mut().find(|k| k.stored.fingerprint == fingerprint && k.turn == turn) else { return };
            let before = k.stored.port;
            match &state {
                State::Up { door, .. } => (k.stored.port, k.new) = (door.port(), false),
                State::Failed(t) if std::mem::take(&mut k.new) => {
                    log::info!("remote: paired, but: {}", trouble_key(*t));
                    unreached = Some(k.stored.name.clone());
                }
                _ => {}
            }
            k.state = state;
            let moved = (k.stored.port != before).then(|| device_of(&Stored { port: before, ..k.stored.clone() }, false));
            if moved.is_some() {
                self.save(&kept);
            }
            let k = kept.iter().find(|k| k.stored.fingerprint == fingerprint);
            (k.map(|k| device_of(&k.stored, matches!(k.state, State::Up { .. }))), moved)
        };
        if let Some(old) = moved {
            self.discovery.drop_remote(&old.key());
        }
        if let Some(device) = device {
            self.discovery.put_remote(device);
        }
        if let Some(name) = unreached {
            (self.shared.events)(Event::Unreached(name));
        }
        (self.shared.events)(Event::Remote);
    }

    fn save(&self, kept: &[Kept]) {
        if self.unread.load(Ordering::SeqCst) {
            return;
        }
        let list: Vec<&Stored> = kept.iter().map(|k| &k.stored).collect();
        if let Err(e) = write_json(&self.file, &json!({ "devices": list })) {
            log::error!("remote: not saved: {e}");
        }
    }

    /// The listener's port can change while we run.
    pub fn follow_port(&self) {
        self.port.store(self.shared.listening.load(Ordering::SeqCst), Ordering::SeqCst);
    }

    /// The setting changed.
    pub fn apply(self: &Arc<Self>) {
        self.follow_port();
        if self.shared.settings().remote {
            self.connect_all();
            return;
        }
        self.pair_cancel();
        self.disconnect();
    }

    fn disconnect(&self) {
        let links: Vec<Link> = {
            let mut kept = lock(&self.kept);
            for k in kept.iter_mut() {
                (k.turn, k.state) = (0, State::Waiting);
            }
            kept.iter_mut().filter_map(|k| k.link.take()).collect()
        };
        self.end(links);
        for k in lock(&self.kept).iter() {
            self.discovery.put_remote(device_of(&k.stored, false));
        }
        (self.shared.events)(Event::Remote);
    }

    /// Says goodbye to all at the same time. The window's commands run on a runtime of their own, where another one must not
    /// be waited for (`block_on` panics there): the links report over a channel.
    fn end(&self, links: Vec<Link>) {
        let Some(rt) = lock(&self.rt).as_ref().map(|rt| rt.handle().clone()) else { return };
        let (done, all) = mpsc::channel::<()>();
        for link in links {
            let done = done.clone();
            rt.spawn(async move {
                link.stop().await;
                drop(done);
            });
        }
        drop(done);
        // ends when the last sender is gone
        let _ = all.recv_timeout(Duration::from_secs(3));
    }

    pub fn stop(&self) {
        self.pair_cancel();
        self.disconnect();
        self.shut();
    }

    fn shut(&self) {
        if let Some(rt) = lock(&self.rt).take() {
            rt.shutdown_background();
        }
    }

    /// "Şimdi Dene".
    pub fn retry(&self, fingerprint: &str) {
        if let Some(link) = lock(&self.kept).iter().find(|k| k.stored.fingerprint == fingerprint).and_then(|k| k.link.as_ref()) {
            link.kick();
        }
    }

    /// The key of the way over the server, protected with the Windows account; empty: it is forgotten, and none comes from
    /// another computer any more. Whoever is not connected directly begins anew with it; the others of the user's computers
    /// get it through the tunnel.
    pub fn relay_key(self: &Arc<Self>, key: &str) -> Result<(), &'static str> {
        self.keep_key(key.trim(), true)?;
        if self.shared.settings().remote {
            let direct = |k: &Kept| matches!(k.state, State::Up { road: Road::Near | Road::Direct, .. });
            let others: Vec<String> = {
                let kept = lock(&self.kept);
                for link in kept.iter().filter(|k| direct(k)).filter_map(|k| k.link.as_ref()) {
                    link.news();
                }
                kept.iter().filter(|k| !direct(k)).map(|k| k.stored.fingerprint.clone()).collect()
            };
            for fingerprint in others {
                self.connect(&fingerprint);
            }
        }
        (self.shared.events)(Event::Remote);
        Ok(())
    }

    /// `by_user`: written here, so it counts in any case; otherwise only while one is wanted. False: it was not.
    fn keep_key(&self, key: &str, by_user: bool) -> Result<bool, &'static str> {
        let _one = lock(&self.key_change);
        if !by_user && (!self.env.relay.wants() || self.env.relay.has_refused(key)) {
            return Ok(false);
        }
        let words = if key.is_empty() {
            json!({ "removed": true })
        } else {
            if !is_word(key) {
                return Err("relay_key");
            }
            json!({ "key": hex(&tt_win::dpapi::protect(key.as_bytes()).ok_or("remote_save")?) })
        };
        write_json(&self.relay_file, &words).map_err(|_| "remote_save")?;
        self.env.relay.set_word(key);
        self.env.relay.set_shut(key.is_empty());
        Ok(true)
    }

    /// The key came from another computer of the user's (`link-kit` has asked for it only when there is none here, or the
    /// server refused ours). The link it came over goes on with it by itself.
    fn key_came(&self, fingerprint: &str, turn: u64, key: &str) {
        let name = {
            let kept = lock(&self.kept);
            let Some(k) = kept.iter().find(|k| k.stored.fingerprint == fingerprint && k.turn == turn && k.stored.own) else { return };
            match self.keep_key(key, false) {
                Ok(true) => {}
                Ok(false) => return,
                Err(e) => {
                    log::warn!("remote: the key from {} was not kept: {e}", k.stored.name);
                    return;
                }
            }
            log::info!("remote: the key of the way over the server came from {}", k.stored.name);
            for other in kept.iter().filter(|k| k.stored.fingerprint != fingerprint) {
                if let Some(link) = &other.link {
                    // on to the next one, if that is the user's as well; whoever could not be reached is tried again
                    if matches!(other.state, State::Up { .. }) { link.news() } else { link.kick() }
                }
            }
            k.stored.name.clone()
        };
        (self.shared.events)(Event::RelayKey(name));
        (self.shared.events)(Event::Remote);
    }

    /// Whoever took the key away here and now says that the other computer is his own wants that one's key.
    fn key_welcome(&self) {
        let _one = lock(&self.key_change);
        if matches!(load_word(&self.relay_file), KeyFile::Removed) && std::fs::remove_file(&self.relay_file).is_ok() {
            self.env.relay.set_shut(false);
        }
    }

    /// The device is the user's own computer, or it is not: whether it shares the key of the way over the server.
    pub fn set_own(&self, fingerprint: &str, own: bool) -> bool {
        if own {
            self.key_welcome();
        }
        {
            let mut kept = lock(&self.kept);
            let Some(k) = kept.iter_mut().find(|k| k.stored.fingerprint == fingerprint) else { return false };
            k.stored.own = own;
            k.mine.store(own, Ordering::SeqCst);
            if let Some(link) = k.link.as_ref().filter(|_| own) {
                if matches!(k.state, State::Up { .. }) { link.news() } else { link.kick() }
            }
            self.save(&kept);
        }
        (self.shared.events)(Event::Remote);
        true
    }

    /// The pair ends here; the other side can no longer reach us. What the trust list says about the device stays.
    pub fn remove(&self, fingerprint: &str) -> bool {
        let gone = {
            let mut kept = lock(&self.kept);
            let Some(at) = kept.iter().position(|k| k.stored.fingerprint == fingerprint) else { return false };
            let gone = kept.remove(at);
            self.save(&kept);
            gone
        };
        self.discovery.drop_remote(&device_of(&gone.stored, false).key());
        self.end(gone.link.into_iter().collect());
        (self.shared.events)(Event::Remote);
        true
    }

    // ---- pairing

    /// `own`: the other computer is the user's own as well; it gets the key of the way over the server.
    fn words(&self, own: bool) -> Value {
        let me = self.shared.me();
        let mut words = json!({ "fingerprint": me.fingerprint, "name": me.device_name, "hostname": me.hostname });
        if let Some(key) = own.then(|| self.env.relay.good_word()).flatten() {
            words["relayKey"] = key.into();
        }
        words
    }

    /// A new code for the other computer; an earlier one is worth nothing any more.
    /// `own`: the other computer is the user's own: what it sends is taken without a question, and it gets our key of the
    /// way over the server.
    pub fn pair_show(self: &Arc<Self>, own: bool) -> Result<String, &'static str> {
        let shown = new_code();
        self.pair(read_code(&shown).map_err(|_| "remote_code")?, true, own)?;
        Ok(shown)
    }

    pub fn pair_type(self: &Arc<Self>, typed: &str, own: bool) -> Result<(), &'static str> {
        let code = read_code(typed).map_err(|e| if e == NoCode::Old { "remote_old" } else { "remote_code" })?;
        if lock(&self.pairing).as_ref().is_some_and(|p| p.error.is_none() && read_code(&p.code).as_ref() == Ok(&code)) {
            return Err("remote_self");
        }
        self.pair(code, false, own)
    }

    fn pair(self: &Arc<Self>, code: String, show: bool, own: bool) -> Result<(), &'static str> {
        if lock(&self.kept).len() >= MOST {
            return Err("remote_full");
        }
        let rt = self.runtime().map_err(|_| "remote_tunnel")?;
        self.pair_cancel();
        let id = self.turns.fetch_add(1, Ordering::SeqCst) + 1;
        let shown = if show { show_code(&code) } else { String::new() };
        *lock(&self.pairing) = Some(Pairing { id, code: shown, until: Instant::now() + CODE_LIVES, state: State::Waiting, error: None, work: None });
        let me = self.clone();
        let work = rt.spawn(async move {
            let words = me.words(own);
            let step = |s: State| {
                if let Some(p) = lock(&me.pairing).as_mut().filter(|p| p.id == id) {
                    p.state = s;
                }
                (me.shared.events)(Event::Remote);
            };
            let met = if show { meet::show(&me.env, &code, &words, CODE_LIVES, &step).await } else { meet::type_in(&me.env, &code, &words, &step).await };
            // (the user may have cancelled in the meantime)
            let wanted = || lock(&me.pairing).as_ref().is_some_and(|p| p.id == id);
            let done = met.map_err(trouble_key).and_then(|m| if wanted() { me.met(m, own) } else { Err("remote_broken") });
            let ours = {
                let mut pairing = lock(&me.pairing);
                match (&done, pairing.as_mut().filter(|p| p.id == id)) {
                    (Ok(_), Some(_)) => {
                        *pairing = None;
                        true
                    }
                    (Err(e), Some(p)) => {
                        // a code nobody typed is simply over
                        p.error = Some(if show && *e == "remote_nobody" { "remote_expired" } else { e });
                        true
                    }
                    (_, None) => false,
                }
            };
            if let Ok(name) = done {
                if ours {
                    (me.shared.events)(Event::Paired(name));
                }
                if me.shared.settings().remote {
                    me.connect_all();
                }
            }
            (me.shared.events)(Event::Remote);
        });
        if let Some(p) = lock(&self.pairing).as_mut().filter(|p| p.id == id) {
            p.work = Some(work);
        }
        (self.shared.events)(Event::Remote);
        Ok(())
    }

    /// Both proved that they know the code: the device is written down and trusted from now on.
    fn met(self: &Arc<Self>, met: Met, own: bool) -> Result<String, &'static str> {
        let who = who(&met.other).ok_or("remote_tunnel")?;
        if who.fingerprint.eq_ignore_ascii_case(&self.shared.paths.fingerprint) {
            return Err("remote_self");
        }
        let secret = tt_win::dpapi::protect(&met.secret.0).ok_or("remote_save")?;
        let cert = cert_sha256(&met.cert);
        let mut kept = lock(&self.kept);
        if self.unread.load(Ordering::SeqCst) {
            // the others are still in the file
            let list = load(&self.file).ok_or("remote_save")?;
            kept.extend(list.into_iter().map(fresh));
            self.unread.store(false, Ordering::SeqCst);
        }
        // paired before: the same place in the list, so that its star and the name the user gave it stay
        let before = kept.iter().find(|k| k.stored.fingerprint == who.fingerprint).map(|k| (k.stored.address, k.stored.port));
        let (address, port) = match before {
            Some(place) => place,
            None => {
                let taken = |ip: &Ipv4Addr| kept.iter().any(|k| k.stored.address == *ip);
                let free = (0..100).map(|i| link::own_address(&if i == 0 { who.fingerprint.clone() } else { format!("{}{i}", who.fingerprint) })).find(|ip| !taken(ip));
                (free.ok_or("remote_full")?, DOOR)
            }
        };
        // A device that says it is one we know must have that one's certificate: a code does not make somebody else of it.
        let ip = address.to_string();
        let known = self.shared.trust.edit(|l| {
            let record = l.find(&who.fingerprint);
            let pin = record.and_then(|r| r.pin());
            if pin.as_ref().is_some_and(|pin| *pin != cert) {
                return (Err("remote_identity"), false);
            }
            // Known, but never with a certificate (from unencrypted days): the name alone proves nothing, and what is meant
            // for that device would go to this one. Only the user can say that it is his.
            if record.is_some() && pin.is_none() && !own {
                return (Err("remote_unproven"), false);
            }
            // what the user has allowed this very device before stays allowed
            let auto_accept = if pin.is_some() { own.then_some(true) } else { Some(own) };
            let changed = l.trust(&Update { fingerprint: &who.fingerprint, name: &who.name, ip: &ip, cert: Some(&cert), auto_accept, ..Default::default() }, Utc::now());
            (Ok(()), changed)
        });
        known.map_err(|_| "trust_unreadable")??;
        let stored = Stored {
            fingerprint: who.fingerprint.clone(),
            name: who.name.clone(),
            hostname: who.hostname,
            address,
            port,
            side: met.side,
            secret: hex(&secret),
            since: Utc::now().to_rfc3339(),
            own,
        };
        self.discovery.put_remote(device_of(&stored, false));
        let new = Kept { new: true, ..fresh(stored) };
        let old = match kept.iter_mut().find(|k| k.stored.fingerprint == who.fingerprint) {
            Some(k) => std::mem::replace(k, new).link,
            None => {
                kept.push(new);
                None
            }
        };
        self.save(&kept);
        drop(kept);
        if let (Some(old), Some(rt)) = (old, &*lock(&self.rt)) {
            rt.spawn(old.stop());
        }
        if own {
            self.key_welcome();
        }
        // Only from a computer the user calls his own, and never over one that is here (it may only be unreadable now).
        if own
            && let Some(key) = who.relay
            && matches!(load_word(&self.relay_file), KeyFile::Missing)
            && let Err(e) = self.relay_key(&key)
        {
            log::warn!("remote: the other computer's key was not kept: {e}");
        }
        (self.shared.events)(Event::Trust);
        Ok(who.name)
    }

    pub fn pair_cancel(&self) {
        if let Some(work) = lock(&self.pairing).take().and_then(|p| p.work) {
            work.abort();
        }
        (self.shared.events)(Event::Remote);
    }

    // ---- what the window shows

    pub fn view(&self) -> Value {
        let on = self.shared.settings().remote;
        let devices: Vec<Value> = lock(&self.kept).iter().map(|k| {
            let (state, road, delay, trouble) = match &k.state {
                _ if !on => ("off", None, None, None),
                _ if k.link.is_none() => ("failed", None, None, Some("remote_key")),
                State::Waiting => ("waiting", None, None, None),
                State::Connecting => ("connecting", None, None, None),
                State::Up { road, delay, .. } => ("up", Some(*road), Some(delay.as_millis() as u64), None),
                State::Failed(t) => ("failed", None, None, Some(trouble_key(*t))),
            };
            json!({
                "fingerprint": k.stored.fingerprint, "name": k.stored.name, "key": device_of(&k.stored, false).key(), "since": k.stored.since,
                "state": state, "road": road, "delay": delay, "trouble": trouble, "own": k.stored.own,
            })
        }).collect();
        let pairing = lock(&self.pairing).as_ref().map(|p| json!({
            "code": p.code,
            "secondsLeft": p.until.saturating_duration_since(Instant::now()).as_secs(),
            "state": match p.state { State::Connecting => "connecting", State::Failed(_) => "failed", _ => "waiting" },
            "error": p.error,
            // not over: the code stands, but nobody can come to it at the moment
            "note": match p.state { State::Failed(t) if p.error.is_none() => Some(trouble_key(t)), _ => None },
        }));
        json!({ "on": on, "devices": devices, "pairing": pairing, "relayKey": self.env.relay.ready() })
    }
}

impl Drop for Remote {
    fn drop(&mut self) {
        // a runtime must not simply be dropped on a thread of its own
        self.shut();
    }
}

fn fresh(stored: Stored) -> Kept {
    let mine = Arc::new(AtomicBool::new(stored.own));
    Kept { stored, link: None, state: State::Waiting, turn: 0, new: false, mine }
}

/// Where a paired device's door is while its tunnel stands (for the command line: the running program holds the tunnel).
pub fn door(data: &std::path::Path, fingerprint: &str) -> Option<Device> {
    let all = load(&data.join("remote_devices.json"))?;
    let s = all.iter().find(|s| s.fingerprint.eq_ignore_ascii_case(fingerprint))?;
    let device = device_of(s, true);
    tt_win::sockets::connect(std::net::SocketAddrV4::new(s.address, device.port), Duration::from_millis(1500)).ok()?;
    Some(device)
}

fn device_of(s: &Stored, online: bool) -> Device {
    let port = if s.port == 0 { DOOR } else { s.port };
    Device { ip: s.address.to_string(), port, name: s.name.clone(), hostname: s.hostname.clone(), fingerprint: Some(s.fingerprint.clone()), online, manual: false }
}

/// What is in the file of the relay's key.
enum KeyFile {
    Missing,
    /// The user took it away on this computer.
    Removed,
    Key(String),
    /// Damaged, held by another program, or protected by another Windows account.
    Unreadable,
}

fn load_word(file: &std::path::Path) -> KeyFile {
    let bytes = match std::fs::read(file) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return KeyFile::Missing,
        read => read.unwrap_or_default(),
    };
    let v: Value = serde_json::from_slice(&bytes).unwrap_or_default();
    if v["removed"] == true {
        return KeyFile::Removed;
    }
    let word = v["key"].as_str().and_then(unhex).and_then(|safe| tt_win::dpapi::unprotect(&safe)).and_then(|w| String::from_utf8(w).ok());
    word.map_or_else(|| {
        log::warn!("remote: the relay's key cannot be read by this account");
        KeyFile::Unreadable
    }, KeyFile::Key)
}

/// `None`: the file is there, but another program holds it.
fn load(file: &std::path::Path) -> Option<Vec<Stored>> {
    #[derive(Deserialize)]
    struct List {
        devices: Vec<Stored>,
    }
    let mut read = std::fs::read(file);
    for wait in [50, 100, 200, 400] {
        if read.as_ref().is_ok() || read.as_ref().is_err_and(|e| e.kind() == std::io::ErrorKind::NotFound) {
            break;
        }
        std::thread::sleep(Duration::from_millis(wait));
        read = std::fs::read(file);
    }
    let bytes = match read {
        Ok(bytes) => bytes,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Some(Vec::new()),
        Err(e) => {
            log::error!("remote: the list cannot be read: {e}");
            return None;
        }
    };
    match serde_json::from_slice::<List>(&bytes) {
        Ok(list) => Some(list.devices.into_iter().filter(|s| is_own_address(&s.address.to_string())).take(MOST).collect()),
        Err(e) => {
            log::error!("remote: the list is damaged: {e}");
            put_aside(file).then(Vec::new)
        }
    }
}
