//! The command line of the real exe against a real receiver on this computer. Everything lives in temporary folders;
//! ports 39643-39650, never the installed app's.
#[path = "../../crates/tt-net/tests/common/mod.rs"]
mod common;

use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

use common::{Device, device, file, same};
use serde_json::{Value, json};

struct Run {
    code: i32,
    lines: Vec<Value>,
}

impl Run {
    fn last(&self) -> &Value {
        self.lines.last().expect("a result line")
    }

    fn error(&self) -> &str {
        self.last()["error"]["code"].as_str().unwrap_or("")
    }

    fn stages(&self) -> Vec<&str> {
        self.lines.iter().filter_map(|l| l["stage"].as_str()).collect()
    }
}

fn run_with(home: &Path, args: &[&str], stdin: Option<&[u8]>) -> Run {
    let mut child = Command::new(env!("CARGO_BIN_EXE_transfertcp"))
        .arg("--cli")
        .args(args)
        .env("TRANSFERTCP_HOME", home)
        .env("TRANSFERTCP_NO_REGISTRY", "1")
        .stdin(if stdin.is_some() { Stdio::piped() } else { Stdio::null() })
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    if let Some(data) = stdin {
        child.stdin.take().unwrap().write_all(data).unwrap();
    }
    let out = child.wait_with_output().unwrap();
    let text = String::from_utf8(out.stdout).expect("UTF-8");
    let lines = text.lines().map(|l| serde_json::from_str(l).unwrap_or_else(|e| panic!("{e}: {l}"))).collect();
    Run { code: out.status.code().unwrap_or(-1), lines }
}

fn run(home: &Path, args: &[&str]) -> Run {
    run_with(home, args, None)
}

/// A folder for the sending side, with this receiver as a trusted device.
fn home(name: &str, receiver: &Device, pin: Option<&str>) -> PathBuf {
    let home = std::env::temp_dir().join(format!("tt_cli_{name}_{}", tt_net::new_id()));
    fs::create_dir_all(home.join("data")).unwrap();
    fs::write(home.join("config.json"), json!({ "general": { "device_name": "Komut" }, "transfer": { "port": 39645 } }).to_string()).unwrap();
    let mut record = json!({
        "fingerprint": receiver.shared.paths.fingerprint, "device_name": "Alıcı", "ip": "127.0.0.1",
        "trusted_at": "2026-12-01T10:00:00+00:00", "last_seen": "2026-12-20T10:00:00+00:00", "auto_accept": true
    });
    if let Some(pin) = pin {
        record["cert_sha256"] = json!(pin);
    }
    fs::write(home.join("data/trusted_devices.json"), json!({ "devices": [record] }).to_string()).unwrap();
    home
}

fn address(d: &Device) -> String {
    format!("127.0.0.1:{}", d.port)
}

#[test]
fn files_a_folder_and_texts_arrive_and_are_reported() {
    let b = device("cli-b1");
    let home = home("send", &b, Some(&b.shared.identity.sha256()));
    let one = file(&home, "src/büyük dosya.bin", 7_000_000);
    file(&home, "src/Klasör/alt/iki.txt", 20);
    let folder = home.join("src/Klasör");
    let result = home.join("sonuç.json");
    let r = run(&home, &["send", one.to_str().unwrap(), folder.to_str().unwrap(), "--to", &address(&b), "--result", result.to_str().unwrap()]);
    assert_eq!(r.code, 0, "{:?}", r.last());
    let last = r.last();
    assert_eq!((last["ok"].as_bool(), last["command"].as_str()), (Some(true), Some("send")));
    assert_eq!(last["totals"]["ok"], 2);
    assert_eq!(last["totals"]["bytes"], 7_000_020);
    assert_eq!((last["device"]["name"].as_str(), last["identity_pinned_now"].as_bool()), (Some("Alıcı"), Some(false)));
    assert_eq!(last["files"][1]["relative_path"], "Klasör/alt/iki.txt");
    assert!(r.stages().contains(&"start") && r.stages().iter().filter(|s| **s == "file_done").count() == 2, "{:?}", r.stages());
    assert!(same(&one, &b.inbox().join("büyük dosya.bin")));
    assert!(b.inbox().join("Klasör/alt/iki.txt").is_file());
    let written: Value = serde_json::from_str(&fs::read_to_string(&result).unwrap()).unwrap();
    assert_eq!(&written, last);

    let t = run(&home, &["send-text", "Merhaba, dünya", "--to", &address(&b)]);
    assert_eq!((t.code, t.last()["characters"].as_u64()), (0, Some(14)), "{:?}", t.last());
    let p = run_with(&home, &["send-text", "--stdin", "--to", &address(&b)], Some("borudan şğü\r\n".as_bytes()));
    assert_eq!(p.code, 0, "{:?}", p.last());
    assert_eq!(*b.texts.lock().unwrap(), ["Merhaba, dünya", "borudan şğü"]);

    // the window's history has them, and nothing is left behind to go on by itself
    let h = run(&home, &["history", "--limit", "3"]);
    assert_eq!(h.last()["transfers"].as_array().unwrap().len(), 3);
    assert_eq!((h.last()["more"].as_bool(), h.last()["transfers"][0]["text"].as_str()), (Some(true), Some("borudan şğü")));
    assert!(tt_net::store::Store::open(&home.join("data/transfertcp.db")).pending().is_empty());
    b.end();
    let _ = fs::remove_dir_all(home);
}

#[test]
fn nobody_unverified_receives_anything() {
    let b = device("cli-b2");
    let doc = |home: &Path| file(home, "gizli.txt", 50).display().to_string();
    // no certificate pinned: refused before connecting, unless --pin
    let first = home("pin", &b, None);
    let r = run(&first, &["send", &doc(&first), "--to", &address(&b)]);
    assert_eq!((r.code, r.error()), (1, "identity_not_pinned"), "{:?}", r.last());
    assert_eq!(b.asked(), 0);
    let r = run(&first, &["send", &doc(&first), "--to", &address(&b), "--pin"]);
    assert_eq!((r.code, r.last()["identity_pinned_now"].as_bool()), (0, Some(true)), "{:?}", r.last());
    let r = run(&first, &["send", &doc(&first), "--to", &address(&b)]);
    assert_eq!((r.code, r.last()["identity_pinned_now"].as_bool()), (0, Some(false)), "pinned once is enough: {:?}", r.last());
    // another certificate than the pinned one: always refused, also with --pin
    let other = home("other", &b, Some(&"ab".repeat(32)));
    let asked = b.asked();
    for extra in [&[][..], &["--pin"]] {
        let path = doc(&other);
        let to = address(&b);
        let args: Vec<&str> = ["send", &path, "--to", &to].into_iter().chain(extra.iter().copied()).collect();
        let r = run(&other, &args);
        assert_eq!((r.code, r.error()), (1, "identity_mismatch"), "{:?}", r.last());
        assert!(r.last()["error"]["message"].as_str().unwrap().contains("certificate differs"));
    }
    // a receiver without encryption
    b.change(|s| s.encrypt = false);
    let r = run(&first, &["send-text", "gizli", "--to", &address(&b)]);
    assert_eq!((r.code, r.error()), (1, "encryption_required"), "{:?}", r.last());
    assert_eq!(b.asked(), asked);
    assert!(b.texts.lock().unwrap().is_empty());
    b.end();
    for h in [first, other] {
        let _ = fs::remove_dir_all(h);
    }
}

#[test]
fn a_no_is_reported_as_such() {
    let b = device("cli-b5");
    let home = home("no", &b, Some(&b.shared.identity.sha256()));
    let doc = file(&home, "a.bin", 5000).display().to_string();
    *b.answer.lock().unwrap() = (false, false);
    let r = run(&home, &["send", &doc, "--to", &address(&b)]);
    assert_eq!((r.code, r.error()), (1, "declined_by_receiver"), "{:?}", r.last());
    assert_eq!(r.last()["error"]["message"], "The receiver declined the transfer.");
    assert_eq!(r.last()["files"][0]["error_code"], "declined_by_receiver");
    assert!(!b.inbox().read_dir().is_ok_and(|mut d| d.next().is_some()), "nothing arrived");
    b.end();
    let _ = fs::remove_dir_all(home);
}

#[test]
fn a_timeout_and_wrong_calls_have_their_codes() {
    let b = device("cli-b3");
    let home = home("codes", &b, Some(&b.shared.identity.sha256()));
    let doc = file(&home, "a.bin", 30_000_000).display().to_string();
    b.change(|s| s.speed_limit = 3_000_000);
    let r = run(&home, &["send", &doc, "--to", &address(&b), "--timeout", "2"]);
    assert_eq!((r.code, r.error()), (1, "timeout"), "{:?}", r.last());
    assert_eq!((r.last()["totals"]["cancelled"].as_u64(), r.last()["files"][0]["status"].as_str()), (Some(1), Some("cancelled")));
    assert!(r.stages().contains(&"file_progress"));
    assert!(common::until(5, || !b.inbox().join("a.bin.part").exists()) && !b.inbox().join("a.bin").exists());

    for (args, code) in [
        (vec!["send", "Z:\\yok.txt", "--to", "Alıcı"], "path_not_found"),
        (vec!["send", &doc], "missing_option"),
        (vec!["send", &doc, "--to", "Kimse"], "device_not_found"),
        (vec!["send-text", "  ", "--to", "Alıcı"], "empty_text"),
        (vec!["send-text", "--to", "Alıcı"], "missing_argument"),
        (vec!["send-text", "x", "--stdin", "--to", "Alıcı"], "invalid_value"),
        (vec!["devices", "--wait", "99"], "invalid_value"),
    ] {
        let r = run(&home, &args);
        assert_eq!((r.code, r.error()), (2, code), "{args:?}: {:?}", r.last());
    }
    b.end();
    let _ = fs::remove_dir_all(home);
}

#[test]
fn status_and_devices_only_look() {
    let b = device("cli-b4");
    let home = home("look", &b, Some(&b.shared.identity.sha256()));
    let s = run(&home, &["status"]);
    assert_eq!((s.code, s.lines.len()), (0, 1));
    let last = s.last();
    assert_eq!((last["device_name"].as_str(), last["transfer_port"].as_u64(), last["trusted_devices"].as_u64()), (Some("Komut"), Some(39645), Some(1)));
    assert_eq!((last["encryption"].as_bool(), last["accept_from_anyone"].as_bool(), last["app_running"].as_bool()), (Some(true), Some(false), Some(false)));
    let d = run(&home, &["devices", "--wait", "0"]);
    let row = &d.last()["devices"][0];
    assert_eq!((row["name"].as_str(), row["online"].is_null(), row["identity_pinned"].as_bool()), (Some("Alıcı"), true, Some(true)));
    assert_eq!(row["trusted_at"], "2026-12-01T10:00:00+00:00");
    // looking creates neither an identity nor a database
    assert!(!home.join("data/certs").exists() && !home.join("data/transfertcp.db").exists());
    let v = run(&home, &["version"]);
    assert_eq!(v.last()["version"], env!("CARGO_PKG_VERSION"));
    let h = run(&home, &["help"]);
    let names: Vec<_> = h.last()["commands"].as_array().unwrap().iter().filter_map(|c| c["name"].as_str()).collect();
    assert_eq!(names[..5], ["devices", "send", "send-text", "history", "status"]);
    b.end();
    let _ = fs::remove_dir_all(home);
}
