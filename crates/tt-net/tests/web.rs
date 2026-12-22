//! Sharing with a browser, over real sockets: who gets in, what arrives, what can be taken.
mod common;

use std::fs;
use std::io::{Read, Write};
use std::net::{Shutdown, TcpStream};
use std::sync::Arc;
use std::sync::atomic::Ordering;
use std::time::Duration;

use common::{Device, device, file, same, until};
use serde_json::Value;
use tt_core::transfer::{Direction, Status};
use tt_net::web::WebShare;

struct Page {
    web: Arc<WebShare>,
    port: u16,
    base: String,
}

fn open(d: &Device) -> Page {
    let web = WebShare::new(d.shared.clone());
    web.start(0).unwrap();
    let view = web.view();
    let url = view["links"][0]["url"].as_str().unwrap().to_string();
    let (host, base) = url.strip_prefix("http://").unwrap().split_once('/').unwrap();
    Page { port: host.rsplit(':').next().unwrap().parse().unwrap(), base: format!("/{base}"), web }
}

struct Answer {
    status: u16,
    head: String,
    body: Vec<u8>,
}

impl Answer {
    fn json(&self) -> Value {
        serde_json::from_slice(&self.body).unwrap_or_default()
    }
}

impl Page {
    fn raw(&self, request: &[u8], body: &[u8]) -> Answer {
        let mut s = TcpStream::connect(("127.0.0.1", self.port)).unwrap();
        s.set_read_timeout(Some(Duration::from_secs(20))).unwrap();
        s.write_all(request).unwrap();
        let _ = s.write_all(body);
        let mut all = Vec::new();
        let _ = s.read_to_end(&mut all);
        let at = all.windows(4).position(|w| w == b"\r\n\r\n").unwrap_or(all.len());
        let head = String::from_utf8_lossy(&all[..at]).into_owned();
        let status = head.split(' ').nth(1).and_then(|c| c.parse().ok()).unwrap_or(0);
        Answer { status, head, body: all.get(at + 4..).unwrap_or_default().to_vec() }
    }

    fn ask(&self, method: &str, path: &str, extra: &str, body: &[u8]) -> Answer {
        let head = format!(
            "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nUser-Agent: Mozilla/5.0 (iPhone; CPU)\r\nConnection: close\r\n{extra}Content-Length: {}\r\n\r\n",
            self.port,
            body.len()
        );
        self.raw(head.as_bytes(), body)
    }

    fn get(&self, rest: &str) -> Answer {
        self.ask("GET", &format!("{}{rest}", self.base), "", b"")
    }

    fn post(&self, rest: &str, body: &[u8]) -> Answer {
        self.ask("POST", &format!("{}{rest}", self.base), "", body)
    }
}

#[test]
fn only_the_key_or_the_code_opens_the_page() {
    let d = device("web-key");
    let p = open(&d);
    let page = p.get("");
    assert_eq!(page.status, 200);
    let text = String::from_utf8(page.body.clone()).unwrap();
    assert!(text.contains(r#"data-mode="share""#) && !text.contains("{{") && page.head.contains("Content-Security-Policy: default-src 'none'"));
    // without the key: the door, nothing else
    assert!(String::from_utf8(p.ask("GET", "/", "", b"").body).unwrap().contains(r#"data-mode="door""#));
    for path in ["/0123456789abcdef01234567/", "/0123456789abcdef01234567/list", "/x/file/1/a", "/list", "/../../windows/win.ini"] {
        assert_eq!(p.ask("GET", path, "", b"").status, 404, "{path}");
    }
    // a site that leads its own name here
    let rebound = format!("GET {}list HTTP/1.1\r\nHost: evil.example\r\n\r\n", p.base);
    assert_eq!(p.raw(rebound.as_bytes(), b"").status, 403);
    // the six digits
    let code = p.web.view()["code"].as_str().unwrap().to_string();
    let wrong = if code == "000000" { "000001" } else { "000000" };
    assert_eq!(p.ask("POST", "/code", "", wrong.as_bytes()).json()["error"], "code");
    assert_eq!(p.ask("POST", "/code", "", code.as_bytes()).json()["to"], p.base.as_str());
    let all: Vec<_> = std::thread::scope(|s| (0..9).map(|_| s.spawn(|| p.ask("POST", "/code", "", wrong.as_bytes()).status)).collect::<Vec<_>>().into_iter().map(|h| h.join().unwrap()).collect());
    assert!(all.iter().all(|s| *s == 403));
    assert_eq!(p.ask("POST", "/code", "", code.as_bytes()).json()["error"], "locked", "ten wrong ones end the code");
    assert!(p.web.view()["code"].is_null());
    assert_eq!(p.get("list").status, 200, "whoever has the key stays");
    // ended: the key opens nothing any more
    p.web.stop();
    assert!(p.web.view().is_null());
    assert!(until(3, || TcpStream::connect(("127.0.0.1", p.port)).is_err()));
    d.end();
}

#[test]
fn files_folders_and_texts_come_in() {
    let d = device("web-in");
    let p = open(&d);
    let photo = file(&d.home(), "kaynak/foto.bin", 3_000_000);
    let data = fs::read(&photo).unwrap();
    let r = p.post("upload?name=tatil%20%C5%9F.jpg&batch=ab12", &data);
    assert_eq!((r.status, r.json()["name"].as_str()), (200, Some("tatil ş.jpg")), "{}", r.head);
    assert!(same(&photo, &d.inbox().join("tatil ş.jpg")));
    // the same name again: beside it, never over it
    assert_eq!(p.post("upload?name=tatil%20%C5%9F.jpg&batch=ab13", b"baska").json()["name"], "tatil ş (1).jpg");
    assert!(same(&photo, &d.inbox().join("tatil ş.jpg")));
    // a folder keeps its shape; a way out of the download folder does not exist
    assert_eq!(p.post("upload?name=a.txt&batch=c1&path=Klas%C3%B6r%2Falt%2Fa.txt", b"icerik").status, 200);
    assert_eq!(fs::read(d.inbox().join("Klasör/alt/a.txt")).unwrap(), b"icerik");
    assert_eq!(p.post("upload?name=x.txt&batch=c2&path=..%2F..%2Fx.txt", b"kacak").status, 200);
    assert_eq!(p.post("upload?name=..%5C..%5Cy.txt&batch=c3", b"kacak").status, 200);
    assert!(!d.home().join("x.txt").exists() && !d.home().join("y.txt").exists());
    assert_eq!(p.post("upload?name=bos.txt&batch=c4", b"").status, 200);
    assert_eq!(fs::read(d.inbox().join("bos.txt")).unwrap(), b"");
    let done = d.shared.jobs.all();
    assert!(done.iter().all(|j| j.read(|t| t.status == Status::Completed && t.direction == Direction::Receive && t.device_name == "iPhone")));
    // a text is shown like any other
    assert_eq!(p.post("text", "https://örnek.example/ş".as_bytes()).status, 200);
    assert_eq!(*d.texts.lock().unwrap(), ["https://örnek.example/ş"]);
    assert_eq!(p.post("text", b"   ").status, 413);
    assert_eq!(p.web.view()["visitors"][0]["name"], "iPhone");
    p.web.stop();
    d.end();
}

#[test]
fn a_broken_or_cancelled_upload_leaves_nothing() {
    let d = device("web-break");
    let p = open(&d);
    let head = format!("POST {}upload?name=yarim.bin&batch=q HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nContent-Length: 5000000\r\n\r\n", p.base, p.port);
    let mut s = TcpStream::connect(("127.0.0.1", p.port)).unwrap();
    s.write_all(head.as_bytes()).unwrap();
    for _ in 0..8 {
        s.write_all(&vec![7u8; 100_000]).unwrap();
        std::thread::sleep(Duration::from_millis(40));
    }
    assert!(until(5, || d.shared.jobs.all().first().is_some_and(|j| j.read(|t| t.done > 0))));
    s.shutdown(Shutdown::Both).unwrap();
    let job = d.shared.jobs.all().remove(0);
    assert!(until(5, || job.read(|t| t.status == Status::Failed)));
    // cancelled in the window
    let mut s = TcpStream::connect(("127.0.0.1", p.port)).unwrap();
    s.write_all(head.replace("yarim", "iptal").as_bytes()).unwrap();
    s.write_all(&vec![7u8; 1_000_000]).unwrap();
    assert!(until(5, || d.shared.jobs.all().len() == 2));
    let job = d.shared.jobs.all().remove(1);
    job.cancel();
    let _ = s.write_all(&vec![7u8; 500_000]);
    assert!(until(5, || job.read(|t| t.status == Status::Cancelled)));
    assert!(until(3, || !job.busy.load(Ordering::SeqCst)));
    assert_eq!(fs::read_dir(d.inbox()).unwrap().count(), 0);
    p.web.stop();
    d.end();
}

#[test]
fn what_the_user_added_can_be_taken() {
    let d = device("web-out");
    let p = open(&d);
    let film = file(&d.home(), "paylas/film ç.bin", 2_000_000);
    file(&d.home(), "paylas/Albüm/1.txt", 100);
    file(&d.home(), "paylas/Albüm/alt/2.txt", 70_000);
    assert_eq!(p.web.add(&[film.clone(), d.home().join("paylas/Albüm"), film.clone()]), 2, "once is enough");
    p.web.set_text("not");
    let list = p.get("list").json();
    assert_eq!((list["items"][0]["name"].as_str(), list["items"][1]["name"].as_str(), list["text"].as_str()), (Some("film ç.bin"), Some("Albüm.zip"), Some("not")));
    let data = fs::read(&film).unwrap();
    let whole = p.get("file/1/film");
    assert!(whole.status == 200 && whole.body == data && whole.head.contains("filename*=UTF-8''film%20%C3%A7.bin"), "{}", whole.head);
    let part = p.ask("GET", &format!("{}file/1/film", p.base), "Range: bytes=1999990-\r\n", b"");
    assert!(part.status == 206 && part.body == data[1_999_990..] && part.head.contains("Content-Range: bytes 1999990-1999999/2000000"), "{}", part.head);
    assert_eq!(p.ask("GET", &format!("{}file/1/film", p.base), "Range: bytes=9999999-\r\n", b"").status, 416);
    let zip = p.get("file/2/Alb");
    assert_eq!((zip.status, zip.body.len() as u64), (200, list["items"][1]["size"].as_u64().unwrap()));
    assert!(zip.body.starts_with(b"PK\x03\x04"));
    let cards = d.shared.jobs.all();
    assert_eq!(cards.len(), 2, "pieces of one file are one card");
    assert!(until(3, || cards.iter().all(|j| j.read(|t| t.status == Status::Completed && t.direction == Direction::Send))));
    // taken off the list
    p.web.remove(1);
    assert_eq!(p.get("file/1/film").status, 404);
    p.web.stop();
    d.end();
}
