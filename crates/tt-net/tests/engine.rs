//! Whole programs side by side: they find each other, go on after a break and keep a folder in step.

use std::fs;
use std::net::Ipv4Addr;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tt_core::config::Config;
use tt_core::transfer::Status;
use tt_net::discovery::Ports;
use tt_net::engine::Engine;
use tt_net::shared::{Event, Paths, Settings};
use tt_net::syncer::PairState;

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

/// Both use the same three discovery ports on the loopback, like two sessions of one computer.
fn program(dir: &Path, name: &str, main: u16) -> Arc<Engine> {
    let paths = Paths {
        data: dir.join("data"),
        downloads: dir.join("in"),
        home: dir.into(),
        ports: Ports { main, spares: vec![main + 1], host: Ipv4Addr::LOCALHOST },
        fingerprint: tt_net::identity::cert_sha256(name.as_bytes()),
    };
    let mut settings = Settings::from_config(&Config::load(&dir.join("config.json")), &paths);
    settings.device_name = name.into();
    settings.port = 0;
    let events = |event| {
        if let Event::Question(question) = event {
            question.answer(true, true);
        }
        true
    };
    let engine = Engine::new(paths, settings, Arc::new(events)).unwrap();
    engine.start(Duration::ZERO).unwrap();
    engine
}

fn folder(name: &str) -> PathBuf {
    let dir = std::env::temp_dir().join(format!("tt_engine_{name}_{}", tt_net::new_id()));
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn sees(a: &Engine, name: &str) -> Option<tt_net::discovery::Device> {
    a.discovery.devices().into_iter().find(|d| d.online && d.name == name)
}

#[test]
fn a_send_goes_on_when_the_device_or_the_program_comes_back() {
    let (da, db) = (folder("a"), folder("b"));
    let (a, b) = (program(&da, "bir", 39643), program(&db, "iki", 39643));
    assert!(until(10, || sees(&a, "iki").is_some()));
    let big = da.join("büyük.bin");
    fs::write(&big, vec![7u8; 24_000_000]).unwrap();
    let slow = |e: &Engine, limit| {
        let mut s = (*e.shared.settings()).clone();
        s.speed_limit = limit;
        e.apply(s).unwrap();
    };
    slow(&a, 6_000_000);
    let device = sees(&a, "iki").unwrap();
    let id = a.send(&device, std::slice::from_ref(&big))[0].id.clone();
    assert!(until(15, || a.shared.jobs.get(&id).unwrap().read(|t| t.done > 4_000_000)));
    // The sender's program ends in the middle and starts again: it goes on by itself.
    a.stop();
    drop(a);
    let a = program(&da, "bir", 39643);
    let job = a.shared.jobs.get(&id).expect("the unfinished send is back");
    assert!(until(30, || job.read(|t| t.status == Status::Completed)), "{:?}", job.snapshot());
    assert!(job.read(|t| t.resumed_from) >= 3_000_000, "{:?}", job.snapshot());
    assert_eq!(fs::read(db.join("in/büyük.bin")).unwrap(), fs::read(&big).unwrap());
    assert!(a.shared.store.pending().is_empty());
    // Given up while it waits.
    b.stop();
    assert!(until(10, || sees(&a, "iki").is_none()));
    let id = a.send(&device, &[big])[0].id.clone();
    a.cancel(&id);
    assert!(until(10, || a.shared.jobs.get(&id).unwrap().read(|t| t.status == Status::Cancelled)));
    a.stop();
    let _ = (fs::remove_dir_all(da), fs::remove_dir_all(db));
}

#[test]
fn a_folder_stays_in_step() {
    let (da, db) = (folder("c"), folder("d"));
    let (a, b) = (program(&da, "üç", 39647), program(&db, "dört", 39647));
    assert!(until(10, || sees(&a, "dört").is_some()));
    let src = da.join("Notlar");
    fs::create_dir_all(src.join("alt")).unwrap();
    fs::write(src.join("bir.txt"), "1").unwrap();
    let pair = a.syncer.add(&src, &b.shared.paths.fingerprint, "dört").unwrap();
    assert!(a.syncer.add(&src, &b.shared.paths.fingerprint, "dört").is_none());
    let there = db.join("in/Notlar");
    assert!(until(10, || there.join("bir.txt").is_file()));
    assert!(until(5, || a.syncer.pairs()[0].state == PairState::UpToDate));
    // Changes go over by themselves; a program's working files do not.
    fs::write(src.join("alt/iki.txt"), "2").unwrap();
    fs::write(src.join("~$iki.docx"), "x").unwrap();
    assert!(until(12, || there.join("alt/iki.txt").is_file()));
    assert!(!there.join("~$iki.docx").exists());
    // Deleted here: it stays there. Deleted there: "now" brings it back.
    fs::remove_file(src.join("bir.txt")).unwrap();
    fs::remove_file(there.join("alt/iki.txt")).unwrap();
    assert!(until(12, || a.syncer.pairs()[0].state == PairState::UpToDate));
    a.syncer.run_now(&pair.id);
    assert!(until(10, || there.join("alt/iki.txt").is_file()));
    assert!(there.join("bir.txt").is_file());
    a.syncer.set_enabled(&pair.id, false);
    assert_eq!(a.syncer.pairs()[0].state, PairState::Off);
    a.syncer.remove(&pair.id);
    assert!(a.syncer.pairs().is_empty() && there.is_dir());
    a.stop();
    b.stop();
    let _ = (fs::remove_dir_all(da), fs::remove_dir_all(db));
}
