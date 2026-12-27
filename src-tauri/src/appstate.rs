//! What the running app keeps: the settings (`config.json`, the same file as 1.x), the engine, the questions waiting
//! for the user, the speed graph and the update. Every change the window must see bumps `rev`; the emitter (lib.rs)
//! sends the new state.
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, OnceLock};
use std::time::{Duration, Instant, SystemTime};

use serde_json::{Value, json};
use tt_core::admission::{ASK_TIMEOUT, GrantNote, Question, RequestKind};
use tt_core::config::Config;
use tt_core::names::clean_display_name;
use tt_core::transfer::Transfer;
use tt_net::discovery::{Device, Ports};
use tt_net::engine::Engine;
use tt_net::shared::{CertQuestion, Events, Paths, Settings};
use tt_net::store::KnownDevice;

use crate::groups::{Group, Speed, groups};
use app_shell::update::Updates;
use crate::{tray};

pub fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

/// Received texts kept for the window until the user closes them.
const TEXTS_KEPT: usize = 20;
/// Names a question lists; the rest is a number.
const ITEMS_SHOWN: usize = 8;

/// A folder of its own (`TRANSFERTCP_HOME`): a test copy next to the installed app.
pub fn test_home() -> Option<PathBuf> {
    std::env::var_os("TRANSFERTCP_HOME").filter(|h| !h.is_empty()).map(PathBuf::from)
}

/// The app's identifier (single instance, WebView data): every test copy has its own.
pub fn identifier() -> String {
    match test_home() {
        Some(home) => {
            let id = tt_net::identity::cert_sha256(home.display().to_string().to_lowercase().as_bytes());
            format!("{}.test-{}", crate::IDENTIFIER, &id[..8])
        }
        None => crate::IDENTIFIER.into(),
    }
}

fn env_dir(name: &str, fallback: &str) -> PathBuf {
    let set = std::env::var_os(name).filter(|v| !v.is_empty()).map(PathBuf::from);
    set.unwrap_or_else(|| std::env::home_dir().unwrap_or_default().join("AppData").join(fallback))
}

/// Where 1.x keeps them: the settings under `%APPDATA%`, everything else under `%LOCALAPPDATA%`.
pub fn config_file() -> PathBuf {
    match test_home() {
        Some(home) => home.join("config.json"),
        None => env_dir("APPDATA", "Roaming").join("TransferTCP").join("config.json"),
    }
}

pub fn data_dir() -> PathBuf {
    match test_home() {
        Some(home) => home.join("data"),
        None => env_dir("LOCALAPPDATA", "Local").join("TransferTCP"),
    }
}

pub fn paths(config: &Config) -> Paths {
    let home = std::env::home_dir().unwrap_or_default();
    match test_home() {
        Some(own) => {
            // the installed app's discovery ports are never touched: these are next to the test copy's own port
            let port = config.port();
            // (`TRANSFERTCP_LOOPBACK`: only this computer can reach it)
            let host = if std::env::var_os("TRANSFERTCP_LOOPBACK").is_some() { std::net::Ipv4Addr::LOCALHOST } else { Ports::default().host };
            let ports = Ports { main: port + 1, spares: vec![port + 2, port + 3], host };
            let id = format!("{}-{}", tt_win::hwid::fingerprint(), own.display());
            Paths { data: own.join("data"), downloads: own.join("downloads"), home: own, ports, fingerprint: tt_net::identity::cert_sha256(id.as_bytes()) }
        }
        None => {
            let data = data_dir();
            let downloads = tt_win::files::downloads().or_else(|| Some(home.join("Downloads")).filter(|d| d.is_dir() || home.is_dir()));
            Paths {
                downloads: downloads.unwrap_or_else(|| data.join("downloads")),
                data,
                home,
                ports: Ports::default(),
                fingerprint: tt_win::hwid::fingerprint().into(),
            }
        }
    }
}

/// Something that waits for the user.
#[derive(Clone)]
pub enum Ask {
    /// May this device send? (120 s)
    Incoming { question: Arc<Question>, until: Instant },
    /// A known receiver has a new certificate.
    Certificate(CertQuestion),
    /// A text that arrived; stays until it is closed.
    Text { from: String, ip: String, text: String },
}

pub struct AppState {
    config: Mutex<Config>,
    /// The settings file as we last read or wrote it (the command line changes it too).
    config_seen: Mutex<Option<SystemTime>>,
    pub paths: Paths,
    pub engine: OnceLock<Arc<Engine>>,
    /// Why the engine or its listener did not start ("" = fine).
    pub trouble: Mutex<String>,
    asks: Mutex<Vec<(String, Ask)>>,
    speed: Mutex<Speed>,
    pub first_run: bool,
    pub rev: AtomicU64,
    /// Bumped by window shows, so the state goes out right away.
    pub kick: AtomicU64,
    pub quitting: AtomicBool,
    pub update: Updates,
    /// `%LOCALAPPDATA%\TransferTCP`: the database, the identity, the logs, the update check's time stamp.
    pub dir: PathBuf,
    pub toasts: app_shell::toast::Toasts,
}

/// The window's name of a setting → its place in config.json.
const KEYS: [(&str, &str, &str); 23] = [
    ("firstRun", "general", "first_run"),
    ("deviceName", "general", "device_name"),
    ("startMinimized", "general", "start_minimized"),
    ("notifications", "general", "notifications_enabled"),
    ("sounds", "general", "play_sounds"),
    ("downloadFolder", "transfer", "download_folder"),
    ("port", "transfer", "port"),
    ("speedLimit", "transfer", "speed_limit"),
    ("maxConcurrent", "transfer", "max_concurrent_transfers"),
    ("autoOpen", "transfer", "auto_open_file"),
    ("overwrite", "transfer", "overwrite_existing"),
    ("autoResume", "transfer", "auto_resume"),
    ("theme", "ui", "theme"),
    ("language", "ui", "language"),
    ("accent", "ui", "accent"),
    ("design", "ui", "design"),
    ("logging", "advanced", "enable_logging"),
    ("autoUpdateCheck", "advanced", "auto_update_check"),
    ("autoUpdateInstall", "advanced", "auto_update_install"),
    ("encrypt", "advanced", "encryption_enabled"),
    ("acceptAnyone", "advanced", "accept_from_anyone"),
    ("remote", "advanced", "remote_enabled"),
    ("dismissedNotice", "advanced", "dismissed_notice"),
];

/// 1.x's ten colours, in its order.
pub const ACCENTS: [&str; 10] = ["cyan", "blue", "teal", "indigo", "violet", "rose", "orange", "red", "green", "yellow"];

/// Checks a value for a setting; `Err` is a key of the UI's dictionary.
pub fn checked(key: &str, value: &Value) -> Result<Value, &'static str> {
    let one_of = |list: &[&str]| value.as_str().filter(|v| list.contains(v)).map(Value::from).ok_or("invalid_value");
    match key {
        "deviceName" => value.as_str().map(|v| clean_display_name(v).into()).ok_or("invalid_value"),
        "dismissedNotice" => value.as_str().map(Value::from).ok_or("invalid_value"),
        "downloadFolder" => {
            let folder = value.as_str().ok_or("invalid_value")?.trim();
            if folder.is_empty() || Path::new(folder).is_absolute() { Ok(folder.into()) } else { Err("folder_not_absolute") }
        }
        "port" => value.as_u64().filter(|p| (1024..=65535).contains(p)).map(Value::from).ok_or("invalid_port"),
        "speedLimit" => value.as_u64().map(Value::from).ok_or("invalid_value"),
        "maxConcurrent" => value.as_u64().filter(|n| (1..=10).contains(n)).map(Value::from).ok_or("invalid_value"),
        "theme" => one_of(&["system", "dark", "light"]),
        "language" => one_of(&["auto", "tr", "en"]),
        "design" => one_of(&["neumorphic", "glass"]),
        "accent" => one_of(&ACCENTS),
        _ if KEYS.iter().any(|(k, ..)| *k == key) => value.as_bool().map(Value::from).ok_or("invalid_value"),
        _ => Err("invalid_value"),
    }
}

impl AppState {
    pub fn load(update: Updates) -> AppState {
        let file = config_file();
        let first_run = !file.exists();
        let config = Config::load(&file);
        crate::lang::set_turkish(crate::lang::ui_turkish(&config.text("ui", "language")));
        AppState {
            paths: paths(&config),
            config_seen: Mutex::new(modified(&file)),
            config: Mutex::new(config),
            engine: OnceLock::new(),
            trouble: Mutex::default(),
            asks: Mutex::default(),
            speed: Mutex::default(),
            first_run,
            rev: AtomicU64::new(1),
            kick: AtomicU64::new(0),
            quitting: AtomicBool::new(false),
            update,
            dir: data_dir(),
            toasts: app_shell::toast::Toasts::new(),
        }
    }

    pub fn bump(&self) {
        self.rev.fetch_add(1, Ordering::Relaxed);
    }

    pub fn with_config<R>(&self, f: impl FnOnce(&Config) -> R) -> R {
        f(&lock(&self.config))
    }

    pub fn flag(&self, section: &str, key: &str) -> bool {
        self.with_config(|c| c.flag(section, key))
    }

    /// Opens the engine (the certificates, the database) and starts listening. A taken port or a folder that cannot
    /// be written is said in the window; the app itself still runs.
    pub fn start_engine(&self, events: Events) {
        let settings = self.with_config(|c| Settings::from_config(c, &self.paths));
        let said = match Engine::new(self.paths.clone(), settings, events) {
            Ok(engine) => {
                let _ = self.engine.set(engine.clone());
                // after an update the old process may still hold the port for a moment
                match engine.start(Duration::from_secs(5)) {
                    Ok(_) => String::new(),
                    Err(e) => format!("listen|{e}"),
                }
            }
            Err(e) => format!("engine|{e}"),
        };
        if !said.is_empty() {
            crate::log_tagged(&self.dir, "engine", &said);
        }
        *lock(&self.trouble) = said;
        self.bump();
    }

    // ---------------------------------------------------------------- settings

    /// One setting from the window, the tray or the first run; everything that uses it follows at once.
    pub fn set(&self, key: &str, value: &Value) -> Result<(), String> {
        let value = checked(key, value)?;
        let Some((_, section, name)) = KEYS.iter().find(|(k, ..)| *k == key) else { return Err("invalid_value".into()) };
        self.reload_external();
        {
            let mut config = lock(&self.config);
            if let Err(e) = config.set(section, name, value) {
                crate::log_tagged(&self.dir, "settings", &format!("save failed: {e}"));
                return Err("save_failed".into());
            }
            *lock(&self.config_seen) = modified(&config_file());
        }
        self.config_changed();
        Ok(())
    }

    /// Back to the defaults, except what belongs to this computer and not to taste (`KEPT`).
    pub fn reset(&self) -> Result<(), String> {
        const KEPT: [&str; 3] = ["firstRun", "deviceName", "dismissedNotice"];
        self.reload_external();
        {
            let mut config = lock(&self.config);
            let changed = KEYS.iter().filter(|(key, ..)| !KEPT.contains(key)).map(|(_, section, name)| (*section, *name));
            if let Err(e) = config.reset(changed) {
                crate::log_tagged(&self.dir, "settings", &format!("save failed: {e}"));
                return Err("save_failed".into());
            }
            *lock(&self.config_seen) = modified(&config_file());
        }
        self.config_changed();
        Ok(())
    }

    pub fn set_raw(&self, section: &str, key: &str, value: Value) {
        let mut config = lock(&self.config);
        let _ = config.set(section, key, value);
        *lock(&self.config_seen) = modified(&config_file());
    }

    fn config_changed(&self) {
        crate::lang::set_turkish(crate::lang::ui_turkish(&self.with_config(|c| c.text("ui", "language"))));
        if let Some(engine) = self.engine.get() {
            let settings = self.with_config(|c| Settings::from_config(c, &self.paths));
            if let Err(e) = engine.apply(settings) {
                crate::log_tagged(&self.dir, "engine", &format!("settings not applied: {e}"));
                *lock(&self.trouble) = format!("listen|{e}");
            } else {
                lock(&self.trouble).clear();
            }
        }
        self.bump();
    }

    /// The file changed outside the app (the command line, an editor): used if it is readable, left alone if not.
    pub fn reload_external(&self) {
        let file = config_file();
        let now = modified(&file);
        if now.is_none() || *lock(&self.config_seen) == now {
            return;
        }
        let readable = std::fs::read(&file).ok().is_some_and(|b| serde_json::from_slice::<Value>(&b).is_ok_and(|v| v.is_object()));
        if !readable {
            return; // half written or damaged: looked at again next second; the next save of ours repairs it
        }
        *lock(&self.config) = Config::load(&file);
        *lock(&self.config_seen) = modified(&file);
        self.config_changed();
    }

    // ---------------------------------------------------------------- questions

    pub fn ask(&self, id: String, ask: Ask) {
        let mut asks = lock(&self.asks);
        asks.push((id, ask));
        let texts = asks.iter().filter(|(_, a)| matches!(a, Ask::Text { .. })).count();
        if texts > TEXTS_KEPT && let Some(at) = asks.iter().position(|(_, a)| matches!(a, Ask::Text { .. })) {
            asks.remove(at); // it stays in the history
        }
        drop(asks);
        self.bump();
    }

    pub fn asks(&self) -> Vec<(String, Ask)> {
        lock(&self.asks).clone()
    }

    /// Questions that ended by themselves (time, or the sender gave up) leave. True when one did.
    pub fn prune_asks(&self) -> bool {
        let mut asks = lock(&self.asks);
        let before = asks.len();
        let shared = self.engine.get().map(|e| &e.shared);
        asks.retain(|(_, a)| match a {
            Ask::Incoming { question, .. } => question.is_open(),
            Ask::Certificate(q) => shared.is_none_or(|s| s.certificate_open(&q.id)),
            Ask::Text { .. } => true,
        });
        let changed = asks.len() != before;
        drop(asks);
        if changed {
            self.bump();
        }
        changed
    }

    /// The user's answer. False when the question was gone already.
    pub fn answer(&self, id: &str, accept: bool, always: bool) -> bool {
        let ask = {
            let mut asks = lock(&self.asks);
            let Some(at) = asks.iter().position(|(i, _)| i == id) else { return false };
            asks.remove(at).1
        };
        match ask {
            Ask::Incoming { question, .. } => question.answer(accept, always && question.offers_always()),
            Ask::Certificate(q) => {
                if let Some(engine) = self.engine.get() {
                    engine.shared.answer_certificate(&q.id, accept, always);
                }
            }
            Ask::Text { .. } => {}
        }
        self.bump();
        true
    }

    pub fn text_of(&self, id: &str) -> Option<String> {
        lock(&self.asks).iter().find_map(|(i, a)| match a {
            Ask::Text { text, .. } if i == id => Some(text.clone()),
            _ => None,
        })
    }

    /// Nothing may be asked any more: every open question is a "no" to its sender.
    pub fn refuse_all(&self) {
        let ids: Vec<String> = lock(&self.asks).iter().map(|(id, _)| id.clone()).collect();
        for id in ids {
            self.answer(&id, false, false);
        }
    }

    // ---------------------------------------------------------------- transfers

    pub fn transfers(&self) -> Vec<Transfer> {
        self.engine.get().map(|e| e.shared.jobs.all().iter().map(|j| j.snapshot()).collect()).unwrap_or_default()
    }

    pub fn cards(&self) -> Vec<Group> {
        groups(&self.transfers())
    }

    /// Something is on its way or about to be: updates and "Çıkış" ask first.
    pub fn busy(&self) -> bool {
        !lock(&self.asks).iter().all(|(_, a)| matches!(a, Ask::Text { .. })) || self.engine.get().is_some_and(|e| e.shared.jobs.active(None) > 0)
    }

    /// The phone's page listens here.
    pub fn web_port(&self) -> u16 {
        // a test copy keeps to the ports next to its own
        self.with_config(Config::port).saturating_add(if test_home().is_some() { 4 } else { 10 })
    }

    /// The graph takes a point; true when it changed.
    pub fn sample(&self, cards: &[Group]) -> bool {
        lock(&self.speed).sample(cards, Instant::now())
    }

    /// The graph and the running cards for the open window, without the rest of the state.
    pub fn kick_graph(&self, app: &tauri::AppHandle) {
        use tauri::Emitter;
        let speed = lock(&self.speed);
        let _ = app.emit_to("main", crate::PULSE_EVENT, json!({"sent": speed.sent, "received": speed.received}));
    }

    pub fn menu_state(&self, window_visible: bool) -> tray::MenuState {
        let offer = self.update.offer().map(|o| o.version);
        let active = self.engine.get().map(|e| e.shared.jobs.active(None)).unwrap_or(0);
        self.with_config(|c| tray::menu_state(c, active, window_visible, offer))
    }

    // ---------------------------------------------------------------- the window's view

    /// Everything the window shows (`AppView` in src/lib/api.ts).
    pub fn view(&self, autostart: bool, cards: &[Group]) -> Value {
        let lang = if crate::lang::turkish() { "tr" } else { "en" };
        let config = lock(&self.config);
        let mut settings: serde_json::Map<String, Value> = KEYS.iter().map(|(key, section, name)| {
            let value = config.get(section, name).filter(|v| checked(key, v).is_ok()).cloned();
            ((*key).to_string(), value.unwrap_or_else(|| Config::default_of(section, name)))
        }).collect();
        settings.insert("autostart".into(), autostart.into());
        settings.insert("shellMenu".into(), crate::shellmenu::is_enabled().into());
        settings.insert("port".into(), config.port().into());
        settings.insert("speedLimit".into(), config.speed_limit().into());
        let (read_only, dismissed) = (config.is_read_only(), config.text("advanced", "dismissed_notice"));
        drop(config);

        let notice = crate::updater::last_notice()
            .and_then(|n| crate::remote_notice::parse_notice(&n, lang, chrono::Utc::now().timestamp()))
            .filter(|n| n.id != dismissed);
        let engine = self.engine.get();
        let shared = engine.map(|e| &e.shared);
        let speed = lock(&self.speed);
        json!({
            "rev": self.rev.load(Ordering::Relaxed),
            "version": env!("CARGO_PKG_VERSION"),
            "lang": lang,
            "settings": settings,
            "readOnly": read_only,
            "me": {
                "name": shared.map(|s| s.settings().device_name.clone()).unwrap_or_default(),
                "folder": shared.map(|s| s.settings().folder.display().to_string()).unwrap_or_default(),
                "port": shared.map(|s| s.listening.load(Ordering::SeqCst)).unwrap_or(0),
                "addresses": tt_win::netif::interfaces().iter().map(|i| i.ip.to_string()).collect::<Vec<_>>(),
                "trouble": lock(&self.trouble).clone(),
                "code": shared.map(|s| short_code(&s.identity.sha256())).unwrap_or_default(),
            },
            "devices": engine.map(|e| self.devices(e)).unwrap_or_default(),
            "transfers": cards,
            "speed": {"sent": speed.sent, "received": speed.received},
            "asks": self.asks().iter().map(|(id, ask)| ask_view(id, ask)).collect::<Vec<_>>(),
            "syncs": engine.map(|e| json!(e.syncer.pairs())).unwrap_or_else(|| json!([])),
            "trusted": shared.map(|s| trusted(s)).unwrap_or_else(|| json!([])),
            "web": engine.map(|e| e.web.view()).unwrap_or(Value::Null),
            "remote": engine.map(|e| e.remote.view()).unwrap_or_else(|| json!({"on": false, "devices": [], "pairing": null, "relayKey": false})),
            "notice": notice,
            "dataDir": self.dir.display().to_string(),
        })
    }

    /// Devices in sight and known ones that are away; the names and stars the user gave them come from the database.
    fn devices(&self, engine: &Engine) -> Vec<Value> {
        let known = engine.shared.store.devices();
        let all = engine.discovery.devices();
        let live = engine.discovery.ways();
        let same = |d: &Device, k: &KnownDevice| d.ip == k.ip && d.port == k.port;
        let twin = |d: &Device, k: &KnownDevice| is_twin(&all, d, k);
        let mut out: Vec<Value> = live.iter().map(|d| {
            let own = known.iter().find(|k| same(d, k));
            let others = || known.iter().filter(|k| twin(d, k));
            let mut k = own.cloned();
            if let Some(k) = &mut k {
                k.favorite |= others().any(|o| o.favorite);
                k.custom_name = k.custom_name.take().or_else(|| others().find_map(|o| o.custom_name.clone()));
            }
            device_view(d, k.as_ref().or_else(|| others().next()))
        }).collect();
        // the starred ones stay in the list while they are away
        out.extend(known.iter().filter(|k| k.favorite && !live.iter().any(|d| same(d, k) || twin(d, k))).map(|k| {
            let away = Device { ip: k.ip.clone(), port: k.port, name: k.name.clone(), hostname: k.hostname.clone(), fingerprint: None, online: false, manual: false };
            device_view(&away, Some(k))
        }));
        out
    }
}

/// A paired device has two addresses, one here and one at the end of the tunnel, but it is one device: its star and the name
/// the user gave it count for both.
fn is_twin(all: &[Device], d: &Device, k: &KnownDevice) -> bool {
    !k.hostname.is_empty() && k.hostname == d.hostname && k.name == d.name && tt_net::remote::is_own_address(&k.ip) != d.remote()
        && all.iter().any(|r| r.remote() && r.fingerprint == d.fingerprint)
}

/// Where the user's words about this device are written down.
pub fn records_of(engine: &Engine, d: &Device) -> Vec<(String, u16)> {
    let all = engine.discovery.devices();
    let twins = engine.shared.store.devices().into_iter().filter(|k| is_twin(&all, d, k)).map(|k| (k.ip, k.port));
    std::iter::once((d.ip.clone(), d.port)).chain(twins).collect()
}

fn modified(path: &Path) -> Option<SystemTime> {
    std::fs::metadata(path).and_then(|m| m.modified()).ok()
}

fn device_view(d: &Device, known: Option<&tt_net::store::KnownDevice>) -> Value {
    let custom = known.and_then(|k| k.custom_name.clone()).filter(|n| !n.is_empty());
    json!({
        "key": d.key(),
        "name": custom.as_ref().unwrap_or(&d.name),
        "announced": d.name,
        "custom": custom.is_some(),
        "hostname": d.hostname,
        "ip": d.ip,
        "port": d.port,
        "online": d.online,
        "manual": d.manual,
        "favorite": known.is_some_and(|k| k.favorite),
        "lastSeen": known.and_then(|k| k.last_seen.clone()),
        "syncable": d.fingerprint.is_some(),
        "remote": d.remote(),
    })
}

fn trusted(shared: &tt_net::shared::Shared) -> Value {
    let Ok(list) = shared.trust.try_read() else { return json!([]) };
    json!(list.devices().iter().map(|r| json!({
        "fingerprint": r.fingerprint(),
        "name": r.name(),
        "ip": r.ip(),
        "pinned": r.pin().is_some(),
        "autoAccept": r.auto_accept(),
        "plain": !r.plain_from().is_empty() || !r.plain_to().is_empty(),
        "lastSeen": r.last_seen().map(|t| t.timestamp_millis()),
    })).collect::<Vec<_>>())
}

pub fn ask_view(id: &str, ask: &Ask) -> Value {
    match ask {
        Ask::Incoming { question: q, until } => json!({
            "id": id,
            "kind": match q.kind { RequestKind::Text => "text", RequestKind::Offer => "offer", RequestKind::File => "file" },
            "name": q.name(),
            "announced": q.announced(),
            "ip": q.peer.ip,
            "state": q.state.name(),
            "warns": q.state.warns() || q.peer.plain,
            "plain": q.peer.plain,
            "known": q.known,
            "items": q.items.iter().take(ITEMS_SHOWN).map(|i| json!({"name": i.name, "size": i.size, "files": i.files, "folder": i.folder})).collect::<Vec<_>>(),
            "more": q.items.len().saturating_sub(ITEMS_SHOWN),
            "files": q.total_files,
            "bytes": q.total_bytes,
            "sync": q.sync,
            "offersAlways": q.offers_always(),
            "note": q.grant_note.map(|n| match n {
                GrantNote::Folder(files) => json!({"kind": "folder", "files": files}),
                GrantNote::Window(files, seconds) => json!({"kind": "window", "files": files, "seconds": seconds}),
            }),
            "secondsLeft": until.saturating_duration_since(Instant::now()).as_secs(),
        }),
        Ask::Certificate(q) if q.plain => json!({"id": id, "kind": "plain", "name": q.name, "ip": q.ip}),
        Ask::Certificate(q) => json!({"id": id, "kind": "certificate", "name": q.name, "ip": q.ip, "code": q.before.is_none().then(|| short_code(&q.cert)), "before": q.before}),
        Ask::Text { from, ip, text } => json!({"id": id, "kind": "message", "name": from, "ip": ip, "text": text}),
    }
}

/// The first bytes of a certificate's hash, readable for a comparison on the phone: "3F9A 11C0 …".
fn short_code(cert: &str) -> String {
    let hex: Vec<char> = cert.chars().take(16).flat_map(char::to_uppercase).collect();
    hex.chunks(4).map(|c| c.iter().collect::<String>()).collect::<Vec<_>>().join(" ")
}

pub fn incoming(question: Arc<Question>) -> Ask {
    Ask::Incoming { question, until: Instant::now() + ASK_TIMEOUT }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_setting_checks_its_value() {
        for (key, section, name) in KEYS {
            let default = Config::default_of(section, name);
            assert!(!default.is_null(), "{key} has no default");
            assert!(checked(key, &default).is_ok(), "{key}: its own default is refused");
            assert!(checked(key, &json!([1])).is_err(), "{key} takes a list");
        }
        assert_eq!(checked("port", &json!(80)), Err("invalid_port"));
        assert_eq!(checked("maxConcurrent", &json!(11)), Err("invalid_value"));
        assert_eq!(checked("downloadFolder", &json!(r"belgeler\x")), Err("folder_not_absolute"));
        assert_eq!(checked("downloadFolder", &json!("")), Ok(json!("")));
        assert_eq!(checked("deviceName", &json!("  Kasa  ")), Ok(json!("Kasa")));
        assert_eq!(checked("nope", &json!(true)), Err("invalid_value"));
    }

    #[test]
    fn a_paired_device_has_one_star_for_both_addresses() {
        let device = |ip: &str, print: &str| Device { ip: ip.into(), port: 38520, name: "Okul".into(), hostname: "OKUL-PC".into(), fingerprint: Some(print.into()), online: true, manual: false };
        let known = |ip: &str, hostname: &str| KnownDevice { ip: ip.into(), port: 38520, name: "Okul".into(), hostname: hostname.into(), favorite: true, custom_name: None, last_seen: None };
        let (here, far) = (device("192.168.1.7", "aa"), device("127.77.3.4", "aa"));
        let all = [here.clone(), far.clone()];
        assert!(is_twin(&all, &far, &known("192.168.1.9", "OKUL-PC")) && is_twin(&all, &here, &known("127.77.3.4", "OKUL-PC")));
        // two computers of this network stay two, also with the same name
        assert!(!is_twin(&all, &here, &known("192.168.1.9", "OKUL-PC")));
        assert!(!is_twin(&all, &far, &known("192.168.1.9", "BASKA")) && !is_twin(&all, &far, &known("192.168.1.9", "")));
        // not paired: no twin
        assert!(!is_twin(std::slice::from_ref(&here), &here, &known("127.77.3.4", "OKUL-PC")));
    }

    #[test]
    fn a_certificate_code_is_short_and_grouped() {
        assert_eq!(short_code("3f9a11c0aabbccddeeff"), "3F9A 11C0 AABB CCDD");
        assert_eq!(short_code(""), "");
    }
}
