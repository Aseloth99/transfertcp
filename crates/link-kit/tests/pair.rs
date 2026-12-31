//! Two ends on this computer: the first meeting, the tunnel, what happens when one goes and comes back, the relay.
use link_kit::keys::{Keys, Secret, Side, new_code, random, read_code};
use link_kit::link::{Env, Link, Pair, Road, State, Trouble};
use link_kit::meet::{self, Met};
use link_kit::rendezvous::{Board, Heard, Rendezvous};
use link_kit::testing::env;
use serde_json::{Value, json};
use std::net::{Ipv4Addr, SocketAddrV4};
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU16, AtomicUsize, Ordering};
use std::time::{Duration, Instant};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::runtime::Handle;
use tokio::sync::watch;
use tokio::time::timeout;

fn live(f: impl Future<Output = ()>) {
    let rt = tokio::runtime::Runtime::new().unwrap();
    rt.block_on(f);
    rt.shutdown_background();
}

/// A program that gives back what it gets, and first says from where it was called.
async fn echo() -> Arc<AtomicU16> {
    let l = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = l.local_addr().unwrap().port();
    tokio::spawn(async move {
        while let Ok((mut s, from)) = l.accept().await {
            tokio::spawn(async move {
                let std::net::IpAddr::V4(ip) = from.ip() else { return };
                s.write_all(&ip.octets()).await.unwrap();
                let (mut r, mut w) = s.split();
                _ = tokio::io::copy(&mut r, &mut w).await;
                _ = w.shutdown().await;
            });
        }
    });
    Arc::new(AtomicU16::new(port))
}

struct End {
    link: Link,
    state: watch::Receiver<State>,
}

fn start(env: &Env, secret: [u8; 32], side: Side, own: Ipv4Addr, program: &Arc<AtomicU16>) -> End {
    start_at(env, secret, side, own, 0, program)
}

fn start_at(env: &Env, secret: [u8; 32], side: Side, own: Ipv4Addr, port: u16, program: &Arc<AtomicU16>) -> End {
    start_as(env, secret, side, own, port, program, false)
}

/// `mine`: the other computer is the user's own; the server's word is taken from it.
fn start_as(env: &Env, secret: [u8; 32], side: Side, own: Ipv4Addr, port: u16, program: &Arc<AtomicU16>, mine: bool) -> End {
    let (tx, state) = watch::channel(State::Waiting);
    let relay = env.relay.clone();
    let gift = Arc::new(move |word: String| relay.set_word(&word));
    let pair = Pair { secret: Secret(secret), side, own, port, mine: Arc::new(AtomicBool::new(mine)), gift };
    let link = Link::start(&Handle::current(), env.clone(), pair, program.clone(), move |s| {
        eprintln!("{side:?}: {s:?}");
        _ = tx.send(s);
    });
    End { link, state }
}

impl End {
    async fn up(&mut self, within: u64) -> (Road, SocketAddrV4) {
        let s = timeout(Duration::from_secs(within), self.state.wait_for(|s| matches!(s, State::Up { .. }))).await.expect("in time").unwrap().clone();
        let State::Up { road, door, .. } = s else { unreachable!() };
        (road, door)
    }

    async fn waiting(&mut self, within: u64) {
        timeout(Duration::from_secs(within), self.state.wait_for(|s| *s == State::Waiting)).await.expect("in time").unwrap();
    }
}

async fn round_trip(door: SocketAddrV4, seen_as: Ipv4Addr, size: usize) -> Duration {
    let mut s = TcpStream::connect(door).await.unwrap();
    let mut ip = [0u8; 4];
    let begun = Instant::now();
    let data: Vec<u8> = (0..size).map(|i| (i * 31 % 251) as u8).collect();
    let (mut r, mut w) = s.split();
    let send = async {
        w.write_all(&data).await.unwrap();
        w.shutdown().await.unwrap();
    };
    let mut back = Vec::with_capacity(size);
    let get = async {
        r.read_exact(&mut ip).await.unwrap();
        r.read_to_end(&mut back).await.unwrap();
    };
    futures_join(send, get).await;
    assert_eq!(Ipv4Addr::from(ip), seen_as, "the program sees the pair's own address");
    assert!(back == data, "{} of {size} bytes came back", back.len());
    begun.elapsed()
}

async fn futures_join(a: impl Future<Output = ()>, b: impl Future<Output = ()>) {
    let (mut a, mut b) = (std::pin::pin!(a), std::pin::pin!(b));
    let (mut da, mut db) = (false, false);
    std::future::poll_fn(move |cx| {
        da = da || a.as_mut().poll(cx).is_ready();
        db = db || b.as_mut().poll(cx).is_ready();
        if da && db { std::task::Poll::Ready(()) } else { std::task::Poll::Pending }
    }).await
}

const HOME: Ipv4Addr = Ipv4Addr::new(127, 77, 1, 1);
const SCHOOL: Ipv4Addr = Ipv4Addr::new(127, 77, 2, 2);

async fn show(e: &Env, code: &str, name: &str, limit: u64) -> Result<Met, Trouble> {
    meet::show(e, code, &json!({ "name": name }), Duration::from_secs(limit), &|_| {}).await
}

async fn type_in(e: &Env, code: &str, name: &str) -> Result<Met, Trouble> {
    meet::type_in(e, code, &json!({ "name": name }), &|_| {}).await
}

/// Shows `code` on a task of its own.
fn shown(e: &Env, code: &str, name: &'static str) -> tokio::task::JoinHandle<Result<Met, Trouble>> {
    let (e, code) = (e.clone(), code.to_string());
    tokio::spawn(async move { show(&e, &code, name, 60).await })
}

fn name(m: &Met) -> String {
    serde_json::from_slice::<Value>(&m.other).unwrap()["name"].as_str().unwrap().into()
}

#[test]
fn a_short_code_pairs_two_computers_without_any_way_between_them() {
    live(async {
        let board = Board::default();
        let (mut a, mut b) = (env(&board, ""), env(&board, ""));
        // no address to try: only the board
        (a.locals, b.locals) = (Vec::new, Vec::new);
        let code = read_code(&new_code()).unwrap();
        let (cert_a, cert_b) = (a.papers.cert.to_vec(), b.papers.cert.to_vec());
        assert!(cert_a != cert_b);
        // typed before the other one listens: it waits
        let begun = Instant::now();
        let typed = { let (b, code) = (b.clone(), code.clone()); tokio::spawn(async move { type_in(&b, &code, "Okul").await }) };
        tokio::time::sleep(Duration::from_millis(500)).await;
        let shown = shown(&a, &code, "Ev");
        let Ok(Ok(typed)) = typed.await else { panic!("not paired") };
        let Ok(Ok(shown)) = shown.await else { panic!("not paired") };
        eprintln!("paired in {:?}", begun.elapsed());
        assert!(begun.elapsed() < Duration::from_secs(4));
        assert!(typed.secret == shown.secret && typed.side == Side::A && shown.side == Side::B);
        assert!(typed.cert == cert_a && shown.cert == cert_b, "each has the other one's certificate");
        assert_eq!((name(&typed), name(&shown)), ("Ev".into(), "Okul".into()));
        // a question, an answer, two proofs; none of them tells the code
        assert_eq!(board.published.load(Ordering::SeqCst), 4);
        assert!(board.all().iter().all(|n| !n.contains(&code) && !n.contains("Okul") && !n.contains("Ev\"")));
    });
}

#[test]
fn a_few_wrong_codes_end_the_right_one() {
    live(async {
        let board = Board::default();
        let (a, b) = (env(&board, ""), env(&board, ""));
        let shown = shown(&a, "K7QF29", "Ev");
        let begun = Instant::now();
        for wrong in ["K7QF28", "K7AAAA", "K70000"] {
            assert_eq!(type_in(&b, wrong, "?").await.err(), Some(Trouble::Wrong), "{wrong}");
        }
        assert!(begun.elapsed() < Duration::from_secs(14), "told soon: {:?}", begun.elapsed());
        assert_eq!(shown.await.unwrap().err(), Some(Trouble::Burned));
        let end = timeout(Duration::from_secs(45), type_in(&b, "K7QF29", "?")).await.expect("in time");
        assert_eq!(end.err(), Some(Trouble::Nobody), "the right one comes too late");
    });
}

#[test]
fn two_codes_at_one_place_do_not_get_in_each_others_way() {
    live(async {
        let board = Board::default();
        let all: Vec<Env> = (0..4).map(|_| env(&board, "")).collect();
        let (one, two, other) = (shown(&all[0], "K7QF29", "Bir"), shown(&all[1], "K7ZZZZ", "İki"), shown(&all[2], "M7QF29", "Üç"));
        tokio::time::sleep(Duration::from_millis(200)).await;
        let b = &all[3];
        assert_eq!(type_in(b, "K7ZZZZ", "?").await.map(|m| name(&m)).ok().as_deref(), Some("İki"));
        assert_eq!(type_in(b, "K7QF29", "?").await.map(|m| name(&m)).ok().as_deref(), Some("Bir"));
        assert!(one.await.unwrap().is_ok() && two.await.unwrap().is_ok());
        other.abort();
    });
}

/// The board, and somebody at it who reads every note first.
struct Watched<F>(Board, F);

impl<F: Fn(&Board, &str, &Value) + Send + Sync> Rendezvous for Watched<F> {
    fn publish(&self, topic: &str, note: &str) -> std::io::Result<()> {
        (self.1)(&self.0, topic, &serde_json::from_str(note).unwrap());
        self.0.publish(topic, note)
    }
    fn listen(&self, topic: &str, on: &mut dyn FnMut(Heard) -> bool) -> std::io::Result<()> {
        self.0.listen(topic, on)
    }
}

fn watched(by: impl Fn(&Board, &str, &Value) + Send + Sync + 'static) -> Env {
    let board = Board::default();
    Env { board: Arc::new(Watched(board.clone(), by)), ..env(&board, "") }
}

/// Otherwise one side would hold a pair the other knows nothing of.
#[test]
fn a_strangers_wrong_and_a_late_answer_do_not_split_the_two() {
    live(async {
        let id = |n: u32| format!("{n:032x}");
        let liar = watched(move |b, topic, v| if v["kind"] == "prove" {
            b.publish(topic, &json!({ "v": 1, "kind": "wrong", "id": id(1), "to": v["id"] }).to_string()).unwrap();
        });
        // longer than one side waits
        let slow = watched(|_, _, v| if v["kind"] == "done" { std::thread::sleep(Duration::from_secs(17)) });
        let both = |e: Env| async move {
            let shown = shown(&e, "K7QF29", "Ev");
            (type_in(&e, "K7QF29", "Okul").await.map(|m| m.secret).ok(), shown.await.unwrap().map(|m| m.secret).ok())
        };
        let (one, two) = (tokio::spawn(both(liar)), tokio::spawn(both(slow)));
        for (a, b) in [one.await.unwrap(), two.await.unwrap()] {
            assert!(a.is_some() && a == b);
        }
    });
}

#[test]
fn strangers_questions_end_the_code_and_not_the_pairs() {
    live(async {
        let board = Board::default();
        let topic = Arc::new(std::sync::Mutex::new((String::new(), Value::Null)));
        let t = topic.clone();
        let spy = Env { board: Arc::new(Watched(board.clone(), move |_: &Board, topic: &str, v: &Value| *t.lock().unwrap() = (topic.into(), v.clone()))), ..env(&board, "") };
        _ = timeout(Duration::from_millis(500), type_in(&spy, "K7AAAA", "?")).await;
        let (topic, mut ask) = topic.lock().unwrap().clone();
        let e = env(&board, "");
        let mut ends = Vec::new();
        for code in 0..7 {
            let shown = shown(&e, "K7QF29", "Ev");
            tokio::time::sleep(Duration::from_millis(150)).await;
            for n in 0..14 {
                ask["id"] = format!("{:032x}", code * 100 + n + 7).into();
                board.publish(&topic, &ask.to_string()).unwrap();
            }
            ends.push(shown.await.unwrap().err().unwrap());
        }
        assert_eq!(ends[..5], [Trouble::Burned; 5]);
        assert_eq!(ends[5..], [Trouble::Many; 2]);
        // a pair is still found
        let p = echo().await;
        let mut a = start(&e, [11; 32], Side::A, Ipv4Addr::new(127, 77, 11, 1), &p);
        let _b = start(&e, [11; 32], Side::B, Ipv4Addr::new(127, 77, 11, 2), &p);
        a.up(15).await;
    });
}

#[test]
fn who_shows_a_code_hears_that_the_board_is_out_of_reach() {
    live(async {
        let board = Board::default();
        board.down.store(true, Ordering::SeqCst);
        let e = env(&board, "");
        assert_eq!(type_in(&e, "K7QF29", "?").await.err(), Some(Trouble::Board));
        let (tx, mut said) = watch::channel(State::Waiting);
        let e2 = e.clone();
        let shown = tokio::spawn(async move { meet::show(&e2, "K7QF29", &json!({ "name": "Ev" }), Duration::from_secs(90), &|s| _ = tx.send(s)).await });
        timeout(Duration::from_secs(25), said.wait_for(|s| *s == State::Failed(Trouble::Board))).await.expect("in time").unwrap();
        // it goes on trying, and the code still works
        board.down.store(false, Ordering::SeqCst);
        timeout(Duration::from_secs(35), said.wait_for(|s| *s == State::Waiting)).await.expect("in time").unwrap();
        assert!(type_in(&e, "K7QF29", "Okul").await.is_ok());
        assert_eq!(shown.await.unwrap().map(|m| name(&m)).ok().as_deref(), Some("Okul"));
    });
}

#[test]
fn a_pair_finds_each_other_carries_connections_and_comes_back() {
    live(async {
        let board = Board::default();
        let e = env(&board, "");
        let (home, school) = (echo().await, echo().await);
        let mut a = start_at(&e, [9; 32], Side::A, HOME, 39643, &home);
        tokio::time::sleep(Duration::from_millis(300)).await;
        let mut b = start(&e, [9; 32], Side::B, SCHOOL, &school);
        let (road, door) = a.up(15).await;
        let (_, back_door) = b.up(15).await;
        assert_eq!((road, door, *back_door.ip()), (Road::Near, SocketAddrV4::new(HOME, 39643), SCHOOL));
        // to the other one's program and the other way round; many at once
        let took = round_trip(door, SCHOOL, 64 << 20).await;
        eprintln!("64 MB there and back in {took:?}");
        round_trip(back_door, HOME, 1 << 20).await;
        let all: Vec<_> = (0..20).map(|i| tokio::spawn(round_trip(door, SCHOOL, 100_000 * i + 1))).collect();
        for t in all {
            t.await.unwrap();
        }
        // a program that does not listen: the connection ends, the tunnel stays
        let port = school.swap(0, Ordering::SeqCst);
        let mut s = TcpStream::connect(door).await.unwrap();
        assert_eq!(timeout(Duration::from_secs(5), s.read(&mut [0; 4])).await.unwrap().unwrap_or(0), 0);
        school.store(port, Ordering::SeqCst);
        round_trip(door, SCHOOL, 10).await;
        // it goes with a goodbye, and nobody calls after it
        b.link.stop().await;
        a.waiting(5).await;
        assert!(TcpStream::connect(door).await.is_err(), "the door is closed");
        let notes = board.published.load(Ordering::SeqCst);
        tokio::time::sleep(Duration::from_secs(4)).await;
        assert_eq!(board.published.load(Ordering::SeqCst), notes);
        let mut b = start(&e, [9; 32], Side::B, SCHOOL, &school);
        b.up(15).await;
        let (_, again) = a.up(15).await;
        assert_eq!(again, door, "the same door as before");
        round_trip(door, SCHOOL, 1000).await;
        // switched off and on again with a connection still open
        let mut held = TcpStream::connect(door).await.unwrap();
        held.write_all(b"x").await.unwrap();
        a.link.stop().await;
        let begun = Instant::now();
        let mut a = start_at(&e, [9; 32], Side::A, HOME, 39643, &home);
        assert_eq!(a.up(15).await.1, door, "the same door as before");
        // what lies on the board from a moment ago leads nobody astray
        eprintln!("back in {:?}", begun.elapsed());
        assert!(begun.elapsed() < Duration::from_secs(6));
        round_trip(door, SCHOOL, 1000).await;
    });
}

#[test]
fn both_calling_at_once_meet_as_well() {
    live(async {
        let board = Board::default();
        let e = env(&board, "");
        let p = echo().await;
        let mut a = start(&e, [3; 32], Side::A, Ipv4Addr::new(127, 77, 3, 1), &p);
        let mut b = start(&e, [3; 32], Side::B, Ipv4Addr::new(127, 77, 3, 2), &p);
        let begun = Instant::now();
        a.up(15).await;
        b.up(15).await;
        eprintln!("met in {:?}", begun.elapsed());
        assert!(begun.elapsed() < Duration::from_secs(8));
    });
}

#[test]
fn without_udp_the_way_goes_over_the_relay() {
    live(async {
        let board = Board::default();
        let relay = link_kit::relay::testing::serve().await;
        let mut e = env(&board, &relay);
        // a network that lets no packet through: no address to try
        e.locals = Vec::new;
        let p = echo().await;
        let mut a = start(&e, [4; 32], Side::A, Ipv4Addr::new(127, 77, 4, 1), &p);
        let mut b = start(&e, [4; 32], Side::B, Ipv4Addr::new(127, 77, 4, 2), &p);
        let (road, door) = a.up(30).await;
        b.up(5).await;
        assert_eq!(road, Road::Relay);
        let took = round_trip(door, Ipv4Addr::new(127, 77, 4, 2), 16 << 20).await;
        eprintln!("16 MB over the relay and back in {took:?}");
    });
}

/// `RELAY_URL`, `RELAY_WORD`: another one instead of our own (`cargo test -- --nocapture holds_back` shows how fast it is).
#[test]
fn a_relay_that_holds_back_is_used_well() {
    live(async {
        let board = Board::default();
        let mut e = env(&board, &link_kit::relay::testing::serve_at(10e6, Duration::from_millis(30)).await);
        if let (Ok(url), Ok(word)) = (std::env::var("RELAY_URL"), std::env::var("RELAY_WORD")) {
            let server = link_kit::relay::Server::new(&url, "TransferTCP");
            server.set_word(&word);
            e.relay = Arc::new(server);
        }
        e.locals = Vec::new;
        let p = echo().await;
        let mut a = start(&e, [6; 32], Side::A, Ipv4Addr::new(127, 77, 6, 1), &p);
        let mut b = start(&e, [6; 32], Side::B, Ipv4Addr::new(127, 77, 6, 2), &p);
        let (road, door) = a.up(30).await;
        b.up(5).await;
        assert_eq!(road, Road::Relay);
        let took = round_trip(door, Ipv4Addr::new(127, 77, 6, 2), 6 << 20).await;
        eprintln!("6 MB there and back at 10 MB/s in {took:?}");
        // 12 MB at 10 MB/s; a busy computer may take some times as long
        assert!(took < Duration::from_secs(8), "{took:?}");
    });
}

/// In front of a server: how many lines go through it at the moment.
async fn counted(url: &str) -> (String, Arc<AtomicUsize>) {
    let to = url.strip_prefix("ws://").unwrap().split('/').next().unwrap().to_string();
    let l = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let (at, open) = (l.local_addr().unwrap(), Arc::new(AtomicUsize::new(0)));
    let count = open.clone();
    tokio::spawn(async move {
        while let Ok((mut s, _)) = l.accept().await {
            let (to, open) = (to.clone(), count.clone());
            tokio::spawn(async move {
                let mut on = TcpStream::connect(to).await.unwrap();
                open.fetch_add(1, Ordering::SeqCst);
                _ = tokio::io::copy_bidirectional(&mut s, &mut on).await;
                open.fetch_sub(1, Ordering::SeqCst);
            });
        }
    });
    (format!("ws://{at}/relay"), open)
}

#[test]
fn from_the_server_to_a_direct_way_without_cutting_anything_off() {
    static OPEN: AtomicBool = AtomicBool::new(false);
    live(async {
        let board = Board::default();
        let (url, guests) = counted(&link_kit::relay::testing::serve().await).await;
        let mut e = env(&board, &url);
        e.again = const { &[Duration::from_secs(1)] };
        e.locals = || if OPEN.load(Ordering::SeqCst) { vec![(Ipv4Addr::LOCALHOST, 8)] } else { vec![] };
        let p = echo().await;
        let (home, school) = (Ipv4Addr::new(127, 77, 14, 1), Ipv4Addr::new(127, 77, 14, 2));
        let mut a = start(&e, [14; 32], Side::A, home, &p);
        let mut b = start(&e, [14; 32], Side::B, school, &p);
        let (road, door) = a.up(30).await;
        assert_eq!((road, b.up(5).await.0), (Road::Relay, Road::Relay));
        // something is on its way, and will be for a while
        let slow = tokio::spawn(async move {
            let mut s = TcpStream::connect(door).await.unwrap();
            s.read_exact(&mut [0; 4]).await.unwrap();
            for i in 0..90u32 {
                s.write_all(&i.to_be_bytes()).await.unwrap();
                assert_eq!(s.read_u32().await.unwrap(), i);
                tokio::time::sleep(Duration::from_millis(100)).await;
            }
        });
        // tries that lead nowhere disturb nobody
        a.state.mark_unchanged();
        assert!(timeout(Duration::from_secs(4), a.state.changed()).await.is_err(), "it stays as it is");
        let notes = board.published.load(Ordering::SeqCst);
        OPEN.store(true, Ordering::SeqCst);
        let near = |s: &State| matches!(s, State::Up { road: Road::Near, .. });
        let seen = Instant::now();
        timeout(Duration::from_secs(12), a.state.wait_for(near)).await.expect("in time").unwrap();
        timeout(Duration::from_secs(2), b.state.wait_for(near)).await.expect("in time").unwrap();
        eprintln!("direct after {:?}", seen.elapsed());
        assert_eq!(a.up(1).await.1, door, "the same door");
        assert_eq!(board.published.load(Ordering::SeqCst), notes, "the board hears nothing of it");
        assert!(!slow.is_finished() && guests.load(Ordering::SeqCst) == 2, "the old way is still there");
        // new ones go the new way, both ways round
        round_trip(door, school, 16 << 20).await;
        round_trip(b.up(1).await.1, home, 1 << 20).await;
        slow.await.expect("nothing was cut off");
        // then the server is left
        for _ in 0..250 {
            if guests.load(Ordering::SeqCst) == 0 {
                break;
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
        assert_eq!(guests.load(Ordering::SeqCst), 0, "the place on the server is free");
        round_trip(door, school, 1 << 20).await;
        assert_eq!((a.up(1).await.0, b.up(1).await.0), (Road::Near, Road::Near));
        // and a goodbye ends it on both sides
        b.link.stop().await;
        a.waiting(5).await;
    });
}

/// The word of the way over the server is written at home; the computer at school has none, and there is no other way to it.
#[test]
fn the_servers_word_goes_to_the_users_other_computer_and_to_nobody_else() {
    use link_kit::relay::{Server, testing::{WORD, serve}};
    live(async {
        let url = serve().await;
        let p = echo().await;
        // who begins, who has said that the other one is his own, whether the word was taken away there, and what comes of it
        let cases = [(true, true, true, false, true), (false, true, true, false, true), (true, false, true, false, false), (true, true, false, false, false), (true, true, true, true, false)];
        let mut all = Vec::new();
        for (i, (home_first, home_says, school_says, shut, there)) in cases.into_iter().enumerate() {
            let (url, p) = (url.clone(), p.clone());
            all.push(tokio::spawn(async move {
                let board = Board::default();
                let mut home = env(&board, &url);
                home.locals = Vec::new;
                let mut school = home.clone();
                school.relay = Arc::new(Server::new(&url, "test"));
                school.relay.set_shut(shut);
                let i = i as u8;
                let ip = |n| Ipv4Addr::new(127, 77, 20 + i, n);
                let first = |a: bool| start_as(if a { &home } else { &school }, [30 + i; 32], if a { Side::A } else { Side::B }, ip(if a { 1 } else { 2 }), 0, &p, if a { home_says } else { school_says });
                let one = first(home_first);
                tokio::time::sleep(Duration::from_millis(400)).await;
                let mut other = first(!home_first);
                if there {
                    let begun = Instant::now();
                    let (road, door) = other.up(20).await;
                    eprintln!("case {i}: over the server after {:?}", begun.elapsed());
                    assert_eq!(road, Road::Relay);
                    assert_eq!(school.relay.good_word().as_deref(), Some(WORD));
                    round_trip(door, ip(if home_first { 1 } else { 2 }), 1000).await;
                    // on the board nothing can be read
                    assert!(board.all().iter().all(|n| !n.contains("akt_")));
                } else {
                    let failed = |s: &State| matches!(s, State::Failed(Trouble::WordHere | Trouble::WordThere));
                    timeout(Duration::from_secs(20), other.state.wait_for(failed)).await.expect("in time").unwrap();
                    tokio::time::sleep(Duration::from_secs(5)).await;
                    assert!(school.relay.good_word().is_none(), "case {i}");
                }
                drop(one);
            }));
        }
        for case in all {
            case.await.unwrap();
        }
    });
}

#[test]
fn the_servers_word_goes_through_a_tunnel_that_stands() {
    use link_kit::relay::{Server, testing::{WORD, serve}};
    live(async {
        let (url, board, p) = (serve().await, Board::default(), echo().await);
        let none = |e: &Env| Env { relay: Arc::new(Server::new(&url, "test")), ..e.clone() };
        let home = none(&env(&board, &url));
        let school = none(&home);
        let mut a = start_as(&home, [40; 32], Side::A, Ipv4Addr::new(127, 77, 40, 1), 0, &p, true);
        let mut b = start_as(&school, [40; 32], Side::B, Ipv4Addr::new(127, 77, 40, 2), 0, &p, true);
        assert_eq!((a.up(15).await.0, b.up(5).await.0), (Road::Near, Road::Near));
        // the user writes it at school
        school.relay.set_word(WORD);
        b.link.news();
        for _ in 0..50 {
            if home.relay.ready() {
                break;
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
        assert_eq!(home.relay.good_word().as_deref(), Some(WORD));
        // one that was there before is found as soon as the two are connected
        a.link.stop().await;
        home.relay.set_word("");
        b.waiting(5).await;
        let mut a = start_as(&home, [40; 32], Side::A, Ipv4Addr::new(127, 77, 40, 1), 0, &p, true);
        a.up(15).await;
        for _ in 0..50 {
            if home.relay.ready() {
                break;
            }
            tokio::time::sleep(Duration::from_millis(100)).await;
        }
        assert_eq!(home.relay.good_word().as_deref(), Some(WORD));
    });
}

#[test]
fn trouble_has_a_name() {
    live(async {
        let board = Board::default();
        let mut e = env(&board, "");
        e.locals = Vec::new;
        let p = echo().await;
        let mut a = start(&e, [5; 32], Side::A, Ipv4Addr::new(127, 77, 5, 1), &p);
        let _b = start(&e, [5; 32], Side::B, Ipv4Addr::new(127, 77, 5, 2), &p);
        timeout(Duration::from_secs(15), a.state.wait_for(|s| *s == State::Failed(Trouble::Udp))).await.unwrap().unwrap();
        // the board itself is away
        let down = Board::default();
        down.down.store(true, Ordering::SeqCst);
        let mut c = start(&env(&down, ""), [6; 32], Side::A, Ipv4Addr::new(127, 77, 5, 3), &p);
        timeout(Duration::from_secs(15), c.state.wait_for(|s| *s == State::Failed(Trouble::Board))).await.unwrap().unwrap();
        // back again: a kick is enough
        down.down.store(false, Ordering::SeqCst);
        c.link.kick();
        c.waiting(30).await;
    });
}

#[test]
fn a_side_that_vanishes_is_missed_and_found_again() {
    live(async {
        let board = Board::default();
        let e = env(&board, "");
        let p = echo().await;
        let mut a = start(&e, [7; 32], Side::A, Ipv4Addr::new(127, 77, 7, 1), &p);
        // the other one lives in a runtime of its own, which dies without a word
        let (e2, p2) = (e.clone(), p.clone());
        let rt = tokio::runtime::Runtime::new().unwrap();
        let mut b = rt.spawn(async move { start(&e2, [7; 32], Side::B, Ipv4Addr::new(127, 77, 7, 2), &p2) }).await.unwrap();
        a.up(15).await;
        b.up(5).await;
        rt.shutdown_background();
        a.waiting(45).await;
        let mut b = start(&e, [7; 32], Side::B, Ipv4Addr::new(127, 77, 7, 2), &p);
        b.up(30).await;
        a.up(5).await;
    });
}

#[test]
fn a_side_that_begins_anew_is_found_at_once_and_an_old_note_changes_nothing() {
    live(async {
        let board = Board::default();
        let e = env(&board, "");
        let p = echo().await;
        let (home, school) = (Ipv4Addr::new(127, 77, 9, 1), Ipv4Addr::new(127, 77, 9, 2));
        let mut a = start_at(&e, [8; 32], Side::A, home, 39644, &p);
        let (e2, p2) = (e.clone(), p.clone());
        let rt = tokio::runtime::Runtime::new().unwrap();
        let mut b = rt.spawn(async move { start(&e2, [8; 32], Side::B, school, &p2) }).await.unwrap();
        let (_, door) = a.up(15).await;
        b.up(5).await;
        tokio::time::sleep(Duration::from_millis(4500)).await;
        // the board shows "I am here" of long ago once more: the tunnel answers, so it stays
        let keys = Keys::of(&Secret([8; 32]));
        let id: String = random::<16>().iter().map(|x| format!("{x:02x}")).collect();
        board.publish(&keys.topic, &keys.seal(json!({ "v": 1, "side": "b", "id": id, "at": [] }).to_string().as_bytes())).unwrap();
        a.state.mark_unchanged();
        assert!(timeout(Duration::from_secs(4), a.state.changed()).await.is_err(), "the tunnel stays");
        round_trip(door, school, 1000).await;
        // the program is killed and started again
        rt.shutdown_background();
        let begun = Instant::now();
        let mut b = start(&e, [8; 32], Side::B, school, &p);
        b.up(12).await;
        eprintln!("found again in {:?}", begun.elapsed());
        assert_eq!(a.up(5).await.1, door, "the same door as before");
        round_trip(door, school, 1000).await;
    });
}

#[test]
fn a_code_nobody_shows_is_not_found() {
    live(async {
        let said = std::sync::Mutex::new(Vec::new());
        let e = env(&Board::default(), "");
        let step = |s| said.lock().unwrap().push(s);
        let end = timeout(Duration::from_secs(34), meet::type_in(&e, "000000", &json!({}), &step)).await.expect("in time");
        assert_eq!(end.err(), Some(Trouble::Nobody));
        assert!(said.lock().unwrap().iter().all(|s| *s == State::Waiting), "{said:?}");
    });
}

/// `cargo test -- --ignored`: one real meeting over the real board, with a code made up here.
#[test]
#[ignore = "needs the internet"]
fn a_short_code_over_the_real_board() {
    live(async {
        let mut e = env(&Board::default(), "");
        e.board = Arc::new(link_kit::rendezvous::Ntfy::new(link_kit::rendezvous::NTFY, "link-kit"));
        let code = read_code(&new_code()).unwrap();
        let shown = shown(&e, &code, "Ev");
        tokio::time::sleep(Duration::from_secs(2)).await;
        let begun = Instant::now();
        assert_eq!(type_in(&e, &code, "Okul").await.map(|m| name(&m)).ok().as_deref(), Some("Ev"));
        assert_eq!(shown.await.unwrap().map(|m| name(&m)).ok().as_deref(), Some("Okul"));
        eprintln!("paired over the real board in {:?}", begun.elapsed());
    });
}

/// Over the real board and the real STUN servers: `cargo test -- --ignored`. Sends a few sealed notes of a made-up pair.
#[test]
#[ignore = "needs the internet"]
fn over_the_real_board() {
    live(async {
        let mut e = env(&Board::default(), "");
        e.board = Arc::new(link_kit::rendezvous::Ntfy::new(link_kit::rendezvous::NTFY, "link-kit"));
        e.stun = link_kit::stun::SERVERS.map(String::from).to_vec();
        e.host = Ipv4Addr::UNSPECIFIED;
        let secret = link_kit::keys::random::<32>();
        let p = echo().await;
        let mut a = start(&e, secret, Side::A, Ipv4Addr::new(127, 77, 8, 1), &p);
        tokio::time::sleep(Duration::from_secs(4)).await;
        let begun = Instant::now();
        let mut b = start(&e, secret, Side::B, Ipv4Addr::new(127, 77, 8, 2), &p);
        let (_, door) = a.up(40).await;
        b.up(5).await;
        eprintln!("met in {:?}", begun.elapsed());
        round_trip(door, Ipv4Addr::new(127, 77, 8, 2), 1 << 20).await;
        a.link.stop().await;
        b.waiting(5).await;
    });
}
