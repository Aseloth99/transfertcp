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
    // One question for the whole batch each time (the yes to encrypted files does not cover the others).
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
fn a_file_the_receiver_is_still_writing_is_tried_again() {
    let (a, b, c) = (device("a7"), device("b7"), device("c7"));
    a.change(|s| s.speed_limit = 6_000_000);
    let first = file(&a.dir, "src/aynı.bin", 9_000_000);
    let second = file(&c.dir, "src/aynı.bin", 400_000);
    let slow = send(&a.shared, &b.target(), &gather(&[first]), None, &Policy::Window);
    assert!(until(10, || slow[0].read(|t| t.done > 0)));
    slow[0].set_paused(true);
    // refused now, but not given up
    let other = send(&c.shared, &b.target(), &gather(std::slice::from_ref(&second)), None, &Policy::Window);
    assert!(until(10, || other[0].read(|t| t.retry > 0)), "{:?}", other[0].snapshot());
    assert!(other[0].read(|t| t.error.as_deref().is_some_and(|e| e.contains(tt_core::errors::BUSY))), "{:?}", other[0].snapshot());
    slow[0].set_paused(false);
    assert_eq!(wait(&slow)[0].status, Status::Completed);
    let done = wait(&other);
    assert_eq!((done[0].status, done[0].error.as_deref()), (Status::Completed, None), "{:?}", done[0]);
    for d in [a, b, c] {
        d.end();
    }
}

#[test]
fn a_broken_transfer_goes_on_where_it_stopped() {
    let (a, b) = (device("a6"), device("b6"));
    a.change(|s| s.speed_limit = 8_000_000);
    // (long enough: a busy computer may let this thread wait for seconds, and there must still be something to break)
    let big = file(&a.dir, "src/yarım.bin", 60_000_000);
    let jobs = send(&a.shared, &b.target(), &gather(std::slice::from_ref(&big)), None, &Policy::Window);
    assert!(until(10, || jobs[0].read(|t| t.done > 3_000_000)));
    // The receiver's program dies and comes back on the same port.
    let (dir, port) = (b.dir.clone(), b.port);
    b.shared.closing.store(true, Ordering::SeqCst);
    b.server.stop();
    assert!(until(20, || jobs[0].read(|t| t.retry > 0)), "{:?}", jobs[0].snapshot());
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

/// Encryption on here, off there: the sender is asked first, and nothing but the handshake goes out before a yes.
#[test]
fn sending_to_a_device_without_encryption_asks_the_sender() {
    let (a, b) = (device("p1"), device("p2"));
    let never: tt_net::wire::StopCheck = Arc::new(|| false);
    let print = b.shared.paths.fingerprint.clone();
    send_text(&a.shared, &b.target(), &Policy::Window, "0", "tanışma", &never).unwrap(); // both know each other
    assert!(a.shared.trust.read().find(&print).unwrap().pin().is_some());
    b.change(|s| s.encrypt = false);
    *a.answer.lock().unwrap() = (true, false);
    a.cert_answer.store(false, Ordering::SeqCst);
    let one = file(&a.dir, "src/gizli.txt", 5000);
    let (asked_a, asked_b) = (a.asked(), b.asked());
    let done = go(&a, &b, &[one.clone()]);
    assert_eq!((done[0].status, done[0].error.as_deref()), (Status::Failed, Some("Karşı cihazda şifreleme kapalı; şifresiz gönderim onaylanmadığı için gönderilmedi.")));
    assert_eq!((a.asked() - asked_a, b.asked() - asked_b), (1, 0), "{:?}", a.questions.lock().unwrap());
    assert!(!b.inbox().join("gizli.txt").exists());
    // a yes: asked once for several files, and not again for the next send
    std::thread::sleep(Duration::from_secs(5));
    a.cert_answer.store(true, Ordering::SeqCst);
    let many: Vec<_> = (0..4).map(|i| file(&a.dir, &format!("src/{i}.bin"), 300_000)).collect();
    let asked = a.asked();
    assert!(go(&a, &b, &many).iter().all(|t| t.status == Status::Completed));
    assert_eq!(a.asked() - asked, 1, "{:?}", a.questions.lock().unwrap());
    assert_eq!(go(&a, &b, &[one])[0].status, Status::Completed);
    assert_eq!(a.asked() - asked, 1);
    assert!(!a.shared.trust.read().plain_allowed(&print, "127.0.0.1")); // only for now
    // encryption is back there: encrypted again, no question
    b.change(|s| s.encrypt = true);
    send_text(&a.shared, &b.target(), &Policy::Window, "9", "yine şifreli", &never).unwrap();
    assert_eq!(a.asked() - asked, 1);
    a.end();
    b.end();
}

#[test]
fn a_lasting_yes_to_unencrypted_sends_is_kept_for_the_address() {
    let (a, b) = (device("q1"), device("q2"));
    let never: tt_net::wire::StopCheck = Arc::new(|| false);
    let print = b.shared.paths.fingerprint.clone();
    b.change(|s| s.encrypt = false);
    send_text(&a.shared, &b.target(), &Policy::Window, "1", "bir", &never).unwrap(); // (yes, always), a new device
    assert_eq!(*a.questions.lock().unwrap(), ["plain"]);
    let list = a.shared.trust.read();
    assert!(list.plain_allowed(&print, "127.0.0.1") && !list.plain_allowed(&print, "192.168.1.9"));
    // that was about sending: what the device sends is still asked about
    assert!(!list.find(&print).unwrap().auto_accept());
    a.shared.trust.change(&mut |l| l.set_auto_accept(&print, false));
    assert!(!a.shared.trust.read().plain_allowed(&print, "127.0.0.1"));
    // folder sync and the command line never send like that and never ask
    let one = file(&a.dir, "src/es.txt", 100);
    let strict = Policy::Strict { fingerprints: vec![print], pin: true };
    assert!(send_text(&a.shared, &b.target(), &strict, "2", "x", &never).is_err());
    b.change(|s| s.encrypt = true);
    send_text(&a.shared, &b.target(), &Policy::Window, "3", "kimlik", &never).unwrap();
    b.change(|s| s.encrypt = false);
    let sync = || wait(&send(&a.shared, &b.target(), &gather(std::slice::from_ref(&one)), Some("pair-9"), &Policy::Sync)).remove(0);
    let refused = Some("Bu cihaz şifreli bağlantıyla doğrulanmıştı; şifreleme kapalı olduğu için gönderilmedi.".to_string());
    assert_eq!((sync().status, sync().error), (Status::Failed, refused.clone()));
    // not even where the user allowed unencrypted sends, nor with encryption off on both sides
    a.shared.forget(&b.shared.paths.fingerprint);
    send_text(&a.shared, &b.target(), &Policy::Window, "4", "izin", &never).unwrap();
    assert!(a.shared.plain_allowed(&b.shared.paths.fingerprint, "127.0.0.1"));
    assert_eq!((sync().status, sync().error), (Status::Failed, refused.clone()));
    a.change(|s| s.encrypt = false);
    assert_eq!((sync().status, sync().error), (Status::Failed, refused));
    assert_eq!(a.asked(), 2);
    a.end();
    b.end();
}

/// Encryption off here, on there: we send, and the receiver is asked with the warning, also when it takes our encrypted
/// files without asking.
#[test]
fn receiving_without_encryption_asks_the_receiver() {
    let (a, b) = (device("r1"), device("r2"));
    let mine = a.shared.paths.fingerprint.clone();
    let files: Vec<_> = (0..3).map(|i| file(&a.dir, &format!("src/{i}.txt"), 2000 + i)).collect();
    assert_eq!(go(&a, &b, &files[..1])[0].status, Status::Completed); // (yes, always): encrypted, known, automatic
    let asked = b.asked();
    assert_eq!(go(&a, &b, &files[..1])[0].status, Status::Completed);
    assert_eq!(b.asked(), asked);
    a.change(|s| s.encrypt = false);
    *b.answer.lock().unwrap() = (false, false);
    let done = go(&a, &b, &files[1..2]);
    assert_eq!(done[0].status, Status::Failed, "{:?}", done[0]);
    assert!(b.questions.lock().unwrap().last().unwrap().starts_with("plain r1 Offer"), "{:?}", b.questions.lock().unwrap());
    assert!(!b.inbox().join("1.txt").exists());
    assert_eq!(a.asked(), 0); // the side that turned it off is not asked
    a.end();
    b.end();

    // a yes is for this once; "always" for this device at this address; "from everyone" asks nobody
    let (a, b) = (device("r3"), device("r4"));
    let mine2 = a.shared.paths.fingerprint.clone();
    assert_ne!(mine, mine2);
    let files: Vec<_> = (0..5).map(|i| file(&a.dir, &format!("src/{i}.txt"), 2000 + i)).collect();
    a.change(|s| s.encrypt = false);
    *b.answer.lock().unwrap() = (true, false);
    for (n, one) in files[..2].iter().enumerate() {
        assert_eq!(go(&a, &b, std::slice::from_ref(one))[0].status, Status::Completed);
        assert_eq!(b.asked(), n + 1);
    }
    *b.answer.lock().unwrap() = (true, true);
    assert_eq!(go(&a, &b, &files[2..3])[0].status, Status::Completed);
    assert_eq!(b.asked(), 3);
    assert_eq!(go(&a, &b, &files[3..4])[0].status, Status::Completed);
    assert_eq!(b.asked(), 3);
    let list = b.shared.trust.read();
    assert!(list.find(&mine2).unwrap().plain_from() == "127.0.0.1" && list.find(&mine2).unwrap().auto_accept());
    assert!(!list.plain_allowed(&mine2, "127.0.0.1")); // taking is not sending
    b.shared.trust.change(&mut |l| l.remove(&mine2));
    b.change(|s| s.accept_anyone = true);
    assert_eq!(go(&a, &b, &files[4..5])[0].status, Status::Completed);
    assert_eq!(b.asked(), 3);
    a.end();
    b.end();
}

/// Off on both sides: nobody asked for encryption, so nobody is warned (the usual question stays).
#[test]
fn encryption_off_on_both_sides_is_no_reason_to_ask() {
    let (a, b) = (device("s1"), device("s2"));
    for d in [&a, &b] {
        d.change(|s| s.encrypt = false);
    }
    let one = file(&a.dir, "src/duz.txt", 900);
    assert_eq!(go(&a, &b, &[one])[0].status, Status::Completed);
    assert_eq!(a.asked(), 0);
    assert_eq!(*b.questions.lock().unwrap(), ["s1 Offer duz.txt"]);
    a.end();
    b.end();
}

/// Holds the questions about unencrypted sends until the test answers them.
fn slowly(d: &Device) -> Arc<std::sync::Mutex<Vec<tt_net::shared::CertQuestion>>> {
    d.hold.store(true, Ordering::SeqCst);
    d.held.clone()
}

#[test]
fn several_sends_wait_for_one_answer() {
    let (a, b) = (device("u1"), device("u2"));
    b.change(|s| s.encrypt = false);
    let held = slowly(&a);
    let files: Vec<_> = (0..5).map(|i| file(&a.dir, &format!("src/{i}.txt"), 900)).collect();
    let start = |i: usize| send(&a.shared, &b.target(), &gather(&files[i..=i]), None, &Policy::Window);
    let question = |n: usize| {
        assert!(until(10, || held.lock().unwrap().len() > n), "question {n}");
        std::thread::sleep(Duration::from_millis(700)); // the other send joins in
        held.lock().unwrap()[n].id.clone()
    };
    // an earlier no is forgotten when the user says yes
    let first = start(0);
    a.shared.answer_certificate(&question(0), false, false);
    assert_eq!(wait(&first)[0].status, Status::Failed);
    std::thread::sleep(Duration::from_secs(5));
    let (one, two) = (start(1), start(2));
    let id = question(1);
    // one of the two is given up: the question stays for the other one
    one[0].cancel();
    assert_eq!(wait(&one)[0].status, Status::Cancelled);
    assert!(a.shared.certificate_open(&id) && two[0].busy.load(Ordering::SeqCst));
    let three = start(3);
    std::thread::sleep(Duration::from_millis(700));
    a.shared.answer_certificate(&id, true, false);
    assert_eq!((wait(&two)[0].status, wait(&three)[0].status), (Status::Completed, Status::Completed));
    assert!(!a.shared.certificate_open(&id));
    assert_eq!(held.lock().unwrap().len(), 2);
    // the last one is given up: the question is over
    a.shared.forget(&b.shared.paths.fingerprint);
    let four = start(4);
    let id = question(2);
    four[0].cancel();
    assert_eq!(wait(&four)[0].status, Status::Cancelled);
    assert!(until(3, || !a.shared.certificate_open(&id)));
    a.end();
    b.end();
}

/// Encryption is turned on while files are on their way: the next ones do not go out in the open.
#[test]
fn turning_encryption_on_counts_from_the_next_file() {
    for other_side_encrypts in [false, true] {
        let (a, b) = (device("v1"), device("v2"));
        a.change(|s| (s.encrypt, s.concurrent, s.speed_limit) = (false, 1, 3_000_000));
        b.change(|s| s.encrypt = other_side_encrypts);
        a.cert_answer.store(false, Ordering::SeqCst);
        let files: Vec<_> = (0..4).map(|i| file(&a.dir, &format!("src/{i}.bin"), 1_500_000)).collect();
        let jobs = send(&a.shared, &b.target(), &gather(&files), None, &Policy::Window);
        assert!(until(20, || jobs[0].read(|t| t.done > 0)));
        assert_eq!(a.asked(), 0);
        a.change(|s| (s.encrypt, s.speed_limit) = (true, 0));
        let ended = wait(&jobs);
        let done = ended.iter().filter(|t| t.status == Status::Completed).count();
        if other_side_encrypts {
            // the rest goes encrypted, within the permission the receiver gave
            assert_eq!((done, a.asked(), b.asked()), (4, 0, 1), "{ended:?}");
        } else {
            assert!(done < 4 && a.asked() == 1, "{done} {}: {ended:?}", a.asked());
            assert!(!b.inbox().join("3.bin").exists());
        }
        a.end();
        b.end();
    }
}

/// "Always send unencrypted" is about sending. Somebody at that address who says he is the device gets no file in.
#[test]
fn the_permission_to_send_lets_nothing_in() {
    let (a, b) = (device("x1"), device("x2"));
    let print = b.shared.paths.fingerprint.clone();
    let mine = file(&b.dir, "src/gelen.txt", 700);
    // a takes b's (encrypted) files without asking
    assert_eq!(go(&b, &a, &[mine])[0].status, Status::Completed);
    assert!(a.shared.trust.read().find(&print).unwrap().auto_accept());
    b.change(|s| s.encrypt = false);
    let never: tt_net::wire::StopCheck = Arc::new(|| false);
    send_text(&a.shared, &b.target(), &Policy::Window, "1", "hep", &never).unwrap(); // (yes, always)
    assert!(a.shared.trust.read().plain_allowed(&print, "127.0.0.1"));
    let before = a.asked();
    *a.answer.lock().unwrap() = (false, false);
    let evil = file(&b.dir, "src/kotu.exe", 700);
    assert_eq!(go(&b, &a, &[evil])[0].status, Status::Failed);
    assert_eq!(a.asked(), before + 1);
    assert!(!a.inbox().join("kotu.exe").exists());
    a.end();
    b.end();
}

/// A yes that is not for good ends when the device shows up at another address: the old one may be somebody else's now.
#[test]
fn a_yes_for_today_ends_when_the_device_moves() {
    let (a, b) = (device("y1"), device("y2"));
    let print = b.shared.paths.fingerprint.clone();
    let never: tt_net::wire::StopCheck = Arc::new(|| false);
    b.change(|s| s.encrypt = false);
    *a.answer.lock().unwrap() = (true, false);
    let send = |id: &str| send_text(&a.shared, &b.target(), &Policy::Window, id, "metin", &never);
    send("1").unwrap();
    send("2").unwrap();
    assert_eq!(a.asked(), 1);
    a.shared.trust.change(&mut |l| l.trust(&tt_core::trust::Update { fingerprint: &print, ip: "10.9.9.9", ..Default::default() }, chrono::Utc::now()));
    assert!(!a.shared.plain_allowed(&print, "127.0.0.1"));
    send("3").unwrap(); // asked again; the user says it is fine
    assert_eq!(a.asked(), 2);
    send("4").unwrap(); // (the list still has the device elsewhere: once asked is enough)
    assert_eq!((a.asked(), a.shared.trust.read().find(&print).unwrap().ip()), (2, "10.9.9.9"));
    a.end();
    b.end();
}

/// While the user thinks about one device, the others get their files, also with a single send at a time.
#[test]
fn an_open_question_holds_up_nobody_else() {
    let (a, b, c) = (device("z1"), device("z2"), device("z3"));
    let never: tt_net::wire::StopCheck = Arc::new(|| false);
    for d in [&b, &c] {
        send_text(&a.shared, &d.target(), &Policy::Window, "0", "merhaba", &never).unwrap();
    }
    b.change(|s| s.encrypt = false);
    a.change(|s| (s.encrypt, s.concurrent, s.speed_limit) = (false, 1, 3_000_000));
    let held = slowly(&a);
    let files: Vec<_> = (0..3).map(|i| file(&a.dir, &format!("src/{i}.bin"), 1_500_000)).collect();
    let jobs = send(&a.shared, &b.target(), &gather(&files), None, &Policy::Window);
    assert!(until(20, || jobs[0].read(|t| t.done > 0)));
    a.change(|s| (s.encrypt, s.speed_limit) = (true, 0));
    assert!(until(20, || !held.lock().unwrap().is_empty()));
    let small = file(&a.dir, "src/kucuk.txt", 100);
    assert_eq!(wait(&send(&a.shared, &c.target(), &gather(&[small]), None, &Policy::Window))[0].status, Status::Completed);
    let id = held.lock().unwrap()[0].id.clone();
    assert!(a.shared.certificate_open(&id));
    a.shared.answer_certificate(&id, true, false);
    assert!(wait(&jobs).iter().all(|t| t.status == Status::Completed));
    a.end();
    b.end();
    c.end();
}
