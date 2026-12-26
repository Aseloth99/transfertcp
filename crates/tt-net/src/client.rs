//! A connection to a receiver: handshake, TLS, and whether it is the device it claims to be.

use crate::job::lock;
use crate::remote::is_own_address;
use crate::shared::Shared;
use crate::tls;
use crate::wire::{StopCheck, Wire, WireError};
use chrono::Utc;
use std::io;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tt_core::admission::ASK_TIMEOUT;
use tt_core::errors::{IdentityProblem, SendError};
use tt_core::protocol::{Feature, Features, MessageType, handshake, negotiate, text_message, text_problem};
use tt_core::trust::{PeerCheck, PinCheck};
use tt_win::sockets::connect;

const CONNECT: Duration = Duration::from_secs(6);
const HANDSHAKE: Duration = Duration::from_secs(30);
pub const TRANSFER: Duration = Duration::from_secs(180);
/// The receiver's user has 120 s to answer; its "no answer" must still arrive.
pub const ANSWER: Duration = Duration::from_secs(ASK_TIMEOUT.as_secs() + 30);

const PIECE_LAN: usize = 4 * 1024 * 1024;
const PIECE_WAN: usize = 256 * 1024;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Target {
    pub ip: Ipv4Addr,
    pub port: u16,
    pub name: String,
    /// The device id it announced on the network, when known.
    pub fingerprint: Option<String>,
}

/// How strictly the receiver's identity is checked.
#[derive(Debug, Clone)]
pub enum Policy {
    /// The window: unknown receivers are recorded; a changed certificate, or a receiver with encryption turned off while
    /// ours is on, is put to the user.
    Window,
    /// Folder sync: like the window, but it works on its own: unencrypted only with a device that never proved itself, and
    /// only when encryption is off here.
    Sync,
    /// The command line: only these trusted devices, always encrypted, never a question.
    Strict { fingerprints: Vec<String>, pin: bool },
}

impl Policy {
    /// Unfinished sends of the window go on by themselves later; a command ends with its result.
    pub fn goes_on(&self) -> bool {
        matches!(self, Policy::Window | Policy::Sync)
    }
}

pub struct Session {
    pub wire: Wire,
    pub features: Features,
    /// Bytes per chunk.
    pub piece: usize,
    pub fingerprint: String,
    ip: String,
    secure: bool,
    pub used: Instant,
}

pub fn send_error(error: WireError) -> SendError {
    match error {
        WireError::Stopped => SendError::Cancelled,
        WireError::Closed => SendError::Network(io::ErrorKind::ConnectionReset.into()),
        WireError::Timeout => SendError::Network(io::ErrorKind::TimedOut.into()),
        WireError::Garbage => SendError::BadAnswer("message"),
        WireError::Tls(e) => SendError::Tls(e.to_string()),
        WireError::Io(e) => SendError::Network(e),
    }
}

impl Session {
    pub fn open(shared: &Arc<Shared>, target: &Target, policy: &Policy, stop: &StopCheck) -> Result<Self, SendError> {
        for _ in 0..3 {
            if let Some(session) = Self::attempt(shared, target, policy, stop)? {
                return Ok(session);
            }
        }
        Err(SendError::CertificateDeclined)
    }

    /// `None`: the user accepted a new certificate, connect again.
    fn attempt(shared: &Arc<Shared>, target: &Target, policy: &Policy, stop: &StopCheck) -> Result<Option<Self>, SendError> {
        if stop() {
            return Err(SendError::Cancelled);
        }
        let settings = shared.settings();
        let ip = target.ip.to_string();
        let remote = is_own_address(&ip);
        let encrypt = settings.encrypt || remote || matches!(policy, Policy::Strict { .. });
        let socket = connect(SocketAddrV4::new(target.ip, target.port), CONNECT).map_err(SendError::Connect)?;
        let mut wire = Wire::new(socket, HANDSHAKE, stop.clone());
        wire.send(&handshake(&shared.me(), encrypt, encrypt.then_some(shared.identity.pem.as_str()))).map_err(send_error)?;
        let answer = wire.receive().map_err(send_error)?;
        match answer.kind {
            Some(MessageType::HandshakeAck) if answer.compatible() => {}
            Some(MessageType::HandshakeAck) => return Err(SendError::HandshakeRejected("unsupported_version".into())),
            Some(MessageType::HandshakeReject) => return Err(SendError::HandshakeRejected(answer.text("reason").unwrap_or("").into())),
            _ => return Err(SendError::BadAnswer("handshake")),
        }
        let secure = encrypt && answer.flag("supports_encryption").unwrap_or(false);
        if remote && !secure {
            return Err(SendError::EncryptionRequired);
        }
        let claimed = answer.text("fingerprint").unwrap_or("").trim().to_lowercase();
        if let Policy::Strict { fingerprints, .. } = policy {
            if !secure {
                return Err(SendError::EncryptionRequired);
            }
            if claimed.is_empty() || !fingerprints.iter().any(|f| f.eq_ignore_ascii_case(&claimed)) {
                return Err(SendError::Identity(IdentityProblem::Claim, Some(claimed)));
            }
        } else if let Some(before) = check_claim(shared, target, &ip, &claimed)? {
            // The network gave a known device's address to another one: the user says whether it is the one they mean.
            wire.close();
            if !shared.ask_moved(&claimed, &target.name, &ip, &before, || stop()) {
                return Err(if stop() { SendError::Cancelled } else { SendError::CertificateDeclined });
            }
            shared.trust.edit(|l| {
                let changed = l.release_ip(&ip, &claimed);
                (changed, changed)
            }).map_err(|_| SendError::TrustUnavailable)?;
            return Ok(None);
        }
        if !secure && matches!(policy, Policy::Sync) {
            let list = shared.trust.try_read().map_err(|_| SendError::TrustUnavailable)?;
            if list.find(&claimed).is_some_and(|r| r.pin().is_some()) {
                return Err(SendError::PinnedNotEncrypted);
            }
            if settings.encrypt {
                return Err(SendError::PlainDeclined);
            }
        }
        if !secure && settings.encrypt && !shared.plain_allowed(&claimed, &ip) {
            // Our side wants encryption, the receiver has it turned off. Nothing private went out yet.
            wire.close();
            let name = plain_name(shared, target, &ip, &claimed);
            if !shared.ask_plain(&claimed, &name, &ip, || stop()) {
                return Err(if stop() { SendError::Cancelled } else { SendError::PlainDeclined });
            }
            return Ok(None);
        }
        let mut cert = None;
        if secure {
            let tls = tls::client(&shared.identity).map_err(|e| SendError::Tls(e.to_string()))?;
            wire.secure(tls.into(), HANDSHAKE).map_err(send_error)?;
            cert = wire.peer_cert();
        }
        match policy {
            Policy::Strict { pin, .. } => confirm(shared, &claimed, cert.as_deref().unwrap_or(""), &ip, *pin)?,
            Policy::Window | Policy::Sync if !claimed.is_empty() => {
                let list = shared.trust.try_read().map_err(|_| SendError::TrustUnavailable)?;
                let pinned = list.find(&claimed).and_then(|r| r.pin());
                if let (Some(pinned), Some(cert)) = (&pinned, &cert)
                    && pinned != cert
                {
                    wire.close();
                    let name = if target.name.is_empty() { list.find(&claimed).map_or("", |r| r.name()) } else { &target.name };
                    if !shared.ask_certificate(&claimed, name, &ip, cert, || stop()) {
                        return Err(if stop() { SendError::Cancelled } else { SendError::CertificateDeclined });
                    }
                    let repinned = shared.trust.edit(|l| {
                        let changed = l.repin(&claimed, cert, Some(false), Utc::now());
                        (changed, changed)
                    });
                    shared.gate.forget(&claimed);
                    (shared.events)(crate::shared::Event::Trust);
                    return if repinned.unwrap_or(false) { Ok(None) } else { Err(SendError::TrustUnavailable) };
                }
                let wrote = shared.trust.edit(|l| {
                    let changed = l.record_receiver(&claimed, &target.name, &ip, cert.as_deref(), Utc::now());
                    (changed, changed)
                });
                if wrote.map_err(|_| SendError::TrustUnavailable)? {
                    (shared.events)(crate::shared::Event::Trust);
                }
            }
            Policy::Window | Policy::Sync => {}
        }
        if !claimed.is_empty() {
            *lock(&shared.receiver) = Some(claimed.clone());
        }
        let near = !remote && (target.ip.is_private() || target.ip.is_link_local() || target.ip.is_loopback());
        let piece = match (secure, near) {
            (true, true) => PIECE_LAN,
            (true, false) => PIECE_WAN,
            (false, _) => settings.chunk,
        };
        wire.timeout = TRANSFER;
        Ok(Some(Self { wire, features: negotiate(&answer.data), piece, fingerprint: claimed, ip, secure, used: Instant::now() }))
    }

    /// May the next file go over this kept connection? Not over an unencrypted one once encryption was turned on here.
    pub fn still_fine(&self, shared: &Shared) -> bool {
        self.secure || !shared.settings().encrypt || shared.plain_allowed(&self.fingerprint, &self.ip)
    }

    pub fn has(&self, feature: Feature) -> bool {
        self.features.contains(&feature)
    }
}

/// A device that was added by its address may be called by the name on the trusted list (receivers do not say theirs).
fn plain_name(shared: &Shared, target: &Target, ip: &str, claimed: &str) -> String {
    if !target.name.is_empty() && target.name != ip {
        return target.name.clone();
    }
    let known = shared.trust.try_read().ok().and_then(|l| l.find(claimed).map(|r| r.name().to_string()));
    known.filter(|k| !k.is_empty() && k != "Unknown").unwrap_or_else(|| ip.to_string())
}

/// Before anything private goes out: is another device answering at this address? `Some`: the name of the known device
/// that had this address until now.
fn check_claim(shared: &Shared, target: &Target, ip: &str, claimed: &str) -> Result<Option<String>, SendError> {
    let list = shared.trust.try_read().map_err(|_| SendError::TrustUnavailable)?;
    if claimed.is_empty() {
        // Devices that name themselves were at this address: silence is not an answer.
        return if list.find_by_ip(ip).is_some_and(|r| r.pin().is_some()) { Err(SendError::IdentityChanged) } else { Ok(None) };
    }
    if target.fingerprint.as_deref().is_some_and(|f| !f.eq_ignore_ascii_case(claimed)) {
        return Err(SendError::IdentityChanged);
    }
    if list.evaluate(claimed, ip) == PeerCheck::Mismatch {
        return Ok(Some(list.find_by_ip(ip).map_or("", |r| r.name()).to_string()));
    }
    Ok(None)
}

fn confirm(shared: &Shared, claimed: &str, cert: &str, ip: &str, pin: bool) -> Result<(), SendError> {
    let check = shared.trust.edit(|l| l.confirm(claimed, cert, ip, pin, Utc::now())).map_err(|_| SendError::TrustUnavailable)?;
    let problem = match check {
        PinCheck::Verified | PinCheck::Pinned => return Ok(()),
        PinCheck::Mismatch => IdentityProblem::Certificate,
        PinCheck::Missing => IdentityProblem::NotTrusted,
        PinCheck::NotPinned => IdentityProblem::NotPinned,
    };
    Err(SendError::Identity(problem, Some(claimed.into())))
}

/// Sends a text: one try, and only a confirmed one counts.
pub fn send_text(shared: &Arc<Shared>, target: &Target, policy: &Policy, id: &str, text: &str, stop: &StopCheck) -> Result<(), SendError> {
    if let Some(problem) = text_problem(text) {
        return Err(SendError::TextProblem(problem));
    }
    let mut session = Session::open(shared, target, policy, stop)?;
    if !session.has(Feature::Text) {
        session.wire.close();
        return Err(SendError::TextNotSupported);
    }
    session.wire.send(&text_message(id, text)).map_err(send_error)?;
    session.wire.timeout = ANSWER;
    let answer = session.wire.receive();
    session.wire.close();
    match answer {
        Ok(m) if m.kind == Some(MessageType::TextAck) => {
            if m.flag("success").unwrap_or(false) { Ok(()) } else { Err(SendError::from_receiver(m.text("error"))) }
        }
        Err(WireError::Stopped) => Err(SendError::Cancelled),
        _ => Err(SendError::TextNotConfirmed),
    }
}
