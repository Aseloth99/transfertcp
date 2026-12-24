//! Two whole devices on the loopback: every way a transfer can go.

mod common;

use common::{Device, device, device_in, file, same, until, wait};
use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::Ordering;
use std::time::{Duration, Instant};
use tt_core::admission::TrustBook;
use tt_core::transfer::{Status, Transfer};
use tt_net::client::{Policy, Session, Target, send_text};
use tt_net::send::{gather, send};

fn go(from: &Device, to: &Device, paths: &[PathBuf]) -> Vec<Transfer> {
    wait(&send(&from.shared, &to.target(), &gather(paths), None, &Policy::Window))
}

#[test]
fn files_folders_and_empty_ones_arrive_encrypted_and_plain() {
    let (a, b) = (device("a1"), device("b1"));
    for encrypt in [true, false] {
        a.change(|s| s.encrypt = encrypt);
        // The devices pinned each other in the encrypted round: a plain one is refused.
        if !encrypt {
            let one = file(&a.dir, "src/düz.bin", 10);
            assert_eq!(go(&a, &b, &[one])[0].status, Status::Failed);
            a.shared.trust.change(&mut |l| l.clear() > 0);
            b.shared.trust.change(&mut |l| l.clear() > 0);
        }
        let src = a.dir.join(format!("src{encrypt}"));
        let big = file(&src, "büyük dosya.bin", 23_456_789);
        let empty = file(&src, "boş.txt", 0);
        file(&src, "Klasör/alt/bir.txt", 5);
        file(&src, "Klasör/iki.txt", 1_000_000);
        let done = go(&a, &b, &[big.clone(), empty, src.join("Klasör")]);
        assert_eq!(done.len(), 4);
        for t in &done {
            assert_eq!((t.status, t.verified, t.done), (Status::Completed, true, t.size), "{t:?}");
        }
        assert!(same(&big, &b.inbox().join("büyük dosya.bin")));
        assert!(same(&src.join("Klasör/alt/bir.txt"), &b.inbox().join("Klasör/alt/bir.txt")));
        assert_eq!(fs::read(b.inbox().join("boş.txt")).unwrap().len(), 0);
        assert!(!b.inbox().join("büyük dosya.bin.part").exists() && !b.inbox().join("büyük dosya.bin.part.meta").exists());
    }
    // One question for the whole batch each time (the second time after the lists were cleared).
    assert_eq!(b.questions.lock().unwrap().iter().filter(|q| q.contains("Offer")).count(), 2, "{:?}", b.questions.lock().unwrap());
    let received = b.shared.store.history("", 100, 0);
    assert_eq!(received.iter().filter(|r| r.status == "completed" && r.direction == "receive").count(), 8);
    assert!(a.shared.store.pending().is_empty());
    a.end();
    b.end();
}

#[test]
fn a_no_reaches_the_sender_and_nothing_arrives() {
    let (a, b) = (device("a2"), device("b2"));
    *b.answer.lock().unwrap() = (false, false);
    let one = file(&a.dir, "src/bir.txt", 100);
    let two = file(&a.dir, "src/iki.txt", 100);
    let done = go(&a, &b, &[one.clone(), two]);
    for t in &done {
        assert_eq!(t.status, Status::Failed);
        assert_eq!(t.error.as_deref(), Some("Alıcı gönderimi kabul etmedi."));
    }
    assert!(!b.inbox().join("bir.txt").exists());
    assert_eq!(b.asked(), 1);
    // Once only: accepted this time, asked again next time.
    let (c, d) = (device("a3"), device("b3"));
    *d.answer.lock().unwrap() = (true, false);
    assert_eq!(go(&c, &d, std::slice::from_ref(&one))[0].status, Status::Completed);
    assert_eq!(go(&c, &d, std::slice::from_ref(&one))[0].status, Status::Completed);
    assert_eq!(d.asked(), 2);
    for x in [a, b, c, d] {
        x.end();
    }
}

#[test]
fn many_small_files_share_connections() {
    let (a, b) = (device("a4"), device("b4"));
    let src = a.dir.join("çok");
    for i in 0..600 {
        file(&src, &format!("k{}/d{i}.txt", i % 7), 100 + i);
    }
    let begun = Instant::now();
    let done = go(&a, &b, std::slice::from_ref(&src));
    let took = begun.elapsed();
    assert!(done.len() == 600 && done.iter().all(|t| t.status == Status::Completed));
    assert!(same(&src.join("k3/d10.txt"), &b.inbox().join("çok/k3/d10.txt")));
    println!("600 files in {took:?}");
    assert!(took < Duration::from_secs(25), "{took:?}");
    a.end();
    b.end();
}

#[test]
fn pause_resume_and_cancel_from_both_sides() {
    let (a, b) = (device("a5"), device("b5"));
    a.change(|s| s.speed_limit = 6_000_000);
    let big = file(&a.dir, "src/uzun.bin", 9_000_000);
    let received = |b: &Device| b.shared.jobs.all().into_iter().find(|j| j.busy.load(Ordering::SeqCst));
    for side in ["sender", "receiver"] {
        let jobs = send(&a.shared, &b.target(), &gather(std::slice::from_ref(&big)), None, &Policy::Window);
        assert!(until(10, || received(&b).is_some_and(|j| j.read(|t| t.done > 0))));
        let other = received(&b).unwrap();
        let mine = if side == "sender" { &jobs[0] } else { &other };
        mine.set_paused(true);
        assert!(until(5, || jobs[0].read(|t| t.status) == Status::Paused && other.read(|t| t.status) == Status::Paused), "{side}");
        std::thread::sleep(Duration::from_millis(400));
        let held = jobs[0].read(|t| t.done);
        std::thread::sleep(Duration::from_millis(500));
        assert!(jobs[0].read(|t| t.done) <= held + 1_500_000, "{side}");
        mine.set_paused(false);
        assert_eq!(wait(&jobs)[0].status, Status::Completed, "{side}");
        assert!(same(&big, &b.inbox().join("uzun.bin")));
    }
    for side in ["sender", "receiver"] {
        let _ = fs::remove_file(b.inbox().join("uzun.bin"));
        let jobs = send(&a.shared, &b.target(), &gather(std::slice::from_ref(&big)), None, &Policy::Window);
        assert!(until(10, || received(&b).is_some_and(|j| j.read(|t| t.done > 0))));
        let other = received(&b).unwrap();
        if side == "sender" { jobs[0].cancel() } else { other.cancel() }
        assert_eq!(wait(&jobs)[0].status, Status::Cancelled, "{side}");
        assert!(until(5, || other.read(|t| t.status) == Status::Cancelled), "{side}: {:?}", other.snapshot());
        assert_eq!(jobs[0].read(|t| t.cancelled_by_receiver), side == "receiver");
        assert!(until(3, || !b.inbox().join("uzun.bin.part").exists()), "{side}");
        assert!(!b.inbox().join("uzun.bin").exists());
    }
    a.end();
    b.end();
}

#[test]
fn a_broken_transfer_goes_on_where_it_stopped() {
    let (a, b) = (device("a6"), device("b6"));
    a.change(|s| s.speed_limit = 8_000_000);
    let big = file(&a.dir, "src/yarım.bin", 12_000_000);
    let jobs = send(&a.shared, &b.target(), &gather(std::slice::from_ref(&big)), None, &Policy::Window);
    assert!(until(10, || jobs[0].read(|t| t.done > 3_000_000)));
    // The receiver's program dies and comes back on the same port.
    let (dir, port) = (b.dir.clone(), b.port);
    b.shared.closing.store(true, Ordering::SeqCst);
    b.server.stop();
    assert!(until(5, || jobs[0].read(|t| t.retry > 0)));
    drop(b);
    a.change(|s| s.speed_limit = 0);
    let b = device_in("b6", dir);
    // The test asks for any port: bring the new one to where the sender looks.
    let mut settings = (*b.shared.settings()).clone();
    settings.port = port;
    b.shared.set_settings(settings);
    b.server.start(Duration::from_secs(3)).unwrap();
    let done = wait(&jobs);
    assert_eq!(done[0].status, Status::Completed, "{:?}", done[0]);
    assert!(done[0].resumed_from >= 2_000_000, "{}", done[0].resumed_from);
    assert!(same(&big, &b.inbox().join("yarım.bin")));
    a.end();
    b.end();
}

#[test]
fn an_absent_receiver_leaves_the_send_waiting() {
    let (a, b) = (device("a7"), device("b7"));
    let one = file(&a.dir, "src/bekle.txt", 10);
    let target = b.target();
    b.server.stop();
    let jobs = send(&a.shared, &target, &gather(&[one]), None, &Policy::Window);
    assert!(until(5, || jobs[0].read(|t| t.status) == Status::Connecting));
    assert_eq!(a.shared.store.pending().len(), 1);
    // The user gives up: at once, and nothing is left to go on with.
    let begun = Instant::now();
    jobs[0].cancel();
    assert_eq!(wait(&jobs)[0].status, Status::Cancelled);
    assert!(begun.elapsed() < Duration::from_secs(8));
    assert!(a.shared.store.pending().is_empty());
    a.end();
    b.end();
}

#[test]
fn texts_and_changed_certificates() {
    let (a, b) = (device("a8"), device("b8"));
    let never: tt_net::wire::StopCheck = Arc::new(|| false);
    let policy = Policy::Window;
    send_text(&a.shared, &b.target(), &policy, "1", "merhaba\ndünya", &never).unwrap();
    assert_eq!(*b.texts.lock().unwrap(), ["merhaba\ndünya"]);
    assert_eq!(b.shared.store.history("dünya", 5, 0)[0].kind, "text");
    assert!(send_text(&a.shared, &b.target(), &policy, "2", "  ", &never).is_err());

    // The receiver comes back with a new certificate (lost its files): only the user may accept that.
    let list = a.shared.trust.read();
    let pin = list.find(&b.shared.paths.fingerprint).unwrap().pin().unwrap();
    a.shared.trust.change(&mut |l| l.repin(&b.shared.paths.fingerprint, &"0".repeat(64), Some(true), chrono::Utc::now()));
    a.cert_answer.store(false, Ordering::SeqCst);
    let refused = send_text(&a.shared, &b.target(), &policy, "3", "gizli", &never).unwrap_err();
    assert_eq!(refused.user_text(), "Kimliği onaylanmayan cihaza gönderilmedi.");
    assert_eq!(b.texts.lock().unwrap().len(), 1);
    assert_eq!(a.asked(), 1);
    // The command line never asks.
    let strict = Policy::Strict { fingerprints: vec![b.shared.paths.fingerprint.clone()], pin: true };
    assert!(send_text(&a.shared, &b.target(), &strict, "4", "x", &never).is_err());
    a.shared.trust.change(&mut |l| l.repin(&b.shared.paths.fingerprint, &pin, None, chrono::Utc::now()));
    send_text(&a.shared, &b.target(), &strict, "5", "komut", &never).unwrap();
    // A device that is not the chosen one.
    let wrong = Target { fingerprint: Some("ab".repeat(32)), ..b.target() };
    assert!(send_text(&a.shared, &wrong, &policy, "6", "x", &never).is_err());
    a.end();
    b.end();
}

/// The router gave a known device's address to another one: the user is asked once, and a yes settles it.
#[test]
fn a_known_address_that_moved_to_another_device() {
    let (a, b, c) = (device("a9"), device("b9"), device("c9"));
    let never: tt_net::wire::StopCheck = Arc::new(|| false);
    send_text(&a.shared, &b.target(), &Policy::Window, "1", "bir", &never).unwrap();
    assert_eq!(a.asked(), 0);
    a.cert_answer.store(false, Ordering::SeqCst);
    let refused = send_text(&a.shared, &c.target(), &Policy::Window, "2", "iki", &never).unwrap_err();
    assert_eq!(refused.user_text(), "Kimliği onaylanmayan cihaza gönderilmedi.");
    assert_eq!((a.asked(), c.texts.lock().unwrap().len()), (1, 0));
    // a no holds for a minute without asking again; here the other device is asked about through a new list
    let d = device("d9");
    a.cert_answer.store(true, Ordering::SeqCst);
    send_text(&a.shared, &d.target(), &Policy::Window, "3", "üç", &never).unwrap();
    send_text(&a.shared, &d.target(), &Policy::Window, "4", "dört", &never).unwrap();
    assert_eq!((a.asked(), d.texts.lock().unwrap().len()), (2, 2));
    // the first device is still known, only without this address
    assert!(a.shared.trust.read().find(&b.shared.paths.fingerprint).unwrap().pin().is_some());
    send_text(&a.shared, &b.target(), &Policy::Window, "5", "beş", &never).unwrap();
    assert_eq!(a.asked(), 2);
    for device in [a, b, c, d] {
        device.end();
    }
}

#[test]
fn folder_sync_sends_what_is_missing_and_spares_local_edits() {
    let (a, b) = (device("a9"), device("b9"));
    let src = a.dir.join("Belgeler");
    file(&src, "bir.txt", 100);
    file(&src, "alt/iki.txt", 200);
    let round = |a: &Device, b: &Device| -> HashMap<String, Status> {
        let jobs = send(&a.shared, &b.target(), &gather(std::slice::from_ref(&src)), Some("pair-1"), &Policy::Window);
        wait(&jobs).into_iter().filter(|t| t.status != Status::Connecting).map(|t| (t.name, t.status)).collect()
    };
    assert_eq!(round(&a, &b).len(), 2);
    let there = b.inbox().join("Belgeler");
    assert!(same(&src.join("alt/iki.txt"), &there.join("alt/iki.txt")));
    assert_eq!(round(&a, &b).len(), 0); // nothing new
    file(&src, "üç.txt", 300);
    fs::remove_file(there.join("bir.txt")).unwrap();
    let second = round(&a, &b);
    assert!(second.len() == 2 && second.contains_key("üç.txt") && second.contains_key("bir.txt"), "{second:?}");
    // Edited on both sides: theirs stays, ours comes beside it.
    std::thread::sleep(Duration::from_millis(20));
    fs::write(there.join("alt/iki.txt"), "benim notum").unwrap();
    file(&src, "alt/iki.txt", 250);
    assert_eq!(round(&a, &b).len(), 1);
    assert_eq!(fs::read_to_string(there.join("alt/iki.txt")).unwrap(), "benim notum");
    assert!(same(&src.join("alt/iki.txt"), &there.join("alt/iki (1).txt")));
    assert_eq!(b.asked(), 1); // trusted since the first time
    a.end();
    b.end();
}

#[test]
fn a_long_sync_list_is_asked_in_parts_and_leaves_nothing_behind() {
    const FILES: usize = tt_core::protocol::SYNC_MAX_FILES + 50;
    let (a, b) = (device("a11"), device("b11"));
    let src = a.dir.join("Arşiv");
    for i in 0..FILES {
        file(&src, &format!("{:02}/{i:05}.txt", i / 100), 10 + i % 7);
    }
    let round = || wait(&send(&a.shared, &b.target(), &gather(std::slice::from_ref(&src)), Some("pair-1"), &Policy::Window));
    assert!(round().iter().all(|t| t.status == Status::Completed));
    let rows = a.shared.store.history("", 10_000, 0).len();
    assert_eq!(rows, FILES);
    let cards: Vec<String> = a.shared.jobs.all().iter().map(|j| j.id.clone()).collect();
    a.shared.jobs.remove(&cards);

    // One file of each part is gone over there, one is new: only these three come.
    let gone = ["00/00007.txt".to_string(), format!("{:02}/{:05}.txt", (FILES - 1) / 100, FILES - 1)];
    for name in &gone {
        fs::remove_file(b.inbox().join("Arşiv").join(name)).unwrap();
    }
    file(&src, "yeni.txt", 5);
    round();
    let mut sent: Vec<_> = a.shared.jobs.all().iter().map(|j| j.snapshot()).map(|t| (t.relative_path.unwrap(), t.status)).collect();
    sent.sort_by(|x, y| x.0.cmp(&y.0));
    let expected = [&gone[0], &gone[1], &"yeni.txt".to_string()].map(|n| (format!("Arşiv/{n}"), Status::Completed));
    assert_eq!(sent, expected);
    assert!(gone.iter().all(|n| same(&src.join(n), &b.inbox().join("Arşiv").join(n))));
    // The others leave no card, no history row, and are known as sent.
    assert_eq!(a.shared.store.history("", 10_000, 0).len(), rows + 3);
    assert_eq!(a.shared.store.sent_journal("pair-1").len(), FILES + 1);
    a.end();
    b.end();
}

#[test]
fn stale_and_wrong_requests_are_refused() {
    let (a, b) = (device("a10"), device("b10"));
    let never: tt_net::wire::StopCheck = Arc::new(|| false);
    let hostile = [("../kaçak.txt", None), ("a.txt", Some("..\\..\\kaçak.txt")), ("C:\\Windows\\x.txt", None)];
    for (i, (name, relative)) in hostile.into_iter().enumerate() {
        let mut session = Session::open(&a.shared, &b.target(), &Policy::Window, &never).unwrap();
        let info = tt_core::protocol::FileInfo {
            transfer_id: format!("h{i}"), filename: name.into(), filesize: 0, relative_path: relative.map(str::to_string), ..Default::default()
        };
        session.wire.send(&tt_core::protocol::file_info(&info)).unwrap();
        let _ = session.wire.receive();
        let _ = session.wire.send(&tt_core::protocol::transfer_complete(&info.transfer_id, ""));
        let _ = session.wire.receive();
        session.wire.close();
    }
    assert!(!b.dir.join("kaçak.txt").exists() && !b.dir.parent().unwrap().join("kaçak.txt").exists());
    // A sync question without an accepted offer gets nothing.
    let mut session = Session::open(&a.shared, &b.target(), &Policy::Window, &never).unwrap();
    session.wire.send(&tt_core::protocol::sync_query("none", "pair-1", &[])).unwrap();
    assert!(session.wire.receive().is_err());
    a.end();
    b.end();
}
