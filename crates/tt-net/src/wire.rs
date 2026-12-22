//! One connection: framed messages and raw chunks, plain or TLS. The socket never blocks; every wait is cut into short
//! steps so a cancel or a shutdown is felt at once.

use rustls::{Connection, Error as TlsError};
use std::io::{self, IoSlice, Read, Write};
use std::net::{Shutdown, TcpStream};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tt_core::protocol::{HEADER_SIZE, MAX_MESSAGE, Message};
use tt_win::sockets::{Ready, wait};

const STEP: Duration = Duration::from_millis(250);
const READ_BUFFER: usize = 256 * 1024;
/// How long a started write may go on after `stop`: a half-sent chunk would leave the other side out of step.
const WRITE_GRACE: Duration = Duration::from_secs(3);
/// Memory for a message grows with what really arrives, not with what its header claims.
const BODY_STEP: usize = 64 * 1024;

pub type StopCheck = Arc<dyn Fn() -> bool + Send + Sync>;

#[derive(Debug)]
pub enum WireError {
    /// The other side ended the connection.
    Closed,
    /// `stop` said so.
    Stopped,
    Timeout,
    /// Not a message (length, JSON).
    Garbage,
    Tls(TlsError),
    Io(io::Error),
}

impl From<io::Error> for WireError {
    fn from(error: io::Error) -> Self {
        WireError::Io(error)
    }
}

impl WireError {
    pub fn into_io(self) -> io::Error {
        match self {
            WireError::Io(e) => e,
            WireError::Timeout => io::ErrorKind::TimedOut.into(),
            WireError::Tls(e) => io::Error::new(io::ErrorKind::ConnectionReset, e),
            WireError::Closed | WireError::Stopped | WireError::Garbage => io::ErrorKind::ConnectionReset.into(),
        }
    }
}

pub struct Wire {
    socket: TcpStream,
    tls: Option<Connection>,
    /// Bytes from the socket that TLS (or the reader) has not taken yet.
    buffer: Vec<u8>,
    at: usize,
    len: usize,
    pub timeout: Duration,
    /// The whole phase (handshake, first request) ends here, however slowly the bytes drip in.
    pub deadline: Option<Instant>,
    stop: StopCheck,
    /// A write ended in the middle: nothing sensible can follow it.
    torn: bool,
}

/// Closes the connection from another thread; whoever waits on it wakes up.
pub struct Breaker(TcpStream);

impl Breaker {
    pub fn trip(&self) {
        let _ = self.0.shutdown(Shutdown::Both);
    }
}

impl Wire {
    pub fn new(socket: TcpStream, timeout: Duration, stop: StopCheck) -> Self {
        Self { socket, tls: None, buffer: vec![0; READ_BUFFER], at: 0, len: 0, timeout, deadline: None, stop, torn: false }
    }

    pub fn breaker(&self) -> io::Result<Breaker> {
        self.socket.try_clone().map(Breaker)
    }

    pub fn set_stop(&mut self, stop: StopCheck) {
        self.stop = stop;
    }

    pub fn is_stopped(&self) -> bool {
        (self.stop)()
    }

    /// When a wait that begins now has to end.
    fn limit(&self) -> Instant {
        let until = Instant::now() + self.timeout;
        self.deadline.map_or(until, |d| d.min(until))
    }

    pub fn is_encrypted(&self) -> bool {
        self.tls.is_some()
    }

    /// Switches to TLS and finishes the handshake within `limit`.
    pub fn secure(&mut self, mut tls: Connection, limit: Duration) -> Result<(), WireError> {
        tls.set_buffer_limit(Some(2 * 1024 * 1024));
        self.tls = Some(tls);
        let until = Instant::now() + limit;
        loop {
            self.flush_tls(until)?;
            let Some(tls) = &self.tls else { return Ok(()) };
            if !tls.is_handshaking() {
                return Ok(());
            }
            self.feed_tls(until)?;
        }
    }

    /// SHA-256 of the certificate the other side proved.
    pub fn peer_cert(&self) -> Option<String> {
        let cert = self.tls.as_ref()?.peer_certificates()?.first()?;
        Some(crate::identity::cert_sha256(cert))
    }

    /// Waits for the socket until `until`; checks `stop` in between.
    fn wait_for(&self, what: Ready, mut until: Instant) -> Result<(), WireError> {
        let mut stopping = false;
        loop {
            if (self.stop)() {
                if what == Ready::Read || (stopping && Instant::now() >= until) {
                    return Err(WireError::Stopped);
                }
                if !stopping {
                    stopping = true;
                    until = until.min(Instant::now() + WRITE_GRACE);
                }
            }
            let left = until.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return Err(WireError::Timeout);
            }
            if wait(&self.socket, what, left.min(STEP))? {
                return Ok(());
            }
        }
    }

    /// Fills the buffer when it is empty. `false` = end of the stream.
    fn fill(&mut self, until: Instant) -> Result<bool, WireError> {
        while self.at == self.len {
            match self.socket.read(&mut self.buffer) {
                Ok(0) => return Ok(false),
                Ok(n) => (self.at, self.len) = (0, n),
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => self.wait_for(Ready::Read, until)?,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                Err(e) => return Err(e.into()),
            }
        }
        Ok(true)
    }

    /// Hands some received bytes to TLS.
    fn feed_tls(&mut self, until: Instant) -> Result<(), WireError> {
        if !self.fill(until)? {
            return Err(WireError::Closed);
        }
        let Some(tls) = &mut self.tls else { return Ok(()) };
        let mut rest = &self.buffer[self.at..self.len];
        let took = tls.read_tls(&mut rest)?;
        self.at += took;
        if let Err(error) = tls.process_new_packets() {
            let _ = self.flush_tls(until); // the alert tells the other side why
            return Err(WireError::Tls(error));
        }
        Ok(())
    }

    fn flush_tls(&mut self, until: Instant) -> Result<(), WireError> {
        loop {
            let Some(tls) = self.tls.as_mut().filter(|t| t.wants_write()) else { return Ok(()) };
            match tls.write_tls(&mut self.socket) {
                Ok(_) => {}
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => self.wait_for(Ready::Write, until)?,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                Err(e) => return Err(e.into()),
            }
        }
    }

    /// Reads some bytes; 0 = the stream ended.
    fn read_some(&mut self, out: &mut [u8], until: Instant) -> Result<usize, WireError> {
        if self.tls.is_none() {
            if self.at == self.len && out.len() >= READ_BUFFER {
                // Straight into the target, without the copy.
                loop {
                    match self.socket.read(out) {
                        Ok(n) => return Ok(n),
                        Err(e) if e.kind() == io::ErrorKind::WouldBlock => self.wait_for(Ready::Read, until)?,
                        Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                        Err(e) => return Err(e.into()),
                    }
                }
            }
            if !self.fill(until)? {
                return Ok(0);
            }
            let n = out.len().min(self.len - self.at);
            out[..n].copy_from_slice(&self.buffer[self.at..self.at + n]);
            self.at += n;
            return Ok(n);
        }
        loop {
            let Some(tls) = &mut self.tls else { return Ok(0) };
            match tls.reader().read(out) {
                Ok(n) => return Ok(n),
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => {}
                Err(e) if e.kind() == io::ErrorKind::UnexpectedEof => return Ok(0),
                Err(e) => return Err(e.into()),
            }
            match self.feed_tls(until) {
                Err(WireError::Closed) => return Ok(0),
                other => other?,
            }
        }
    }

    /// Fills `out`; each piece may take up to the timeout (a slow but living connection is fine).
    pub fn read_exact(&mut self, out: &mut [u8]) -> Result<(), WireError> {
        let mut got = 0;
        while got < out.len() {
            let until = self.limit();
            if self.deadline.is_some_and(|d| Instant::now() >= d) {
                return Err(WireError::Timeout);
            }
            match self.read_some(&mut out[got..], until)? {
                0 => return Err(WireError::Closed),
                n => got += n,
            }
        }
        Ok(())
    }

    pub fn write_all(&mut self, data: &[u8]) -> Result<(), WireError> {
        self.write_parts(&[data])
    }

    /// Writes the parts one after another as if they were one.
    pub fn write_parts(&mut self, parts: &[&[u8]]) -> Result<(), WireError> {
        let result = self.write_now(parts);
        self.torn |= result.is_err();
        result
    }

    fn write_now(&mut self, parts: &[&[u8]]) -> Result<(), WireError> {
        if self.tls.is_some() {
            for part in parts {
                let mut rest = *part;
                while !rest.is_empty() {
                    let until = self.limit();
                    let Some(tls) = &mut self.tls else { break };
                    let n = tls.writer().write(&rest[..rest.len().min(1024 * 1024)])?;
                    rest = &rest[n..];
                    if n == 0 || !rest.is_empty() {
                        self.flush_tls(until)?;
                    }
                }
            }
            return self.flush_tls(self.limit());
        }
        let mut slices: Vec<IoSlice> = parts.iter().map(|p| IoSlice::new(p)).collect();
        let mut rest = &mut slices[..];
        while rest.iter().any(|s| !s.is_empty()) {
            match self.socket.write_vectored(rest) {
                Ok(0) => return Err(WireError::Closed),
                Ok(n) => IoSlice::advance_slices(&mut rest, n),
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => self.wait_for(Ready::Write, self.limit())?,
                Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
                Err(e) => return Err(e.into()),
            }
        }
        Ok(())
    }

    pub fn send(&mut self, message: &Message) -> Result<(), WireError> {
        self.write_all(&message.frame())
    }

    /// The last word before the end ("cancel"): goes out even when `stop` holds, unless a write broke off half way.
    pub fn farewell(&mut self, message: &Message) {
        if !self.torn {
            self.stop = Arc::new(|| false);
            self.deadline = Some(Instant::now() + Duration::from_secs(1));
            let _ = self.send(message);
        }
    }

    pub fn receive(&mut self) -> Result<Message, WireError> {
        self.receive_up_to(MAX_MESSAGE)
    }

    pub fn receive_up_to(&mut self, max: usize) -> Result<Message, WireError> {
        let mut header = [0u8; HEADER_SIZE];
        self.read_exact(&mut header)?;
        let length = usize::try_from(u64::from_be_bytes(header)).ok().filter(|l| (1..=max).contains(l)).ok_or(WireError::Garbage)?;
        let mut body = Vec::new();
        while body.len() < length {
            let from = body.len();
            body.resize(length.min(from + BODY_STEP.max(from)), 0);
            self.read_exact(&mut body[from..])?;
        }
        Message::decode(&body).ok_or(WireError::Garbage)
    }

    /// Is there anything to read (data, or the news that the connection ended) within `limit`? Ignores `stop`.
    pub fn has_data(&mut self, limit: Duration) -> bool {
        if self.at < self.len {
            return true;
        }
        if let Some(tls) = &mut self.tls {
            match tls.process_new_packets() {
                Ok(state) if state.plaintext_bytes_to_read() > 0 || state.peer_has_closed() => return true,
                Err(_) => return true,
                _ => {}
            }
        }
        wait(&self.socket, Ready::Read, limit).unwrap_or(true)
    }

    /// Ends the connection so that the last message still arrives: closing with unread data would reset it.
    pub fn close(mut self) {
        self.stop = Arc::new(|| false);
        if let Some(tls) = &mut self.tls {
            tls.send_close_notify();
            let _ = self.flush_tls(Instant::now() + Duration::from_millis(500));
        }
        let _ = self.socket.shutdown(Shutdown::Write);
        let until = Instant::now() + Duration::from_millis(1500);
        loop {
            match self.socket.read(&mut self.buffer) {
                Ok(0) => break,
                Ok(_) => {}
                Err(e) if e.kind() == io::ErrorKind::WouldBlock => {
                    let left = until.saturating_duration_since(Instant::now());
                    if left.is_zero() || !wait(&self.socket, Ready::Read, left).unwrap_or(false) {
                        break;
                    }
                }
                Err(_) => break,
            }
            if Instant::now() >= until {
                break;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::identity::Identity;
    use crate::tls;
    use std::net::{Ipv4Addr, SocketAddrV4};
    use std::sync::atomic::{AtomicBool, Ordering};
    use std::thread;
    use tt_core::protocol::{MessageType, control, text_message};
    use tt_win::sockets::{connect, listen_exclusive, tune};

    fn pair(stop: StopCheck) -> (Wire, Wire) {
        let listener = listen_exclusive(Ipv4Addr::LOCALHOST, 0).unwrap();
        let port = listener.local_addr().unwrap().port();
        let client = connect(SocketAddrV4::new(Ipv4Addr::LOCALHOST, port), Duration::from_secs(5)).unwrap();
        let (server, _) = listener.accept().unwrap();
        tune(&server).unwrap();
        let limit = Duration::from_secs(10);
        (Wire::new(client, limit, stop), Wire::new(server, limit, Arc::new(|| false)))
    }

    fn identity(name: &str) -> Identity {
        let dir = std::env::temp_dir().join(format!("tt_wire_{name}_{}", crate::new_id()));
        let id = Identity::load_or_create(&dir).unwrap();
        assert_eq!(id.sha256(), Identity::load_or_create(&dir).unwrap().sha256());
        std::fs::remove_dir_all(dir).unwrap();
        id
    }

    /// The receiver expects `announced`, the sender connects as `actual`.
    fn secured(announced: &Identity, actual: &Identity) -> (Result<Wire, WireError>, Result<Wire, WireError>) {
        let receiver = identity("receiver");
        let (mut a, mut b) = pair(Arc::new(|| false));
        let limit = Duration::from_secs(5);
        let expected = tls::server(&receiver, Some(announced.cert.clone())).unwrap();
        let server = thread::spawn(move || b.secure(expected.into(), limit).map(|()| b));
        let sender = a.secure(tls::client(actual).unwrap().into(), limit).map(|()| a);
        (sender, server.join().unwrap())
    }

    #[test]
    fn both_ends_prove_their_certificates() {
        let me = identity("me");
        let (sender, receiver) = secured(&me, &me);
        let (mut sender, mut receiver) = (sender.unwrap(), receiver.unwrap());
        assert_eq!(receiver.peer_cert(), Some(me.sha256()));
        assert!(sender.peer_cert().is_some_and(|c| c.len() == 64 && c != me.sha256()));
        let data: Vec<u8> = (0..9_000_000u32).map(|i| (i * 7) as u8).collect();
        let copy = data.clone();
        let server = thread::spawn(move || {
            assert_eq!(receiver.receive().unwrap().text("text"), Some("selam"));
            let mut got = vec![0; copy.len()];
            receiver.read_exact(&mut got).unwrap();
            assert!(got == copy);
            receiver.send(&control(MessageType::Pong, "x")).unwrap();
            receiver.close();
        });
        sender.send(&text_message("1", "selam")).unwrap();
        sender.write_parts(&[&data[..100], &data[100..]]).unwrap();
        assert_eq!(sender.receive().unwrap().kind, Some(MessageType::Pong));
        assert!(matches!(sender.receive(), Err(WireError::Closed)));
        drop(sender);
        server.join().unwrap();
    }

    #[test]
    fn a_strangers_certificate_is_refused() {
        let (sender, receiver) = secured(&identity("me2"), &identity("stranger"));
        assert!(matches!(receiver, Err(WireError::Tls(_))));
        // The sender learns it with the first answer it waits for.
        if let Ok(mut wire) = sender {
            let _ = wire.send(&text_message("1", "selam"));
            assert!(wire.receive().is_err());
        }
    }

    #[test]
    fn waiting_stops_when_asked() {
        let stop = Arc::new(AtomicBool::new(false));
        let flag = stop.clone();
        let (mut a, _b) = pair(Arc::new(move || flag.load(Ordering::SeqCst)));
        let begun = Instant::now();
        let setter = thread::spawn(move || {
            thread::sleep(Duration::from_millis(100));
            stop.store(true, Ordering::SeqCst);
        });
        assert!(matches!(a.receive(), Err(WireError::Stopped)));
        assert!(begun.elapsed() < Duration::from_secs(2));
        setter.join().unwrap();
    }

    #[test]
    fn the_last_message_arrives_before_the_end() {
        let (mut a, mut b) = pair(Arc::new(|| false));
        a.write_all(&vec![1u8; 300_000]).unwrap(); // never read by b
        b.send(&control(MessageType::Cancel, "son")).unwrap();
        let closing = thread::spawn(move || b.close());
        assert_eq!(a.receive().unwrap().text("transfer_id"), Some("son"));
        assert!(matches!(a.receive(), Err(WireError::Closed)));
        drop(a);
        closing.join().unwrap();
    }

    #[test]
    fn garbage_is_not_a_message() {
        let (mut a, mut b) = pair(Arc::new(|| false));
        a.write_all(&u64::MAX.to_be_bytes()).unwrap();
        assert!(matches!(b.receive(), Err(WireError::Garbage)));
    }
}
