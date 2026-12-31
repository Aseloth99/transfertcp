//! The way around networks that let no UDP out: both sides hold a WebSocket to the same room of a server, which passes
//! every message on. To QUIC it looks like a UDP address on this computer: packets sent there come out on the other side.

use crate::keys::{Side, random};
use base64::Engine as _;
use rustls::crypto::CryptoProvider;
use rustls::pki_types::ServerName;
use rustls::{ClientConfig, ClientConnection, RootCertStore};
use std::collections::HashSet;
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, SocketAddr};
use std::pin::Pin;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::task::{Context, Poll, ready};
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, BufReader, ReadBuf, WriteHalf};
use tokio::net::{TcpStream, UdpSocket};
use tokio::sync::{Mutex, watch};
use tokio::task::JoinSet;
use tokio::time::{sleep, timeout};

const PING: Duration = Duration::from_secs(25);
/// Nothing for this long, not even an answer to a ping: the line is dead.
const SILENT: Duration = Duration::from_secs(60);
const MOST: usize = 64 * 1024;

fn bad(what: &str) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, what.to_string())
}

/// The server in between, and the word that opens it: it serves its owner's devices only. The word may change while we run.
#[derive(Default)]
pub struct Server {
    /// `wss://host/path`
    url: String,
    /// What we call ourselves there.
    agent: &'static str,
    word: std::sync::Mutex<String>,
    /// When the server said that it does not know the word.
    wrong: std::sync::Mutex<Option<std::time::Instant>>,
    /// Every word it did not know while we ran: such a one is not taken from another computer.
    refused: std::sync::Mutex<HashSet<String>>,
    /// The user took the word away: none comes back by itself.
    shut: AtomicBool,
}

/// A word the server does not know is not shown to it again for this long: it shuts out whoever tries many.
const WRONG_FOR: Duration = Duration::from_secs(1800);

/// Can it stand in a header line, and is it long enough to be a secret?
pub fn is_word(word: &str) -> bool {
    (12..=200).contains(&word.len()) && word.bytes().all(|b| b.is_ascii_alphanumeric() || b"_-.~+/=".contains(&b))
}

impl Server {
    pub fn new(url: &str, agent: &'static str) -> Self {
        Self { url: url.into(), agent, word: Default::default(), wrong: Default::default(), refused: Default::default(), shut: Default::default() }
    }

    /// Anything that is no word closes the way over the server.
    pub fn set_word(&self, word: &str) {
        *self.word.lock().unwrap_or_else(std::sync::PoisonError::into_inner) = if is_word(word) { word.into() } else { String::new() };
        self.set_wrong(None);
    }

    fn set_wrong(&self, at: Option<std::time::Instant>) {
        *self.wrong.lock().unwrap_or_else(std::sync::PoisonError::into_inner) = at;
    }

    /// Whether a word may come from another computer of the user's.
    pub fn set_shut(&self, shut: bool) {
        self.shut.store(shut, Ordering::SeqCst);
    }

    /// What it said to `word`. The answer may be late, and another word here by now.
    pub(crate) fn answered(&self, word: &str, known: bool) {
        let mut refused = self.refused.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
        if known { refused.remove(word) } else { refused.insert(word.into()) };
        drop(refused);
        if self.word() == word {
            self.set_wrong((!known).then(std::time::Instant::now));
        }
    }

    /// The server did not know this one.
    pub fn has_refused(&self, word: &str) -> bool {
        self.refused.lock().unwrap_or_else(std::sync::PoisonError::into_inner).contains(word)
    }

    /// The word, to be handed on. One the server has refused is of no use to anybody.
    pub fn good_word(&self) -> Option<String> {
        let word = self.word();
        (!self.url.is_empty() && !word.is_empty() && !self.has_refused(&word)).then_some(word)
    }

    /// We have none, or the server refused ours; and the user has not taken it away here.
    pub fn wants(&self) -> bool {
        !self.url.is_empty() && !self.shut.load(Ordering::SeqCst) && self.good_word().is_none()
    }

    fn known_wrong(&self) -> bool {
        self.wrong.lock().unwrap_or_else(std::sync::PoisonError::into_inner).is_some_and(|at| at.elapsed() < WRONG_FOR)
    }

    fn word(&self) -> String {
        self.word.lock().unwrap_or_else(std::sync::PoisonError::into_inner).clone()
    }

    /// There is a server, and we have its word.
    pub fn ready(&self) -> bool {
        !self.url.is_empty() && !self.word().is_empty()
    }
}

/// The server said no; its HTTP answer.
#[derive(Debug)]
pub struct Refused(pub u16);

impl std::fmt::Display for Refused {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "the server answered {}", self.0)
    }
}

impl std::error::Error for Refused {}

impl Refused {
    /// Is this error one of them?
    pub fn of(e: &io::Error) -> Option<u16> {
        e.get_ref()?.downcast_ref::<Refused>().map(|r| r.0)
    }
}

// ------------------------------------------------------------------------------------------------------- TLS

/// A TCP connection, with TLS or (tests, this computer only) without.
struct Line {
    tcp: TcpStream,
    tls: Option<ClientConnection>,
}

/// rustls reads and writes through this without ever waiting.
struct Now<'a>(&'a TcpStream);

impl Read for Now<'_> {
    fn read(&mut self, to: &mut [u8]) -> io::Result<usize> {
        self.0.try_read(to)
    }
}

impl Write for Now<'_> {
    fn write(&mut self, from: &[u8]) -> io::Result<usize> {
        self.0.try_write(from)
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

impl Line {
    fn drain(&mut self, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        let Some(tls) = &mut self.tls else { return Poll::Ready(Ok(())) };
        while tls.wants_write() {
            ready!(self.tcp.poll_write_ready(cx))?;
            match tls.write_tls(&mut Now(&self.tcp)) {
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => {}
                r => _ = r?,
            }
        }
        Poll::Ready(Ok(()))
    }
}

impl AsyncRead for Line {
    fn poll_read(mut self: Pin<&mut Self>, cx: &mut Context<'_>, to: &mut ReadBuf<'_>) -> Poll<io::Result<()>> {
        let me = &mut *self;
        let Some(tls) = &mut me.tls else { return Pin::new(&mut me.tcp).poll_read(cx, to) };
        loop {
            match tls.reader().read(to.initialize_unfilled()) {
                Ok(n) => {
                    to.advance(n);
                    return Poll::Ready(Ok(()));
                }
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => {}
                Err(e) => return Poll::Ready(Err(e)),
            }
            ready!(me.tcp.poll_read_ready(cx))?;
            match tls.read_tls(&mut Now(&me.tcp)) {
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => continue,
                r => _ = r?,
            }
            tls.process_new_packets().map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
            // What TLS itself wants to say, and what waited for the handshake, goes out now, all of it: one call may take only
            // the first of several records, and the other side would wait for the rest. If there is no room, the next writer
            // takes it along (waiting for room here would take the writer's place).
            while tls.wants_write() {
                match tls.write_tls(&mut Now(&me.tcp)) {
                    Err(e) if e.kind() == io::ErrorKind::WouldBlock => break,
                    r => _ = r?,
                }
            }
        }
    }
}

impl AsyncWrite for Line {
    fn poll_write(mut self: Pin<&mut Self>, cx: &mut Context<'_>, from: &[u8]) -> Poll<io::Result<usize>> {
        let me = &mut *self;
        if me.tls.is_none() {
            return Pin::new(&mut me.tcp).poll_write(cx, from);
        }
        // what was there before goes first, so nothing piles up
        ready!(me.drain(cx))?;
        let n = me.tls.as_mut().map_or(Ok(0), |t| t.writer().write(from))?;
        if let Poll::Ready(Err(e)) = me.drain(cx) {
            return Poll::Ready(Err(e));
        }
        Poll::Ready(Ok(n))
    }

    fn poll_flush(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        ready!(self.drain(cx))?;
        Pin::new(&mut self.tcp).poll_flush(cx)
    }

    fn poll_shutdown(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<io::Result<()>> {
        if let Some(t) = &mut self.tls {
            t.send_close_notify();
        }
        ready!(self.drain(cx))?;
        Pin::new(&mut self.tcp).poll_shutdown(cx)
    }
}

// ------------------------------------------------------------------------------------------------- WebSocket

/// `wss://host/path` or, for tests, `ws://127.0.0.1:port/path`.
fn parts(url: &str) -> io::Result<(bool, String, u16, String)> {
    let (secure, rest) = match (url.strip_prefix("wss://"), url.strip_prefix("ws://")) {
        (Some(r), _) => (true, r),
        (_, Some(r)) => (false, r),
        _ => return Err(bad("relay address")),
    };
    let (host, path) = rest.split_once('/').unwrap_or((rest, ""));
    let (name, port) = match host.rsplit_once(':') {
        Some((n, p)) => (n, p.parse().map_err(|_| bad("relay port"))?),
        None => (host, if secure { 443 } else { 80 }),
    };
    if name.is_empty() || (!secure && name != "127.0.0.1") {
        return Err(bad("relay address"));
    }
    Ok((secure, name.into(), port, format!("/{path}")))
}

async fn dial(url: &str, server: &Server, word: &str, crypto: Arc<CryptoProvider>) -> io::Result<BufReader<Line>> {
    let (secure, host, port, path) = parts(url)?;
    let tcp = TcpStream::connect((host.as_str(), port)).await?;
    tcp.set_nodelay(true)?;
    let tls = if secure {
        let roots = RootCertStore { roots: webpki_roots::TLS_SERVER_ROOTS.to_vec() };
        let mut config = ClientConfig::builder_with_provider(crypto)
            .with_safe_default_protocol_versions().map_err(io::Error::other)?.with_root_certificates(roots).with_no_client_auth();
        config.alpn_protocols = vec![b"http/1.1".to_vec()];
        Some(ClientConnection::new(Arc::new(config), ServerName::try_from(host.clone()).map_err(io::Error::other)?).map_err(io::Error::other)?)
    } else {
        None
    };
    let mut line = BufReader::with_capacity(2 * MOST, Line { tcp, tls });
    let key = base64::engine::general_purpose::STANDARD.encode(random::<16>());
    let ask = format!("GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: {}\r\nAuthorization: Bearer {word}\r\n\r\n", server.agent);
    line.write_all(ask.as_bytes()).await?;
    line.flush().await?;
    let mut head = Vec::new();
    while !head.ends_with(b"\r\n\r\n") {
        let before = head.len();
        if line.read_until(b'\n', &mut head).await? == 0 || head.len() > 16 * 1024 || head.len() == before {
            return Err(bad("relay answer"));
        }
    }
    let first = head.split(|b| *b == b'\r').next().map(|l| String::from_utf8_lossy(l).into_owned()).unwrap_or_default();
    let digest = ring::digest::digest(&ring::digest::SHA1_FOR_LEGACY_USE_ONLY, format!("{key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11").as_bytes());
    let want = base64::engine::general_purpose::STANDARD.encode(digest);
    let accept = String::from_utf8_lossy(&head).lines().filter_map(|l| l.split_once(':')).find(|(k, _)| k.eq_ignore_ascii_case("sec-websocket-accept")).map(|(_, v)| v.trim().to_string());
    match first.split(' ').nth(1).and_then(|s| s.parse().ok()) {
        Some(101) if accept == Some(want) => Ok(line),
        Some(status @ 400..=599) => Err(io::Error::new(io::ErrorKind::PermissionDenied, Refused(status))),
        _ => Err(bad("relay answer")),
    }
}

const TEXT: u8 = 1;
const BINARY: u8 = 2;
const CLOSE: u8 = 8;
const PINGED: u8 = 9;
const PONG: u8 = 10;

/// One whole message as a client sends it (masked, as the protocol wants).
fn frame(kind: u8, body: &[u8], to: &mut Vec<u8>) {
    to.push(0x80 | kind);
    match body.len() {
        n @ 0..=125 => to.push(0x80 | n as u8),
        n @ 126..=0xFFFF => {
            to.push(0x80 | 126);
            to.extend((n as u16).to_be_bytes());
        }
        n => {
            to.push(0x80 | 127);
            to.extend((n as u64).to_be_bytes());
        }
    }
    let mask = random::<4>();
    to.extend(mask);
    to.extend(body.iter().zip(mask.iter().cycle()).map(|(b, m)| b ^ m));
}

/// The next message; one in several pieces is put together.
async fn message(from: &mut (impl AsyncRead + Unpin), body: &mut Vec<u8>) -> io::Result<u8> {
    body.clear();
    let mut kind = 0;
    loop {
        let mut head = [0u8; 2];
        from.read_exact(&mut head).await?;
        let len = match head[1] {
            126 => from.read_u16().await? as usize,
            127 => usize::try_from(from.read_u64().await?).unwrap_or(usize::MAX),
            n @ 0..=125 => n as usize,
            _ => return Err(bad("a server does not mask")),
        };
        let code = head[0] & 15;
        if head[0] & 0x70 != 0 || body.len().saturating_add(len) > MOST {
            return Err(bad("relay message"));
        }
        if code >= CLOSE {
            // may come between the pieces of another one
            let mut own = vec![0; len];
            from.read_exact(&mut own).await?;
            if kind == 0 {
                *body = own;
                return Ok(code);
            }
            if code == CLOSE {
                return Err(io::ErrorKind::ConnectionAborted.into());
            }
            continue;
        }
        if (code == 0) == (kind == 0) {
            return Err(bad("relay message"));
        }
        kind = if code == 0 { kind } else { code };
        let start = body.len();
        body.resize(start + len, 0);
        from.read_exact(&mut body[start..]).await?;
        if head[0] & 0x80 != 0 {
            return Ok(kind);
        }
    }
}

// ----------------------------------------------------------------------------------------------------- relay

/// Our place in the room; leaving it closes everything.
pub struct Relay {
    /// What QUIC is told as the other side's address.
    pub address: SocketAddr,
    /// The other side is in the room.
    pub other: watch::Receiver<bool>,
    _work: JoinSet<()>,
}

async fn send(to: &Mutex<WriteHalf<BufReader<Line>>>, kind: u8, body: &[u8]) -> io::Result<()> {
    let mut b = Vec::with_capacity(body.len() + 14);
    frame(kind, body, &mut b);
    let mut to = to.lock().await;
    to.write_all(&b).await?;
    to.flush().await
}

/// `quic`: the loopback address QUIC sends from. The room is added to the server's address.
pub async fn enter(server: &Server, room: &str, side: Side, quic: SocketAddr, crypto: Arc<CryptoProvider>) -> io::Result<Relay> {
    let url = format!("{}/{room}?side={}", server.url.trim_end_matches('/'), side.word());
    if server.known_wrong() {
        return Err(io::Error::new(io::ErrorKind::PermissionDenied, Refused(401)));
    }
    let word = server.word();
    let line = timeout(Duration::from_secs(12), dial(&url, server, &word, crypto)).await?.inspect_err(|e| {
        if Refused::of(e) == Some(401) {
            server.answered(&word, false);
        }
    })?;
    server.answered(&word, true);
    let (mut from, to) = tokio::io::split(line);
    let to = Arc::new(Mutex::new(to));
    let here = Arc::new(UdpSocket::bind((Ipv4Addr::LOCALHOST, 0)).await?);
    // from now on it hears nobody else on this computer
    here.connect(quic).await?;
    crate::tunnel::roomy(&*here);
    let address = here.local_addr()?;
    let (there, other) = watch::channel(false);
    let mut work = JoinSet::new();

    let (out, socket) = (to.clone(), here.clone());
    work.spawn(async move {
        let mut b = vec![0u8; MOST];
        loop {
            match socket.recv(&mut b).await {
                Ok(n) => {
                    if send(&out, BINARY, &b[..n]).await.is_err() {
                        return;
                    }
                }
                // Windows reports the other end's closed port here; it may open again
                Err(_) => sleep(Duration::from_millis(20)).await,
            }
        }
    });
    let out = to.clone();
    work.spawn(async move {
        loop {
            sleep(PING).await;
            if send(&out, PINGED, b"").await.is_err() {
                return;
            }
        }
    });
    work.spawn(async move {
        let mut b = Vec::new();
        while let Ok(Ok(kind)) = timeout(SILENT, message(&mut from, &mut b)).await {
            match kind {
                BINARY => _ = here.send(&b).await,
                TEXT if b == b"peer:1" => _ = there.send(true),
                TEXT if b == b"peer:0" => _ = there.send(false),
                PINGED => _ = send(&to, PONG, &b).await,
                CLOSE => break,
                _ => {}
            }
        }
        _ = there.send(false);
    });
    Ok(Relay { address, other, _work: work })
}

/// A relay for tests, as small as it can be: the same rules as the real one.
#[cfg(feature = "testing")]
pub mod testing {
    use super::*;
    use std::collections::HashMap;
    use tokio::net::TcpListener;
    use tokio::sync::mpsc;

    type Room = HashMap<String, mpsc::Sender<(u8, Vec<u8>)>>;

    /// What opens it.
    pub const WORD: &str = "akt_only-for-tests";

    /// One who has the word.
    pub fn guest_of(url: &str) -> Server {
        let s = Server::new(url, "test");
        s.set_word(WORD);
        s
    }

    /// Its address: `ws://127.0.0.1:port/relay`.
    pub async fn serve() -> String {
        serve_at(f64::INFINITY, Duration::ZERO).await
    }

    /// The same, but it lets only so many bytes a second through, all rooms together, as the site's does, and what it has it
    /// passes on only every `nap` in one go, as a busy computer does. What finds no place in the queue is lost.
    pub async fn serve_at(bytes_a_second: f64, nap: Duration) -> String {
        let pace = Arc::new(std::sync::Mutex::new(std::time::Instant::now()));
        let l = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await.unwrap();
        let url = format!("ws://{}/relay", l.local_addr().unwrap());
        let rooms: Arc<Mutex<HashMap<String, Room>>> = Arc::default();
        tokio::spawn(async move {
            while let Ok((tcp, _)) = l.accept().await {
                tokio::spawn(guest(tcp, rooms.clone(), pace.clone(), bytes_a_second, nap));
            }
        });
        url
    }

    async fn guest(tcp: TcpStream, rooms: Arc<Mutex<HashMap<String, Room>>>, pace: Arc<std::sync::Mutex<std::time::Instant>>, bytes_a_second: f64, nap: Duration) -> io::Result<()> {
        let mut tcp = BufReader::new(tcp);
        let mut head = Vec::new();
        while !head.ends_with(b"\r\n\r\n") {
            tcp.read_until(b'\n', &mut head).await?;
        }
        let head = String::from_utf8(head).unwrap();
        if !head.lines().any(|l| l.strip_prefix("Authorization: Bearer ") == Some(WORD)) {
            return tcp.write_all(b"HTTP/1.1 401 Unauthorized\r\nContent-Length: 0\r\n\r\n").await;
        }
        let key = head.lines().find_map(|l| l.strip_prefix("Sec-WebSocket-Key: ")).unwrap();
        let digest = ring::digest::digest(&ring::digest::SHA1_FOR_LEGACY_USE_ONLY, format!("{key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11").as_bytes());
        let accept = base64::engine::general_purpose::STANDARD.encode(digest);
        tcp.write_all(format!("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nSec-WebSocket-Accept: {accept}\r\n\r\n").as_bytes()).await?;
        let path = head.split(' ').nth(1).unwrap().to_string();
        let (room, side) = path.rsplit('/').next().unwrap().split_once("?side=").unwrap();
        let (tx, mut rx) = mpsc::channel::<(u8, Vec<u8>)>(1024);
        let there = {
            let mut r = rooms.lock().await;
            let room = r.entry(room.into()).or_default();
            room.insert(side.into(), tx.clone());
            let other = room.iter().find(|(s, _)| *s != side).map(|(_, t)| t.clone());
            if let Some(o) = &other {
                _ = o.try_send((TEXT, b"peer:1".to_vec()));
            }
            other.is_some()
        };
        if there {
            _ = tx.try_send((TEXT, b"peer:1".to_vec()));
        }
        let (mut from, mut to) = tokio::io::split(tcp);
        tokio::spawn(async move {
            while let Some((kind, body)) = rx.recv().await {
                let pause = {
                    let (mut free, now) = (pace.lock().unwrap(), std::time::Instant::now());
                    let start = (*free).max(now.checked_sub(Duration::from_millis(100)).unwrap_or(now));
                    *free = start + Duration::from_secs_f64(body.len() as f64 / bytes_a_second);
                    start.saturating_duration_since(now)
                };
                if pause >= Duration::from_millis(15) {
                    sleep(pause).await;
                }
                if !nap.is_zero() && rx.is_empty() {
                    sleep(nap).await;
                }
                let mut b = vec![0x80 | kind];
                if body.len() < 126 { b.push(body.len() as u8) } else { b.push(126); b.extend((body.len() as u16).to_be_bytes()) }
                b.extend(body);
                if to.write_all(&b).await.is_err() {
                    return;
                }
            }
        });
        loop {
            let mut h = [0u8; 2];
            if from.read_exact(&mut h).await.is_err() {
                break;
            }
            let len = match h[1] & 127 { 126 => from.read_u16().await? as usize, n => n as usize };
            let mut mask = [0u8; 4];
            from.read_exact(&mut mask).await?;
            let mut body = vec![0; len];
            from.read_exact(&mut body).await?;
            body.iter_mut().zip(mask.iter().cycle()).for_each(|(b, m)| *b ^= m);
            match h[0] & 15 {
                BINARY => {
                    let o = rooms.lock().await.get(room).and_then(|r| r.iter().find(|(s, _)| *s != side).map(|(_, t)| t.clone()));
                    if let Some(o) = o {
                        _ = o.try_send((BINARY, body));
                    }
                }
                PINGED => _ = tx.try_send((PONG, body)),
                _ => {}
            }
        }
        let mut r = rooms.lock().await;
        if let Some(room) = r.get_mut(room) && room.get(side).is_some_and(|t| t.same_channel(&tx)) {
            room.remove(side);
            for o in room.values() {
                _ = o.try_send((TEXT, b"peer:0".to_vec()));
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn addresses() {
        assert_eq!(parts("wss://relay.example/api/relay/v1/abc?side=a").unwrap(), (true, "relay.example".into(), 443, "/api/relay/v1/abc?side=a".into()));
        assert_eq!(parts("ws://127.0.0.1:81/x").unwrap(), (false, "127.0.0.1".into(), 81, "/x".into()));
        for wrong in ["ws://relay.example/x", "http://relay.example", "wss://", "wss://a:b/"] {
            assert!(parts(wrong).is_err(), "{wrong}");
        }
    }

    #[test]
    fn words() {
        assert!(is_word("akt_0123456789abcdefABCDEF-_"));
        for wrong in ["", "short", "with space 123456", "akt_line\r\nHost: other", "akt_ünlü_1234567", &"a".repeat(201)] {
            assert!(!is_word(wrong), "{wrong}");
        }
        let s = Server::new("wss://relay.example/x", "test");
        assert!(!s.ready());
        s.set_word("akt_0123456789");
        assert!(s.ready());
        s.set_word("akt_line\r\nHost: other");
        assert!(!s.ready(), "what is no word closes the way");
        assert!(s.wants());
        s.set_shut(true);
        assert!(!s.wants(), "the user took it away");
        assert!(!Server::default().ready() && !Server::default().wants());
    }

    /// A server that says everything in one breath and nothing more until it is asked: what was written before the handshake
    /// was over must reach it all the same.
    #[test]
    fn the_first_words_do_not_wait_for_the_server() {
        let papers = crate::testing::papers();
        let mut config = rustls::ServerConfig::builder_with_provider(papers.crypto.clone()).with_safe_default_protocol_versions().unwrap().with_no_client_auth()
            .with_single_cert(vec![papers.cert.clone()], papers.key.clone_key()).unwrap();
        config.send_tls13_tickets = 0;
        let door = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let at = door.local_addr().unwrap();
        let server = std::thread::spawn(move || {
            let mut tcp = door.accept().unwrap().0;
            tcp.set_read_timeout(Some(Duration::from_secs(5))).unwrap();
            let mut tls = rustls::ServerConnection::new(Arc::new(config)).unwrap();
            let mut got = [0u8; 5];
            let mut n = 0;
            while n < got.len() {
                if tls.read_tls(&mut tcp).unwrap() == 0 {
                    break;
                }
                tls.process_new_packets().unwrap();
                let mut all = Vec::new();
                while tls.wants_write() {
                    tls.write_tls(&mut all).unwrap();
                }
                tcp.write_all(&all).unwrap();
                n += tls.reader().read(&mut got[n..]).unwrap_or(0);
            }
            tls.writer().write_all(&got).unwrap();
            while tls.wants_write() {
                tls.write_tls(&mut tcp).unwrap();
            }
        });
        tokio::runtime::Runtime::new().unwrap().block_on(async {
            let mut roots = RootCertStore::empty();
            roots.add(papers.cert.clone()).unwrap();
            let config = ClientConfig::builder_with_provider(papers.crypto).with_safe_default_protocol_versions().unwrap().with_root_certificates(roots).with_no_client_auth();
            let tls = ClientConnection::new(Arc::new(config), ServerName::try_from("link-kit.test").unwrap()).unwrap();
            let mut line = Line { tcp: TcpStream::connect(at).await.unwrap(), tls: Some(tls) };
            line.write_all(b"hello").await.unwrap();
            line.flush().await.unwrap();
            let mut back = [0u8; 5];
            timeout(Duration::from_secs(4), line.read_exact(&mut back)).await.expect("the server heard us").unwrap();
            assert_eq!(&back, b"hello");
        });
        server.join().unwrap();
    }

    #[test]
    fn a_wrong_word_is_told_apart_from_a_broken_line() {
        tokio::runtime::Runtime::new().unwrap().block_on(async {
            let url = testing::serve().await;
            let quic = UdpSocket::bind("127.0.0.1:0").await.unwrap().local_addr().unwrap();
            let server = Server::new(&url, "test");
            server.set_word("akt_another-one");
            let e = enter(&server, "room", Side::A, quic, crate::testing::papers().crypto).await.err().unwrap();
            assert_eq!(Refused::of(&e), Some(401));
            // it is not shown there again, until there is another one
            assert!(server.known_wrong());
            let nowhere = Server { url: "ws://127.0.0.1:9/relay".into(), ..server };
            assert_eq!(Refused::of(&enter(&nowhere, "room", Side::A, quic, crate::testing::papers().crypto).await.err().unwrap()), Some(401));
            // nobody else gets it either, and a better one is welcome
            assert!(nowhere.good_word().is_none() && nowhere.wants() && nowhere.has_refused("akt_another-one"));
            nowhere.set_word(testing::WORD);
            assert!(!nowhere.known_wrong() && !nowhere.wants());
            // a late answer to the old one says nothing about the new one
            nowhere.answered("akt_another-one", false);
            assert!(!nowhere.known_wrong() && nowhere.good_word().is_some());
            assert_eq!(nowhere.good_word().as_deref(), Some(testing::WORD));
            let nobody = testing::guest_of("ws://127.0.0.1:9/relay");
            let e = enter(&nobody, "room", Side::A, quic, crate::testing::papers().crypto).await.err().unwrap();
            assert_eq!(Refused::of(&e), None);
        });
    }

    /// Through real TLS to a real server, with a word it does not know: `RELAY_URL=wss://… cargo test -- --ignored refuses`.
    #[test]
    #[ignore = "asks a server on the internet"]
    fn a_real_server_refuses() {
        let url = std::env::var("RELAY_URL").expect("RELAY_URL");
        tokio::runtime::Runtime::new().unwrap().block_on(async {
            let server = Server::new(&url, "TransferTCP");
            server.set_word("akt_only-a-trial-no-key");
            let quic = UdpSocket::bind("127.0.0.1:0").await.unwrap().local_addr().unwrap();
            let e = enter(&server, "abcdefghijklmnop234567", Side::A, quic, crate::testing::papers().crypto).await.err().unwrap();
            assert_eq!(Refused::of(&e), Some(401), "{e}");
        });
    }

    #[test]
    fn packets_pass_through_the_room_and_only_to_the_other_side() {
        tokio::runtime::Runtime::new().unwrap().block_on(async {
            let server = testing::guest_of(&testing::serve().await);
            let (qa, qb) = (UdpSocket::bind("127.0.0.1:0").await.unwrap(), UdpSocket::bind("127.0.0.1:0").await.unwrap());
            let mut a = enter(&server, "room", Side::A, qa.local_addr().unwrap(), crate::testing::papers().crypto).await.unwrap();
            assert!(!*a.other.borrow());
            let mut b = enter(&server, "room", Side::B, qb.local_addr().unwrap(), crate::testing::papers().crypto).await.unwrap();
            timeout(Duration::from_secs(3), a.other.wait_for(|o| *o)).await.unwrap().unwrap();
            timeout(Duration::from_secs(3), b.other.wait_for(|o| *o)).await.unwrap().unwrap();
            let mut buf = [0u8; 2000];
            for n in [1usize, 125, 126, 1452] {
                qa.send_to(&vec![n as u8; n], a.address).await.unwrap();
                let (len, from) = timeout(Duration::from_secs(3), qb.recv_from(&mut buf)).await.unwrap().unwrap();
                assert_eq!((len, buf[0], from), (n, n as u8, b.address));
            }
            qb.send_to(b"back", b.address).await.unwrap();
            assert_eq!(timeout(Duration::from_secs(3), qa.recv_from(&mut buf)).await.unwrap().unwrap().0, 4);
            drop(b);
            timeout(Duration::from_secs(3), a.other.wait_for(|o| !*o)).await.unwrap().unwrap();
        });
    }
}
