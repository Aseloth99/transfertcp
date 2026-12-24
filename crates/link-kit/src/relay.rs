//! The way around networks that let no UDP out: both sides hold a WebSocket to the same room of a server, which passes
//! every message on. To QUIC it looks like a UDP address on this computer: packets sent there come out on the other side.

use crate::keys::{Side, random};
use base64::Engine as _;
use rustls::crypto::CryptoProvider;
use rustls::pki_types::ServerName;
use rustls::{ClientConfig, ClientConnection, RootCertStore};
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, SocketAddr};
use std::pin::Pin;
use std::sync::Arc;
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
            // an answer TLS itself wants to give goes out when there is room; waiting here would take the writer's place
            _ = tls.write_tls(&mut Now(&me.tcp));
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

async fn dial(url: &str, crypto: Arc<CryptoProvider>) -> io::Result<BufReader<Line>> {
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
    let ask = format!("GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: link-kit\r\n\r\n");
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
    if first.split(' ').nth(1) != Some("101") || accept != Some(want) {
        return Err(bad(&format!("relay: {first}")));
    }
    Ok(line)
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

/// `quic`: the loopback address QUIC sends from. `base`: `wss://host/path`, the room is added to it.
pub async fn enter(base: &str, room: &str, side: Side, quic: SocketAddr, crypto: Arc<CryptoProvider>) -> io::Result<Relay> {
    let url = format!("{}/{room}?side={}", base.trim_end_matches('/'), side.word());
    let line = timeout(Duration::from_secs(12), dial(&url, crypto)).await??;
    let (mut from, to) = tokio::io::split(line);
    let to = Arc::new(Mutex::new(to));
    let here = Arc::new(UdpSocket::bind((Ipv4Addr::LOCALHOST, 0)).await?);
    // from now on it hears nobody else on this computer
    here.connect(quic).await?;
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

    /// Its address: `ws://127.0.0.1:port/relay`.
    pub async fn serve() -> String {
        let l = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).await.unwrap();
        let url = format!("ws://{}/relay", l.local_addr().unwrap());
        let rooms: Arc<Mutex<HashMap<String, Room>>> = Arc::default();
        tokio::spawn(async move {
            while let Ok((tcp, _)) = l.accept().await {
                tokio::spawn(guest(tcp, rooms.clone()));
            }
        });
        url
    }

    async fn guest(tcp: TcpStream, rooms: Arc<Mutex<HashMap<String, Room>>>) -> io::Result<()> {
        let mut tcp = BufReader::new(tcp);
        let mut head = Vec::new();
        while !head.ends_with(b"\r\n\r\n") {
            tcp.read_until(b'\n', &mut head).await?;
        }
        let head = String::from_utf8(head).unwrap();
        let key = head.lines().find_map(|l| l.strip_prefix("Sec-WebSocket-Key: ")).unwrap();
        let digest = ring::digest::digest(&ring::digest::SHA1_FOR_LEGACY_USE_ONLY, format!("{key}258EAFA5-E914-47DA-95CA-C5AB0DC85B11").as_bytes());
        let accept = base64::engine::general_purpose::STANDARD.encode(digest);
        tcp.write_all(format!("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nSec-WebSocket-Accept: {accept}\r\n\r\n").as_bytes()).await?;
        let path = head.split(' ').nth(1).unwrap().to_string();
        let (room, side) = path.rsplit('/').next().unwrap().split_once("?side=").unwrap();
        let (tx, mut rx) = mpsc::channel::<(u8, Vec<u8>)>(256);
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
    fn packets_pass_through_the_room_and_only_to_the_other_side() {
        tokio::runtime::Runtime::new().unwrap().block_on(async {
            let url = testing::serve().await;
            let (qa, qb) = (UdpSocket::bind("127.0.0.1:0").await.unwrap(), UdpSocket::bind("127.0.0.1:0").await.unwrap());
            let mut a = enter(&url, "room", Side::A, qa.local_addr().unwrap(), crate::testing::papers().crypto).await.unwrap();
            assert!(!*a.other.borrow());
            let mut b = enter(&url, "room", Side::B, qb.local_addr().unwrap(), crate::testing::papers().crypto).await.unwrap();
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
