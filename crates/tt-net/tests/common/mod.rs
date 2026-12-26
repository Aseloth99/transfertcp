//! A whole device on the loopback, with folders of its own.
#![allow(dead_code)]

use std::fs;
use std::net::Ipv4Addr;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tt_core::config::Config;
use tt_core::transfer::Transfer;
use tt_net::client::Target;
use tt_net::discovery::Ports;
use tt_net::job::Job;
use tt_net::server::Server;
use tt_net::shared::{Event, Paths, Settings, Shared};

struct Printer;

impl log::Log for Printer {
    fn enabled(&self, _: &log::Metadata) -> bool {
        true
    }

    fn log(&self, record: &log::Record) {
        if record.target().starts_with("tt_") {
            println!("{} {:?} {}", record.level(), std::thread::current().name(), record.args());
        }
    }

    fn flush(&self) {}
}

pub struct Device {
    pub shared: Arc<Shared>,
    pub server: Server,
    pub dir: PathBuf,
    pub port: u16,
    /// What the user answers: (accept, always).
    pub answer: Arc<Mutex<(bool, bool)>>,
    pub cert_answer: Arc<AtomicBool>,
    pub questions: Arc<Mutex<Vec<String>>>,
    pub texts: Arc<Mutex<Vec<String>>>,
    /// Keep the questions about receivers open for the test to answer.
    pub hold: Arc<AtomicBool>,
    pub held: Arc<Mutex<Vec<tt_net::shared::CertQuestion>>>,
}

pub fn device(name: &str) -> Device {
    if log::set_logger(&Printer).is_ok() {
        log::set_max_level(log::LevelFilter::Info);
    }
    let dir = std::env::temp_dir().join(format!("tt_loop_{name}_{}", tt_net::new_id()));
    device_in(name, dir)
}

pub fn device_in(name: &str, dir: PathBuf) -> Device {
    let paths = Paths {
        data: dir.join("data"),
        downloads: dir.join("in"),
        home: dir.clone(),
        ports: Ports { main: 0, spares: vec![], host: Ipv4Addr::LOCALHOST },
        fingerprint: tt_net::identity::cert_sha256(name.as_bytes()),
    };
    let mut settings = Settings::from_config(&Config::load(&dir.join("config.json")), &paths);
    settings.device_name = name.into();
    settings.port = 0;
    let (answer, cert_answer) = (Arc::new(Mutex::new((true, true))), Arc::new(AtomicBool::new(true)));
    let (questions, texts) = (Arc::<Mutex<Vec<String>>>::default(), Arc::<Mutex<Vec<String>>>::default());
    let slot: Arc<Mutex<Option<Arc<Shared>>>> = Arc::default();
    let (hold, held) = (Arc::<AtomicBool>::default(), Arc::<Mutex<Vec<tt_net::shared::CertQuestion>>>::default());
    let (hold2, held2) = (hold.clone(), held.clone());
    let (a, c, q, t, s) = (answer.clone(), cert_answer.clone(), questions.clone(), texts.clone(), slot.clone());
    let events = Arc::new(move |event: Event| {
        match event {
            Event::Question(question) => {
                q.lock().unwrap().push(format!("{}{} {:?} {}", if question.peer.plain { "plain " } else { "" }, question.peer.name, question.kind, question.items.iter().map(|i| i.name.as_str()).collect::<Vec<_>>().join(",")));
                let (accept, always) = *a.lock().unwrap();
                question.answer(accept, always);
            }
            Event::Certificate(question) if hold2.load(Ordering::SeqCst) => held2.lock().unwrap().push(question),
            Event::Certificate(question) => {
                q.lock().unwrap().push(if question.plain { "plain" } else { "cert" }.into());
                if let Some(shared) = s.lock().unwrap().clone() {
                    let always = a.lock().unwrap().1;
                    shared.answer_certificate(&question.id, c.load(Ordering::SeqCst), always);
                }
            }
            Event::Text { text, .. } => t.lock().unwrap().push(text),
            _ => {}
        }
        true
    });
    let shared = Shared::new(paths, settings, events).unwrap();
    *slot.lock().unwrap() = Some(shared.clone());
    let server = Server::new(shared.clone());
    let port = server.start(Duration::ZERO).unwrap();
    Device { shared, server, dir, port, answer, cert_answer, questions, texts, hold, held }
}

impl Device {
    pub fn target(&self) -> Target {
        Target { ip: Ipv4Addr::LOCALHOST, port: self.port, name: "alıcı".into(), fingerprint: Some(self.shared.paths.fingerprint.clone()) }
    }

    pub fn home(&self) -> PathBuf {
        self.dir.clone()
    }

    pub fn inbox(&self) -> PathBuf {
        self.dir.join("in")
    }

    pub fn change(&self, edit: impl FnOnce(&mut Settings)) {
        let mut settings = (*self.shared.settings()).clone();
        edit(&mut settings);
        self.shared.set_settings(settings);
    }

    pub fn asked(&self) -> usize {
        self.questions.lock().unwrap().len()
    }

    pub fn end(self) {
        self.shared.closing.store(true, Ordering::SeqCst);
        self.server.stop();
        std::thread::sleep(Duration::from_millis(50));
        drop(self.shared);
        let _ = fs::remove_dir_all(&self.dir);
    }
}

pub fn file(dir: &Path, name: &str, size: usize) -> PathBuf {
    let path = dir.join(name);
    fs::create_dir_all(path.parent().unwrap()).unwrap();
    let mut x = size as u32 | 1;
    let data: Vec<u8> = (0..size)
        .map(|_| {
            x ^= x << 13;
            x ^= x >> 17;
            x ^= x << 5;
            x as u8
        })
        .collect();
    fs::write(&path, data).unwrap();
    path
}

pub fn until(limit: u64, mut done: impl FnMut() -> bool) -> bool {
    let begun = Instant::now();
    while begun.elapsed() < Duration::from_secs(limit) {
        if done() {
            return true;
        }
        std::thread::sleep(Duration::from_millis(10));
    }
    false
}

pub fn wait(jobs: &[Arc<Job>]) -> Vec<Transfer> {
    assert!(until(40, || jobs.iter().all(|j| !j.busy.load(Ordering::SeqCst))), "{:?}", jobs[0].snapshot());
    jobs.iter().map(|j| j.snapshot()).collect()
}

pub fn same(a: &Path, b: &Path) -> bool {
    fs::read(a).unwrap() == fs::read(b).unwrap()
}
