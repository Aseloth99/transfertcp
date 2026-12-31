//! Keeps one pair together: leaves a note, hears the other side's, opens the way, holds the tunnel, and begins again when
//! it breaks. The board is asked for as little as possible: one note when we come, and then only when something happens.

use crate::keys::{Keys, Secret, Side, random};
use crate::line::{FRESH, Line, TICK, Watch, publish};
use crate::punch::{CandKind, Candidate, PunchState, PunchStats, Puncher, order, short_nonce};
use crate::relay::{self, Refused, Server};
use crate::rendezvous::Rendezvous;
use crate::stun;
use crate::tunnel::{ANEW, BYE, Papers, Tunnel, Way, answers, first};
use crate::ways::{Held, House};
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::io;
use std::net::{IpAddr, Ipv4Addr, SocketAddr, SocketAddrV4};
use std::sync::{Arc, Mutex, PoisonError};
use std::sync::atomic::{AtomicBool, AtomicU16, AtomicUsize, Ordering};
use std::time::{Duration, Instant};
use tokio::net::{TcpListener, UdpSocket};
use tokio::sync::Notify;
use tokio::time::{sleep, timeout};

/// What the program gives us; the same for all pairs.
#[derive(Clone)]
pub struct Env {
    pub board: Arc<dyn Rendezvous>,
    /// "host:port", the first one's answer counts.
    pub stun: Vec<String>,
    /// The way over a server; without its word there is none.
    pub relay: Arc<Server>,
    pub udp: fn(Ipv4Addr, u16) -> io::Result<std::net::UdpSocket>,
    /// Our addresses with their prefix length.
    pub locals: fn() -> Vec<(Ipv4Addr, u8)>,
    /// Unspecified in the program; the loopback in tests.
    pub host: Ipv4Addr,
    pub papers: Papers,
    /// One for the whole program.
    pub budget: Arc<Budget>,
    /// The pauses between the tries to get from the server to a direct way; the last one again and again (`AGAIN`).
    pub again: &'static [Duration],
    /// A way that has stood this long will hold (`HELD`).
    pub held: Duration,
}

/// The first one soon: over the board the two begin some seconds apart, inside the tunnel at the same moment.
pub const AGAIN: &[Duration] = &[Duration::from_secs(30), Duration::from_secs(300), Duration::from_secs(1200), Duration::from_secs(3600)];

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Road {
    /// The same network, or two networks behind one router.
    Near,
    /// Through both routers.
    Direct,
    /// Over the server.
    Relay,
}

/// Why it did not work; the program has a sentence for each.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Trouble {
    /// The board cannot be reached: no internet, or it is blocked.
    Board,
    /// It takes no more notes from this network today.
    Full,
    /// Nobody answered.
    Nobody,
    /// Both networks let no UDP out, and there was no way over the server.
    Udp,
    /// Only ours does not,
    UdpHere,
    /// or only the other one.
    UdpThere,
    /// Our packets do not get through in one direction.
    OneWay,
    /// Both routers give every destination another port.
    Routers,
    /// Only ours does: nobody can tell where our packets will come from.
    RoutersHere,
    /// Only the other one.
    RoutersThere,
    /// Found each other, but no packet arrived.
    Blocked,
    /// The way was there, but the tunnel did not come up.
    Tunnel,
    /// No direct way. Over the server there would be one, but only the other side has its word.
    WordHere,
    /// The same, and only we have it.
    WordThere,
    /// The server does not know our word.
    WordWrong,
    /// The server passes nothing on at the moment: switched off,
    RelayOff,
    /// or it has no room.
    RelayFull,
    /// It was asked too often; it hears us again in a few minutes.
    RelayBusy,
    /// We were at the server, the other side did not come: its word is wrong, or its network does not let it.
    RelayAlone,
    /// The first meeting: somebody shows a code there, but another one.
    Wrong,
    /// Too many codes were tried on ours; it is over.
    Burned,
    /// The other side was there, and then it was not: it may count us as paired.
    Broken,
    /// Too many asked today; the notes left are for the pairs.
    Many,
}

impl Trouble {
    pub(crate) fn of_board(e: &io::Error) -> Trouble {
        if e.kind() == io::ErrorKind::QuotaExceeded { Trouble::Full } else { Trouble::Board }
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum State {
    /// The other side is not there; we listen.
    Waiting,
    Connecting,
    /// `door`: connections made there come out at the other side's program.
    Up { road: Road, door: SocketAddrV4, delay: Duration },
    /// We try again by ourselves.
    Failed(Trouble),
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub(crate) struct Note {
    v: u8,
    side: Side,
    /// Of this try; 32 hex digits.
    pub id: String,
    /// The other side's `id` this one answers; empty: "I am here".
    #[serde(default)]
    pub to: String,
    at: Vec<Candidate>,
    #[serde(default)]
    stun: bool,
    #[serde(default)]
    varies: bool,
    #[serde(default)]
    relay: bool,
    /// The server's word is welcome: the other computer is the user's own as well, and there is none here.
    #[serde(default)]
    wants: bool,
    /// Here it is. (The note is sealed with the pair's secret, like all of them.)
    #[serde(default, skip_serializing_if = "Option::is_none")]
    word: Option<String>,
}

impl Note {
    /// One the side `own` can do something with.
    pub fn fair(&self, own: Side) -> bool {
        self.v == VERSION && self.side != own && self.id.len() == 32 && self.at.len() <= 16
    }
}

/// What lies at the pair's place on the board.
#[derive(Serialize, Deserialize)]
#[serde(untagged)]
enum Said {
    Note(Note),
    /// The server's word alone, for a side that asked for it in its answer. (Versions before do not know this one.)
    Word { v: u8, side: Side, give: String },
}

/// The word of the way over the server, between two computers of the same user. Neither gives nor takes it when the user has
/// not said that here.
#[derive(Clone)]
pub(crate) struct Share {
    relay: Arc<Server>,
    mine: Arc<AtomicBool>,
    gift: Gift,
}

impl Share {
    pub fn wants(&self) -> bool {
        self.mine.load(Ordering::SeqCst) && self.relay.wants()
    }

    pub fn word(&self) -> Option<String> {
        self.mine.load(Ordering::SeqCst).then(|| self.relay.good_word())?
    }

    /// It came; whether it was welcome.
    pub fn take(&self, word: String) -> bool {
        let welcome = self.wants() && relay::is_word(&word) && !self.relay.has_refused(&word);
        if welcome {
            (self.gift)(word);
        }
        welcome
    }
}

#[cfg(test)]
pub(crate) fn share_of_nobody(env: &Env) -> Share {
    Share { relay: env.relay.clone(), mine: Arc::default(), gift: Arc::new(|_| ()) }
}

const VERSION: u8 = 1;
const ANSWER_WAIT: Duration = Duration::from_secs(20);
const STUN_WAIT: Duration = Duration::from_millis(1500);
const STUN_AGAIN: Duration = Duration::from_millis(400);
const SHAKE: Duration = Duration::from_secs(9);
const RELAY_WAIT: Duration = Duration::from_secs(20);
/// "I am here" without an answer: again after this long, in case a note was lost.
const REMIND: Duration = Duration::from_secs(1800);
/// After trouble: the pauses before the next try.
const PAUSES: [Duration; 6] = [Duration::from_secs(2), Duration::from_secs(10), Duration::from_secs(45), Duration::from_secs(180), Duration::from_secs(600), REMIND];
/// A tunnel that broke sooner than this counts as trouble as well. (Some firewalls let a new way be for half a minute.)
pub const HELD: Duration = Duration::from_secs(60);
const DAY: Duration = Duration::from_secs(86_400);
/// Notes a day at most, all pairs together: the board gives every address 250. By ourselves, as answers, and when the
/// user asked for it.
const CALLS: usize = 180;
const ANSWERS: usize = 215;
const WISHES: usize = 240;
/// Answers to people with a code a day. Everybody can ask there, and must not use up what the pairs need.
const STRANGERS: usize = 60;
/// Answers to one pair a day: a broken program over there must not use up what the others need.
const ANSWERS_ONE: usize = 100;
/// Notes from before the tunnel may still come in for this long.
const SETTLED: Duration = Duration::from_secs(4);

pub(crate) fn hex(b: &[u8]) -> String {
    b.iter().map(|x| format!("{x:02x}")).collect()
}

fn micros() -> u64 {
    static START: std::sync::LazyLock<Instant> = std::sync::LazyLock::new(Instant::now);
    START.elapsed().as_micros() as u64
}

// ----------------------------------------------------------------------------------------------- the notes

/// What the other side writes, each note once.
struct Inbox {
    line: Line<Said>,
    env: Env,
    keys: Arc<Keys>,
    share: Share,
    /// The server's word came, and nothing was made of it yet.
    got: bool,
    seen: VecDeque<String>,
    /// "I am here" that came while we were busy with an earlier one.
    later: Option<(Note, Instant)>,
}

impl Inbox {
    fn new(m: &Meeting) -> Inbox {
        let (k, side) = (m.keys.clone(), m.side);
        let line = Line::new(&m.env.board, &m.keys.topic, move |text| {
            serde_json::from_slice(&k.open(text)?).ok().filter(|said| match said {
                Said::Note(n) => n.fair(side),
                Said::Word { v, side: by, .. } => *v == VERSION && *by != side,
            })
        });
        Inbox { line, env: m.env.clone(), keys: m.keys.clone(), share: m.share.clone(), got: false, seen: VecDeque::new(), later: None }
    }

    /// The next note not seen before. A new line brings the last two minutes again. The server's word is taken in passing.
    async fn next(&mut self) -> (Note, Duration) {
        loop {
            let (said, age) = self.line.next().await;
            let n = match said {
                Said::Note(n) => n,
                Said::Word { give, .. } => {
                    self.got |= age < FRESH && self.share.take(give);
                    continue;
                }
            };
            let mark = format!("{}{}", n.id, n.to);
            if !self.seen.contains(&mark) {
                self.seen.push_back(mark);
                if self.seen.len() > 64 {
                    self.seen.pop_front();
                }
                if let Some(word) = &n.word {
                    self.got |= age < FRESH && self.share.take(word.clone());
                }
                return (n, age);
            }
        }
    }

    fn seal(&self, said: &Said) -> io::Result<String> {
        Ok(self.keys.seal(&serde_json::to_vec(said)?))
    }

    async fn publish(&self, note: &Note) -> io::Result<()> {
        publish(&self.env.board, &self.keys.topic, &self.seal(&Said::Note(note.clone()))?).await
    }
}

// ----------------------------------------------------------------------------------------------- one try

/// A socket and what the world sees of it.
pub(crate) struct Ears {
    socket: UdpSocket,
    at: Vec<Candidate>,
    stun: bool,
    varies: bool,
}

impl Ears {
    pub async fn open(env: &Env) -> io::Result<Ears> {
        let socket = (env.udp)(env.host, 0)?;
        socket.set_nonblocking(true)?;
        let socket = UdpSocket::from_std(socket)?;
        let port = socket.local_addr()?.port();
        let mut at: Vec<Candidate> = (env.locals)().into_iter().take(6).map(|(ip, _)| Candidate { addr: SocketAddr::new(ip.into(), port), kind: CandKind::Local }).collect();
        let seen = ask_stun(&socket, &env.stun).await;
        if let Some(m) = seen.first()
            && !at.iter().any(|c| c.addr == *m)
        {
            at.push(Candidate { addr: *m, kind: CandKind::Reflexive });
        }
        Ok(Ears { socket, at, stun: !seen.is_empty(), varies: seen.windows(2).any(|w| w[0] != w[1]) })
    }
}

/// Our public address as each server sees it, in the servers' order.
async fn ask_stun(socket: &UdpSocket, servers: &[String]) -> Vec<SocketAddr> {
    let mut asked: Vec<(SocketAddr, [u8; 12], Option<SocketAddr>)> = Vec::new();
    for s in servers {
        if let Ok(Ok(all)) = timeout(Duration::from_secs(3), tokio::net::lookup_host(s.as_str())).await
            && let Some(a) = all.into_iter().find(SocketAddr::is_ipv4)
        {
            asked.push((a, random(), None));
        }
    }
    let end = Instant::now() + STUN_WAIT;
    let mut again = Instant::now();
    let mut b = [0u8; 1500];
    while asked.iter().any(|a| a.2.is_none()) && Instant::now() < end {
        if Instant::now() >= again {
            for a in asked.iter().filter(|a| a.2.is_none()) {
                _ = socket.send_to(&stun::binding_request(&a.1), a.0).await;
            }
            again += STUN_AGAIN;
        }
        let wait = again.min(end).saturating_duration_since(Instant::now()).max(Duration::from_millis(1));
        match timeout(wait, socket.recv_from(&mut b)).await {
            Ok(Ok((n, from))) => {
                if let Some(a) = asked.iter_mut().find(|a| a.0 == from && a.2.is_none()) {
                    a.2 = stun::parse_response(&b[..n], &a.1).filter(SocketAddr::is_ipv4);
                }
            }
            Ok(Err(_)) => sleep(Duration::from_millis(20)).await,
            Err(_) => {}
        }
    }
    asked.into_iter().filter_map(|a| a.2).collect()
}

async fn punch(socket: &UdpSocket, mut p: Puncher) -> (PunchState, PunchStats) {
    let mut b = [0u8; 1500];
    loop {
        for (to, packet) in p.poll(micros()) {
            _ = socket.send_to(&packet, to).await;
        }
        match p.state(micros()) {
            PunchState::Running => {}
            s => return (s, p.stats),
        }
        let wait = Duration::from_micros(p.next_wake().saturating_sub(micros()).max(1_000));
        match timeout(wait, socket.recv_from(&mut b)).await {
            Ok(Ok((n, from))) => {
                if let Some((to, answer)) = p.on_packet(micros(), from, &b[..n]) {
                    _ = socket.send_to(&answer, to).await;
                }
            }
            Ok(Err(_)) => sleep(Duration::from_millis(10)).await,
            Err(_) => {}
        }
    }
}

pub(crate) struct Meeting {
    pub env: Env,
    pub keys: Arc<Keys>,
    pub side: Side,
    pub share: Share,
}

impl Meeting {
    fn puncher(&self, own: &Note, their: &Note) -> Puncher {
        Puncher::new(self.keys.probe.clone(), short_nonce(&own.id), short_nonce(&their.id), order(&their.at, &(self.env.locals)()), micros())
    }

    /// The tunnel through the way that has just opened.
    async fn through(&self, ears: Ears, peer: SocketAddr, kind: CandKind) -> io::Result<(Tunnel, Road)> {
        let road = if kind == CandKind::Local { Road::Near } else { Road::Direct };
        let way = Way { socket: ears.socket.into_std()?, to: peer };
        Ok((Tunnel::open(way, &self.keys, self.side, &self.env.papers, SHAKE).await?, road))
    }

    /// Only the direct way; both have the other's note and begin at this moment.
    pub async fn straight(&self, ears: Ears, own: &Note, their: &Note) -> io::Result<(Tunnel, Road)> {
        if own.at.is_empty() && their.at.is_empty() {
            return Err(io::ErrorKind::AddrNotAvailable.into());
        }
        match punch(&ears.socket, self.puncher(own, their)).await {
            (PunchState::Done { peer, kind }, _) => self.through(ears, peer, kind).await,
            _ => Err(io::ErrorKind::NotConnected.into()),
        }
    }

    /// Both have the other's note: open the way. The other side may only now be answering our own call, when its note that we
    /// went by was from before: then that answer counts.
    async fn go(&self, inbox: &mut Inbox, ears: Ears, own: &Note, their: Note) -> Result<(Tunnel, Road), Trouble> {
        let mut their = their;
        // the server's word goes to a computer of the user's that has none, so that both can go there in this very try
        let mut gave = own.word.is_some();
        if !gave && their.wants && let Some(give) = self.share.word()
            && let Ok(text) = inbox.seal(&Said::Word { v: VERSION, side: self.side, give })
        {
            let (board, topic) = (self.env.board.clone(), self.keys.topic.clone());
            self.env.budget.take();
            gave = true;
            tokio::spawn(async move { publish(&board, &topic, &text).await });
        }
        let (state, stats) = loop {
            let p = self.puncher(own, &their);
            let answer = async {
                loop {
                    let (n, age) = inbox.next().await;
                    if n.to == own.id {
                        return n;
                    }
                    if n.to.is_empty() && age < FRESH {
                        inbox.later = Some((n, Instant::now()));
                    }
                }
            };
            match first(punch(&ears.socket, p), answer).await {
                Ok(done) => break done,
                Err(newer) => their = newer,
            }
        };
        let mut trouble = if stats.heard > 0 && stats.answered == 0 {
            Trouble::OneWay
        } else if !own.stun || !their.stun {
            match (own.stun, their.stun) {
                (false, true) => Trouble::UdpHere,
                (true, false) => Trouble::UdpThere,
                _ => Trouble::Udp,
            }
        } else if own.varies || their.varies {
            match (own.varies, their.varies) {
                (true, false) => Trouble::RoutersHere,
                (false, true) => Trouble::RoutersThere,
                _ => Trouble::Routers,
            }
        } else {
            Trouble::Blocked
        };
        if let PunchState::Done { peer, kind } = state {
            match self.through(ears, peer, kind).await {
                Ok(way) => return Ok(way),
                Err(e) => log::info!("link: the direct way broke off: {e}"),
            }
            trouble = Trouble::Tunnel;
        }
        // (as the notes say it: what one side has got meanwhile from somewhere else, the other does not know yet)
        let got = std::mem::take(&mut inbox.got);
        match ((own.relay || got) && self.env.relay.ready(), their.relay || gave) {
            (true, true) => match self.relay().await {
                Ok(t) => return Ok((t, Road::Relay)),
                Err(e) => {
                    log::info!("link: the relay: {e}");
                    trouble = match Refused::of(&e) {
                        Some(401) => Trouble::WordWrong,
                        Some(404) => Trouble::RelayOff,
                        Some(429) => Trouble::RelayBusy,
                        Some(503) => Trouble::RelayFull,
                        _ if e.kind() == io::ErrorKind::NotConnected => Trouble::RelayAlone,
                        _ => trouble,
                    };
                }
            },
            (false, true) => trouble = Trouble::WordHere,
            (true, false) => trouble = Trouble::WordThere,
            (false, false) => {}
        }
        Err(trouble)
    }

    async fn relay(&self) -> io::Result<Tunnel> {
        let socket = std::net::UdpSocket::bind((Ipv4Addr::LOCALHOST, 0))?;
        let mut r = relay::enter(&self.env.relay, &self.keys.room, self.side, socket.local_addr()?, self.env.papers.crypto.clone()).await?;
        timeout(RELAY_WAIT, r.other.wait_for(|o| *o)).await.map_err(|_| io::ErrorKind::NotConnected)?.map_err(io::Error::other)?;
        let mut t = Tunnel::open(Way { socket, to: r.address }, &self.keys, self.side, &self.env.papers, SHAKE).await?;
        t.keep(r);
        Ok(t)
    }

    pub fn note(&self, ears: &Ears, id: &str, to: &str) -> Note {
        Note { v: VERSION, side: self.side, id: id.into(), to: to.into(), at: ears.at.clone(), stun: ears.stun, varies: ears.varies, relay: self.env.relay.ready(), wants: self.share.wants(), word: None }
    }

    /// Answers a side that is there now.
    async fn answer(&self, inbox: &mut Inbox, their: Note) -> Result<(Tunnel, Road), Trouble> {
        let ears = Ears::open(&self.env).await.map_err(|_| Trouble::Udp)?;
        let word = if their.wants { self.share.word() } else { None };
        let own = Note { word, ..self.note(&ears, &hex(&random::<16>()), &their.id) };
        self.env.budget.take();
        inbox.publish(&own).await.map_err(|e| Trouble::of_board(&e))?;
        self.go(inbox, ears, &own, their).await
    }

    /// Says that we are here and waits for an answer. `found`: there is one.
    async fn call(&self, inbox: &mut Inbox, found: &(dyn Fn() + Sync)) -> Result<(Tunnel, Road), Trouble> {
        let ears = Ears::open(&self.env).await.map_err(|_| Trouble::Udp)?;
        let own = self.note(&ears, &hex(&random::<16>()), "");
        self.env.budget.take();
        inbox.publish(&own).await.map_err(|e| Trouble::of_board(&e))?;
        let end = Instant::now() + ANSWER_WAIT;
        // both may call at the same moment: then B answers, and A waits for that
        let mut also: Option<Note> = None;
        let their = loop {
            let Ok((n, age)) = timeout(end.saturating_duration_since(Instant::now()), inbox.next()).await else { break None };
            if n.to == own.id {
                break Some(n);
            }
            if n.to.is_empty() && age < FRESH {
                also = Some(n);
                if self.side == Side::B {
                    break None;
                }
            }
        };
        if their.is_some() || also.is_some() {
            found();
        }
        match (their, also) {
            (Some(their), _) => self.go(inbox, ears, &own, their).await,
            (None, Some(their)) => {
                let word = if their.wants { self.share.word() } else { None };
                let own = Note { to: their.id.clone(), word, ..own };
                self.env.budget.take();
                inbox.publish(&own).await.map_err(|e| Trouble::of_board(&e))?;
                self.go(inbox, ears, &own, their).await
            }
            (None, None) => Err(Trouble::Nobody),
        }
    }
}

/// What happened in the last 24 hours.
#[derive(Default)]
struct Day(VecDeque<Instant>);

impl Day {
    fn add(&mut self) {
        self.0.push_back(Instant::now());
    }

    fn count(&mut self) -> usize {
        while self.0.front().is_some_and(|t| t.elapsed() > DAY) {
            self.0.pop_front();
        }
        self.0.len()
    }
}

/// The notes of all pairs of this program: the board counts by address, not by pair.
#[derive(Default)]
pub struct Budget {
    out: Mutex<Day>,
    strangers: Mutex<Day>,
    /// Pairs whose other side is not there.
    away: AtomicUsize,
}

impl Budget {
    pub(crate) fn take(&self) {
        self.out.lock().unwrap_or_else(PoisonError::into_inner).add();
    }

    /// An answer to somebody who asks at a code's place; false: no more of them today.
    pub(crate) fn stranger(&self) -> bool {
        let mut day = self.strangers.lock().unwrap_or_else(PoisonError::into_inner);
        let room = day.count() < STRANGERS && self.below(WISHES);
        if room {
            day.add();
        }
        room
    }

    pub(crate) fn below(&self, most: usize) -> bool {
        self.out.lock().unwrap_or_else(PoisonError::into_inner).count() < most
    }

    /// Until we say "I am here" again, in case a note was lost: longer, the more devices are away and the more often
    /// (`quiet`) nobody answered. Whoever comes back says so himself.
    fn reminder(&self, quiet: usize) -> Duration {
        let away = self.away.load(Ordering::SeqCst).div_ceil(3).max(1);
        let quiet = (1 + quiet / 8).min(8);
        (REMIND * (away * quiet) as u32).min(REMIND * 12)
    }
}

/// Counts one pair as away for as long as it is.
struct Away<'a>(&'a Budget, bool);

impl Away<'_> {
    fn set(&mut self, away: bool) {
        match (self.1, away) {
            (false, true) => _ = self.0.away.fetch_add(1, Ordering::SeqCst),
            (true, false) => _ = self.0.away.fetch_sub(1, Ordering::SeqCst),
            _ => {}
        }
        self.1 = away;
    }
}

impl Drop for Away<'_> {
    fn drop(&mut self) {
        self.set(false);
    }
}

// ----------------------------------------------------------------------------------------------- one pair

/// One pair, for as long as this lives.
pub struct Link {
    kick: Arc<Notify>,
    news: Arc<Notify>,
    end: Arc<Notify>,
    work: tokio::task::JoinHandle<()>,
}

/// What the program does with the server's word when it comes from the other computer.
pub type Gift = Arc<dyn Fn(String) + Send + Sync>;

pub struct Pair {
    pub secret: Secret,
    pub side: Side,
    /// The other side's address on this computer's loopback; its door is there, and its connections come from there.
    pub own: Ipv4Addr,
    /// The door's port, if it is free.
    pub port: u16,
    /// The other computer is the user's own as well: the server's word goes there and may come from there.
    pub mine: Arc<AtomicBool>,
    pub gift: Gift,
}

impl Link {
    /// `program`: the port our program listens on. `on` is called with every change.
    pub fn start(on_rt: &tokio::runtime::Handle, env: Env, pair: Pair, program: Arc<AtomicU16>, on: impl Fn(State) + Send + Sync + 'static) -> Link {
        let (kick, news, end) = (Arc::new(Notify::new()), Arc::new(Notify::new()), Arc::new(Notify::new()));
        let work = on_rt.spawn(run(env, pair, program, Tell(Box::new(on), Mutex::default()), (kick.clone(), news.clone(), end.clone())));
        Link { kick, news, end, work }
    }

    /// The server's word or `Pair::mine` changed: what follows from it for the other computer.
    pub fn news(&self) {
        self.news.notify_one();
    }

    /// "Try now".
    pub fn kick(&self) {
        self.kick.notify_one();
    }

    /// Says goodbye; the other side then does not look for us.
    pub async fn stop(self) {
        self.end.notify_one();
        let quick = self.work.abort_handle();
        if timeout(Duration::from_secs(2), self.work).await.is_err() {
            quick.abort();
        }
    }
}

/// Tells every state once.
struct Tell(Box<dyn Fn(State) + Send + Sync>, Mutex<Option<State>>);

impl Tell {
    fn say(&self, s: State) {
        let mut last = self.1.lock().unwrap_or_else(PoisonError::into_inner);
        if last.as_ref() != Some(&s) {
            (self.0)(s.clone());
            *last = Some(s);
        }
    }
}

/// The same port as last time, so that the device stays the same one; a connection that is just ending may still hold it.
async fn open_door(own: Ipv4Addr, port: u16) -> io::Result<(SocketAddrV4, TcpListener)> {
    let mut door = TcpListener::bind((own, port)).await;
    for _ in 0..20 {
        if door.is_ok() {
            break;
        }
        sleep(Duration::from_millis(50)).await;
        door = TcpListener::bind((own, port)).await;
    }
    let door = match door {
        Ok(d) => d,
        Err(_) => TcpListener::bind((own, 0)).await?,
    };
    match door.local_addr()? {
        SocketAddr::V4(at) => Ok((at, door)),
        SocketAddr::V6(_) => Err(io::ErrorKind::AddrNotAvailable.into()),
    }
}

async fn run(env: Env, pair: Pair, program: Arc<AtomicU16>, on: Tell, (kick, news, end): (Arc<Notify>, Arc<Notify>, Arc<Notify>)) {
    let share = Share { relay: env.relay.clone(), mine: pair.mine, gift: pair.gift };
    let meeting = Arc::new(Meeting { env: env.clone(), keys: Arc::new(Keys::of(&pair.secret)), side: pair.side, share });
    let mut inbox = Inbox::new(&meeting);
    let tries = Arc::new(AtomicUsize::new(0));
    let mut away = Away(&env.budget, false);
    away.set(true);
    let mut answered = Day::default();
    let (mut fails, mut quiet) = (0, 0);
    let mut due = Instant::now();
    let mut back: Option<Note> = None;
    // the other side has to hear that we are here now, whatever lies on the board from before
    let mut begin = true;
    on.say(State::Waiting);
    loop {
        // until it is time to call, or the other side does, or something about our network changed
        let mut wish = false;
        let heard = if back.is_some() || std::mem::take(&mut begin) { back.take() } else { match first(first(wait_for(&mut inbox, due), kick.notified()), end.notified()).await {
            Err(()) => return,
            // the user wants it now; the line may be a dead one
            Ok(Err(())) => {
                inbox.line.renew();
                (fails, quiet, wish) = (0, 0, true);
                None
            }
            Ok(Ok(Woken::Note(n))) => Some(n),
            Ok(Ok(Woken::Due)) => None,
            Ok(Ok(Woken::Back)) => {
                (fails, quiet) = (0, 0);
                None
            }
            Ok(Ok(Woken::Changed)) => {
                inbox.line.renew();
                (fails, quiet) = (0, 0);
                tries.store(0, Ordering::SeqCst);
                // the new network needs a moment
                sleep(Duration::from_secs(2)).await;
                None
            }
        } };
        let room = match &heard {
            Some(_) => answered.count() < ANSWERS_ONE && env.budget.below(ANSWERS),
            None => env.budget.below(if wish { WISHES } else { CALLS }),
        };
        if !room {
            log::warn!("link: enough notes for one day");
            if wish {
                on.say(State::Failed(Trouble::Full));
            }
            due = Instant::now() + REMIND;
            continue;
        }
        if heard.is_some() {
            answered.add();
        }
        if wish {
            on.say(State::Connecting);
        }
        let met = {
            let try_it = async {
                match heard {
                    Some(n) => {
                        on.say(State::Connecting);
                        meeting.answer(&mut inbox, n).await
                    }
                    None => meeting.call(&mut inbox, &|| on.say(State::Connecting)).await,
                }
            };
            match first(try_it, end.notified()).await {
                Ok(met) => met,
                Err(()) => return,
            }
        };
        let (tunnel, road) = match met {
            Ok(t) => t,
            Err(Trouble::Nobody) => {
                on.say(State::Waiting);
                fails = 0;
                due = Instant::now() + env.budget.reminder(quiet);
                quiet += 1;
                continue;
            }
            Err(t) => {
                on.say(State::Failed(t));
                due = Instant::now() + PAUSES[fails.min(PAUSES.len() - 1)];
                fails += 1;
                continue;
            }
        };
        let door = match open_door(pair.own, pair.port).await {
            Ok(d) => d,
            Err(e) => {
                log::error!("link: no door on {}: {e}", pair.own);
                tunnel.close(BYE).await;
                on.say(State::Failed(Trouble::Tunnel));
                due = Instant::now() + PAUSES[3];
                continue;
            }
        };
        let up = Instant::now();
        quiet = 0;
        inbox.later = None;
        away.set(false);
        let now = Mutex::new(tunnel.line.clone());
        let up_by = |road, delay| on.say(State::Up { road, door: door.0, delay });
        up_by(road, tunnel.line.rtt());
        let mut lines = vec![Held::new(tunnel, road)];
        // a side that has the tunnel does not say "I am here": it has begun anew, and ours leads nowhere
        let anew = async {
            loop {
                let (n, age) = inbox.next().await;
                // an old note shown again must not end a tunnel that works
                let line = now.lock().unwrap_or_else(PoisonError::into_inner).clone();
                if n.to.is_empty() && age < FRESH && up.elapsed() > SETTLED && !answers(&line).await {
                    return n;
                }
            }
        };
        let house = House { meeting: &meeting, door: &door.1, own: pair.own, program: &program, news: &news, tries: &tries, now: &now, on: &up_by };
        let over = first(first(house.carry(&mut lines), anew), end.notified()).await;
        drop(door.1);
        match over {
            Err(()) => {
                for h in lines.iter().rev() {
                    h.tunnel.close(BYE).await;
                }
                return;
            }
            Ok(Err(note)) => {
                log::info!("link: the other side began anew");
                for h in &lines {
                    h.tunnel.line.close(quinn::VarInt::from_u32(ANEW), b"");
                }
                on.say(State::Waiting);
                back = Some(note);
            }
            Ok(Ok(why)) => {
                let bye = matches!(&why, quinn::ConnectionError::ApplicationClosed(c) if c.error_code == quinn::VarInt::from_u32(BYE));
                log::info!("link: over: {why}");
                for h in &lines {
                    h.tunnel.line.close(quinn::VarInt::from_u32(BYE), b"");
                }
                on.say(State::Waiting);
                // the board's line may have died with the tunnel, without a word
                inbox.line.renew();
                if up.elapsed() > HELD {
                    fails = 0;
                }
                due = Instant::now() + if bye { env.budget.reminder(0) } else { PAUSES[fails.min(PAUSES.len() - 1)] };
                fails += usize::from(!bye);
            }
        }
        away.set(true);
    }
}

enum Woken {
    Note(Note),
    Due,
    /// Another network, or the computer slept.
    Changed,
    /// The board was out of reach for a while.
    Back,
}

/// Also looks every few seconds whether the computer slept or has other addresses now.
async fn wait_for(inbox: &mut Inbox, due: Instant) -> Woken {
    let mut watch = Watch::new(inbox.env.locals);
    loop {
        if let Some((n, _)) = inbox.later.take().filter(|(_, at)| at.elapsed() < FRESH) {
            return Woken::Note(n);
        }
        // the server's word may have come after our try was over
        if inbox.line.missed.swap(false, Ordering::SeqCst) || std::mem::take(&mut inbox.got) {
            return Woken::Back;
        }
        let step = TICK.min(due.saturating_duration_since(Instant::now()));
        match timeout(step, inbox.next()).await {
            Ok((n, age)) if n.to.is_empty() && age < FRESH => return Woken::Note(n),
            Ok(_) => watch.awake(),
            Err(_) if Instant::now() >= due => return Woken::Due,
            Err(_) if watch.moved(step) => return Woken::Changed,
            Err(_) => {}
        }
    }
}

/// The loopback address of a pair: always the same for the same device.
pub fn own_address(id: &str) -> Ipv4Addr {
    let d = ring::digest::digest(&ring::digest::SHA256, id.to_lowercase().as_bytes());
    let part = |i: usize| (u16::from_be_bytes([d.as_ref()[i], d.as_ref()[i + 1]]) % 254 + 1) as u8;
    Ipv4Addr::new(127, 77, part(0), part(2))
}

/// An address of `own_address`: a device over the internet, not one of this network.
pub fn is_own_address(ip: &str) -> bool {
    matches!(ip.parse(), Ok(IpAddr::V4(v)) if v.octets()[..2] == [127, 77])
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn all_pairs_share_what_the_board_allows() {
        let b = Budget::default();
        let mut pairs: Vec<Away> = (0..32).map(|_| Away(&b, false)).collect();
        for away in 1..=pairs.len() {
            pairs[away - 1].set(true);
            let a_day = |quiet| away as u64 * DAY.as_secs() / b.reminder(quiet).as_secs();
            assert!(a_day(0) <= CALLS as u64, "{away} devices: {} notes", a_day(0));
            assert!(a_day(100) <= a_day(0));
        }
        assert_eq!(b.reminder(1000), REMIND * 12);
        pairs.truncate(2);
        assert_eq!((b.away.load(Ordering::SeqCst), b.reminder(0)), (2, REMIND));
        for _ in 0..CALLS {
            assert!(b.below(CALLS));
            b.take();
        }
        // calls by ourselves are over; an answer and the user's own wish still go out
        assert!(!b.below(CALLS) && b.below(ANSWERS) && b.below(WISHES));
        // strangers have a share of their own
        assert_eq!((0..200).filter(|_| b.stranger()).count(), STRANGERS);
    }

    #[test]
    fn the_servers_word_is_taken_only_when_it_is_welcome() {
        let env = crate::testing::env(&crate::rendezvous::Board::default(), "ws://127.0.0.1:9/relay");
        let came = Arc::new(Mutex::new(Vec::new()));
        let (gift, relay) = ({ let came = came.clone(); Arc::new(move |w| came.lock().unwrap().push(w)) }, env.relay.clone());
        let share = Share { relay: relay.clone(), mine: Arc::default(), gift };
        let (old, new) = ("akt_the-old-one", "akt_the-new-one");
        relay.set_word("");
        assert!(!share.take(new.into()) && share.word().is_none(), "not the user's own computer");
        share.mine.store(true, Ordering::SeqCst);
        assert!(!share.take("no word".into()));
        relay.set_word(old);
        assert!(!share.take(new.into()), "there is one");
        assert_eq!(share.word().as_deref(), Some(old));
        // the server has never heard of it: it goes to nobody, a new one is welcome, and the same one is not taken again
        relay.answered(old, false);
        assert!(share.word().is_none() && share.wants() && !share.take(old.into()));
        relay.set_word("");
        assert!(!share.take(old.into()));
        assert!(share.take(new.into()));
        relay.set_shut(true);
        assert!(!share.take(new.into()), "the user took it away");
        assert_eq!(*came.lock().unwrap(), [new]);
    }

    #[test]
    fn a_gap_in_the_line_is_noticed_and_a_stopped_line_ends_soon() {
        let rt = tokio::runtime::Runtime::new().unwrap();
        let board = crate::rendezvous::Board::default();
        let env = crate::testing::env(&board, "");
        let share = share_of_nobody(&env);
        let meeting = Meeting { env, keys: Arc::new(Keys::of(&Secret([7; 32]))), side: Side::A, share };
        rt.block_on(async {
            let mut inbox = Inbox::new(&meeting);
            assert!(timeout(Duration::from_millis(300), wait_for(&mut inbox, Instant::now() + DAY)).await.is_err());
            inbox.line.missed.store(true, Ordering::SeqCst);
            assert!(matches!(wait_for(&mut inbox, Instant::now() + DAY).await, Woken::Back));
            assert!(matches!(wait_for(&mut inbox, Instant::now()).await, Woken::Due));
            // a call that came while we were busy is answered at once, an old one is not
            let note = |id: &str| Note { v: VERSION, side: Side::B, id: id.into(), to: String::new(), at: vec![], stun: false, varies: false, relay: false, wants: false, word: None };
            inbox.later = Some((note("new"), Instant::now()));
            assert!(matches!(wait_for(&mut inbox, Instant::now() + DAY).await, Woken::Note(n) if n.id == "new"));
            inbox.later = Instant::now().checked_sub(FRESH).map(|at| (note("old"), at));
            assert!(matches!(wait_for(&mut inbox, Instant::now()).await, Woken::Due));
            // nothing comes in, but the thread notices that nobody listens any more
            let line = Arc::downgrade(&inbox.line.stop);
            drop(inbox);
            // (a busy computer lets the thread wait)
            for _ in 0..50 {
                sleep(Duration::from_millis(100)).await;
                if line.upgrade().is_none() {
                    return;
                }
            }
            panic!("the line is still open");
        });
    }
}
