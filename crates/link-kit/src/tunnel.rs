//! QUIC between the two sides, over whatever way there is. The certificates mean nothing here: right after the handshake
//! each side proves that it knows the pair's secret, for this one connection. Then every stream carries one plain TCP
//! connection from the door of one side to the program's port on the other.

use crate::keys::{Keys, Side};
use crate::relay::Relay;
use quinn::crypto::rustls::{QuicClientConfig, QuicServerConfig};
use quinn::{ClientConfig, Connection, Endpoint, EndpointConfig, RecvStream, SendStream, ServerConfig, TransportConfig, VarInt};
use rustls::client::danger::{HandshakeSignatureValid, ServerCertVerified, ServerCertVerifier};
use rustls::server::danger::{ClientCertVerified, ClientCertVerifier};
use rustls::crypto::{CryptoProvider, verify_tls13_signature};
use rustls::pki_types::{CertificateDer, PrivateKeyDer, ServerName, UnixTime};
use rustls::version::TLS13;
use rustls::{DigitallySignedStruct, DistinguishedName, SignatureScheme};
use std::io;
use std::net::{Ipv4Addr, SocketAddr};
use std::sync::Arc;
use std::time::Duration;
use tokio::net::{TcpSocket, TcpStream};
use tokio::sync::mpsc;
use tokio::task::JoinSet;
use tokio::time::timeout;

const ALPN: &[u8] = b"link-kit/1";
const PROOF: Duration = Duration::from_secs(8);
/// So many may knock at the same time while we wait for the right one.
const KNOCKS: usize = 16;
/// One piece on its way through; bigger ones only cost memory.
const PIECE: usize = 64 * 1024;
/// What a stream starts with.
const DOOR: u8 = b'T';
const ASKED: u8 = b'?';
/// The two programs' own words (`ways`). Versions before 2.5 of the program close such a stream without an answer.
const TALK: u8 = b'W';
const TALK_MOST: usize = 8 * 1024;
/// The last of what we sent, over a slow server.
const ARRIVES: Duration = Duration::from_secs(120);
/// So long an answer may take.
const ASK: Duration = Duration::from_secs(2);

/// The other side is closing down on purpose (nobody has to look for it).
pub const BYE: u32 = 1;
/// Closed because the other side already looks for a new way.
pub const ANEW: u32 = 3;
/// Closed because there is a better way, and nothing travels on this one any more.
pub const MOVED: u32 = 4;
const STRANGER: u32 = 2;

fn other(e: impl std::fmt::Display) -> io::Error {
    io::Error::other(e.to_string())
}

/// The first of the two that is ready. (tokio's `select!` needs a package we do not have.)
pub(crate) async fn first<A, B>(a: impl Future<Output = A>, b: impl Future<Output = B>) -> Result<A, B> {
    let (mut a, mut b) = (std::pin::pin!(a), std::pin::pin!(b));
    std::future::poll_fn(move |cx| {
        if let std::task::Poll::Ready(v) = a.as_mut().poll(cx) {
            return std::task::Poll::Ready(Ok(v));
        }
        b.as_mut().poll(cx).map(Err)
    }).await
}

/// This program's certificate and the crypto library the program has chosen. Both sides show theirs and prove that they
/// hold its key (`Tunnel::other_cert`).
pub struct Papers {
    pub crypto: Arc<CryptoProvider>,
    pub cert: CertificateDer<'static>,
    pub key: PrivateKeyDer<'static>,
}

impl Clone for Papers {
    fn clone(&self) -> Self {
        Self { crypto: self.crypto.clone(), cert: self.cert.clone(), key: self.key.clone_key() }
    }
}

/// Takes every certificate, but checks that the other side holds its key. Who it is, the proof tells.
#[derive(Debug)]
struct Anyone(Arc<CryptoProvider>);

impl ServerCertVerifier for Anyone {
    fn verify_server_cert(&self, _: &CertificateDer<'_>, _: &[CertificateDer<'_>], _: &ServerName<'_>, _: &[u8], _: UnixTime) -> Result<ServerCertVerified, rustls::Error> {
        Ok(ServerCertVerified::assertion())
    }

    fn verify_tls12_signature(&self, _: &[u8], _: &CertificateDer<'_>, _: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, rustls::Error> {
        Err(rustls::Error::General("only TLS 1.3".into()))
    }

    fn verify_tls13_signature(&self, m: &[u8], cert: &CertificateDer<'_>, dss: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, rustls::Error> {
        verify_tls13_signature(m, cert, dss, &self.0.signature_verification_algorithms)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        self.0.signature_verification_algorithms.supported_schemes()
    }
}

impl ClientCertVerifier for Anyone {
    fn root_hint_subjects(&self) -> &[DistinguishedName] {
        &[]
    }

    fn verify_client_cert(&self, _: &CertificateDer<'_>, _: &[CertificateDer<'_>], _: UnixTime) -> Result<ClientCertVerified, rustls::Error> {
        Ok(ClientCertVerified::assertion())
    }

    fn verify_tls12_signature(&self, m: &[u8], cert: &CertificateDer<'_>, dss: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, rustls::Error> {
        ServerCertVerifier::verify_tls12_signature(self, m, cert, dss)
    }

    fn verify_tls13_signature(&self, m: &[u8], cert: &CertificateDer<'_>, dss: &DigitallySignedStruct) -> Result<HandshakeSignatureValid, rustls::Error> {
        ServerCertVerifier::verify_tls13_signature(self, m, cert, dss)
    }

    fn supported_verify_schemes(&self) -> Vec<SignatureScheme> {
        ServerCertVerifier::supported_verify_schemes(self)
    }
}

/// Packets come in bursts, over the relay above all: a TCP line that had to wait brings everything at once. Windows keeps
/// only 64 KB for a socket and drops the rest, which QUIC takes for a full line: it became ten times slower.
pub(crate) fn roomy<'a>(socket: impl Into<socket2::SockRef<'a>>) {
    if let Err(e) = socket.into().set_recv_buffer_size(4 << 20) {
        log::warn!("link: small buffer: {e}");
    }
}

fn transport() -> Arc<TransportConfig> {
    let mut t = TransportConfig::default();
    t.max_concurrent_bidi_streams(VarInt::from_u32(128))
        .max_concurrent_uni_streams(VarInt::from_u32(0))
        .datagram_receive_buffer_size(None)
        .keep_alive_interval(Some(Duration::from_secs(8)))
        .max_idle_timeout(Some(VarInt::from_u32(30_000).into()))
        // enough for 500 Mbit/s over 120 ms
        .stream_receive_window(VarInt::from_u32(8 << 20))
        .receive_window(VarInt::from_u32(24 << 20))
        .send_window(16 << 20);
    Arc::new(t)
}

fn configs(papers: &Papers) -> io::Result<(ClientConfig, ServerConfig)> {
    let crypto = papers.crypto.clone();
    let mut c = rustls::ClientConfig::builder_with_provider(crypto.clone()).with_protocol_versions(&[&TLS13]).map_err(other)?
        .dangerous().with_custom_certificate_verifier(Arc::new(Anyone(crypto.clone())))
        .with_client_auth_cert(vec![papers.cert.clone()], papers.key.clone_key()).map_err(other)?;
    c.alpn_protocols = vec![ALPN.to_vec()];
    c.resumption = rustls::client::Resumption::disabled();
    let mut s = rustls::ServerConfig::builder_with_provider(crypto.clone()).with_protocol_versions(&[&TLS13]).map_err(other)?
        .with_client_cert_verifier(Arc::new(Anyone(crypto))).with_single_cert(vec![papers.cert.clone()], papers.key.clone_key()).map_err(other)?;
    s.alpn_protocols = vec![ALPN.to_vec()];
    let mut client = ClientConfig::new(Arc::new(QuicClientConfig::try_from(c).map_err(other)?));
    client.transport_config(transport());
    let mut server = ServerConfig::with_crypto(Arc::new(QuicServerConfig::try_from(s).map_err(other)?));
    server.transport_config(transport());
    Ok((client, server))
}

/// A way to the other side: a socket of ours and where to send.
pub struct Way {
    pub socket: std::net::UdpSocket,
    pub to: SocketAddr,
}

pub struct Tunnel {
    pub line: Connection,
    end: Endpoint,
    pub side: Side,
    /// Our place on the relay, when the way goes over it.
    relay: Option<Relay>,
    /// Every connection it carries holds one of these.
    flow: Arc<()>,
}

/// A stream of the two programs' own words: to answer, and to hear.
pub(crate) type Words = (SendStream, RecvStream);

fn session(line: &Connection) -> io::Result<[u8; 32]> {
    let mut out = [0u8; 32];
    line.export_keying_material(&mut out, b"link-kit proof v1", b"").map_err(|_| other("no keying material"))?;
    Ok(out)
}

/// A shows its proof first; B answers only to a right one.
async fn prove(line: &Connection, keys: &Keys, side: Side) -> io::Result<()> {
    let s = session(line)?;
    let mut theirs = [0u8; 32];
    let (mut to, mut from) = if side == Side::A { line.open_bi().await? } else { line.accept_bi().await? };
    if side == Side::A {
        to.write_all(&keys.proof(&s, side)).await?;
    }
    from.read_exact(&mut theirs).await.map_err(other)?;
    if !keys.proven(&s, side.other(), &theirs) {
        line.close(VarInt::from_u32(STRANGER), b"");
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    if side == Side::B {
        to.write_all(&keys.proof(&s, side)).await?;
    }
    _ = to.finish();
    Ok(())
}

impl Tunnel {
    /// Within `limit`, on both sides at about the same time.
    pub async fn open(way: Way, keys: &Keys, side: Side, papers: &Papers, limit: Duration) -> io::Result<Tunnel> {
        way.socket.set_nonblocking(true)?;
        roomy(&way.socket);
        let (client, server) = configs(papers)?;
        let end = Endpoint::new(EndpointConfig::default(), (side == Side::B).then_some(server), way.socket, Arc::new(quinn::TokioRuntime))?;
        let shake = async {
            if side == Side::A {
                let line = end.connect_with(client, way.to, "link").map_err(other)?.await?;
                timeout(PROOF, prove(&line, keys, side)).await??;
                return Ok(line);
            }
            // whoever knocks first may be a stranger who found the port: nobody waits for him
            let (right, mut found) = mpsc::channel(1);
            let keys = Arc::new(keys.clone());
            let mut knocks = JoinSet::new();
            loop {
                match first(found.recv(), end.accept()).await {
                    Ok(Some(line)) => return Ok(line),
                    Err(Some(knock)) if knocks.len() < KNOCKS => {
                        let (right, keys) = (right.clone(), keys.clone());
                        knocks.spawn(async move {
                            let Ok(Ok(line)) = timeout(PROOF, async { knock.await }).await else { return };
                            match timeout(PROOF, prove(&line, &keys, side)).await {
                                Ok(Ok(())) => _ = right.send(line).await,
                                _ => log::debug!("link: a stranger knocked"),
                            }
                        });
                    }
                    Err(Some(knock)) => knock.ignore(),
                    Ok(None) | Err(None) => return Err(io::Error::from(io::ErrorKind::ConnectionAborted)),
                }
                while knocks.try_join_next().is_some() {}
            }
        };
        let line = timeout(limit, shake).await??;
        // nobody else comes in through this port
        end.set_server_config(None);
        Ok(Tunnel { line, end, side, relay: None, flow: Arc::default() })
    }

    /// The certificate of the other side, which holds the key to it.
    pub fn other_cert(&self) -> Option<CertificateDer<'static>> {
        self.line.peer_identity()?.downcast::<Vec<CertificateDer<'static>>>().ok()?.first().cloned()
    }

    /// The relay stays for as long as the tunnel does.
    pub fn keep(&mut self, relay: Relay) {
        self.relay = Some(relay);
    }

    /// A connection made at our door goes to the other side's program.
    pub(crate) fn enter(&self, tcp: TcpStream) {
        let (line, flow) = (self.line.clone(), self.flow.clone());
        tokio::spawn(async move {
            let _flow = flow;
            if let Ok((mut to, from)) = line.open_bi().await
                && to.write_all(&[DOOR]).await.is_ok()
            {
                pump(tcp, to, from).await;
            }
        });
    }

    /// What the other side has opened: a connection to our program at `port`, which sees it come from `own` (so that it can
    /// tell the devices apart), or something it has to say.
    pub(crate) fn serve(&self, (to, mut from): Words, own: Ipv4Addr, port: u16, words: mpsc::Sender<Words>) {
        let flow = self.flow.clone();
        tokio::spawn(async move {
            let _flow = flow;
            let mut kind = [0u8; 1];
            if from.read_exact(&mut kind).await.is_err() {
                return;
            }
            match kind[0] {
                DOOR if port != 0 => if let Ok(tcp) = to_program(own, port).await {
                    pump(tcp, to, from).await;
                },
                TALK => _ = words.try_send((to, from)),
                _ => {}
            }
        });
    }

    /// Something is on its way through it.
    pub(crate) fn busy(&self) -> bool {
        Arc::strong_count(&self.flow) > 1
    }

    /// Closes it, says why (`BYE`, `ANEW`, `MOVED`), and waits a moment until that is out.
    pub async fn close(&self, why: u32) {
        self.line.close(VarInt::from_u32(why), b"");
        _ = timeout(Duration::from_millis(600), self.end.wait_idle()).await;
    }
}

/// Whether the other side is still at the other end: it acknowledges what we send, even if it does nothing with it.
pub(crate) async fn answers(line: &Connection) -> bool {
    let heard = || line.stats().udp_rx.datagrams;
    let before = heard();
    let Ok(Ok((mut to, _))) = timeout(ASK, line.open_bi()).await else { return false };
    _ = to.write_all(&[ASKED]).await;
    _ = to.finish();
    for _ in 0..20 {
        tokio::time::sleep(ASK / 20).await;
        if heard() > before {
            return true;
        }
    }
    false
}

/// Says something to the other program; what it answers comes in on the stream.
pub(crate) async fn talk(line: &Connection, words: &[u8]) -> io::Result<RecvStream> {
    let (mut to, from) = timeout(ASK, line.open_bi()).await??;
    to.write_all(&[TALK]).await?;
    write_words(&mut to, words).await?;
    Ok(from)
}

pub(crate) async fn write_words(to: &mut SendStream, words: &[u8]) -> io::Result<()> {
    let len = u16::try_from(words.len()).ok().filter(|n| usize::from(*n) <= TALK_MOST).ok_or(io::ErrorKind::InvalidInput)?;
    to.write_all(&[&len.to_be_bytes(), words].concat()).await?;
    _ = to.finish();
    Ok(())
}

/// `UnexpectedEof`: the stream was closed without a word.
pub(crate) async fn read_words(from: &mut RecvStream) -> io::Result<Vec<u8>> {
    let mut len = [0u8; 2];
    tokio::io::AsyncReadExt::read_exact(from, &mut len).await?;
    let mut words = vec![0; usize::from(u16::from_be_bytes(len))];
    if words.len() > TALK_MOST {
        return Err(io::ErrorKind::InvalidData.into());
    }
    tokio::io::AsyncReadExt::read_exact(from, &mut words).await?;
    Ok(words)
}

async fn to_program(own: Ipv4Addr, port: u16) -> io::Result<TcpStream> {
    let s = TcpSocket::new_v4()?;
    s.bind((own, 0).into())?;
    timeout(Duration::from_secs(5), s.connect((Ipv4Addr::LOCALHOST, port).into())).await?
}

/// Both directions until both are done; a broken one ends the other, and the far side hears that it was not a normal end.
async fn pump(mut tcp: TcpStream, to: SendStream, from: RecvStream) {
    _ = tcp.set_nodelay(true);
    let mut quic = tokio::io::join(from, to);
    let done = tokio::io::copy_bidirectional_with_sizes(&mut tcp, &mut quic, PIECE, PIECE).await;
    let (mut from, mut to) = quic.into_inner();
    if done.is_ok() {
        drop(tcp);
        // handed over is not arrived: a tunnel that is closed for a better one waits for this (`busy`)
        _ = timeout(ARRIVES, to.stopped()).await;
    } else {
        _ = to.reset(VarInt::from_u32(1));
        _ = from.stop(VarInt::from_u32(1));
        // not a clean end for the program either
        _ = tcp.set_zero_linger();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::keys::Secret;
    use crate::testing::papers;

    #[test]
    fn a_burst_finds_room() {
        let s = std::net::UdpSocket::bind("127.0.0.1:0").unwrap();
        roomy(&s);
        assert!(socket2::SockRef::from(&s).recv_buffer_size().unwrap() >= 4 << 20);
        let to = std::net::UdpSocket::bind("127.0.0.1:0").unwrap();
        for _ in 0..1000 {
            to.send_to(&[7; 1400], s.local_addr().unwrap()).unwrap();
        }
        s.set_read_timeout(Some(Duration::from_millis(300))).unwrap();
        assert_eq!((0..1000).take_while(|_| s.recv(&mut [0; 1400]).is_ok()).count(), 1000);
    }

    fn socket() -> (std::net::UdpSocket, SocketAddr) {
        let s = std::net::UdpSocket::bind("127.0.0.1:0").unwrap();
        let at = s.local_addr().unwrap();
        (s, at)
    }

    #[test]
    fn strangers_at_the_port_hold_nobody_up() {
        let rt = tokio::runtime::Runtime::new().unwrap();
        rt.block_on(async {
            let (us, at) = socket();
            let (them, from) = socket();
            let keys = || Keys::of(&Secret([5; 32]));
            let waits = tokio::spawn(async move { Tunnel::open(Way { socket: us, to: from }, &keys(), Side::B, &papers(), Duration::from_secs(6)).await.map(|t| (t.other_cert(), t)) });
            // these come first; they finish the handshake and then say nothing
            let mut silent = Vec::new();
            for _ in 0..3 {
                let (s, _) = socket();
                s.set_nonblocking(true).unwrap();
                let end = Endpoint::new(EndpointConfig::default(), None, s, Arc::new(quinn::TokioRuntime)).unwrap();
                let line = end.connect_with(configs(&papers()).unwrap().0, at, "link").unwrap().await.unwrap();
                silent.push((end, line));
            }
            // one with another secret is sent away
            let (s, _) = socket();
            assert!(Tunnel::open(Way { socket: s, to: at }, &Keys::of(&Secret([6; 32])), Side::A, &papers(), Duration::from_secs(4)).await.is_err());
            let own = papers();
            let right = Tunnel::open(Way { socket: them, to: at }, &keys(), Side::A, &own, Duration::from_secs(4)).await.expect("let in");
            let (cert, _tunnel) = waits.await.unwrap().expect("let in");
            assert_eq!(cert.unwrap(), own.cert);
            assert!(right.other_cert().is_some());
            // the silent ones are out
            for (_, line) in &silent {
                assert!(timeout(Duration::from_secs(3), line.closed()).await.is_ok());
            }
        });
        rt.shutdown_background();
    }
}
