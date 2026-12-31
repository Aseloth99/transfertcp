//! Two programs that do not see each other in the network: paired with a code, they find each other over the board.

use link_kit::rendezvous::Board;
use serde_json::Value;
use std::fs;
use std::net::Ipv4Addr;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tt_core::config::Config;
use tt_core::transfer::Status;
use tt_net::discovery::{Device, Ports};
use tt_net::engine::Engine;
use tt_net::remote::{Places, is_own_address};
use tt_net::shared::{Event, Paths, Settings};

fn until(limit: u64, mut done: impl FnMut() -> bool) -> bool {
    let begun = Instant::now();
    while begun.elapsed() < Duration::from_secs(limit) {
        if done() {
            return true;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
    false
}

struct Program {
    engine: Arc<Engine>,
    questions: Arc<AtomicUsize>,
    paired: Arc<Mutex<Vec<String>>>,
    unreached: Arc<Mutex<Vec<String>>>,
    /// From whom the key of the way over the server came.
    came: Arc<Mutex<Vec<String>>>,
    dir: PathBuf,
}

fn program(dir: &Path, name: &str, udp: u16, board: &Board, edit: impl FnOnce(&mut Settings)) -> Program {
    let places = Places { board: Arc::new(board.clone()), stun: Vec::new(), relay: String::new(), locals: || vec![(Ipv4Addr::LOCALHOST, 8)], host: Ipv4Addr::LOCALHOST, again: &[], held: Duration::from_secs(3) };
    program_at(dir, name, udp, edit, places)
}

fn program_at(dir: &Path, name: &str, udp: u16, edit: impl FnOnce(&mut Settings), places: Places) -> Program {
    let paths = Paths {
        data: dir.join("data"),
        downloads: dir.join("in"),
        home: dir.into(),
        ports: Ports { main: udp, spares: vec![], host: Ipv4Addr::LOCALHOST },
        fingerprint: tt_net::identity::cert_sha256(name.as_bytes()),
    };
    let mut settings = Settings::from_config(&Config::load(&dir.join("config.json")), &paths);
    settings.device_name = name.into();
    settings.port = 0;
    edit(&mut settings);
    let (questions, paired) = (Arc::<AtomicUsize>::default(), Arc::<Mutex<Vec<String>>>::default());
    let (unreached, came) = (Arc::<Mutex<Vec<String>>>::default(), Arc::<Mutex<Vec<String>>>::default());
    let (q, p, u, c) = (questions.clone(), paired.clone(), unreached.clone(), came.clone());
    let events = move |event| {
        match event {
            Event::Question(question) => {
                q.fetch_add(1, Ordering::SeqCst);
                question.answer(true, false);
            }
            Event::Paired(name) => p.lock().unwrap().push(name),
            Event::Unreached(name) => u.lock().unwrap().push(name),
            Event::RelayKey(name) => c.lock().unwrap().push(name),
            _ => {}
        }
        true
    };
    let engine = Engine::with_places(paths, settings, Arc::new(events), places).unwrap();
    engine.start(Duration::ZERO).unwrap();
    Program { engine, questions, paired, unreached, came, dir: dir.into() }
}

fn folder(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("tt_remote_{name}_{}", tt_net::new_id()));
    fs::create_dir_all(&dir).unwrap();
    dir
}

impl Program {
    fn far(&self) -> Option<Device> {
        self.engine.discovery.devices().into_iter().find(|d| d.online && d.remote())
    }

    fn pairing(&self) -> Value {
        self.engine.remote.view()["pairing"].clone()
    }

    fn send(&self, path: &Path) -> Status {
        let job = self.engine.send(&self.far().expect("the other one is there"), &[path.to_path_buf()]).remove(0);
        until(30, || !job.busy.load(Ordering::SeqCst));
        assert_eq!(job.read(|t| t.error.clone()), None);
        job.read(|t| t.status)
    }
}

/// As the window calls: from a thread of its own tokio runtime.
fn as_the_window<T: Send + 'static>(engine: &Arc<Engine>, call: impl FnOnce(&Engine) -> T + Send + 'static) -> T {
    static WINDOW: std::sync::LazyLock<tokio::runtime::Runtime> = std::sync::LazyLock::new(|| tokio::runtime::Runtime::new().unwrap());
    let (done, end) = std::sync::mpsc::channel();
    let engine = engine.clone();
    WINDOW.spawn(async move { done.send(call(&engine)) });
    end.recv_timeout(Duration::from_secs(10)).expect("the call comes back")
}

fn pair(a: &Program, b: &Program, a_accepts: bool, b_accepts: bool) {
    let code = a.engine.remote.pair_show(a_accepts).unwrap();
    assert_eq!(code.len(), 7, "{code}");
    assert_eq!(a.engine.remote.pair_type(&code, true), Err("remote_self"));
    b.engine.remote.pair_type(&code.to_lowercase().replace('-', " "), b_accepts).unwrap();
    assert!(until(20, || !a.paired.lock().unwrap().is_empty() && !b.paired.lock().unwrap().is_empty()), "{} {}", a.pairing(), b.pairing());
    assert!(until(20, || a.far().is_some() && b.far().is_some()), "{} {}", a.engine.remote.view(), b.engine.remote.view());
    assert!(a.pairing().is_null() && b.pairing().is_null());
}

#[test]
fn a_paired_device_is_there_and_takes_files() {
    let (at_home, at_school, board) = (folder("home"), folder("school"), Board::default());
    let home = program(&at_home, "Ev", 39751, &board, |_| {});
    // its user has switched encryption off for the local network: over the internet that does not count
    let school = program(&at_school, "Okul", 39752, &board, |s| s.encrypt = false);
    pair(&home, &school, false, true);
    let there = home.far().unwrap();
    assert_eq!((there.name.as_str(), is_own_address(&there.ip), there.manual), ("Okul", true, false));
    // nobody sits in front of the one at school: it was told to accept
    let big = at_home.join("ödev.bin");
    fs::write(&big, vec![7u8; 5_000_000]).unwrap();
    assert_eq!(home.send(&big), Status::Completed);
    assert_eq!(fs::read(at_school.join("in").join("ödev.bin")).unwrap().len(), 5_000_000);
    assert_eq!(school.questions.load(Ordering::SeqCst), 0);
    // the other way round the user is asked
    let note = at_school.join("not.txt");
    fs::write(&note, "selam").unwrap();
    assert_eq!(school.send(&note), Status::Completed);
    assert_eq!(home.questions.load(Ordering::SeqCst), 1);
    home.engine.send_text(&there, "merhaba").unwrap();
    // the secret is not readable on the disk
    let kept = fs::read_to_string(at_home.join("data").join("remote_devices.json")).unwrap();
    assert!(kept.contains("Okul") && kept.contains("\"side\""));
    // it goes and comes back: no code, no question
    school.engine.stop();
    assert!(until(8, || home.far().is_none()));
    let stopped = school.dir.clone();
    drop(school);
    let school = program(&stopped, "Okul", 39752, &board, |_| {});
    assert!(until(25, || home.far().is_some() && school.far().is_some()));
    assert_eq!(home.send(&big), Status::Completed);
    // switched off and on again
    let mut off = (*school.engine.shared.settings()).clone();
    off.remote = false;
    let door = home.far().unwrap();
    let off_too = off.clone();
    as_the_window(&school.engine, move |e| e.apply(off_too)).unwrap();
    assert!(school.far().is_none(), "away at once");
    assert!(until(8, || home.far().is_none()));
    assert_eq!(school.engine.remote.view()["devices"][0]["state"], "off");
    off.remote = true;
    as_the_window(&school.engine, move |e| e.apply(off)).unwrap();
    assert!(until(25, || home.far().is_some()));
    assert_eq!(home.far().unwrap().key(), door.key(), "the same place in the list");
    // paired once more without the tick: the one at school keeps taking everything, and the place stays
    assert!(school.engine.shared.trust.try_read().unwrap().find(&home.engine.shared.paths.fingerprint).unwrap().auto_accept());
    home.paired.lock().unwrap().clear();
    school.paired.lock().unwrap().clear();
    pair(&home, &school, false, false);
    assert!(school.engine.shared.trust.try_read().unwrap().find(&home.engine.shared.paths.fingerprint).unwrap().auto_accept());
    assert_eq!(home.far().unwrap().key(), door.key(), "the same place in the list");
    // removed on one side: the other cannot come back
    let id = school.engine.shared.paths.fingerprint.clone();
    let gone = id.clone();
    assert!(as_the_window(&home.engine, move |e| e.remote.remove(&gone)));
    assert!(home.engine.discovery.devices().is_empty() && until(8, || school.far().is_none()));
    assert_eq!(home.engine.remote.view()["devices"], serde_json::json!([]));
    home.engine.stop();
    school.engine.stop();
    let _ = (fs::remove_dir_all(at_home), fs::remove_dir_all(at_school));
}

#[test]
fn a_device_that_claims_to_be_a_known_one_is_not_paired() {
    let (one, two, three, board) = (folder("one"), folder("two"), folder("three"), Board::default());
    let a = program(&one, "Bir", 39753, &board, |_| {});
    let b = program(&two, "İki", 39754, &board, |_| {});
    // "İki" is known here with another certificate
    let id = b.engine.shared.paths.fingerprint.clone();
    a.engine.shared.trust.edit(|l| {
        let cert = "ab".repeat(32);
        ((), l.trust(&tt_core::trust::Update { fingerprint: &id, name: "İki", ip: "192.168.1.9", cert: Some(&cert), ..Default::default() }, chrono::Utc::now()))
    }).unwrap();
    let code = a.engine.remote.pair_show(true).unwrap();
    b.engine.remote.pair_type(&code, true).unwrap();
    assert!(until(20, || a.pairing()["error"] == "remote_identity"), "{}", a.pairing());
    assert_eq!(a.engine.remote.view()["devices"], serde_json::json!([]));
    assert_eq!(a.engine.shared.trust.try_read().unwrap().find(&id).unwrap().pin().unwrap(), "ab".repeat(32));
    // Known there without any certificate: only the user can say that it is the same device
    let id = a.engine.shared.paths.fingerprint.clone();
    let c = program(&three, "Üç", 39749, &board, |_| {});
    let theirs = c.engine.shared.paths.fingerprint.clone();
    c.engine.shared.trust.edit(|l| ((), l.trust(&tt_core::trust::Update { fingerprint: &id, name: "Bir", ip: "192.168.1.8", ..Default::default() }, chrono::Utc::now()))).unwrap();
    for (own, pinned) in [(false, false), (true, true)] {
        let code = a.engine.remote.pair_show(false).unwrap();
        c.engine.remote.pair_type(&code, own).unwrap();
        if own {
            assert!(until(20, || !c.paired.lock().unwrap().is_empty()), "{}", c.pairing());
        } else {
            assert!(until(20, || c.pairing()["error"] == "remote_unproven"), "{}", c.pairing());
        }
        assert_eq!(c.engine.shared.trust.try_read().unwrap().find(&id).unwrap().pin().is_some(), pinned);
    }
    assert!(a.engine.shared.trust.try_read().unwrap().find(&theirs).is_some());
    c.engine.stop();
    // nonsense instead of a code, and one of a version before this
    assert_eq!(b.engine.remote.pair_type("1234", true), Err("remote_code"));
    assert_eq!(b.engine.remote.pair_type("K7QF-29MX-RT4B-8HWD", true), Err("remote_old"));
    // three wrong ones: the right one is worth nothing any more, and both are told
    let code = a.engine.remote.pair_show(true).unwrap();
    let last = code.chars().last().unwrap();
    for c in ['0', '1', '2', '3'].into_iter().filter(|c| *c != last).take(3) {
        b.engine.remote.pair_type(&format!("{}{c}", &code[..6]), true).unwrap();
        assert!(until(10, || b.pairing()["error"] == "remote_wrong"), "{}", b.pairing());
    }
    assert!(until(5, || a.pairing()["error"] == "remote_burned"), "{}", a.pairing());
    // no board: said so
    board.down.store(true, Ordering::SeqCst);
    b.engine.remote.pair_type(&code, true).unwrap();
    assert!(until(20, || b.pairing()["error"] == "remote_board"), "{}", b.pairing());
    b.engine.remote.pair_cancel();
    assert!(b.pairing().is_null());
    a.engine.stop();
    b.engine.stop();
    let _ = (fs::remove_dir_all(one), fs::remove_dir_all(two), fs::remove_dir_all(three));
}

#[test]
fn a_folder_stays_in_step_and_the_same_network_comes_first() {
    let (one, two, board) = (folder("sync1"), folder("sync2"), Board::default());
    let a = program(&one, "Bir", 39755, &board, |_| {});
    let b = program(&two, "İki", 39756, &board, |_| {});
    pair(&a, &b, true, true);
    let papers = one.join("Belgeler");
    fs::create_dir_all(&papers).unwrap();
    fs::write(papers.join("a.txt"), "1").unwrap();
    let id = b.engine.shared.paths.fingerprint.clone();
    a.engine.syncer.add(&papers, &id, "İki").unwrap();
    let there = two.join("in").join("Belgeler").join("a.txt");
    assert!(until(20, || fs::read_to_string(&there).is_ok_and(|t| t == "1")));
    // seen in the network as well: that way is taken
    let near = Device { ip: "127.0.0.1".into(), port: b.engine.shared.listening.load(Ordering::SeqCst), name: "İki".into(), hostname: String::new(), fingerprint: Some(id.clone()), online: true, manual: true };
    // first somebody else who only uses the name, then a port where nobody is: the tunnel stays the way
    let c = program(&folder("sync3"), "Üç", 39757, &Board::default(), |_| {});
    let liar = Device { port: c.engine.shared.listening.load(Ordering::SeqCst), ..near.clone() };
    let nobody = Device { port: 39650, ..near.clone() };
    a.engine.discovery.put_manual(liar.clone());
    a.engine.discovery.put_manual(nobody);
    fs::write(papers.join("lie.txt"), "0").unwrap();
    assert!(until(20, || fs::read_to_string(there.with_file_name("lie.txt")).is_ok_and(|t| t == "0")));
    std::thread::sleep(Duration::from_secs(2));
    assert_eq!(a.engine.discovery.ways().iter().filter(|d| d.online).map(Device::key).collect::<Vec<_>>(), [a.far().unwrap().key()]);
    assert_eq!(a.questions.load(Ordering::SeqCst), 0, "nobody is asked about it");
    a.engine.discovery.put_manual(near.clone());
    assert!(until(20, || a.engine.discovery.ways().iter().any(|d| d.online && !d.remote())), "the right one is taken");
    let used = Arc::new(AtomicBool::new(false));
    fs::write(papers.join("b.txt"), "2").unwrap();
    assert!(until(20, || {
        if a.engine.shared.jobs.all().iter().any(|j| j.read(|t| t.device_ip == "127.0.0.1")) {
            used.store(true, Ordering::SeqCst);
        }
        fs::read_to_string(there.with_file_name("b.txt")).is_ok_and(|t| t == "2")
    }));
    assert!(used.load(Ordering::SeqCst));
    let ways = || a.engine.discovery.ways().iter().map(Device::key).collect::<Vec<_>>();
    assert_eq!(ways(), [near.key()], "once in the list");
    // another name at the address that was right does not inherit that
    let other = Device { fingerprint: Some("cd".repeat(16)), ..near.clone() };
    assert!(other.way() != near.way());
    // it leaves this network: the tunnel's entry alone is left
    a.engine.discovery.put_manual(Device { online: false, ..near });
    assert_eq!(ways(), [a.far().unwrap().key()], "once in the list");
    a.engine.stop();
    b.engine.stop();
    c.engine.stop();
    let _ = fs::remove_dir_all(&c.dir);
    let _ = (fs::remove_dir_all(one), fs::remove_dir_all(two));
}

#[test]
fn a_list_that_cannot_be_read_is_not_written_over() {
    use std::os::windows::fs::OpenOptionsExt;
    let (one, two, three, board) = (folder("locked1"), folder("locked2"), folder("locked3"), Board::default());
    let a = program(&one, "Bir", 39758, &board, |_| {});
    let b = program(&two, "İki", 39759, &board, |_| {});
    let c = program(&three, "Üç", 39760, &board, |_| {});
    pair(&a, &b, true, true);
    a.engine.stop();
    drop(a);
    // another program holds the file while we start
    let file = one.join("data").join("remote_devices.json");
    let held = fs::OpenOptions::new().read(true).share_mode(0).open(&file).unwrap();
    let a = program(&one, "Bir", 39758, &board, |_| {});
    assert_eq!(a.engine.remote.view()["devices"], serde_json::json!([]));
    let code = a.engine.remote.pair_show(true).unwrap();
    c.engine.remote.pair_type(&code, true).unwrap();
    assert!(until(20, || a.pairing()["error"] == "remote_save"), "{}", a.pairing());
    // free again: the new one stands next to the old one
    drop(held);
    pair(&a, &c, true, true);
    let names = || a.engine.remote.view()["devices"].as_array().unwrap().iter().filter(|d| d["state"] == "up").map(|d| d["name"].as_str().unwrap().to_string()).collect::<Vec<_>>();
    assert!(until(25, || names() == ["İki", "Üç"]), "{}", a.engine.remote.view());
    for p in [a, b, c] {
        p.engine.stop();
        let _ = fs::remove_dir_all(&p.dir);
    }
}

/// Two networks without a direct way: over the server, once both have its key, and with the reason in words until then.
#[test]
fn over_the_server_with_its_key_on_both_sides() {
    use link_kit::relay::testing::{WORD, serve};
    let rt = tokio::runtime::Runtime::new().unwrap();
    let (relay, board, dir) = (rt.block_on(serve()), Board::default(), folder("relay"));
    // no address to try: as if every packet was held back
    let far = |name: &str, udp: u16| program_at(&dir.join(name), name, udp, |_| {}, Places { board: Arc::new(board.clone()), stun: Vec::new(), relay: relay.clone(), locals: Vec::new, host: Ipv4Addr::LOCALHOST, again: &[], held: Duration::from_secs(3) });
    let (a, b) = (far("ra", 47941), far("rb", 47942));
    let key = |p: &Program, key: &str| as_the_window(&p.engine, { let key = key.to_string(); move |e| e.remote.relay_key(&key) });

    assert_eq!(key(&a, "kısa"), Err("relay_key"));
    assert_eq!(a.engine.remote.view()["relayKey"], false);
    key(&a, &format!("  {WORD} ")).unwrap();
    assert_eq!(a.engine.remote.view()["relayKey"], true);
    let kept = fs::read_to_string(dir.join("ra/data/remote_relay.json")).unwrap();
    assert!(!kept.contains("akt_"), "never in the open: {kept}");

    // Only one of them has it. The pairing itself needs no way between the two: it works, and then both say why the
    // device cannot be reached.
    let trouble = |p: &Program, of: &Program| p.engine.remote.view()["devices"].as_array().unwrap().iter().find(|d| d["fingerprint"] == of.engine.shared.paths.fingerprint.as_str()).map(|d| d["trouble"].clone());
    let code = a.engine.remote.pair_show(false).unwrap();
    b.engine.remote.pair_type(&code, true).unwrap();
    assert!(until(10, || !a.paired.lock().unwrap().is_empty() && !b.paired.lock().unwrap().is_empty()), "{} {}", a.pairing(), b.pairing());
    assert!(until(60, || trouble(&b, &a) == Some("relay_here".into()) && trouble(&a, &b) == Some("relay_there".into())), "{} {}", a.engine.remote.view(), b.engine.remote.view());
    assert!(!dir.join("rb/data/remote_relay.json").exists(), "a key goes only to a computer of one's own");
    assert_eq!((a.unreached.lock().unwrap().clone(), b.unreached.lock().unwrap().clone()), (vec!["rb".to_string()], vec!["ra".to_string()]), "told once");

    // a key the server does not know
    key(&b, "akt_not-the-right-one").unwrap();
    assert!(until(60, || trouble(&b, &a) == Some("relay_wrong".into())), "{}", b.engine.remote.view());

    // Paired once more as the user's own computer. The key somebody wrote there himself stays for as long as the server
    // takes it; this one it does not, so ours comes in its place.
    for p in [&a, &b] {
        p.paired.lock().unwrap().clear();
    }
    let again = |p: &Program, q: &Program, own: bool| {
        let code = p.engine.remote.pair_show(true).unwrap();
        q.engine.remote.pair_type(&code, own).unwrap();
        assert!(until(10, || !p.paired.lock().unwrap().is_empty() && !q.paired.lock().unwrap().is_empty()), "{} {}", p.pairing(), q.pairing());
    };
    again(&a, &b, true);
    assert!(until(40, || a.far().is_some() && b.far().is_some()), "{} {}", a.engine.remote.view(), b.engine.remote.view());
    assert_eq!(b.came.lock().unwrap().drain(..).collect::<Vec<_>>(), ["ra"], "told once");
    key(&b, "").unwrap();
    // (nobody plants a key in a computer whose user does not call the other one his own)
    for own in [false, true] {
        for p in [&a, &b] {
            p.paired.lock().unwrap().clear();
        }
        again(&a, &b, own);
        assert_eq!(b.engine.remote.view()["relayKey"], own);
    }
    let kept = fs::read_to_string(dir.join("rb/data/remote_relay.json")).unwrap();
    assert!(!kept.contains("akt_"), "never in the open: {kept}");
    assert!(until(40, || a.far().is_some() && b.far().is_some()), "{} {}", a.engine.remote.view(), b.engine.remote.view());
    let road = |p: &Program| p.engine.remote.view()["devices"][0]["road"].clone();
    assert_eq!((road(&a), road(&b)), ("relay".into(), "relay".into()));
    assert_eq!(a.engine.remote.view()["devices"].as_array().unwrap().len(), 1, "the same device");
    let sent = dir.join("büyük.bin");
    fs::write(&sent, vec![7u8; 6_000_000]).unwrap();
    assert_eq!(a.send(&sent), Status::Completed);
    assert_eq!(fs::read(dir.join("rb/in/büyük.bin")).unwrap(), fs::read(&sent).unwrap());

    // without the key the way is closed at once, on both sides
    key(&b, "").unwrap();
    assert_eq!(serde_json::from_slice::<Value>(&fs::read(dir.join("rb/data/remote_relay.json")).unwrap()).unwrap(), serde_json::json!({ "removed": true }));
    assert!(until(90, || b.engine.remote.view()["devices"][0]["trouble"] == "relay_here"), "{}", b.engine.remote.view());
    assert!(a.far().is_none());
    assert_eq!(b.engine.remote.view()["relayKey"], false, "what the user took away does not come back by itself");
    // until he asks for it
    let id = a.engine.shared.paths.fingerprint.clone();
    assert!(as_the_window(&b.engine, move |e| e.remote.set_own(&id, true)));
    assert!(until(60, || a.far().is_some() && b.far().is_some()), "{} {}", a.engine.remote.view(), b.engine.remote.view());
    a.engine.stop();
    b.engine.stop();
}

/// Paired first, the key comes later and is written on one computer only.
#[test]
fn a_key_written_on_one_computer_goes_to_the_users_others() {
    use link_kit::relay::testing::{WORD, serve};
    let rt = tokio::runtime::Runtime::new().unwrap();
    let (relay, board, dir) = (rt.block_on(serve()), Board::default(), folder("keys"));
    let far = |name: &str, udp: u16| program_at(&dir.join(name), name, udp, |_| {}, Places { board: Arc::new(board.clone()), stun: Vec::new(), relay: relay.clone(), locals: Vec::new, host: Ipv4Addr::LOCALHOST, again: &[], held: Duration::from_secs(3) });
    let (home, school, laptop, friend) = (far("ev", 47943), far("okul", 47944), far("dizustu", 47945), far("arkadas", 47946));
    let join = |p: &Program, q: &Program, p_own: bool, q_own: bool| {
        for x in [p, q] {
            x.paired.lock().unwrap().clear();
        }
        let code = p.engine.remote.pair_show(p_own).unwrap();
        q.engine.remote.pair_type(&code, q_own).unwrap();
        assert!(until(15, || !p.paired.lock().unwrap().is_empty() && !q.paired.lock().unwrap().is_empty()), "{} {}", p.pairing(), q.pairing());
    };
    join(&home, &school, true, true);
    // the laptop knows only the one at school
    join(&school, &laptop, true, true);
    // the friend says that this is his own computer; here nobody has said so
    join(&home, &friend, false, true);
    let has = |p: &Program| p.engine.remote.view()["relayKey"] == true;
    assert!([&home, &school, &laptop, &friend].iter().all(|p| !has(p)));
    as_the_window(&home.engine, |e| e.remote.relay_key(WORD)).unwrap();
    assert!(until(60, || has(&school) && has(&laptop)), "{} {}", school.engine.remote.view(), laptop.engine.remote.view());
    assert!(until(60, || laptop.far().is_some() && home.far().is_some()), "{} {}", home.engine.remote.view(), laptop.engine.remote.view());
    assert_eq!((school.came.lock().unwrap().clone(), laptop.came.lock().unwrap().clone()), (vec!["ev".to_string()], vec!["okul".to_string()]));
    let trouble = || friend.engine.remote.view()["devices"][0]["trouble"].clone();
    assert!(until(60, || trouble() == "relay_here"), "{}", friend.engine.remote.view());
    assert!(!has(&friend) && !dir.join("arkadas/data/remote_relay.json").exists());
    // the user marks it later on: now it goes there too
    let id = friend.engine.shared.paths.fingerprint.clone();
    assert!(as_the_window(&home.engine, move |e| e.remote.set_own(&id, true)));
    assert!(until(60, || has(&friend)), "{}", friend.engine.remote.view());
    // it is kept like one that was written there, and is still there after a new start
    let kept = fs::read_to_string(dir.join("okul/data/remote_relay.json")).unwrap();
    assert!(!kept.contains("akt_"), "never in the open: {kept}");
    school.engine.stop();
    drop(school);
    let school = far("okul", 47944);
    assert!(has(&school));
    assert_eq!(school.engine.remote.view()["devices"].as_array().unwrap().iter().map(|d| d["own"].clone()).collect::<Vec<_>>(), [true, true]);
    for p in [home, school, laptop, friend] {
        p.engine.stop();
    }
    let _ = fs::remove_dir_all(dir);
}

/// A direct way opens while a file is on its way over the server: the file arrives whole, the next one goes the new way.
#[test]
fn a_file_survives_the_change_to_a_direct_way() {
    use link_kit::relay::testing::{WORD, serve_at};
    static OPEN: AtomicBool = AtomicBool::new(false);
    let rt = tokio::runtime::Runtime::new().unwrap();
    // 4 MB a second
    let (relay, board, dir) = (rt.block_on(serve_at(4e6, Duration::ZERO)), Board::default(), folder("change"));
    let far = |name: &str, udp: u16| program_at(&dir.join(name), name, udp, |_| {}, Places {
        board: Arc::new(board.clone()), stun: Vec::new(), relay: relay.clone(), host: Ipv4Addr::LOCALHOST, again: const { &[Duration::from_secs(1)] }, held: Duration::from_secs(3),
        locals: || if OPEN.load(Ordering::SeqCst) { vec![(Ipv4Addr::LOCALHOST, 8)] } else { vec![] },
    });
    let (a, b) = (far("ca", 47947), far("cb", 47948));
    as_the_window(&a.engine, |e| e.remote.relay_key(WORD)).unwrap();
    pair(&a, &b, true, true);
    let road = |p: &Program| p.engine.remote.view()["devices"][0]["road"].clone();
    assert_eq!((road(&a), road(&b)), ("relay".into(), "relay".into()));
    let sent = dir.join("film.bin");
    fs::write(&sent, (0..40_000_000u32).map(|i| (i * 7 % 253) as u8).collect::<Vec<_>>()).unwrap();
    let job = a.engine.send(&a.far().unwrap(), &[sent.clone()]).remove(0);
    let done = || job.read(|t| t.done);
    assert!(until(20, || done() > 4_000_000));
    OPEN.store(true, Ordering::SeqCst);
    assert!(until(15, || road(&a) == "near" && road(&b) == "near"), "{}", a.engine.remote.view());
    let then = done();
    assert!(job.busy.load(Ordering::SeqCst) && then < 36_000_000, "still under way: {then}");
    assert!(a.far().is_some() && b.far().is_some(), "never away");
    assert!(until(60, || !job.busy.load(Ordering::SeqCst)));
    assert_eq!(job.read(|t| (t.status, t.error.clone())), (Status::Completed, None));
    assert_eq!(fs::read(dir.join("cb/in/film.bin")).unwrap(), fs::read(&sent).unwrap());
    let begun = Instant::now();
    let second = dir.join("ikinci.bin");
    fs::copy(&sent, &second).unwrap();
    assert_eq!(a.send(&second), Status::Completed);
    // (over the server it takes ten seconds)
    assert!(begun.elapsed() < Duration::from_secs(8), "{:?}", begun.elapsed());
    assert_eq!(fs::read(dir.join("cb/in/ikinci.bin")).unwrap(), fs::read(&sent).unwrap());
    a.engine.stop();
    b.engine.stop();
    let _ = fs::remove_dir_all(dir);
}
