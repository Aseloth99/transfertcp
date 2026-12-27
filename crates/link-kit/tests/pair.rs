//! Two ends on this computer: the first meeting, the tunnel, what happens when one goes and comes back, the relay.
use link_kit::keys::{Keys, Secret, Side, new_code, random, read_code};
use link_kit::link::{self, Env, Link, Pair, Road, State, Trouble};
use link_kit::rendezvous::{Board, Rendezvous as _};
use link_kit::testing::env;
use serde_json::{Value, json};
use std::net::{Ipv4Addr, SocketAddrV4};
use std::sync::Arc;
use std::sync::atomic::{AtomicU16, Ordering};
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
    let (tx, state) = watch::channel(State::Waiting);
    let link = Link::start(&Handle::current(), env.clone(), Pair { secret: Secret(secret), side, own, port }, program.clone(), move |s| {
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

#[test]
fn a_code_pairs_two_computers() {
    live(async {
        let board = Board::default();
        let (a, b) = (env(&board, ""), env(&board, ""));
        let code = read_code(&new_code()).unwrap();
        let c2 = code.clone();
        let (cert_a, cert_b) = (a.papers.cert.to_vec(), b.papers.cert.to_vec());
        assert!(cert_a != cert_b);
        let shown = tokio::spawn(async move { link::show(&a, &c2, &json!({ "name": "Ev" }), Duration::from_secs(30), &|_| {}).await });
        tokio::time::sleep(Duration::from_millis(200)).await;
        // a wrong code finds nobody
        let nothing = json!({});
        assert!(timeout(Duration::from_secs(3), link::type_in(&b, "0000000000000000", &nothing, &|_| {})).await.is_err());
        // each knows the other one's certificate: not a claim, the tunnel has checked the key
        let Ok(typed) = link::type_in(&b, &code, &json!({ "name": "Okul" }), &|_| {}).await else { panic!("not paired") };
        let Ok(Ok(shown)) = shown.await else { panic!("not paired") };
        assert!(typed.secret == shown.secret && typed.side != shown.side);
        assert!(typed.cert == cert_a && shown.cert == cert_b);
        assert!(typed.secret != Secret::of_code(&code), "the code itself is worth nothing afterwards");
        let name = |b: &[u8]| serde_json::from_slice::<Value>(b).unwrap()["name"].clone();
        assert_eq!((name(&typed.other), name(&shown.other)), (json!("Ev"), json!("Okul")));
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
        let nothing = json!({});
        let step = |s| said.lock().unwrap().push(s);
        assert!(timeout(Duration::from_secs(22), link::type_in(&e, "0000000000000000", &nothing, &step)).await.is_err());
        assert!(said.lock().unwrap().iter().all(|s| *s == State::Waiting), "{said:?}");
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
