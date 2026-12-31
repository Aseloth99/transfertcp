//! What a pair does while it is up. New connections take the newest tunnel. When that one goes over the server, the two
//! keep trying quietly whether a direct way opens by now; they talk about it inside the tunnel, the board hears nothing of
//! it. What is on its way stays on the old tunnel to its end: no file is cut off. The old way stays until the new one has
//! held for a while; if that breaks or falls silent, the old one is there at once.

use crate::keys::{Side, random};
use crate::line::{TICK, Watch};
use crate::link::{Ears, Meeting, Note, Road, hex};
use crate::tunnel::{ANEW, BYE, MOVED, Tunnel, Words, answers, first, read_words, talk, write_words};
use quinn::{Connection, ConnectionError, RecvStream, SendStream, VarInt};
use serde::{Deserialize, Serialize};
use std::io;
use std::net::Ipv4Addr;
use std::sync::atomic::{AtomicU16, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};
use tokio::net::TcpListener;
use tokio::sync::{Notify, Semaphore, mpsc};
use tokio::task::JoinSet;
use tokio::time::{sleep, timeout};

/// How long the old way is left alone, with nothing on it, before it is closed.
const QUIET: Duration = Duration::from_secs(5);
/// With two of them, how often we ask the new one whether it is still there,
const CHECK: Duration = Duration::from_secs(5);
/// and how often we look at all.
const LOOK: Duration = Duration::from_secs(1);
/// One whole try: our addresses, the other side's, the opening.
const TRY: Duration = Duration::from_secs(45);
/// The other side has its own addresses to find out first.
const HEAR: Duration = Duration::from_secs(12);
/// So many tunnels at most; a third one only while a broken one has not been noticed yet.
const MOST: usize = 3;

/// What the two programs say to each other inside the tunnel.
#[derive(Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Talk {
    /// "These are my addresses now"; the answer is the same.
    Way(Note),
    /// "Have you got the server's word for me?"
    Want,
    /// Here it is.
    Word(String),
}

impl Talk {
    async fn read(from: &mut RecvStream) -> io::Result<Talk> {
        Ok(serde_json::from_slice(&timeout(HEAR, read_words(from)).await??)?)
    }

    async fn write(&self, to: &mut SendStream) -> io::Result<()> {
        write_words(to, &serde_json::to_vec(self)?).await
    }

    async fn say(&self, line: &Connection) -> io::Result<RecvStream> {
        talk(line, &serde_json::to_vec(self)?).await
    }
}

pub(crate) struct Held {
    pub tunnel: Tunnel,
    pub road: Road,
    since: Instant,
}

impl Held {
    pub fn new(tunnel: Tunnel, road: Road) -> Held {
        Held { tunnel, road, since: Instant::now() }
    }
}

/// What stays the same while the way changes.
pub(crate) struct House<'a> {
    pub meeting: &'a Arc<Meeting>,
    pub door: &'a TcpListener,
    pub own: Ipv4Addr,
    /// The port our program listens on.
    pub program: &'a AtomicU16,
    /// The word of the server is new here, or the other computer is the user's own now.
    pub news: &'a Notify,
    /// How often a direct way was looked for in vain.
    pub tries: &'a Arc<AtomicUsize>,
    /// The tunnel new connections take.
    pub now: &'a Mutex<Connection>,
    pub on: &'a (dyn Fn(Road, Duration) + Sync),
}

async fn any(lines: &[Held]) -> (usize, Result<Words, ConnectionError>) {
    let mut all: Vec<_> = lines.iter().map(|h| Box::pin(h.tunnel.line.accept_bi())).collect();
    std::future::poll_fn(|cx| {
        for (i, one) in all.iter_mut().enumerate() {
            if let std::task::Poll::Ready(came) = one.as_mut().poll(cx) {
                return std::task::Poll::Ready((i, came));
            }
        }
        std::task::Poll::Pending
    }).await
}

impl House<'_> {
    fn newest(&self, lines: &[Held]) {
        if let Some(h) = lines.last() {
            *self.now.lock().unwrap_or_else(PoisonError::into_inner) = h.tunnel.line.clone();
            (self.on)(h.road, h.tunnel.line.rtt());
        }
    }

    /// Carries connections until no tunnel is left, or the other side says goodbye. `lines`: the newest last, never empty.
    pub async fn carry(&self, lines: &mut Vec<Held>) -> ConnectionError {
        let m = self.meeting;
        let (word, mut words) = mpsc::channel::<Words>(4);
        let (found, mut founds) = mpsc::channel::<(Tunnel, Road)>(1);
        let one = Arc::new(Semaphore::new(1));
        // ends with us
        let mut work = JoinSet::new();
        // the tunnel over the server that is being looked beyond
        let mut beyond = None;
        let mut quiet: Option<Instant> = None;
        let mut checked = Instant::now();
        if let Some(h) = lines.last() && m.share.wants() {
            work.spawn(want(m.clone(), h.tunnel.line.clone()));
        }
        loop {
            while work.try_join_next().is_some() {}
            if let Some(h) = lines.last() && m.side == Side::A && h.road == Road::Relay && beyond != Some(h.tunnel.line.stable_id()) {
                beyond = Some(h.tunnel.line.stable_id());
                work.spawn(look(m.clone(), h.tunnel.line.clone(), self.tries.clone(), found.clone()));
            }
            if lines.len() > 1 && lines[0].tunnel.busy() {
                quiet = None;
            } else if lines.len() > 1 {
                quiet.get_or_insert_with(Instant::now);
            }
            if lines.len() > 1 && checked.elapsed() > CHECK {
                let new = &lines[lines.len() - 1];
                if answers(&new.tunnel.line).await {
                    // one side alone lets go of the old way, and only when the other one is surely on the new
                    if m.side == Side::A && new.since.elapsed() > m.env.held && quiet.is_some_and(|q| q.elapsed() > QUIET) {
                        let old = lines.remove(0);
                        tokio::spawn(async move { old.tunnel.close(MOVED).await });
                        quiet = None;
                    }
                } else if answers(&lines[0].tunnel.line).await {
                    // Silent: until it speaks again or is over, new connections go the other way. (What is on it may still arrive.)
                    log::info!("link: {:?} is silent, on over {:?}", new.road, lines[0].road);
                    lines.rotate_left(1);
                    (quiet, beyond) = (None, None);
                    self.newest(lines);
                }
                checked = Instant::now();
            }
            let came = first(first(any(lines), self.door.accept()), first(first(founds.recv(), words.recv()), self.news.notified()));
            let came = if lines.len() > 1 {
                let Ok(came) = timeout(LOOK, came).await else { continue };
                came
            } else {
                came.await
            };
            match came {
                Ok(Ok((i, Ok(stream)))) => lines[i].tunnel.serve(stream, self.own, self.program.load(Ordering::SeqCst), word.clone()),
                Ok(Ok((i, Err(gone)))) => {
                    let old = lines.remove(i);
                    if old.road != Road::Relay && old.since.elapsed() > m.env.held {
                        self.tries.store(0, Ordering::SeqCst);
                    }
                    let parted = matches!(&gone, ConnectionError::ApplicationClosed(c) if [BYE, ANEW].map(VarInt::from_u32).contains(&c.error_code));
                    // (one that was found at this very moment)
                    if lines.is_empty() && let Ok((tunnel, road)) = founds.try_recv() {
                        lines.push(Held::new(tunnel, road));
                    }
                    if parted || lines.is_empty() {
                        return gone;
                    }
                    log::info!("link: {:?} is over ({gone}), on over {:?}", old.road, lines[lines.len() - 1].road);
                    if i == lines.len() {
                        beyond = None;
                        self.newest(lines);
                    }
                }
                Ok(Err(Ok((tcp, _)))) => if let Some(h) = lines.last() {
                    h.tunnel.enter(tcp);
                },
                Ok(Err(Err(_))) => sleep(Duration::from_millis(50)).await,
                Err(Ok(Ok(Some((tunnel, road))))) => {
                    log::info!("link: a better way: {road:?}, {} ms", tunnel.line.rtt().as_millis());
                    lines.push(Held::new(tunnel, road));
                    (quiet, checked) = (None, Instant::now());
                    self.newest(lines);
                }
                Err(Ok(Err(Some(stream)))) => if work.len() < 8 {
                    work.spawn(heard(m.clone(), stream, (lines.len() < MOST).then(|| one.clone()), found.clone()));
                },
                Err(Err(())) => if let Some(h) = lines.last() {
                    let (m, line) = (m.clone(), h.tunnel.line.clone());
                    if let Some(word) = m.share.word() {
                        work.spawn(async move { _ = Talk::Word(word).say(&line).await });
                    } else if m.share.wants() {
                        work.spawn(want(m, line));
                    }
                },
                // (we hold the senders ourselves)
                Err(Ok(Ok(None) | Err(None))) => {}
            }
        }
    }
}

/// Asks the other computer for the server's word.
async fn want(m: Arc<Meeting>, line: Connection) {
    if let Ok(mut from) = Talk::Want.say(&line).await
        && let Ok(Talk::Word(word)) = Talk::read(&mut from).await
    {
        m.share.take(word);
    }
}

/// Looks for a direct way from time to time, and at once when our network changed. Ends with the first one.
async fn look(m: Arc<Meeting>, line: Connection, tries: Arc<AtomicUsize>, found: mpsc::Sender<(Tunnel, Road)>) {
    let mut watch = Watch::new(m.env.locals);
    loop {
        let Some(pause) = m.env.again.get(tries.load(Ordering::SeqCst)).or(m.env.again.last()) else { return };
        let due = Instant::now() + *pause;
        while Instant::now() < due {
            let step = TICK.min(due.saturating_duration_since(Instant::now()));
            sleep(step).await;
            if watch.moved(step) {
                tries.store(0, Ordering::SeqCst);
                // the new network needs a moment
                sleep(Duration::from_secs(2)).await;
                break;
            }
        }
        tries.fetch_add(1, Ordering::SeqCst);
        match timeout(TRY, ask(&m, &line)).await {
            Ok(Ok(way)) => {
                _ = found.send(way).await;
                return;
            }
            Ok(Err(e)) if e.kind() == io::ErrorKind::UnexpectedEof => {
                log::info!("link: the program over there does not look for better ways yet");
                return;
            }
            Ok(Err(e)) => log::info!("link: no direct way yet: {e}"),
            Err(_) => log::info!("link: no direct way yet: it took too long"),
        }
        // (the try was no sleep)
        watch.awake();
    }
}

async fn ask(m: &Meeting, line: &Connection) -> io::Result<(Tunnel, Road)> {
    let ears = Ears::open(&m.env).await?;
    let own = m.note(&ears, &hex(&random::<16>()), "");
    let mut from = Talk::Way(own.clone()).say(line).await?;
    match Talk::read(&mut from).await? {
        Talk::Way(their) if their.fair(m.side) && their.to == own.id => m.straight(ears, &own, &their).await,
        _ => Err(io::ErrorKind::InvalidData.into()),
    }
}

/// The other program says something. `one`: only one try at a time; `None`: no more tunnels at the moment.
async fn heard(m: Arc<Meeting>, (mut to, mut from): Words, one: Option<Arc<Semaphore>>, found: mpsc::Sender<(Tunnel, Road)>) {
    match Talk::read(&mut from).await {
        Ok(Talk::Want) => if let Some(word) = m.share.word() {
            _ = Talk::Word(word).write(&mut to).await;
        },
        Ok(Talk::Word(word)) => _ = m.share.take(word),
        Ok(Talk::Way(their)) if their.fair(m.side) => {
            let ears = match one.map(Semaphore::try_acquire_owned) {
                Some(Ok(one)) => timeout(HEAR, Ears::open(&m.env)).await.ok().and_then(Result::ok).map(|ears| (one, ears)),
                _ => None,
            };
            // (a stream that simply ends would say that we do not know the question)
            let Some((_one, ears)) = ears else {
                _ = to.reset(VarInt::from_u32(1));
                return;
            };
            let answer = async {
                let own = m.note(&ears, &hex(&random::<16>()), &their.id);
                Talk::Way(own.clone()).write(&mut to).await?;
                m.straight(ears, &own, &their).await
            };
            match timeout(TRY, answer).await {
                Ok(Ok(way)) => _ = found.send(way).await,
                Ok(Err(e)) => log::info!("link: no direct way yet: {e}"),
                Err(_) => {}
            }
        }
        Ok(Talk::Way(_)) => {}
        Err(e) => log::debug!("link: not understood: {e}"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::keys::{Keys, Secret};
    use crate::link::share_of_nobody;
    use crate::tunnel::Way;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpStream;

    async fn two(m: &[Arc<Meeting>; 2]) -> [Tunnel; 2] {
        let s: Vec<_> = (0..2).map(|_| std::net::UdpSocket::bind("127.0.0.1:0").unwrap()).collect();
        let at: Vec<_> = s.iter().map(|s| s.local_addr().unwrap()).collect();
        let mut all = s.into_iter().zip([at[1], at[0]]).zip(m.clone()).map(|((socket, to), m)| tokio::spawn(async move {
            Tunnel::open(Way { socket, to }, &m.keys, m.side, &m.env.papers, Duration::from_secs(5)).await.unwrap()
        }));
        let (a, b) = (all.next().unwrap(), all.next().unwrap());
        [a.await.unwrap(), b.await.unwrap()]
    }

    /// One that was found and breaks: what goes over the old one still does, new connections go there again.
    #[test]
    fn a_new_way_that_breaks_leaves_the_old_one() {
        let rt = tokio::runtime::Runtime::new().unwrap();
        rt.block_on(async {
            let board = crate::rendezvous::Board::default();
            let env = crate::testing::env(&board, "");
            let keys = Arc::new(Keys::of(&Secret([3; 32])));
            let m = [Side::A, Side::B].map(|side| Arc::new(Meeting { env: env.clone(), keys: keys.clone(), side, share: share_of_nobody(&env) }));
            let program = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let port = program.local_addr().unwrap().port();
            tokio::spawn(async move {
                while let Ok((mut s, _)) = program.accept().await {
                    tokio::spawn(async move {
                        let (mut r, mut w) = s.split();
                        _ = tokio::io::copy(&mut r, &mut w).await;
                    });
                }
            });
            let ([a1, b1], [a2, b2]) = (two(&m).await, two(&m).await);
            let (doors, mut ends, mut lines, mut roads) = (Mutex::new(Vec::new()), Vec::new(), Vec::new(), Vec::new());
            for (m, old, new) in [(m[0].clone(), a1, a2), (m[1].clone(), b1, b2)] {
                let door = TcpListener::bind("127.0.0.1:0").await.unwrap();
                doors.lock().unwrap().push(door.local_addr().unwrap());
                lines.push((old.line.clone(), new.line.clone()));
                let (say, road) = mpsc::unbounded_channel();
                roads.push(road);
                ends.push(tokio::spawn(async move {
                    let now = Mutex::new(new.line.clone());
                    let (program, news, tries) = (AtomicU16::new(port), Notify::new(), Arc::new(AtomicUsize::new(3)));
                    let on = move |road, _| _ = say.send(road);
                    let house = House { meeting: &m, door: &door, own: Ipv4Addr::new(127, 77, 50, 1), program: &program, news: &news, tries: &tries, now: &now, on: &on };
                    let gone = house.carry(&mut vec![Held::new(old, Road::Relay), Held::new(new, Road::Near)]).await;
                    assert_eq!(tries.load(Ordering::SeqCst), 3, "it did not hold");
                    gone
                }));
            }
            let door = doors.lock().unwrap()[0];
            let echo = |s: TcpStream| async move {
                let mut s = s;
                s.write_all(b"there and back").await.unwrap();
                let mut b = [0; 14];
                timeout(Duration::from_secs(5), s.read_exact(&mut b)).await.expect("in time").unwrap();
                assert_eq!(&b, b"there and back");
                s
            };
            let on_new = echo(TcpStream::connect(door).await.unwrap()).await;
            assert!(lines[0].1.stats().frame_tx.stream > lines[0].0.stats().frame_tx.stream);
            // the new way breaks
            lines[0].1.close(VarInt::from_u32(9), b"");
            for road in &mut roads {
                assert_eq!(timeout(Duration::from_secs(5), road.recv()).await.expect("in time"), Some(Road::Relay));
            }
            let mut on_new = on_new;
            assert_eq!(timeout(Duration::from_secs(5), on_new.read(&mut [0; 1])).await.expect("in time").unwrap_or(0), 0, "what went over it hears so");
            echo(TcpStream::connect(door).await.unwrap()).await;
            assert!(ends.iter().all(|e| !e.is_finished()));
            // the last one: over, on both sides
            lines[1].0.close(VarInt::from_u32(BYE), b"");
            for e in ends {
                timeout(Duration::from_secs(5), e).await.expect("in time").unwrap();
            }
        });
        rt.shutdown_background();
    }

    /// The new way falls silent without an end (a firewall that thought better of it): new connections go the old way soon,
    /// long before the line is given up.
    #[test]
    fn a_new_way_that_falls_silent_is_left() {
        let rt = tokio::runtime::Runtime::new().unwrap();
        rt.block_on(async {
            let mut env = crate::testing::env(&crate::rendezvous::Board::default(), "");
            env.held = Duration::ZERO;
            let keys = Arc::new(Keys::of(&Secret([6; 32])));
            let m = [Side::A, Side::B].map(|side| Arc::new(Meeting { env: env.clone(), keys: keys.clone(), side, share: share_of_nobody(&env) }));
            let [old, far] = two(&m).await;
            // the other end of the new one lives in a runtime of its own, which stops without a word
            let other = tokio::runtime::Runtime::new().unwrap();
            let sockets: Vec<_> = (0..2).map(|_| std::net::UdpSocket::bind("127.0.0.1:0").unwrap()).collect();
            let at: Vec<_> = sockets.iter().map(|s| s.local_addr().unwrap()).collect();
            let mut sockets = sockets.into_iter();
            let (here, there, b) = (sockets.next().unwrap(), sockets.next().unwrap(), m[1].clone());
            let to = at[0];
            let gone = other.spawn(async move { Tunnel::open(Way { socket: there, to }, &b.keys, b.side, &b.env.papers, Duration::from_secs(5)).await.unwrap() });
            let new = Tunnel::open(Way { socket: here, to: at[1] }, &m[0].keys, m[0].side, &m[0].env.papers, Duration::from_secs(5)).await.unwrap();
            let gone = gone.await.unwrap();
            let line = new.line.clone();
            let door = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let at = door.local_addr().unwrap();
            let (say, mut roads) = mpsc::unbounded_channel();
            let tries = Arc::new(AtomicUsize::new(3));
            let (here, after) = (m[0].clone(), tries.clone());
            let work = tokio::spawn(async move {
                let now = Mutex::new(new.line.clone());
                let (program, news) = (AtomicU16::new(0), Notify::new());
                let on = move |road, _| _ = say.send(road);
                let house = House { meeting: &here, door: &door, own: Ipv4Addr::new(127, 77, 50, 2), program: &program, news: &news, tries: &tries, now: &now, on: &on };
                house.carry(&mut vec![Held::new(old, Road::Relay), Held::new(new, Road::Near)]).await
            });
            other.shutdown_background();
            std::mem::forget(gone);
            assert_eq!(timeout(Duration::from_secs(12), roads.recv()).await.expect("in time"), Some(Road::Relay));
            // a connection made now comes out at the other end of the old one
            let _tcp = TcpStream::connect(at).await.unwrap();
            let came = timeout(Duration::from_secs(5), async {
                loop {
                    let (_, mut from) = far.line.accept_bi().await.unwrap();
                    let mut kind = [0; 1];
                    from.read_exact(&mut kind).await.unwrap();
                    if kind == *b"T" {
                        return;
                    }
                }
            });
            came.await.expect("in time");
            // it had held (for no time at all, here): the next search begins from the start
            line.close(VarInt::from_u32(9), b"");
            for _ in 0..50 {
                if after.load(Ordering::SeqCst) == 0 {
                    break;
                }
                sleep(Duration::from_millis(100)).await;
            }
            assert_eq!(after.load(Ordering::SeqCst), 0);
            assert!(!work.is_finished());
        });
        rt.shutdown_background();
    }

    /// Versions before close a stream they do not know: nobody asks them again.
    #[test]
    fn a_program_that_does_not_know_the_question_is_not_asked_again() {
        let rt = tokio::runtime::Runtime::new().unwrap();
        rt.block_on(async {
            let mut env = crate::testing::env(&crate::rendezvous::Board::default(), "");
            env.again = const { &[Duration::from_millis(100)] };
            let keys = Arc::new(Keys::of(&Secret([4; 32])));
            let m = [Side::A, Side::B].map(|side| Arc::new(Meeting { env: env.clone(), keys: keys.clone(), side, share: share_of_nobody(&env) }));
            let [a, b] = two(&m).await;
            let asked = tokio::spawn(async move {
                let mut n = 0;
                while let Ok(Ok((_to, mut from))) = timeout(Duration::from_secs(2), b.line.accept_bi()).await {
                    let mut kind = [0; 1];
                    from.read_exact(&mut kind).await.unwrap();
                    assert_eq!(kind, *b"W");
                    n += 1;
                }
                n
            });
            let (found, mut founds) = mpsc::channel(1);
            timeout(Duration::from_secs(10), look(m[0].clone(), a.line.clone(), Arc::default(), found)).await.expect("it gives up");
            assert!(founds.try_recv().is_err());
            assert_eq!(asked.await.unwrap(), 1);
        });
        rt.shutdown_background();
    }
}
