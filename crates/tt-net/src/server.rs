//! The listener: who may connect, the handshake, and what each connection asks for.

use crate::identity::announced_cert;
use crate::receive::{After, receive_file, stamp_of};
use crate::remote::is_own_address;
use crate::shared::{Event, Shared};
use crate::slots::Ticket;
use crate::tls;
use crate::wire::{Wire, WireError};
use std::io;
use std::net::{IpAddr, Ipv4Addr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};
use tt_core::admission::{Decision, Peer, PeerState, Request, TrustBook, Waiting, identify};
use tt_core::config::DEFAULT_PORT;
use tt_core::names::target_components;
use tt_core::protocol::{
    Feature, Features, Message, MessageType, file_info_reject, handshake_ack, handshake_reject, negotiate, offer_ack, parse_file_info, parse_offer,
    parse_sync_query, parse_text, sync_answer, text_ack,
};
use tt_core::sync::needed;
use tt_win::sockets::{listen_exclusive, tune};

const HANDSHAKE: Duration = Duration::from_secs(10);
const HANDSHAKE_CROWDED: Duration = Duration::from_secs(3);
const FIRST_REQUEST: Duration = Duration::from_secs(15);
/// A kept-open connection (2.0 senders) that asks for nothing more ends after this.
const NEXT_REQUEST: Duration = Duration::from_secs(60);
const TRANSFER: Duration = Duration::from_secs(180);
const MAX_HANDSHAKE: usize = 64 * 1024;

const TEXT_NOT_SHOWN: &str = "Alıcı cihaz metni gösteremedi.";

pub struct Server {
    shared: Arc<Shared>,
    running: Mutex<Option<(Arc<AtomicBool>, JoinHandle<()>)>>,
}

/// The ports to try: the wanted one, its neighbours, then the usual ones (`usual`: not in tests).
fn candidates(wanted: u16, usual: bool) -> Vec<u16> {
    let mut ports: Vec<u16> = (0..10).filter_map(|n| wanted.checked_add(n)).collect();
    if usual {
        ports.extend((0..10).map(|n| DEFAULT_PORT + n).filter(|p| !ports.contains(p)).collect::<Vec<_>>());
    }
    ports
}

impl Server {
    pub fn new(shared: Arc<Shared>) -> Self {
        Self { shared, running: Mutex::default() }
    }

    /// Listens on the wanted port or the next free one; `patience`: the wanted port alone is tried this long first (after
    /// an update the old program may still be closing). The port we got.
    pub fn start(&self, patience: Duration) -> io::Result<u16> {
        self.stop();
        let wanted = self.shared.settings().port;
        let host = self.shared.paths.ports.host;
        let until = Instant::now() + patience;
        let mut listener = listen_exclusive(host, wanted);
        while listener.is_err() && Instant::now() < until {
            thread::sleep(Duration::from_millis(250));
            listener = listen_exclusive(host, wanted);
        }
        for port in candidates(wanted, !host.is_loopback()).into_iter().skip(1) {
            if listener.is_ok() {
                break;
            }
            listener = listen_exclusive(host, port);
        }
        let listener = listener?;
        listener.set_nonblocking(true)?;
        let port = listener.local_addr()?.port();
        let stop = Arc::new(AtomicBool::new(false));
        let (shared, flag) = (self.shared.clone(), stop.clone());
        let thread = thread::Builder::new().name("listener".into()).spawn(move || accept(&shared, &listener, &flag))?;
        *crate::job::lock(&self.running) = Some((stop, thread));
        self.shared.listening.store(port, Ordering::SeqCst);
        if port != wanted {
            (self.shared.events)(Event::PortChanged(port));
        }
        Ok(port)
    }

    /// Takes no more connections; the running ones end by `Shared::closing` or on their own.
    pub fn stop(&self) {
        if let Some((stop, thread)) = crate::job::lock(&self.running).take() {
            stop.store(true, Ordering::SeqCst);
            let _ = thread.join();
            self.shared.listening.store(0, Ordering::SeqCst);
        }
    }
}

fn accept(shared: &Arc<Shared>, listener: &TcpListener, stop: &AtomicBool) {
    while !stop.load(Ordering::SeqCst) {
        let (socket, from) = match listener.accept() {
            Ok(got) => got,
            Err(e) => {
                let pause = if e.kind() == io::ErrorKind::WouldBlock { 40 } else { 200 };
                thread::sleep(Duration::from_millis(pause));
                continue;
            }
        };
        let IpAddr::V4(ip) = from.ip() else { continue };
        let shared = shared.clone();
        let work = move || {
            if let Err(e) = serve(&shared, socket, ip) {
                log::debug!("connection from {ip}: {e:?}");
            }
        };
        if let Err(e) = thread::Builder::new().name("receive".into()).spawn(work) {
            log::error!("no thread for a connection: {e}");
        }
    }
}

fn serve(shared: &Arc<Shared>, socket: TcpStream, ip: Ipv4Addr) -> Result<(), WireError> {
    tune(&socket)?;
    let closing = shared.closing.clone();
    let mut wire = Wire::new(socket, HANDSHAKE, Arc::new(move || closing.load(Ordering::SeqCst)));
    let Some(ticket) = shared.slots.enter(ip, wire.breaker()?) else { return Ok(()) };
    let limit = if shared.slots.is_crowded() { HANDSHAKE_CROWDED } else { HANDSHAKE };
    wire.deadline = Some(Instant::now() + limit);
    let hello = wire.receive_up_to(MAX_HANDSHAKE)?;
    if hello.kind != Some(MessageType::Handshake) {
        return Err(WireError::Garbage);
    }
    if !hello.compatible() {
        wire.farewell(&handshake_reject("unsupported_version"));
        wire.close();
        return Ok(());
    }
    // from outside this network never in the clear, whatever the setting says
    let wanted = shared.settings().encrypt || is_own_address(&ip.to_string());
    let encrypt = wanted && hello.flag("supports_encryption").unwrap_or(false);
    let features = negotiate(&hello.data);
    wire.send(&handshake_ack(&shared.paths.fingerprint, encrypt))?;
    if encrypt {
        let announced = hello.text("cert").and_then(announced_cert);
        wire.secure(tls::server(&shared.identity, announced).map_err(WireError::Tls)?.into(), limit)?;
    }
    let peer = Peer::new(hello.text("device_name").unwrap_or(""), &ip.to_string(), hello.text("fingerprint"), wire.peer_cert().as_deref())
        .unencrypted(wanted && !encrypt);
    if identify(&shared.trust.read(), &peer).0 == PeerState::Verified {
        ticket.trusted();
    }
    wire.deadline = Some(Instant::now() + FIRST_REQUEST);
    let result = requests(shared, &mut wire, &peer, &features, &ticket);
    wire.close();
    result
}

fn requests(shared: &Arc<Shared>, wire: &mut Wire, peer: &Peer, features: &Features, ticket: &Ticket) -> Result<(), WireError> {
    loop {
        let request = match wire.receive() {
            Err(WireError::Closed | WireError::Timeout) => return Ok(()),
            other => other?,
        };
        wire.deadline = None;
        wire.timeout = TRANSFER;
        let after = match request.kind {
            Some(MessageType::Offer) => take_offer(shared, wire, peer, &request, ticket)?,
            Some(MessageType::TextMessage) => take_text(shared, wire, peer, &request, ticket)?,
            Some(MessageType::FileInfo) => take_file(shared, wire, peer, features, &request, ticket)?,
            Some(MessageType::SyncQuery) if features.contains(&Feature::Sync) => take_sync(shared, wire, peer, &request)?,
            Some(MessageType::Ping) => After::Next,
            _ => return Err(WireError::Garbage),
        };
        if after == After::Close || !features.contains(&Feature::Session) || shared.is_closing() {
            return Ok(());
        }
        let closing = shared.closing.clone();
        wire.set_stop(Arc::new(move || closing.load(Ordering::SeqCst)));
        wire.deadline = Some(Instant::now() + NEXT_REQUEST);
    }
}

fn decide(shared: &Arc<Shared>, wire: &mut Wire, peer: &Peer, request: &Request, ticket: &Ticket) -> Decision {
    let mut begin = || ticket.leave_pending();
    // While the user thinks a sender says nothing: anything to read means that it gave up.
    let mut alive = || !wire.has_data(Duration::ZERO);
    let decision = shared.gate.decide(peer, request, shared.settings().accept_anyone, Waiting { alive: &mut alive, begin: &mut begin });
    if decision.accepted() {
        ticket.admitted();
        (shared.events)(Event::Trust);
    }
    decision
}

fn take_offer(shared: &Arc<Shared>, wire: &mut Wire, peer: &Peer, request: &Message, ticket: &Ticket) -> Result<After, WireError> {
    let offer = match parse_offer(&request.data) {
        Ok(offer) => offer,
        Err((id, reason)) => {
            wire.send(&offer_ack(&id, Some(&reason)))?;
            return Ok(After::Close);
        }
    };
    match decide(shared, wire, peer, &Request::offer(&offer), ticket) {
        Decision::Accept => {
            wire.send(&offer_ack(&offer.offer_id, None))?;
            Ok(After::Next)
        }
        Decision::Reject(reason) => {
            wire.send(&offer_ack(&offer.offer_id, Some(reason)))?;
            Ok(After::Close)
        }
    }
}

fn take_text(shared: &Arc<Shared>, wire: &mut Wire, peer: &Peer, request: &Message, ticket: &Ticket) -> Result<After, WireError> {
    let (id, text) = match parse_text(&request.data) {
        Ok(got) => got,
        Err((id, reason)) => {
            wire.send(&text_ack(&id, Some(&reason)))?;
            return Ok(After::Close);
        }
    };
    if let Decision::Reject(reason) = decide(shared, wire, peer, &Request::text(&id, text.chars().count()), ticket) {
        wire.send(&text_ack(&id, Some(reason)))?;
        return Ok(After::Close);
    }
    let history_id = format!("{}-{id}", &crate::receive::receive_id(peer, "")[..11]);
    let shown = (shared.events)(Event::Text { id: history_id.clone(), from: peer.name.clone(), ip: peer.ip.clone(), text: text.clone() });
    shared.store.put_text(&history_id, &peer.ip, &peer.name, "receive", shown, None, &text);
    wire.send(&text_ack(&id, (!shown).then_some(TEXT_NOT_SHOWN)))?;
    Ok(After::Next)
}

fn take_file(shared: &Arc<Shared>, wire: &mut Wire, peer: &Peer, features: &Features, request: &Message, ticket: &Ticket) -> Result<After, WireError> {
    let info = match parse_file_info(&request.data) {
        Ok(info) => info,
        Err(reason) => {
            wire.send(&file_info_reject(request.text("transfer_id").unwrap_or(""), &reason))?;
            return Ok(After::Close);
        }
    };
    if let Decision::Reject(reason) = decide(shared, wire, peer, &Request::file(&info), ticket) {
        wire.send(&file_info_reject(&info.transfer_id, reason))?;
        return Ok(After::Close);
    }
    let sync = info.sync_id.is_some()
        && features.contains(&Feature::Sync)
        && info.offer_id.as_deref().is_some_and(|offer| shared.gate.holds_offer(peer, offer));
    let after = receive_file(shared, wire, peer, features, &info, sync);
    let done = shared.jobs.get(&crate::receive::receive_id(peer, &info.transfer_id));
    if done.is_some_and(|j| j.read(|t| t.status == tt_core::transfer::Status::Completed)) {
        shared.gate.finish(peer, info.offer_id.as_deref(), &info.transfer_id);
    }
    Ok(after)
}

/// Folder sync asks what is still missing. Only an accepted offer opens this, and only the sync's own journal answers.
fn take_sync(shared: &Arc<Shared>, wire: &mut Wire, peer: &Peer, request: &Message) -> Result<After, WireError> {
    let Some((sync_id, files)) = parse_sync_query(&request.data) else { return Err(WireError::Garbage) };
    let offer = request.text("offer_id").unwrap_or("");
    if !shared.gate.holds_offer(peer, offer) {
        return Err(WireError::Garbage);
    }
    let (fingerprint, proof) = peer.origin();
    let journal = shared.store.received_journal(&format!("{fingerprint}|{proof}"), &sync_id, files.iter().map(|f| f.path.as_str()));
    let root = shared.settings().folder.clone();
    let need = needed(&files, &journal, |path| {
        let place: PathBuf = target_components(Some(path), path).iter().fold(root.clone(), |p, c| p.join(c));
        stamp_of(&place)
    });
    wire.send(&sync_answer(&sync_id, &need))?;
    Ok(After::Next)
}
