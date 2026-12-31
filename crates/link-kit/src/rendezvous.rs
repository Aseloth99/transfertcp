//! The meeting point: a public notice board (ntfy.sh over HTTPS 443, which school networks let through). It sees a name that
//! means nothing and sealed notes; files never go through it. Behind a trait, so that tests have a board of their own.

use std::collections::HashMap;
use std::io::{self, BufRead, Read};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, PoisonError};
use std::time::{Duration, Instant};

pub const NTFY: &str = "https://ntfy.sh";
/// Notes of this age are still handed out when somebody starts to listen.
const PAST: Duration = Duration::from_secs(120);
/// A line that is silently dead would never be noticed: it is opened anew this often.
const ANEW: Duration = Duration::from_secs(600);
/// A line of the board with one note in it is far shorter; a longer one is not collected in memory.
const LINE: u64 = 32 * 1024;

pub enum Heard {
    /// The line stands.
    Open,
    /// A note and how old it is by the board's own clock.
    Note(String, Duration),
    /// Nothing new; asks whether to go on.
    Alive,
}

pub trait Rendezvous: Send + Sync {
    fn publish(&self, topic: &str, note: &str) -> io::Result<()>;
    /// Blocks while the line stands; `on` returns false to end it.
    fn listen(&self, topic: &str, on: &mut dyn FnMut(Heard) -> bool) -> io::Result<()>;
}

pub struct Ntfy {
    base: String,
    agent: ureq::Agent,
}

fn other(e: impl std::fmt::Display) -> io::Error {
    io::Error::other(e.to_string())
}

impl Ntfy {
    /// `program`: goes out as the user agent, nothing else about this computer does.
    pub fn new(base: &str, program: &str) -> Ntfy {
        let agent = ureq::Agent::config_builder()
            .timeout_connect(Some(Duration::from_secs(8)))
            .timeout_recv_response(Some(Duration::from_secs(10)))
            .timeout_send_body(Some(Duration::from_secs(10)))
            .timeout_recv_body(Some(ANEW))
            .http_status_as_error(false)
            .max_redirects(0)
            .user_agent(program)
            .build()
            .into();
        Ntfy { base: base.trim_end_matches('/').into(), agent }
    }
}

/// One line of the board's stream: what it is about, its time, the note.
fn read_line(line: &str) -> Option<(String, i64, String)> {
    let v: serde_json::Value = serde_json::from_str(line).ok()?;
    let text = |k: &str| v.get(k).and_then(|t| t.as_str()).unwrap_or("").to_string();
    Some((text("event"), v.get("time")?.as_i64()?, text("message")))
}

/// The next line without its end; `None` when there is none any more, an error when it does not end.
fn next_line(from: &mut impl BufRead) -> io::Result<Option<String>> {
    let mut line = Vec::new();
    from.take(LINE).read_until(b'\n', &mut line)?;
    if line.is_empty() {
        return Ok(None);
    }
    if line.len() as u64 == LINE {
        return Err(io::ErrorKind::InvalidData.into());
    }
    Ok(Some(String::from_utf8_lossy(&line).trim_end().to_string()))
}

/// 429: it takes only so many notes a day from one network (250 of ours and of everybody else behind the same address).
fn refused(status: u16) -> io::Error {
    if status == 429 { io::Error::new(io::ErrorKind::QuotaExceeded, "HTTP 429") } else { other(format!("HTTP {status}")) }
}

impl Rendezvous for Ntfy {
    fn publish(&self, topic: &str, note: &str) -> io::Result<()> {
        let r = self.agent.post(format!("{}/{topic}", self.base)).send(note).map_err(other)?;
        if r.status().is_success() { Ok(()) } else { Err(refused(r.status().as_u16())) }
    }

    fn listen(&self, topic: &str, on: &mut dyn FnMut(Heard) -> bool) -> io::Result<()> {
        let mut r = self.agent.get(format!("{}/{topic}/json?since={}s", self.base, PAST.as_secs())).call().map_err(other)?;
        if r.status().as_u16() != 200 {
            return Err(refused(r.status().as_u16()));
        }
        // the board's clock counts, not ours: a laptop's may be wrong
        let mut now = 0;
        let mut from = io::BufReader::new(r.body_mut().as_reader());
        while let Some(line) = next_line(&mut from)? {
            let Some((event, at, note)) = read_line(&line) else { continue };
            let go_on = match event.as_str() {
                "open" => {
                    now = at;
                    on(Heard::Open)
                }
                "message" => on(Heard::Note(note, Duration::from_secs((now - at).max(0) as u64))),
                _ => on(Heard::Alive),
            };
            if !go_on {
                return Ok(());
            }
        }
        Err(io::ErrorKind::ConnectionAborted.into())
    }
}

/// A board inside this process, for tests.
#[derive(Clone, Default)]
pub struct Board {
    notes: Arc<(Mutex<Notes>, Condvar)>,
    /// The board cannot be reached.
    pub down: Arc<AtomicBool>,
    pub published: Arc<AtomicUsize>,
}

type Notes = HashMap<String, Vec<(Instant, String)>>;

impl Board {
    /// Everything anybody ever wrote on it.
    pub fn all(&self) -> Vec<String> {
        self.notes.0.lock().unwrap_or_else(PoisonError::into_inner).values().flatten().map(|(_, n)| n.clone()).collect()
    }
}

impl Rendezvous for Board {
    fn publish(&self, topic: &str, note: &str) -> io::Result<()> {
        if self.down.load(Ordering::SeqCst) {
            return Err(io::ErrorKind::HostUnreachable.into());
        }
        self.notes.0.lock().unwrap_or_else(PoisonError::into_inner).entry(topic.into()).or_default().push((Instant::now(), note.into()));
        self.published.fetch_add(1, Ordering::SeqCst);
        self.notes.1.notify_all();
        Ok(())
    }

    fn listen(&self, topic: &str, on: &mut dyn FnMut(Heard) -> bool) -> io::Result<()> {
        let since = Instant::now();
        let mut next = 0;
        let mut open = on(Heard::Open);
        while open {
            if self.down.load(Ordering::SeqCst) {
                return Err(io::ErrorKind::ConnectionReset.into());
            }
            let notes = self.notes.0.lock().unwrap_or_else(PoisonError::into_inner);
            let new: Vec<_> = notes.get(topic).map(|n| n[next.min(n.len())..].to_vec()).unwrap_or_default();
            if new.is_empty() {
                drop(self.notes.1.wait_timeout(notes, Duration::from_millis(50)));
                open = on(Heard::Alive);
                continue;
            }
            drop(notes);
            next += new.len();
            for (at, note) in new {
                let age = since.saturating_duration_since(at);
                open = open && (age > PAST || on(Heard::Note(note, age)));
            }
        }
        Ok(())
    }
}

/// The board as ntfy speaks, on this computer: trials must not use up the real one's notes, which are the user's.
#[cfg(any(test, feature = "testing"))]
pub mod testing {
    use super::*;
    use std::io::Write;
    use std::net::{TcpListener, TcpStream};

    /// Its address. It runs until the process ends and takes `most` notes.
    pub fn serve(most: usize) -> String {
        let door = TcpListener::bind("127.0.0.1:0").expect("a port");
        let at = format!("http://{}", door.local_addr().expect("its address"));
        std::thread::spawn(move || {
            let board = Board::default();
            for guest in door.incoming().flatten() {
                let board = board.clone();
                std::thread::spawn(move || talk(guest, &board, most));
            }
        });
        at
    }

    fn talk(guest: TcpStream, board: &Board, most: usize) -> io::Result<()> {
        let mut out = guest.try_clone()?;
        let mut from = io::BufReader::new(guest);
        while let Some(first) = next_line(&mut from)?.filter(|l| !l.is_empty()) {
            let mut length = 0;
            while let Some(line) = next_line(&mut from)?.filter(|l| !l.is_empty()) {
                if let Some(n) = line.to_ascii_lowercase().strip_prefix("content-length:") {
                    length = n.trim().parse().unwrap_or(0);
                }
            }
            let mut note = vec![0; length];
            from.read_exact(&mut note)?;
            let topic = first.split(['/', ' ', '?']).nth(2).unwrap_or("").to_string();
            if first.starts_with("POST") {
                let full = board.published.load(Ordering::SeqCst) >= most;
                if !full {
                    board.publish(&topic, &String::from_utf8_lossy(&note))?;
                }
                write!(out, "HTTP/1.1 {}\r\nContent-Length: 2\r\n\r\n{{}}", if full { "429 Too Many Requests" } else { "200 OK" })?;
                continue;
            }
            write!(out, "HTTP/1.1 200 OK\r\nContent-Type: application/x-ndjson\r\nConnection: close\r\n\r\n")?;
            let mut spoke = Instant::now();
            return board.listen(&topic, &mut |h| {
                let now = 1_800_000_000;
                let (event, at, note) = match h {
                    Heard::Open => ("open", now, String::new()),
                    Heard::Note(note, age) => ("message", now - age.as_secs(), note),
                    Heard::Alive if spoke.elapsed() < Duration::from_secs(5) => return true,
                    Heard::Alive => ("keepalive", now, String::new()),
                };
                spoke = Instant::now();
                writeln!(out, "{}", serde_json::json!({ "time": at, "event": event, "message": note })).is_ok()
            });
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_board_that_is_full_for_today_says_so() {
        let ntfy = Ntfy::new(&testing::serve(2), "test");
        ntfy.publish("one", "a").unwrap();
        ntfy.publish("one", "b \"ö\"").unwrap();
        assert_eq!(ntfy.publish("one", "c").unwrap_err().kind(), io::ErrorKind::QuotaExceeded);
        let mut seen = Vec::new();
        ntfy.listen("one", &mut |h| {
            if let Heard::Note(n, age) = h {
                assert!(age < Duration::from_secs(5));
                seen.push(n);
            }
            seen.len() < 2
        }).unwrap();
        assert_eq!(seen, ["a", "b \"ö\""]);
        assert_ne!(Ntfy::new("http://127.0.0.1:9", "test").publish("one", "a").unwrap_err().kind(), io::ErrorKind::QuotaExceeded);
    }

    #[test]
    fn lines_of_the_board() {
        let (event, at, note) = read_line(r#"{"id":"a","time":1700000000,"event":"message","topic":"t","message":"abc"}"#).unwrap();
        assert_eq!((event.as_str(), at, note.as_str()), ("message", 1_700_000_000, "abc"));
        assert_eq!(read_line(r#"{"time":5,"event":"open"}"#).unwrap().0, "open");
        assert!(read_line("garbage").is_none() && read_line("{}").is_none());
    }

    #[test]
    fn a_line_without_an_end_is_not_collected() {
        let mut from = io::Cursor::new(b"one\r\n\ntwo".to_vec());
        assert_eq!(next_line(&mut from).unwrap().as_deref(), Some("one"));
        assert_eq!(next_line(&mut from).unwrap().as_deref(), Some(""));
        assert_eq!(next_line(&mut from).unwrap().as_deref(), Some("two"));
        assert_eq!(next_line(&mut from).unwrap(), None);
        assert!(next_line(&mut io::BufReader::new(io::repeat(b'x'))).is_err());
    }

    #[test]
    fn the_board_keeps_topics_apart_and_tells_what_was_there_before() {
        let b = Board::default();
        b.publish("one", "before").unwrap();
        b.publish("two", "not for us").unwrap();
        let b2 = b.clone();
        let t = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(80));
            b2.publish("one", "after").unwrap();
        });
        let mut seen = Vec::new();
        b.listen("one", &mut |h| {
            if let Heard::Note(n, _) = h {
                seen.push(n);
            }
            seen.len() < 2
        }).unwrap();
        t.join().unwrap();
        assert_eq!(seen, ["before", "after"]);
        b.down.store(true, Ordering::SeqCst);
        assert!(b.publish("one", "x").is_err() && b.listen("one", &mut |_| true).is_err());
    }
}
