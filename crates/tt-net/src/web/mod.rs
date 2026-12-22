//! "Telefonla Paylaş": while the user keeps it on, a page on this computer lets a phone (or any browser on the same
//! network) send files here and take the files the user put on it. No app is needed there.
//!
//! Who may use it: whoever has the address with its random key (the QR code), or typed the six digits the window shows.
//! The key dies with the session. The page never sees a path of this computer, nor any file the user did not add; what
//! comes in goes through the same name cleaning as every other transfer and never replaces a file. Browsers know no
//! certificate of ours, so this is plain HTTP: the window says so, and only addresses of private networks are served.
mod http;
mod zip;

use std::collections::HashMap;
use std::fs::{self, File};
use std::io::{self, Read, Seek, SeekFrom, Write};
use std::net::{IpAddr, Ipv4Addr, SocketAddrV4, TcpListener, TcpStream, UdpSocket};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::Serialize;
use serde_json::{Value, json};
use tt_core::errors::ReceiveError;
use tt_core::names::{sanitize_component, target_components};
use tt_core::protocol::TEXT_MAX_CHARS;
use tt_core::transfer::{Direction, SpeedMeter, Status, Transfer};
use tt_win::sockets::{listen_exclusive, tune};

use crate::job::{Job, lock};
use crate::partfile::{finalize, part_path, safe_target};
use crate::send::gather;
use crate::shared::{Event, Shared};
use http::{Line, Request, encode, range};
use zip::Entry;

const PAGE: &str = include_str!("page.html");
/// Sharing nobody used for this long ends by itself.
const IDLE: Duration = Duration::from_secs(60 * 60);
/// A page asks every few seconds; one that has not asked for this long is closed.
const PRESENT: Duration = Duration::from_secs(12);
const MAX_CONNECTIONS: usize = 24;
/// Wrong codes in all before the code stops working, and wrong keys before an address is not answered any more.
const WRONG_CODES: u32 = 10;
const WRONG_KEYS: u32 = 60;
const KEY_LENGTH: usize = 24;
const PIECE: usize = 256 * 1024;
const PROGRESS: Duration = Duration::from_millis(100);
/// Left free on the disk, as for other transfers.
const RESERVE: u64 = 50 * 1024 * 1024;

/// Something the phone may take.
struct Item {
    id: u32,
    name: String,
    size: u64,
    files: Vec<Entry>,
    folder: bool,
    path: PathBuf,
}

struct Visitor {
    name: &'static str,
    seen: Instant,
}

struct Session {
    key: String,
    /// `None` after too many wrong ones.
    code: Option<String>,
    wrong_codes: u32,
    port: u16,
    stop: Arc<AtomicBool>,
    /// The last thing somebody did (a page that only stays open does not count).
    used: Instant,
}

#[derive(Default)]
struct State {
    session: Option<Session>,
    items: Vec<Item>,
    text: String,
    visitors: HashMap<Ipv4Addr, Visitor>,
    wrong_keys: HashMap<Ipv4Addr, u32>,
    next: u32,
    rev: u64,
}

pub struct WebShare {
    shared: Arc<Shared>,
    state: Mutex<State>,
    connections: AtomicUsize,
}

/// A QR code: `size` modules along each side, the dark ones as an SVG path.
#[derive(Serialize, Debug, Clone, PartialEq, Eq)]
pub struct Qr {
    pub size: i32,
    pub path: String,
}

pub fn qr(text: &str) -> Option<Qr> {
    let code = qrcodegen::QrCode::encode_text(text, qrcodegen::QrCodeEcc::Medium).ok()?;
    let mut path = String::new();
    for y in 0..code.size() {
        let mut x = 0;
        while x < code.size() {
            let from = x;
            while x < code.size() && code.get_module(x, y) {
                x += 1;
            }
            if x > from {
                path += &format!("M{from} {y}h{}v1h-{}z", x - from, x - from);
            } else {
                x += 1;
            }
        }
    }
    Some(Qr { size: code.size(), path })
}

/// Addresses a phone could use, the likely one first (the card the default route goes through).
pub fn addresses() -> Vec<Ipv4Addr> {
    // (connecting a UDP socket sends nothing)
    let main = UdpSocket::bind((Ipv4Addr::UNSPECIFIED, 0)).and_then(|s| s.connect((Ipv4Addr::new(192, 0, 2, 1), 9)).and_then(|()| s.local_addr()));
    let main = main.ok().map(|a| a.ip());
    let mut cards: Vec<_> = tt_win::netif::interfaces().into_iter().filter(|i| !i.loopback && !i.ip.is_link_local()).collect();
    cards.sort_by_key(|i| (i.point_to_point, Some(IpAddr::V4(i.ip)) != main));
    cards.into_iter().map(|i| i.ip).collect()
}

/// Networks at home and at work, and the range VPNs like Tailscale use.
fn is_near(ip: Ipv4Addr) -> bool {
    let [a, b, ..] = ip.octets();
    ip.is_loopback() || ip.is_private() || ip.is_link_local() || (a == 100 && (64..128).contains(&b))
}

fn same(a: &str, b: &str) -> bool {
    aws_lc_rs::constant_time::verify_slices_are_equal(a.as_bytes(), b.as_bytes()).is_ok()
}

fn six_digits() -> String {
    let mut bytes = [0u8; 8];
    aws_lc_rs::rand::fill(&mut bytes).expect("the system's random source");
    format!("{:06}", u64::from_ne_bytes(bytes) % 1_000_000)
}

/// What the visitor is called on the cards; names of systems, the same in every language.
fn kind_of(agent: &str) -> &'static str {
    const KINDS: [(&str, &str); 7] = [("iPhone", "iPhone"), ("iPad", "iPad"), ("Android", "Android"), ("Windows", "Windows"), ("Macintosh", "Mac"), ("CrOS", "Chromebook"), ("Linux", "Linux")];
    KINDS.iter().find(|(mark, _)| agent.contains(mark)).map_or("Web", |(_, name)| name)
}

/// The page is opened by address only; a name in `Host` means a foreign site leads here (DNS rebinding).
fn is_address(host: &str) -> bool {
    host.parse::<SocketAddrV4>().is_ok() || host.parse::<Ipv4Addr>().is_ok()
}

impl WebShare {
    pub fn new(shared: Arc<Shared>) -> Arc<Self> {
        Arc::new(Self { shared, state: Mutex::default(), connections: AtomicUsize::new(0) })
    }

    fn changed(&self) {
        (self.shared.events)(Event::Web);
    }

    pub fn is_on(&self) -> bool {
        lock(&self.state).session.is_some()
    }

    /// Opens the page on `port`, or on any free one. Nothing happens when it is open already.
    pub fn start(self: &Arc<Self>, port: u16) -> io::Result<()> {
        let mut state = lock(&self.state);
        if state.session.is_some() {
            return Ok(());
        }
        let host = self.shared.paths.ports.host;
        let listener = listen_exclusive(host, port).or_else(|_| listen_exclusive(host, 0))?;
        listener.set_nonblocking(true)?;
        let stop = Arc::new(AtomicBool::new(false));
        let session = Session {
            key: crate::new_id()[..KEY_LENGTH].into(),
            code: Some(six_digits()),
            wrong_codes: 0,
            port: listener.local_addr()?.port(),
            stop: stop.clone(),
            used: Instant::now(),
        };
        let me = self.clone();
        std::thread::Builder::new().name("web".into()).spawn(move || me.accept(&listener, &stop))?;
        state.session = Some(session);
        state.visitors.clear();
        state.wrong_keys.clear();
        drop(state);
        self.changed();
        Ok(())
    }

    /// Closes the page: its key is worth nothing any more, running transfers end, and the list is empty.
    pub fn stop(&self) {
        let mut state = lock(&self.state);
        let Some(session) = state.session.take() else { return };
        session.stop.store(true, Ordering::SeqCst);
        state.items.clear();
        state.text.clear();
        state.visitors.clear();
        drop(state);
        self.changed();
    }

    // ---- what the phone may take

    pub fn add(&self, paths: &[PathBuf]) -> usize {
        let mut added = Vec::new();
        for path in paths {
            let sources = gather(std::slice::from_ref(path));
            let Some(first) = sources.first() else { continue };
            let folder = first.folder.as_ref().map(|f| f.name.clone());
            let files: Vec<Entry> = sources
                .iter()
                .map(|s| Entry { path: s.path.clone(), name: s.relative.clone().unwrap_or_else(|| s.name.clone()), size: s.size, mtime_ns: s.mtime_ns })
                .collect();
            let size = if folder.is_some() { zip::length(&files) } else { first.size };
            let name = folder.as_ref().map_or_else(|| first.name.clone(), |f| format!("{f}.zip"));
            added.push(Item { id: 0, name, size, files, folder: folder.is_some(), path: path.clone() });
        }
        let mut state = lock(&self.state);
        let before = state.items.len();
        for mut item in added {
            if state.items.iter().any(|i| i.path == item.path) {
                continue;
            }
            state.next += 1;
            item.id = state.next;
            state.items.push(item);
        }
        let count = state.items.len() - before;
        state.touch();
        drop(state);
        self.changed();
        count
    }

    pub fn remove(&self, id: u32) {
        let mut state = lock(&self.state);
        state.items.retain(|i| i.id != id);
        state.touch();
        drop(state);
        self.changed();
    }

    /// The text the page shows, ready to be copied.
    pub fn set_text(&self, text: &str) {
        let mut state = lock(&self.state);
        state.text = text.chars().take(TEXT_MAX_CHARS).collect();
        state.touch();
        drop(state);
        self.changed();
    }

    /// For the window; null while it is off.
    pub fn view(&self) -> Value {
        let state = lock(&self.state);
        let Some(session) = &state.session else { return Value::Null };
        let host = self.shared.paths.ports.host;
        let ips = if host.is_loopback() { vec![host] } else { addresses() };
        let links: Vec<Value> = ips
            .iter()
            .map(|ip| {
                let url = format!("http://{ip}:{}/{}/", session.port, session.key);
                json!({ "ip": ip.to_string(), "address": format!("{ip}:{}", session.port), "qr": qr(&url), "url": url })
            })
            .collect();
        let mut visitors: Vec<(&Ipv4Addr, &Visitor)> = state.visitors.iter().filter(|(_, v)| v.seen.elapsed() < PRESENT).collect();
        visitors.sort_by_key(|(ip, _)| **ip);
        json!({
            "links": links,
            "code": session.code,
            "items": state.items.iter().map(|i| json!({ "id": i.id, "name": i.name, "size": i.size, "folder": i.folder, "files": i.files.len() })).collect::<Vec<_>>(),
            "text": state.text,
            "visitors": visitors.iter().map(|(ip, v)| json!({ "name": v.name, "ip": ip.to_string() })).collect::<Vec<_>>(),
        })
    }

    // ---- serving

    fn accept(self: &Arc<Self>, listener: &TcpListener, stop: &Arc<AtomicBool>) {
        let mut present = 0;
        while !stop.load(Ordering::SeqCst) && !self.shared.is_closing() {
            match listener.accept() {
                Ok((socket, from)) => {
                    let IpAddr::V4(ip) = from.ip() else { continue };
                    let banned = lock(&self.state).wrong_keys.get(&ip).is_some_and(|n| *n >= WRONG_KEYS);
                    if !is_near(ip) || banned || self.connections.load(Ordering::SeqCst) >= MAX_CONNECTIONS {
                        continue;
                    }
                    self.connections.fetch_add(1, Ordering::SeqCst);
                    let (me, stop) = (self.clone(), stop.clone());
                    let work = move || {
                        if let Err(e) = me.serve(socket, ip, stop) {
                            log::debug!("web connection from {ip}: {e}");
                        }
                        me.connections.fetch_sub(1, Ordering::SeqCst);
                    };
                    if std::thread::Builder::new().name("web request".into()).spawn(work).is_err() {
                        self.connections.fetch_sub(1, Ordering::SeqCst);
                    }
                }
                Err(e) => std::thread::sleep(Duration::from_millis(if e.kind() == io::ErrorKind::WouldBlock { 40 } else { 200 })),
            }
            let state = lock(&self.state);
            let now = state.visitors.values().filter(|v| v.seen.elapsed() < PRESENT).count();
            let idle = state.session.as_ref().is_some_and(|s| s.used.elapsed() > IDLE);
            drop(state);
            if now != std::mem::replace(&mut present, now) {
                self.changed();
            }
            if idle {
                self.stop();
            }
        }
    }

    fn serve(&self, socket: TcpStream, ip: Ipv4Addr, stop: Arc<AtomicBool>) -> io::Result<()> {
        tune(&socket)?;
        let closing = self.shared.closing.clone();
        let mut line = Line::new(socket, Arc::new(move || stop.load(Ordering::SeqCst) || closing.load(Ordering::SeqCst)), Duration::from_secs(30));
        while let Some(request) = line.request()? {
            self.answer(&mut line, &request, ip)?;
            if request.header("connection").eq_ignore_ascii_case("close") {
                break;
            }
        }
        Ok(())
    }

    fn answer(&self, line: &mut Line, request: &Request, ip: Ipv4Addr) -> io::Result<()> {
        if !is_address(request.header("host")) {
            return line.refuse("403 Forbidden", &json!({ "error": "host" }));
        }
        let path = request.path.trim_start_matches('/');
        let (key, rest) = path.split_once('/').unwrap_or((path, ""));
        if key.is_empty() || key == "code" {
            return self.door(line, request, key == "code", ip);
        }
        let known = lock(&self.state).session.as_ref().is_some_and(|s| same(&s.key, key));
        if !known {
            *lock(&self.state).wrong_keys.entry(ip).or_default() += 1;
            return line.refuse("404 Not Found", &json!({ "error": "gone" }));
        }
        if !path.contains('/') {
            return line.head("303 See Other", 0, &[("Location", &format!("/{key}/"))]);
        }
        let agent = kind_of(request.header("user-agent"));
        let new = lock(&self.state).visitors.insert(ip, Visitor { name: agent, seen: Instant::now() }).is_none();
        if new {
            self.changed();
        }
        if rest != "list" {
            lock(&self.state).touch();
        }
        match (request.method.as_str(), rest) {
            ("GET", "") => self.page(line, "share"),
            ("GET", "list") => self.list(line),
            ("POST", "upload") => self.upload(line, request, ip, agent),
            ("POST", "text") => self.text(line, request, ip, agent),
            ("GET" | "HEAD", file) if file.starts_with("file/") => self.file(line, request, file, ip, agent),
            _ => line.refuse("404 Not Found", &json!({ "error": "gone" })),
        }
    }

    /// The bare address: asks for the six digits (for browsers without a camera).
    fn door(&self, line: &mut Line, request: &Request, is_code: bool, ip: Ipv4Addr) -> io::Result<()> {
        if !is_code {
            return if request.method == "GET" { self.page(line, "door") } else { line.refuse("404 Not Found", &json!({ "error": "gone" })) };
        }
        if request.method != "POST" {
            return line.refuse("404 Not Found", &json!({ "error": "gone" }));
        }
        let given = String::from_utf8_lossy(&line.small_body(request, 64)?).trim().to_string();
        let mut state = lock(&self.state);
        let Some(session) = &mut state.session else { return line.refuse("404 Not Found", &json!({ "error": "gone" })) };
        if session.code.as_ref().is_some_and(|c| same(c, &given)) {
            let to = json!({ "to": format!("/{}/", session.key) });
            drop(state);
            return line.json("200 OK", &to);
        }
        session.wrong_codes += 1;
        let over = session.wrong_codes >= WRONG_CODES && session.code.take().is_some();
        let locked = session.code.is_none();
        drop(state);
        log::warn!("web: wrong code from {ip}");
        if over {
            self.changed();
        }
        std::thread::sleep(Duration::from_millis(400));
        line.json("403 Forbidden", &json!({ "error": if locked { "locked" } else { "code" } }))
    }

    fn page(&self, line: &mut Line, mode: &str) -> io::Result<()> {
        let nonce = crate::new_id();
        let page = PAGE.replace("{{nonce}}", &nonce).replace("{{mode}}", mode);
        let policy = format!(
            "default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; connect-src 'self'; img-src data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        );
        line.head("200 OK", page.len() as u64, &[("Content-Type", "text/html; charset=utf-8"), ("Content-Security-Policy", &policy)])?;
        line.write_all(page.as_bytes())
    }

    fn list(&self, line: &mut Line) -> io::Result<()> {
        let state = lock(&self.state);
        let items: Vec<Value> = state.items.iter().map(|i| json!({ "id": i.id, "name": i.name, "size": i.size, "folder": i.folder })).collect();
        let value = json!({ "name": self.shared.settings().device_name, "rev": state.rev, "items": items, "text": state.text });
        drop(state);
        line.json("200 OK", &value)
    }

    fn text(&self, line: &mut Line, request: &Request, ip: Ipv4Addr, agent: &'static str) -> io::Result<()> {
        if request.length.is_none_or(|n| n > TEXT_MAX_CHARS as u64 * 4) {
            return line.refuse("413 Content Too Large", &json!({ "error": "long" }));
        }
        let text = String::from_utf8_lossy(&line.small_body(request, TEXT_MAX_CHARS as u64 * 4)?).into_owned();
        if text.trim().is_empty() || text.chars().count() > TEXT_MAX_CHARS {
            return line.json("413 Content Too Large", &json!({ "error": "long" }));
        }
        let (id, from) = (crate::new_id(), ip.to_string());
        self.shared.store.put_text(&id, &from, agent, "receive", true, None, &text);
        (self.shared.events)(Event::Text { id, from: agent.into(), ip: from, text });
        line.json("200 OK", &json!({ "ok": true }))
    }

    // ---- phone → this computer

    fn upload(&self, line: &mut Line, request: &Request, ip: Ipv4Addr, agent: &'static str) -> io::Result<()> {
        let Some(size) = request.length else { return line.refuse("411 Length Required", &json!({ "error": "length" })) };
        let settings = self.shared.settings();
        let name = request.param("name").unwrap_or_default();
        let relative = request.param("path").filter(|p| p.contains('/'));
        let trouble = |line: &mut Line, e: &ReceiveError| {
            log::warn!("web upload: {e:?}");
            line.refuse("507 Insufficient Storage", &json!({ "error": "disk", "text": e.user_text() }))
        };
        if let Err(e) = fs::create_dir_all(&settings.folder) {
            return trouble(line, &ReceiveError::Disk(e));
        }
        let components = target_components(relative.as_deref(), &name);
        let Some(target) = safe_target(&settings.folder, &components) else {
            return line.refuse("400 Bad Request", &json!({ "error": "name" }));
        };
        if let Some(Err(e)) = target.parent().map(fs::create_dir_all) {
            return trouble(line, &ReceiveError::Disk(e));
        }
        if tt_win::files::free_space(&target).is_some_and(|free| size + RESERVE > free) {
            return line.refuse("507 Insufficient Storage", &json!({ "error": "space" }));
        }
        let id = crate::new_id();
        // (a name of its own: another transfer may be writing a file of the same name)
        let short: String = target.file_name().unwrap_or_default().to_string_lossy().chars().take(120).collect();
        let part = part_path(&target.with_file_name(format!("{short}.{}", &id[..8])));
        let mut file = match File::create_new(&part) {
            Ok(file) => file,
            Err(e) => return trouble(line, &ReceiveError::Disk(e)),
        };

        let folder = relative.as_deref().and_then(|p| p.split('/').next()).map(sanitize_component);
        let batch = request.param("batch").filter(|b| b.len() <= 40 && b.bytes().all(|c| c.is_ascii_alphanumeric())).map(|b| format!("web_{ip}_{b}"));
        let mut transfer = Transfer::new(id, Direction::Receive, components.last().cloned().unwrap_or_default(), target.to_string_lossy().into_owned(), size);
        (transfer.device_name, transfer.device_ip) = (agent.into(), ip.to_string());
        transfer.folder_id = folder.as_ref().and(batch.clone());
        (transfer.relative_path, transfer.folder_name, transfer.batch_id) = (relative, folder, batch);
        let job = self.shared.new_job(transfer);
        job.busy.store(true, Ordering::SeqCst);
        job.begin(0);
        let received = self.take(line, &job, &mut file, size).and_then(|()| {
            drop(file);
            finalize(&part, &target, false).map_err(ReceiveError::Finalize)
        });
        let result = match received {
            Ok(place) => {
                let name = place.file_name().unwrap_or_default().to_string_lossy().into_owned();
                job.update(|t| (t.path, t.name) = (place.to_string_lossy().into_owned(), name.clone()));
                job.finish(Status::Completed, None);
                line.json("200 OK", &json!({ "ok": true, "name": name }))
            }
            Err(e) => {
                let _ = fs::remove_file(&part);
                let cancelled = job.is_cancelled();
                job.finish(if cancelled { Status::Cancelled } else { Status::Failed }, (!cancelled).then(|| e.user_text()));
                match e {
                    _ if cancelled => line.refuse("409 Conflict", &json!({ "error": "cancelled" })),
                    ReceiveError::Disk(_) | ReceiveError::Finalize(_) => line.refuse("507 Insufficient Storage", &json!({ "error": "disk" })),
                    _ => Err(io::ErrorKind::ConnectionReset.into()),
                }
            }
        };
        self.settle(&job);
        result
    }

    fn take(&self, line: &mut Line, job: &Job, file: &mut File, size: u64) -> Result<(), ReceiveError> {
        let mut buffer = vec![0u8; PIECE];
        let mut meter = SpeedMeter::new(Instant::now(), 0);
        let mut shown = Instant::now();
        let mut got = 0u64;
        while got < size {
            if job.is_cancelled() {
                return Err(ReceiveError::Cancelled);
            }
            if job.wants_pause() {
                // not reading holds the browser
                self.shared.nap(Duration::from_millis(200), || !self.is_on());
                continue;
            }
            let want = (size - got).min(PIECE as u64) as usize;
            let n = match line.body(&mut buffer[..want]) {
                Ok(0) => return Err(ReceiveError::Incomplete(got, size)),
                Ok(n) => n,
                Err(e) => return Err(ReceiveError::Network(e)),
            };
            file.write_all(&buffer[..n]).map_err(ReceiveError::Disk)?;
            got += n as u64;
            // (the first piece at once: the card is seen to move even when the phone stalls right after it)
            if shown.elapsed() >= PROGRESS || got == n as u64 || got == size {
                shown = Instant::now();
                let speed = meter.update(shown, got);
                job.update(|t| (t.done, t.speed) = (got, speed));
            }
            let rest = self.shared.limiter_in.take(n, self.shared.settings().speed_limit);
            if got < size && !rest.is_zero() {
                self.shared.nap(rest, || job.is_cancelled());
            }
        }
        file.sync_data().map_err(ReceiveError::Disk)
    }

    fn settle(&self, job: &Job) {
        job.busy.store(false, Ordering::SeqCst);
        let done = job.snapshot();
        self.shared.store.put_transfers([&done]);
        (self.shared.events)(Event::Finished(Box::new(done)));
        lock(&self.state).touch();
    }

    // ---- this computer → phone

    fn file(&self, line: &mut Line, request: &Request, path: &str, ip: Ipv4Addr, agent: &'static str) -> io::Result<()> {
        let id = path.split('/').nth(1).and_then(|n| n.parse::<u32>().ok());
        let found = lock(&self.state).items.iter().find(|i| Some(i.id) == id).map(|i| (i.name.clone(), i.size, i.files.clone(), i.folder));
        let Some((name, size, files, folder)) = found else { return line.refuse("404 Not Found", &json!({ "error": "gone" })) };
        let disposition = format!("attachment; filename=\"{}\"; filename*=UTF-8''{}", ascii(&name), encode(&name));
        let mut headers = vec![("Content-Type", "application/octet-stream"), ("Content-Disposition", disposition.as_str())];

        // a file may have changed since it was added
        let mut open = None;
        let mut size = size;
        if !folder {
            let Some((file, now)) = files.first().and_then(|f| File::open(&f.path).ok()).and_then(|f| f.metadata().ok().map(|m| (f, m.len()))) else {
                return line.refuse("404 Not Found", &json!({ "error": "gone" }));
            };
            size = now;
            open = Some(file);
        }
        let (mut first, mut length) = (0, size);
        let mut status = "200 OK";
        let span;
        if let Some(file) = &mut open {
            headers.push(("Accept-Ranges", "bytes"));
            match range(request.header("range"), size) {
                Err(()) => return line.head("416 Range Not Satisfiable", 0, &[("Content-Range", &format!("bytes */{size}"))]),
                Ok(Some((from, count))) => {
                    (first, length, status) = (from, count, "206 Partial Content");
                    span = format!("bytes {from}-{}/{size}", from + count - 1);
                    headers.push(("Content-Range", &span));
                    file.seek(SeekFrom::Start(from))?;
                }
                Ok(None) => {}
            }
        }
        line.head(status, length, &headers)?;
        if request.method == "HEAD" {
            return Ok(());
        }

        // The card of an earlier piece goes on: browsers ask for a file in parts when a connection broke.
        let job_id = format!("web_{ip}_{}", id.unwrap_or(0));
        let shown = if folder { files.first().and_then(|f| f.path.ancestors().nth(f.name.split('/').count() - 1)).unwrap_or(Path::new("")) } else { &files[0].path };
        let job = match self.shared.jobs.get(&job_id) {
            Some(job) if !job.busy.load(Ordering::SeqCst) => {
                job.reopen();
                job
            }
            // two at once (a browser's download manager): the second has a card of its own
            other => {
                let id = if other.is_some() { crate::new_id() } else { job_id };
                let mut t = Transfer::new(id, Direction::Send, name.clone(), shown.to_string_lossy().into_owned(), size);
                (t.device_name, t.device_ip) = (agent.into(), ip.to_string());
                self.shared.new_job(t)
            }
        };
        job.update(|t| t.size = size);
        job.busy.store(true, Ordering::SeqCst);
        job.begin(first);
        let mut out = Counted { line, job: &job, shared: &self.shared, done: first, meter: SpeedMeter::new(Instant::now(), first), shown: Instant::now() };
        let sent = match open {
            Some(file) => copy(file.take(length), &mut out).and_then(|n| if n == length { Ok(()) } else { Err(io::ErrorKind::UnexpectedEof.into()) }),
            None => {
                let mut buffered = io::BufWriter::with_capacity(PIECE, &mut out);
                zip::write(&files, &mut buffered).and_then(|()| buffered.flush())
            }
        };
        let done = out.done;
        job.update(|t| t.done = done);
        match &sent {
            Ok(()) => job.finish(Status::Completed, None),
            Err(_) if job.is_cancelled() => job.finish(Status::Cancelled, None),
            Err(e) => {
                log::warn!("web download: {e}");
                job.finish(Status::Failed, Some("Ağ bağlantısı koptu.".into()))
            }
        };
        self.settle(&job);
        sent
    }
}

impl State {
    fn touch(&mut self) {
        self.rev += 1;
        if let Some(session) = &mut self.session {
            session.used = Instant::now();
        }
    }
}

/// The name for browsers that do not read the UTF-8 form.
fn ascii(name: &str) -> String {
    name.chars().map(|c| if c.is_ascii_graphic() && !"\"\\;%".contains(c) || c == ' ' { c } else { '_' }).collect()
}

fn copy(mut from: impl Read, to: &mut impl Write) -> io::Result<u64> {
    let mut buffer = vec![0u8; PIECE];
    let mut total = 0;
    loop {
        match from.read(&mut buffer)? {
            0 => return Ok(total),
            n => {
                to.write_all(&buffer[..n])?;
                total += n as u64;
            }
        }
    }
}

/// Counts what goes out for the card, and keeps to the speed limit, a pause and a cancel.
struct Counted<'a> {
    line: &'a mut Line,
    job: &'a Job,
    shared: &'a Shared,
    done: u64,
    meter: SpeedMeter,
    shown: Instant,
}

impl Write for Counted<'_> {
    fn write(&mut self, data: &[u8]) -> io::Result<usize> {
        while self.job.wants_pause() && !self.job.is_cancelled() && !self.shared.is_closing() {
            self.shared.nap(Duration::from_millis(200), || false);
        }
        if self.job.is_cancelled() {
            return Err(io::ErrorKind::ConnectionAborted.into());
        }
        let n = self.line.write(data)?;
        self.done += n as u64;
        if self.shown.elapsed() >= PROGRESS {
            self.shown = Instant::now();
            let (done, speed) = (self.done, self.meter.update(self.shown, self.done));
            self.job.update(|t| (t.done, t.speed) = (done, speed));
        }
        let rest = self.shared.limiter.take(n, self.shared.settings().speed_limit);
        if !rest.is_zero() {
            self.shared.nap(rest, || self.job.is_cancelled());
        }
        Ok(n)
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_near_addresses_and_only_by_address() {
        for near in ["192.168.1.5", "10.2.3.4", "172.20.0.9", "169.254.1.1", "100.101.2.3", "127.0.0.1"] {
            assert!(is_near(near.parse().unwrap()), "{near}");
        }
        for far in ["8.8.8.8", "100.128.0.1", "172.32.0.1", "193.140.1.1"] {
            assert!(!is_near(far.parse().unwrap()), "{far}");
        }
        assert!(is_address("192.168.1.20:38530") && is_address("192.168.1.20"));
        assert!(!is_address("evil.example:38530") && !is_address("") && !is_address("localhost:1"));
    }

    #[test]
    fn a_qr_code_as_a_path() {
        let code = qr("http://192.168.1.20:38530/0123456789abcdef01234567/").unwrap();
        assert!((25..=37).contains(&code.size), "{}", code.size);
        assert!(code.path.starts_with("M0 0h7v1h-7z"), "{}", &code.path[..40]);
    }

    #[test]
    fn names_of_visitors_and_files() {
        assert_eq!(kind_of("Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X)"), "iPhone");
        assert_eq!(kind_of("Mozilla/5.0 (Linux; Android 16; SM-S911B)"), "Android");
        assert_eq!(kind_of("curl/8"), "Web");
        assert_eq!(ascii("ödev \"son\".pdf"), "_dev _son_.pdf");
        assert_eq!(six_digits().len(), 6);
    }
}
