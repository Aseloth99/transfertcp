//! `TransferTCP.exe --cli <command>`: sending to trusted devices for scripts and AI agents, without a window (the
//! output contract is in cli_io.rs; the commands, their fields and error codes are 1.x's, so scripts written for 1.x
//! keep working).
//!
//! `run()` hands over to `from_env` before anything else: no window, no web view, no tray icon, no single-instance
//! hand-over, no unattended install, no update check. It works while the window's TransferTCP runs.
//!
//! Safety: only devices this computer ALREADY trusts can be targets, only over TLS, and the receiver must prove it
//! holds the certificate pinned for it (the device id is announced to everyone, so it proves nothing). An unpinned
//! certificate is refused before anything is sent unless `--pin` is given; a different certificate is always refused.
//! Nothing is ever accepted, received or added to the trusted devices from here. The sending itself is the window's.
use std::collections::HashMap;
use std::ffi::OsString;
use std::io::Read;
use std::net::{Ipv4Addr, SocketAddrV4};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, LazyLock, Mutex};
use std::time::{Duration, Instant};

use serde_json::{Value, json};
use tt_core::config::Config;
use tt_core::errors::{Failure, IdentityProblem, SendError};
use tt_core::protocol::{Introduction, TEXT_MAX_CHARS};
use tt_core::transfer::{Status, Transfer};
use tt_core::trust::Record;
use tt_net::client::{Policy, Target, send_text};
use tt_net::discovery::{Device, Discovery};
use tt_net::job::{Job, lock};
use tt_net::send::{Source, gather, send};
use tt_net::shared::{Event, Paths, Settings, Shared};
use tt_net::store::Store;
use tt_net::trust_store::TrustStore;

use crate::appstate;
use crate::cli_io::{self, App, CliError, Command, Context, Fields, Opt};

const PROGRAM: &str = "TransferTCP.exe";
/// `devices`: how long answers are awaited (seconds).
const DEFAULT_WAIT: f64 = 3.0;
/// `send`, `send-text`: how long the target is looked for on the network.
const LOCATE_WAIT: f64 = 3.0;
const STEP: Duration = Duration::from_millis(100);
/// A file's progress lines come at most this often.
const PROGRESS_EVERY: Duration = Duration::from_millis(500);
/// A receiver that has not answered for this long is asking its user.
const ASKING_AFTER: Duration = Duration::from_secs(1);
/// After a cancel: the time the goodbyes to the receiver may take.
const DRAIN: Duration = Duration::from_secs(5);

/// Is this a command line run? Only with `--cli` as the very first argument: everything else starts the app.
pub fn requested(args: &[OsString]) -> bool {
    args.get(1).is_some_and(|a| a == "--cli")
}

/// The first thing `run()` does: `Some(exit code)` for a command line run, `None` to start the app as usual.
pub fn from_env() -> Option<i32> {
    let args: Vec<OsString> = std::env::args_os().collect();
    if !requested(&args) {
        return None;
    }
    let rest: Vec<String> = args[2..].iter().map(|a| a.to_string_lossy().into_owned()).collect();
    Some(cli_io::main(&rest, &app()))
}

const TO_HELP: &str = "Target device: its name, its id from 'devices', or its IP address (IP:PORT skips the network \
search). Only trusted devices; the receiver's identity is verified by its pinned TLS certificate.";
const PIN_HELP: &str = "Trust on first use: if no TLS certificate is pinned for the target yet, pin the one it presents \
now and send (the result says identity_pinned_now: true). Without --pin such a device is refused with \
identity_not_pinned. Use it only when you are sure the right device is answering; sending to it once from the window pins \
the certificate safely. A pinned certificate is never replaced.";

fn app() -> App {
    App {
        name: "TransferTCP",
        version: env!("CARGO_PKG_VERSION"),
        program: PROGRAM,
        description: "TransferTCP sends files, folders and text to other computers on the same network. This command \
line sends to devices this PC already trusts and lists devices, without opening a window. Pairing, accepting and \
receiving stay in the window.",
        commands: vec![
            Command {
                options: vec![Opt::number(
                    "--wait",
                    "SECONDS",
                    "How long to search the network for answers, in seconds (0-30). 0 lists the trusted devices without \
searching (online is then null).",
                    0.0,
                    30.0,
                    DEFAULT_WAIT,
                )],
                examples: vec![format!("{PROGRAM} --cli devices"), format!("{PROGRAM} --cli devices --wait 6"), format!("{PROGRAM} --cli devices --wait 0")],
                result: "devices[] {name, device_name, id, fingerprint, trusted, can_send, identity_pinned, auto_accept, \
online (null without a search), ip, port, hostname, trusted_at, last_seen}, searched_seconds. auto_accept: files from \
that device are received here without asking (its setting in this PC's window; it does not change what the device does \
with files from this PC). can_send is true only for trusted devices; use name or id with --to. A trusted device seen at \
two addresses is listed once per address. identity_pinned: a TLS certificate is pinned for it; send and send-text refuse \
a device without one (identity_not_pinned) unless --pin is given. One send to it from the window pins it.",
                ..Command::new("devices", "List trusted devices and the devices found on the network now, with their online status.", devices)
            },
            Command {
                arguments: "<file-or-folder>...",
                arguments_help: "Files are sent as they are; a folder is sent with its own name as the top folder.",
                min_args: 1,
                max_args: None,
                options: vec![
                    Opt::text("--to", "DEVICE", TO_HELP),
                    Opt::number(
                        "--timeout",
                        "SECONDS",
                        "Give up after this many seconds and cancel what is unfinished (0 = no limit).",
                        0.0,
                        7.0 * 24.0 * 3600.0,
                        0.0,
                    ),
                    Opt::flag("--pin", PIN_HELP),
                ],
                examples: vec![
                    format!("{PROGRAM} --cli send \"D:\\Reports\\q3.pdf\" --to Laptop"),
                    format!("{PROGRAM} --cli send \"D:\\Photos\\Holiday\" notes.txt --to 3f9a1c0b7d2e --timeout 600"),
                    format!("{PROGRAM} --cli send video.mp4 --to 192.168.1.20:38520 --result result.json"),
                    format!("{PROGRAM} --cli send notes.txt --to Laptop --pin"),
                ],
                result: "Progress lines (event=progress) by stage: locating, start, waiting_for_receiver (the receiver is \
asking its user; up to 2 minutes), file_progress (bytes, size, percent, speed_bps, eta_seconds), file_done; each file line \
also carries overall_percent. Result: device {name, id, ip, port} (the verified receiver), files[] (path, relative_path, \
bytes, status ok|failed|cancelled, seconds; failed: error_code, error), totals {files, ok, failed, cancelled, bytes, \
seconds}, identity_pinned_now (true when the receiver's certificate was pinned by this send, only with --pin). If no \
certificate is pinned for the target and --pin is not given, nothing is sent: ok=false with error.code \
identity_not_pinned. If a file did not arrive: ok=false with error.code files_failed, or the reason when it is one of \
identity_mismatch, identity_not_pinned, not_trusted, encryption_required, declined_by_receiver, no_answer_from_receiver, \
cancelled_by_receiver, timeout, cancelled; the same fields come with it.",
                ..Command::new("send", "Send files and folders to a trusted device.", send_files)
            },
            Command {
                arguments: "[text]",
                arguments_help: "The text (up to 100000 characters). Use --stdin to read it from stdin instead.",
                max_args: Some(1),
                options: vec![
                    Opt::text("--to", "DEVICE", TO_HELP),
                    Opt::flag("--stdin", "Read the text from stdin (UTF-8; one trailing line break is removed)."),
                    Opt::flag("--pin", PIN_HELP),
                ],
                examples: vec![
                    format!("{PROGRAM} --cli send-text \"https://example.com/report\" --to Laptop"),
                    format!("type notes.txt | {PROGRAM} --cli send-text --stdin --to Laptop"),
                ],
                result: "device {name, id, ip, port}, characters, message_id (after the receiver confirmed it), \
identity_pinned_now. Errors as for send (identity_mismatch, identity_not_pinned, not_trusted, encryption_required, ...).",
                ..Command::new("send-text", "Send a short text or link to a trusted device (it appears in TransferTCP there).", text)
            },
            Command {
                options: vec![
                    Opt::integer("--limit", "COUNT", "How many entries at most (1-1000).", 1, 1000, 50),
                    Opt::text("--search", "TEXT", "Only entries with this in the file name, the device or the text."),
                ],
                examples: vec![format!("{PROGRAM} --cli history"), format!("{PROGRAM} --cli history --limit 10 --search report")],
                result: "transfers[] (newest first) {id, kind (file or text), direction (send or receive), name, path, bytes, \
bytes_done, device, ip, status, started, ended, error, text (kind=text only)}, more (true when older ones were left out). \
Nothing is changed.",
                ..Command::new("history", "List past transfers and texts, newest first.", history)
            },
            Command {
                examples: vec![format!("{PROGRAM} --cli status")],
                result: "app, version, device_name, hostname, fingerprint (as shown in the window), ip_addresses, \
app_running (the TransferTCP window app is running here, so this PC can receive), transfer_port, download_folder, \
encryption, accept_from_anyone, trusted_devices (count).",
                ..Command::new("status", "Show this PC's TransferTCP status: name, identity, addresses, whether the app is running.", status)
            },
        ],
        notes: vec![
            "Only devices this PC already trusts can be targets. A device becomes trusted after one transfer in the window, \
in either direction, once it is accepted. The command line never pairs, accepts or receives, and never adds devices to the \
trusted list.",
            "--to takes a device name (as shown by 'devices'; a name you gave it in the window works too), its id from \
'devices', or its IP address. IP:PORT connects directly without searching the network (for other networks or VPNs). A name \
you gave in the window belongs to an address (as in the window): it is used only if the trusted device it was given to \
answers at that address.",
            "A device paired with a code in the window ('Another Network') is reached the same way while the window's program \
is running and connected to it: that program holds the connection.",
            "The command line sends only over an encrypted (TLS) connection; if the receiver has encryption turned off, \
nothing is sent (error.code encryption_required). Before anything is sent, the receiver must present the identity of the \
trusted device and the TLS certificate pinned for it; otherwise nothing is sent (error.code identity_mismatch). The \
command line never asks and never replaces a pinned certificate.",
            "A device's certificate is pinned when this PC sends to it once from the window over an encrypted connection \
('devices' shows identity_pinned). If no certificate is pinned for the target yet, nothing is sent (error.code \
identity_not_pinned): send to it once from the window, or pass --pin to trust the certificate it presents now (trust on \
first use; the result then says identity_pinned_now: true). Without --pin the command line never pins. With an IP:PORT \
that no trusted device was last seen at, any trusted device with a pinned certificate is accepted; one without needs --pin \
and must be the only such device.",
            "TransferTCP must be running on the receiving device. Before any file is sent, the receiver is told the list of \
top-level files and folders with their sizes. If it asks its user (a device it does not trust yet, or one with 'Accept \
Without Asking' turned off), the command waits up to 2 minutes (progress stage waiting_for_receiver); if the user declines \
or does not answer, nothing is sent and the result reports error.code declined_by_receiver or no_answer_from_receiver \
(exit code 1). All files and folders of one send are one question. A dropped connection is retried for about a minute, as \
in the window; --timeout caps the whole send.",
            "Relative paths are resolved against the current folder. A folder is sent with its own name as the top folder, \
the same as in the window.",
            "To stop a running send, end the process you started (or press Ctrl+C in a terminal): unfinished files are \
cancelled and the result reports error.code cancelled (exit code 1). If the receiving device cancels, the result reports \
error.code cancelled_by_receiver (exit code 1).",
            "From cmd.exe use 'start /wait' (or pipe the output) so the shell waits for the result and the exit code.",
            "send-text --stdin reads UTF-8. In Windows PowerShell 5.1 run '$OutputEncoding = \
[Text.UTF8Encoding]::new($false)' first, or non-ASCII letters arrive as '?'.",
        ],
    }
}

// ------------------------------------------------------------------ the sentences, in English

/// The window's own dictionary for the core's (Turkish) sentences: one list for both.
static ENGLISH: LazyLock<HashMap<String, String>> = LazyLock::new(|| {
    let source = include_str!("../../src/lib/errors.ts");
    source.lines().filter_map(|l| serde_json::from_str::<HashMap<String, String>>(&format!("{{{}}}", l.trim().strip_suffix(',')?)).ok()).flatten().collect()
});

fn english(text: &str) -> String {
    let text = text.trim();
    if let Some(known) = ENGLISH.get(text) {
        return known.clone();
    }
    match text.strip_prefix("Alıcı cihaz hatası: ") {
        Some(words) => format!("Receiver error: {}", english(words)),
        None if text.is_empty() => "failed".into(),
        None => text.into(),
    }
}

// ------------------------------------------------------------------ this computer

struct Here {
    config: Config,
    paths: Paths,
}

fn here() -> Here {
    let config = Config::load(&appstate::config_file());
    let paths = appstate::paths(&config);
    Here { config, paths }
}

impl Here {
    fn settings(&self) -> Settings {
        Settings::from_config(&self.config, &self.paths)
    }

    /// The database, if there is one: looking never creates it.
    fn store(&self) -> Option<Store> {
        let file = self.paths.data.join("transfertcp.db");
        file.is_file().then(|| Store::open(&file))
    }

    /// Names given to devices in the window (address → name).
    fn custom_names(&self) -> HashMap<String, String> {
        let known = self.store().map(|s| s.devices()).unwrap_or_default();
        let mut names = HashMap::new();
        for d in known {
            if let Some(name) = d.custom_name.filter(|n| !n.trim().is_empty()) {
                names.entry(d.ip).or_insert_with(|| name.trim().to_string());
            }
        }
        names
    }

    /// The trusted devices. A list that is there but cannot be read is an error, never "nobody".
    fn trusted(&self) -> Result<Vec<Trusted>, CliError> {
        let list = TrustStore::new(&self.paths.data).try_read().map_err(|_| {
            CliError::job(
                "trust_store_unreadable",
                "The list of trusted devices could not be read (it may be locked by another program). Try again; nothing was sent.",
            )
        })?;
        let names = self.custom_names();
        Ok(list.devices().iter().filter_map(|r| Trusted::new(r, &names)).collect())
    }

    /// Asks the network once. While the window's app is not running here a goodbye follows: the question shows this
    /// computer to the others, but it could not receive.
    fn scan(&self, ctx: &Context, seconds: f64, unicast: &[Ipv4Addr], broadcast: bool, enough: impl FnMut(&Device) -> bool) -> Result<Vec<Device>, CliError> {
        let settings = self.settings();
        let me = Introduction {
            device_name: settings.device_name.clone(),
            hostname: tt_win::hwid::hostname(),
            fingerprint: self.paths.fingerprint.clone(),
        };
        let discovery = Discovery::new(Arc::new(move || (me.clone(), settings.port)), Arc::new(|_| {}), self.paths.ports.clone());
        let found = discovery
            .scan_until(Duration::from_secs_f64(seconds), unicast, broadcast, !app_running(), enough, || ctx.check().is_err())
            .map_err(|e| CliError::job("network_unavailable", format!("The network could not be searched: {e}")))?;
        ctx.check()?;
        Ok(found)
    }
}

fn app_running() -> bool {
    crate::tektik::win::instance_running(&appstate::identifier())
}

// ------------------------------------------------------------------ devices and targets

#[derive(Debug, Clone, PartialEq)]
struct Trusted {
    fingerprint: String,
    device_name: String,
    /// The name given to it in the window.
    custom_name: Option<String>,
    ip: String,
    trusted_at: Option<String>,
    last_seen: Option<String>,
    pinned: bool,
    auto_accept: bool,
}

impl Trusted {
    /// `None` for records without a real device id (very old versions): those cannot be verified.
    fn new(record: &Record, names: &HashMap<String, String>) -> Option<Self> {
        let fingerprint = record.fingerprint();
        if fingerprint.is_empty() || !fingerprint.bytes().all(|b| b.is_ascii_hexdigit()) {
            return None;
        }
        Some(Self {
            device_name: if record.name().is_empty() { "Unknown".into() } else { record.name().into() },
            custom_name: names.get(record.ip()).cloned(),
            ip: record.ip().into(),
            trusted_at: record.trusted_at().map(|t| t.to_rfc3339()),
            last_seen: record.last_seen().map(|t| t.to_rfc3339()),
            pinned: record.pin().is_some(),
            auto_accept: record.auto_accept(),
            fingerprint,
        })
    }

    fn name(&self) -> &str {
        self.custom_name.as_deref().unwrap_or(&self.device_name)
    }

    fn id(&self) -> &str {
        &self.fingerprint[..self.fingerprint.len().min(12)]
    }

    fn summary(&self) -> Value {
        summary(Some(self), Some(self.ip.as_str()).filter(|ip| !ip.is_empty()), None)
    }
}

fn summary(record: Option<&Trusted>, ip: Option<&str>, port: Option<u16>) -> Value {
    let mut info = Fields::new().with("name", record.map(Trusted::name)).with("id", record.map(Trusted::id));
    if let Some(ip) = ip {
        info.set("ip", ip);
    }
    if let Some(port) = port {
        info.set("port", port);
    }
    info.into_value()
}

/// "AB CD …" as the window shows a device id.
fn grouped(fingerprint: &str) -> String {
    let clean = fingerprint.replace([':', ' '], "").to_uppercase();
    if clean.len() < 16 || !clean.is_ascii() {
        return fingerprint.into();
    }
    clean.as_bytes().chunks(2).take(16).map(|pair| String::from_utf8_lossy(pair).into_owned()).collect::<Vec<_>>().join(" ")
}

/// What `--to` means: which trusted devices, and the address when the target is one.
#[derive(Debug)]
struct Wanted {
    records: Vec<Trusted>,
    ip: Option<Ipv4Addr>,
    port: Option<u16>,
    /// The name given in the window that was used (it belongs to an address).
    alias: Option<String>,
}

/// "192.168.1.20" or "192.168.1.20:38520"; `None` when it does not look like an address at all.
fn parse_address(text: &str) -> Option<Result<(Ipv4Addr, Option<u16>), CliError>> {
    let (host, port) = match text.split_once(':') {
        Some((host, port)) => (host, Some(port)),
        None => (text, None),
    };
    let digits = |s: &str, max: usize| !s.is_empty() && s.len() <= max && s.bytes().all(|b| b.is_ascii_digit());
    if host.split('.').count() != 4 || !host.split('.').all(|part| digits(part, 3)) || port.is_some_and(|p| !digits(p, 5)) {
        return None;
    }
    Some((|| {
        let ip = host.parse().map_err(|_| CliError::usage("invalid_value", format!("--to: '{host}' is not a valid IPv4 address")))?;
        let port = port
            .map(|p| match p.parse::<u16>() {
                Ok(n) if n > 0 => Ok(n),
                _ => Err(CliError::usage("invalid_value", format!("--to: port {p} is outside 1-65535"))),
            })
            .transpose()?;
        Ok((ip, port))
    })())
}

fn resolve(text: &str, trusted: &[Trusted]) -> Result<Wanted, CliError> {
    let raw = text.trim();
    if raw.is_empty() {
        return Err(CliError::usage("missing_option", "This command needs --to <device> (a name, an id or an IP address)."));
    }
    if let Some(address) = parse_address(raw) {
        let (ip, port) = address?;
        let there = ip.to_string();
        return Ok(Wanted { records: trusted.iter().filter(|t| t.ip == there).cloned().collect(), ip: Some(ip), port, alias: None });
    }
    let key = raw.to_lowercase();
    let mut by_name: Vec<&Trusted> = trusted.iter().filter(|t| t.device_name.to_lowercase() == key).collect();
    let by_alias: Vec<&Trusted> = trusted.iter().filter(|t| t.custom_name.as_ref().is_some_and(|n| n.to_lowercase() == key)).collect();
    if by_name.is_empty() && by_alias.is_empty() {
        let hex = key.replace([':', ' ', '-'], "");
        if hex.len() >= 6 && hex.bytes().all(|b| b.is_ascii_hexdigit()) {
            by_name = trusted.iter().filter(|t| t.fingerprint.starts_with(&hex)).collect();
        }
    }
    if by_name.is_empty() && by_alias.is_empty() {
        return Err(CliError::usage(
            "device_not_found",
            format!(
                "No trusted device matches '{raw}'. The command line only sends to devices this PC already trusts; run 'devices' to list them, and pair a new device once in the TransferTCP window."
            ),
        )
        .with("trusted", trusted.iter().map(Trusted::summary).collect::<Vec<_>>()));
    }
    let same = |a: &[&Trusted], b: &[&Trusted]| a.iter().all(|x| b.iter().any(|y| x.fingerprint == y.fingerprint));
    let addresses_differ = by_alias.iter().any(|t| t.ip != by_alias[0].ip);
    let clash = !by_name.is_empty() && !by_alias.is_empty() && !(same(&by_name, &by_alias) && same(&by_alias, &by_name));
    if by_name.len() > 1 || addresses_differ || clash {
        let mut candidates = by_name.clone();
        candidates.extend(by_alias.iter().filter(|t| !by_name.iter().any(|n| n.fingerprint == t.fingerprint)));
        return Err(CliError::usage(
            "ambiguous_device",
            format!("'{raw}' matches {} trusted devices; use the id from 'devices' instead.", candidates.len()),
        )
        .with("candidates", candidates.iter().map(|t| t.summary()).collect::<Vec<_>>()));
    }
    if !by_name.is_empty() {
        return Ok(Wanted { records: by_name.into_iter().cloned().collect(), ip: None, port: None, alias: None });
    }
    // As in the window, a given name belongs to an address.
    let ip = by_alias[0].ip.parse().ok();
    Ok(Wanted { records: by_alias.into_iter().cloned().collect(), ip, port: None, alias: Some(raw.into()) })
}

/// Which of these may answer, and the ones left out because no certificate is pinned for them. `--pin` helps only when
/// there is a single one of those: with more it could not know whose certificate it pins.
fn may_answer(records: &[Trusted], pin: bool) -> (Vec<String>, Vec<Trusted>) {
    let mut allowed: Vec<String> = records.iter().filter(|t| t.pinned).map(|t| t.fingerprint.clone()).collect();
    let mut unpinned: Vec<Trusted> = records.iter().filter(|t| !t.pinned).cloned().collect();
    if pin && unpinned.len() == 1 {
        allowed.extend(unpinned.drain(..).map(|t| t.fingerprint));
    }
    (allowed, unpinned)
}

fn not_pinned(records: &[Trusted], pin: bool, ip: Option<&str>) -> CliError {
    if records.len() <= 1 {
        let record = records.first();
        let name = record.map_or("this trusted device".into(), |r| format!("the trusted '{}'", r.name()));
        let advice = if pin {
            "--pin was not used because more than one trusted device without a pinned certificate could answer there: pass this device's name or id with --pin, or send to it once from the TransferTCP window."
        } else {
            "Send to it once from the TransferTCP window (that pins its certificate), or pass --pin to trust the certificate it presents now (trust on first use)."
        };
        let known = record.map(|r| r.ip.as_str()).filter(|ip| !ip.is_empty());
        return CliError::job(
            "identity_not_pinned",
            format!("No TLS certificate is pinned for {name} yet, so its identity cannot be verified and nothing was sent. {advice}"),
        )
        .with("device", summary(record, ip.or(known), None));
    }
    let place = ip.map(|ip| format!(" at {ip}")).unwrap_or_default();
    let hint = if pin {
        "--pin cannot tell which one to trust: pass the device's name or id with --pin, or send to it once from the TransferTCP window."
    } else {
        "Send to the device once from the TransferTCP window (that pins its certificate), or pass its name or id with --pin."
    };
    CliError::job(
        "identity_not_pinned",
        format!("{} trusted devices could answer{place} and none of them has a pinned TLS certificate yet, so nothing was sent. {hint}", records.len()),
    )
    .with("candidates", records.iter().map(Trusted::summary).collect::<Vec<_>>())
}

/// Where to connect, and who may answer there.
struct Plan {
    ip: Ipv4Addr,
    port: u16,
    allowed: Vec<String>,
    /// The target, when it is known before connecting.
    record: Option<Trusted>,
    /// A certain trusted device was meant (otherwise any pinned trusted device may be at the given IP:PORT).
    expected: bool,
    trusted: Vec<Trusted>,
    unpinned: Vec<String>,
    pin: bool,
}

impl Plan {
    fn find(&self, fingerprint: Option<&str>) -> Option<&Trusted> {
        self.trusted.iter().find(|t| fingerprint.is_some_and(|f| t.fingerprint.eq_ignore_ascii_case(f)))
    }

    fn device(&self, fingerprint: Option<&str>) -> Value {
        summary(self.find(fingerprint).or(self.record.as_ref()), Some(&self.ip.to_string()), Some(self.port))
    }

    fn target(&self) -> Target {
        let name = self.record.as_ref().map_or_else(|| self.ip.to_string(), |r| r.name().to_string());
        Target { ip: self.ip, port: self.port, name, fingerprint: self.record.as_ref().map(|r| r.fingerprint.clone()) }
    }

    fn policy(&self) -> Policy {
        Policy::Strict { fingerprints: self.allowed.clone(), pin: self.pin }
    }
}

fn offline(record: Option<&Trusted>, message: String, ip: Option<&str>) -> CliError {
    let advice = "Make sure TransferTCP is running on it and that both computers are on the same network; for another network or a VPN, pass --to IP:PORT.";
    CliError::job("device_offline", format!("{message} {advice}")).with("device", summary(record, ip, None))
}

/// Finds the target, on the network if need be. What a device says about itself there only shows the way: who it is is
/// checked by its certificate when connecting. A target without a pinned certificate is refused before any of that.
fn locate(ctx: &Context, here: &Here) -> Result<Plan, CliError> {
    let trusted = here.trusted()?;
    let pin = ctx.flag("pin");
    let wanted = resolve(ctx.text("to"), &trusted)?;
    let Some(ip) = wanted.ip else {
        let record = wanted.records[0].clone();
        if may_answer(std::slice::from_ref(&record), pin).0.is_empty() {
            return Err(not_pinned(&[record], pin, None));
        }
        ctx.progress(Fields::new().with("stage", "locating").with("device", record.name()).with("seconds", LOCATE_WAIT));
        // It may have a new address: the whole network is asked, and the last known one directly.
        let last: Vec<Ipv4Addr> = record.ip.parse().ok().into_iter().collect();
        let is_it = |d: &Device| d.fingerprint.as_deref() == Some(record.fingerprint.as_str());
        let seen: Vec<Device> = here.scan(ctx, LOCATE_WAIT, &last, true, is_it)?.into_iter().filter(is_it).collect();
        // not in this network, or a firewall lets nothing but the call through: perhaps the running window has a tunnel to it
        let near = seen.iter().find(|d| d.ip == record.ip).or(seen.first());
        let open = |d: &&Device| d.ip.parse().is_ok_and(|ip| tt_win::sockets::connect(SocketAddrV4::new(ip, d.port), Duration::from_millis(1500)).is_ok());
        let far = if near.filter(open).is_none() { tt_net::remote::door(&here.paths.data, &record.fingerprint) } else { None };
        let best = far.as_ref().or(near);
        let Some((ip, port)) = best.and_then(|d| Some((d.ip.parse().ok()?, d.port))) else {
            let known = Some(record.ip.as_str()).filter(|ip| !ip.is_empty());
            return Err(offline(Some(&record), format!("'{}' was not found on the network.", record.name()), known));
        };
        return Ok(Plan { ip, port, allowed: vec![record.fingerprint.clone()], record: Some(record), expected: true, trusted, unpinned: vec![], pin });
    };

    let there = ip.to_string();
    let expected = !wanted.records.is_empty();
    // No trusted device was last seen there: any pinned one may answer, its certificate says which.
    let (allowed, left_out) = may_answer(if expected { &wanted.records } else { &trusted }, pin);
    if allowed.is_empty() && !left_out.is_empty() {
        return Err(not_pinned(&left_out, pin, Some(&there)));
    }
    let unpinned: Vec<String> = left_out.iter().map(|t| t.fingerprint.clone()).collect();
    let single = (wanted.records.len() == 1).then(|| wanted.records[0].clone());
    if let Some(port) = wanted.port {
        return Ok(Plan { ip, port, allowed, record: single, expected, trusted, unpinned, pin });
    }
    let mut line = Fields::new().with("stage", "locating");
    if let Some(record) = &single {
        line.set("device", record.name());
    }
    ctx.progress(line.with("address", there.as_str()).with("seconds", LOCATE_WAIT));
    let known = |d: &Device| d.ip == there && d.fingerprint.as_ref().is_some_and(|f| allowed.contains(f));
    let answers: Vec<Device> = here.scan(ctx, LOCATE_WAIT, &[ip], false, known)?.into_iter().filter(|d| d.ip == there).collect();
    let matches: Vec<&Device> = answers.iter().filter(|d| known(d)).collect();
    if let Some(first) = matches.first() {
        if matches.iter().any(|d| d.fingerprint != first.fingerprint) {
            let candidates: Vec<Value> = trusted
                .iter()
                .filter(|t| matches.iter().any(|d| d.fingerprint.as_ref() == Some(&t.fingerprint)))
                .map(|t| summary(Some(t), Some(&there), None))
                .collect();
            return Err(CliError::usage("ambiguous_device", format!("More than one trusted device answers at {there}; use the id from 'devices' instead."))
                .with("candidates", candidates));
        }
        let record = trusted.iter().find(|t| first.fingerprint.as_ref() == Some(&t.fingerprint)).cloned();
        let allowed = first.fingerprint.clone().into_iter().collect();
        return Ok(Plan { ip, port: first.port, allowed, record, expected, trusted, unpinned: vec![], pin });
    }
    if let Some(d) = answers.iter().find(|d| d.fingerprint.as_ref().is_some_and(|f| unpinned.contains(f))) {
        let record: Vec<Trusted> = trusted.iter().filter(|t| d.fingerprint.as_ref() == Some(&t.fingerprint)).cloned().collect();
        return Err(not_pinned(&record, pin, Some(&there)));
    }
    if expected && answers.iter().any(|d| d.fingerprint.is_some()) {
        return Err(CliError::job("identity_mismatch", stranger(single.as_ref(), &there, false, wanted.alias.as_deref()))
            .with("device", summary(single.as_ref(), Some(&there), None)));
    }
    if expected {
        let who = single.as_ref().map_or("The trusted device".into(), |r| format!("'{}'", r.name()));
        return Err(offline(single.as_ref(), format!("{who} did not answer at {there}."), Some(&there)));
    }
    Err(CliError::usage(
        "device_not_found",
        format!("No trusted device was found at {there}. The command line only sends to devices this PC already trusts; run 'devices' to list them."),
    )
    .with("trusted", trusted.iter().map(Trusted::summary).collect::<Vec<_>>()))
}

/// Somebody else answered there.
fn stranger(record: Option<&Trusted>, ip: &str, by_certificate: bool, alias: Option<&str>) -> String {
    let advice = " If that device was reinstalled, clear the trusted devices in the window's Settings and pair it again.";
    if by_certificate {
        let name = record.map_or("a trusted device".into(), |r| format!("the trusted '{}'", r.name()));
        return format!("The device at {ip} claims to be {name}, but its certificate differs from the one pinned for it, so nothing was sent.{advice}");
    }
    if let Some(alias) = alias {
        return format!("The name '{alias}' was given in the window to the device at {ip}, and the device there now is not the trusted one it was given to, so nothing was sent.");
    }
    match record {
        Some(r) => format!("The device at {ip} is not the trusted '{}': its identity is different, so nothing was sent.{advice}", r.name()),
        None => format!("The device at {ip} is not the trusted device expected there, so nothing was sent.{advice}"),
    }
}

/// The code and the English sentence for a failed send.
fn explain(failure: &Failure, text: &str, plan: &Plan) -> (&'static str, String) {
    let ip = plan.ip.to_string();
    let claimed = failure.peer.as_deref();
    let left_out = claimed.is_some_and(|f| plan.unpinned.iter().any(|u| u.eq_ignore_ascii_case(f)));
    match failure.code {
        "identity_not_pinned" => {
            let record: Vec<Trusted> = plan.find(claimed).or(plan.record.as_ref()).cloned().into_iter().collect();
            ("identity_not_pinned", not_pinned(&record, plan.pin, Some(&ip)).message)
        }
        "identity_mismatch" if failure.problem == Some(IdentityProblem::Claim) && left_out => {
            let record: Vec<Trusted> = plan.find(claimed).cloned().into_iter().collect();
            ("identity_not_pinned", not_pinned(&record, plan.pin, Some(&ip)).message)
        }
        "identity_mismatch" if failure.problem == Some(IdentityProblem::Certificate) => {
            ("identity_mismatch", stranger(plan.find(claimed).or(plan.record.as_ref()), &ip, true, None))
        }
        "identity_mismatch" if !plan.expected => (
            "not_trusted",
            format!("The device at {ip}:{} is not a device this PC trusts, so nothing was sent. Pair it once in the TransferTCP window.", plan.port),
        ),
        "identity_mismatch" => ("identity_mismatch", stranger(plan.record.as_ref(), &ip, false, None)),
        "encryption_required" => (
            "encryption_required",
            "The receiving device does not accept an encrypted connection (encryption is turned off in its TransferTCP settings). The command line sends only over an encrypted connection, so nothing was sent.".into(),
        ),
        "trust_store_unreadable" => {
            ("trust_store_unreadable", "The list of trusted devices could not be read; nothing was sent. Try again.".into())
        }
        code => (code, english(text)),
    }
}

// ------------------------------------------------------------------ status, devices, history

fn status(_: &Context) -> Result<Fields, CliError> {
    let here = here();
    let settings = here.settings();
    let mut addresses: Vec<String> = tt_win::netif::interfaces().iter().filter(|i| i.broadcast().is_some()).map(|i| i.ip.to_string()).collect();
    addresses.sort();
    addresses.dedup();
    Ok(Fields::new()
        .with("app", "TransferTCP")
        .with("version", env!("CARGO_PKG_VERSION"))
        .with("device_name", settings.device_name.as_str())
        .with("hostname", tt_win::hwid::hostname())
        .with("fingerprint", grouped(&here.paths.fingerprint))
        .with("ip_addresses", addresses)
        .with("app_running", app_running())
        .with("transfer_port", settings.port)
        .with("download_folder", settings.folder.display().to_string())
        .with("encryption", settings.encrypt)
        .with("accept_from_anyone", settings.accept_anyone)
        .with("trusted_devices", here.trusted().ok().map(|t| t.len())))
}

fn devices(ctx: &Context) -> Result<Fields, CliError> {
    let here = here();
    let wait = ctx.number("wait");
    let trusted = here.trusted()?;
    let mut found = Vec::new();
    if wait > 0.0 {
        ctx.progress(Fields::new().with("stage", "searching").with("seconds", wait));
        let known: Vec<Ipv4Addr> = trusted.iter().filter(|t| !tt_net::remote::is_own_address(&t.ip)).filter_map(|t| t.ip.parse().ok()).collect();
        found = here.scan(ctx, wait, &known, true, |_| false)?;
        let away = trusted.iter().filter(|t| !found.iter().any(|d| d.fingerprint.as_ref() == Some(&t.fingerprint)));
        let far: Vec<Device> = away.filter_map(|t| tt_net::remote::door(&here.paths.data, &t.fingerprint)).collect();
        found.extend(far);
    }
    Ok(Fields::new().with("devices", device_rows(&trusted, &found, wait > 0.0)).with("searched_seconds", wait))
}

fn device_rows(trusted: &[Trusted], found: &[Device], searched: bool) -> Vec<Value> {
    // (trusted first, those that are not here last, then by name)
    let mut rows: Vec<((bool, bool, String), Value)> = Vec::new();
    for t in trusted {
        // The same device may be seen at two addresses (cable and Wi-Fi): a row for each.
        let mut seen: Vec<Option<&Device>> = found.iter().filter(|d| d.fingerprint.as_ref() == Some(&t.fingerprint)).map(Some).collect();
        seen.sort_by_key(|d| d.is_some_and(|d| d.ip != t.ip));
        if seen.is_empty() {
            seen.push(None);
        }
        for d in seen {
            let online = searched.then_some(d.is_some());
            let row = Fields::new()
                .with("name", t.name())
                .with("device_name", d.map_or(t.device_name.as_str(), |d| &d.name))
                .with("id", t.id())
                .with("fingerprint", grouped(&t.fingerprint))
                .with("trusted", true)
                .with("can_send", true)
                .with("identity_pinned", t.pinned)
                .with("auto_accept", t.auto_accept)
                .with("online", online)
                .with("ip", d.map(|d| d.ip.as_str()).or(Some(t.ip.as_str()).filter(|ip| !ip.is_empty())))
                .with("port", d.map(|d| d.port))
                .with("hostname", d.map(|d| d.hostname.as_str()))
                .with("trusted_at", t.trusted_at.as_deref())
                .with("last_seen", t.last_seen.as_deref());
            rows.push(((false, online == Some(false), t.name().to_lowercase()), row.into_value()));
        }
    }
    for d in found.iter().filter(|d| !trusted.iter().any(|t| d.fingerprint.as_ref() == Some(&t.fingerprint))) {
        let row = Fields::new()
            .with("name", d.name.as_str())
            .with("device_name", d.name.as_str())
            .with("id", d.fingerprint.as_ref().map(|f| f.chars().take(12).collect::<String>()))
            .with("fingerprint", d.fingerprint.as_deref().map(grouped))
            .with("trusted", false)
            .with("can_send", false)
            .with("identity_pinned", false)
            .with("auto_accept", false)
            .with("online", true)
            .with("ip", d.ip.as_str())
            .with("port", d.port)
            .with("hostname", d.hostname.as_str())
            .with("trusted_at", Value::Null)
            .with("last_seen", Value::Null);
        rows.push(((true, false, d.name.to_lowercase()), row.into_value()));
    }
    rows.sort_by(|a, b| a.0.cmp(&b.0));
    rows.into_iter().map(|(_, row)| row).collect()
}

fn history(ctx: &Context) -> Result<Fields, CliError> {
    let limit = ctx.integer("limit") as usize;
    let mut rows = here().store().map(|s| s.history(ctx.text("search").trim(), limit + 1, 0)).unwrap_or_default();
    let more = rows.len() > limit;
    rows.truncate(limit);
    let rows: Vec<Value> = rows
        .into_iter()
        .map(|r| {
            let mut row = Fields::new()
                .with("id", r.transfer_id)
                .with("kind", r.kind.as_str())
                .with("direction", r.direction)
                .with("name", r.filename)
                .with("path", r.filepath)
                .with("bytes", r.filesize)
                .with("bytes_done", r.done)
                .with("device", r.device_name)
                .with("ip", r.device_ip)
                .with("status", r.status)
                .with("started", r.start_time)
                .with("ended", r.end_time)
                .with("error", r.error.as_deref().map(english));
            if r.kind == "text" {
                row.set("text", r.body);
            }
            row.into_value()
        })
        .collect();
    Ok(Fields::new().with("transfers", rows).with("more", more))
}

// ------------------------------------------------------------------ send

fn full_path(text: &str) -> PathBuf {
    let path = match text.strip_prefix('~') {
        Some(rest) if rest.is_empty() || rest.starts_with(['/', '\\']) => std::env::home_dir().unwrap_or_default().join(rest.trim_start_matches(['/', '\\'])),
        _ => PathBuf::from(text),
    };
    std::path::absolute(&path).unwrap_or(path)
}

/// Everything given must be there and readable: nothing is left out silently.
fn check_paths(paths: &[PathBuf]) -> Result<(), CliError> {
    let missing: Vec<String> = paths.iter().filter(|p| !p.exists()).map(|p| p.display().to_string()).collect();
    if let Some(first) = missing.first() {
        return Err(CliError::usage("path_not_found", format!("Path not found: {first}")).with("missing", missing));
    }
    for path in paths.iter().filter(|p| p.is_dir()) {
        let shown = path.display().to_string();
        if path.file_name().is_none() {
            return Err(CliError::usage("invalid_value", format!("A whole drive cannot be sent; pass a folder instead: {shown}")));
        }
        std::fs::read_dir(path).map_err(|e| CliError::job("path_unreadable", format!("The folder cannot be read: {shown} ({e})")).with("path", shown.as_str()))?;
    }
    Ok(())
}

fn open_shared(here: &Here, events: tt_net::shared::Events) -> Result<Arc<Shared>, CliError> {
    Shared::new(here.paths.clone(), here.settings(), events)
        .map_err(|e| CliError::job("data_unavailable", format!("TransferTCP's data folder cannot be used: {e}; nothing was sent.")))
}

/// Did this command pin the certificate of a device that had none?
fn pinned_now(shared: &Shared, plan: &Plan) -> bool {
    let Ok(list) = shared.trust.try_read() else { return false };
    plan.pin && plan.trusted.iter().filter(|t| !t.pinned).any(|t| list.find(&t.fingerprint).is_some_and(|r| r.pin().is_some()))
}

/// Turns what the jobs do into progress lines and the files' results.
struct Tracker<'a> {
    ctx: &'a Context<'a>,
    plan: &'a Plan,
    sources: &'a [Source],
    jobs: &'a [Arc<Job>],
    done: Vec<Option<Fields>>,
    told: Vec<Option<Instant>>,
    total_bytes: u64,
    begun: Instant,
    told_waiting: bool,
}

fn percent(done: u64, size: u64) -> f64 {
    let p = if size == 0 { 100.0 } else { done as f64 * 100.0 / size as f64 };
    (p.min(100.0) * 10.0).round() / 10.0
}

impl Tracker<'_> {
    fn line(&self, stage: &str, i: usize) -> Fields {
        let s = &self.sources[i];
        Fields::new()
            .with("stage", stage)
            .with("index", i + 1)
            .with("total", self.sources.len())
            .with("file", s.path.display().to_string())
            .with("relative_path", s.relative.as_deref())
    }

    fn poll(&mut self, ended: &[Transfer]) {
        let now: Vec<(bool, Transfer)> = self
            .jobs
            .iter()
            .map(|j| match ended.iter().find(|t| t.id == j.id) {
                Some(t) => (true, t.clone()),
                None => (false, j.snapshot()),
            })
            .collect();
        let sent: u64 = now.iter().map(|(_, t)| if t.status == Status::Completed { t.size } else { t.done.min(t.size) }).sum();
        let overall = percent(sent, self.total_bytes);
        if !self.told_waiting && self.begun.elapsed() >= ASKING_AFTER && now.iter().any(|(_, t)| t.awaiting_acceptance) {
            self.told_waiting = true;
            self.ctx.progress(Fields::new().with("stage", "waiting_for_receiver").with("device", self.plan.device(None)).with("files", self.jobs.len()));
        }
        for (i, (over, t)) in now.iter().enumerate() {
            if self.done[i].is_some() {
                continue;
            }
            if *over {
                let outcome = self.outcome(i, t);
                self.ctx.progress(self.line("file_done", i).merged(outcome.clone()).with("overall_percent", overall));
                self.done[i] = Some(outcome);
            } else if t.status == Status::Transferring && self.told[i].is_none_or(|at| at.elapsed() >= PROGRESS_EVERY) {
                self.told[i] = Some(Instant::now());
                let left = t.size.saturating_sub(t.done);
                self.ctx.progress(
                    self.line("file_progress", i)
                        .with("bytes", t.done)
                        .with("size", t.size)
                        .with("percent", percent(t.done, t.size))
                        .with("speed_bps", t.speed as u64)
                        .with("eta_seconds", (t.speed > 0.0).then(|| (left as f64 / t.speed).ceil() as u64))
                        .with("overall_percent", overall),
                );
            }
        }
    }

    fn outcome(&self, i: usize, t: &Transfer) -> Fields {
        let f = Fields::new().with("bytes", t.size);
        match t.status {
            Status::Completed => {
                let seconds = t.started.zip(t.ended).map(|(a, b)| ((b - a).num_milliseconds().max(0) as f64 / 10.0).round() / 100.0);
                f.with("status", "ok").with("seconds", seconds)
            }
            Status::Cancelled if t.cancelled_by_receiver => f
                .with("status", "cancelled")
                .with("error_code", "cancelled_by_receiver")
                .with("error", "The transfer was cancelled on the receiving device.")
                .with("bytes_sent", t.done),
            Status::Cancelled => f.with("status", "cancelled").with("bytes_sent", t.done),
            _ => {
                let failure = lock(&self.jobs[i].failure).clone().unwrap_or(Failure { code: "transfer_failed", problem: None, peer: None });
                let (code, message) = explain(&failure, t.error.as_deref().unwrap_or(""), self.plan);
                f.with("status", "failed").with("error_code", code).with("error", message).with("bytes_sent", t.done)
            }
        }
    }

    /// Every file's result; what never got one was cancelled.
    fn files(&self) -> Vec<Value> {
        let rows = self.sources.iter().zip(&self.done).map(|(s, done)| {
            let mut row = Fields::new().with("path", s.path.display().to_string()).with("relative_path", s.relative.as_deref());
            row.extend(done.clone().unwrap_or_else(|| Fields::new().with("bytes", s.size).with("status", "cancelled")));
            row.into_value()
        });
        rows.collect()
    }
}

trait Merged {
    fn merged(self, other: Fields) -> Self;
}

impl Merged for Fields {
    fn merged(mut self, other: Fields) -> Self {
        self.extend(other);
        self
    }
}

fn send_files(ctx: &Context) -> Result<Fields, CliError> {
    let paths: Vec<PathBuf> = ctx.args.iter().map(|a| full_path(a)).collect();
    check_paths(&paths)?;
    let sources = gather(&paths);
    let here = here();
    let plan = locate(ctx, &here)?;
    if sources.is_empty() {
        return Err(CliError::job("no_files", "There is nothing to send: the given folders are empty.").with("device", plan.device(None)));
    }
    let total_bytes: u64 = sources.iter().map(|s| s.size).sum();
    ctx.progress(Fields::new().with("stage", "start").with("device", plan.device(None)).with("files", sources.len()).with("total_bytes", total_bytes));

    let ended: Arc<Mutex<Vec<Transfer>>> = Arc::default();
    let list = ended.clone();
    let shared = open_shared(
        &here,
        Arc::new(move |event| {
            if let Event::Finished(t) = event {
                lock(&list).push(*t);
            }
            false // nobody is here to answer a question
        }),
    )?;
    let begun = Instant::now();
    let jobs = send(&shared, &plan.target(), &sources, None, &plan.policy());
    let mut tracker = Tracker {
        ctx,
        plan: &plan,
        sources: &sources,
        jobs: &jobs,
        done: vec![None; jobs.len()],
        told: vec![None; jobs.len()],
        total_bytes,
        begun,
        told_waiting: false,
    };
    let limit = Some(ctx.number("timeout")).filter(|s| *s > 0.0).map(Duration::from_secs_f64);
    let (mut interrupted, mut timed_out) = (false, false);
    let mut stopping: Option<Instant> = None;
    loop {
        tracker.poll(&lock(&ended).clone());
        if tracker.done.iter().all(Option::is_some) {
            break;
        }
        match stopping {
            Some(since) if since.elapsed() > DRAIN => break,
            Some(_) => {}
            None => {
                interrupted = ctx.check().is_err();
                timed_out = !interrupted && limit.is_some_and(|l| begun.elapsed() >= l);
                if interrupted || timed_out {
                    // The receiver hears about it and removes the part it has.
                    jobs.iter().for_each(|j| j.cancel());
                    stopping = Some(Instant::now());
                }
            }
        }
        std::thread::sleep(STEP);
    }
    ctx.finishing();
    // A thread that is still stuck ends now; its row in the history must not stay "on its way".
    shared.closing.store(true, Ordering::SeqCst);
    for (job, _) in jobs.iter().zip(&tracker.done).filter(|(_, done)| done.is_none()) {
        job.finish(Status::Cancelled, None);
        shared.store.put_transfers([&job.snapshot()]);
    }

    let files = tracker.files();
    let count = |status: &str| files.iter().filter(|f| f["status"] == status).count();
    let (ok, failed, cancelled) = (count("ok"), count("failed"), count("cancelled"));
    let arrived: u64 = files.iter().filter(|f| f["status"] == "ok").filter_map(|f| f["bytes"].as_u64()).sum();
    let seconds = (begun.elapsed().as_secs_f64() * 100.0).round() / 100.0;
    let receiver = lock(&shared.receiver).clone();
    let codes: Vec<(String, String)> = files
        .iter()
        .filter(|f| f["status"] != "ok")
        .map(|f| (f["error_code"].as_str().unwrap_or("").to_string(), f["error"].as_str().unwrap_or("").to_string()))
        .collect();
    let total = files.len();
    let result = Fields::new()
        .with("device", plan.device(receiver.as_deref()))
        .with("files", files)
        .with("totals", json!({ "files": total, "ok": ok, "failed": failed, "cancelled": cancelled, "bytes": arrived, "seconds": seconds }))
        .with("identity_pinned_now", pinned_now(&shared, &plan));

    let fail = |code: &str, message: String| Err(CliError::job(code, message).with_all(&result));
    if interrupted {
        return fail("cancelled", "The send was cancelled before it finished.".into());
    }
    if timed_out {
        return fail("timeout", format!("The send did not finish within {} s; unfinished files were cancelled.", ctx.number("timeout")));
    }
    const REASONS: [&str; 7] = [
        "identity_mismatch",
        "identity_not_pinned",
        "not_trusted",
        "encryption_required",
        "trust_store_unreadable",
        "declined_by_receiver",
        "no_answer_from_receiver",
    ];
    for reason in REASONS {
        if let Some((_, message)) = codes.iter().find(|(code, _)| code == reason) {
            return fail(reason, message.clone());
        }
    }
    if failed > 0 {
        return fail("files_failed", format!("{failed} of {total} file(s) failed; see files[].error."));
    }
    let by_receiver = codes.iter().filter(|(code, _)| code == "cancelled_by_receiver").count();
    if by_receiver > 0 {
        return fail("cancelled_by_receiver", format!("The receiving device cancelled {by_receiver} of {total} file(s); see files[].status."));
    }
    Ok(result)
}

// ------------------------------------------------------------------ send-text

fn decode_stdin(data: &[u8]) -> String {
    let utf16 = |rest: &[u8], unit: fn([u8; 2]) -> u16| String::from_utf16_lossy(&rest.as_chunks::<2>().0.iter().map(|c| unit(*c)).collect::<Vec<_>>());
    if let Some(rest) = data.strip_prefix(b"\xFF\xFE") {
        return utf16(rest, u16::from_le_bytes);
    }
    if let Some(rest) = data.strip_prefix(b"\xFE\xFF") {
        return utf16(rest, u16::from_be_bytes);
    }
    let data = data.strip_prefix(b"\xEF\xBB\xBF").unwrap_or(data);
    std::str::from_utf8(data).map_or_else(|_| ansi_to_string(data), str::to_string)
}

fn ansi_to_string(data: &[u8]) -> String {
    use windows::Win32::Globalization::{CP_ACP, MULTI_BYTE_TO_WIDE_CHAR_FLAGS, MultiByteToWideChar};
    // SAFETY: the buffer is sized by the first call.
    unsafe {
        let n = MultiByteToWideChar(CP_ACP, MULTI_BYTE_TO_WIDE_CHAR_FLAGS(0), data, None);
        let mut wide = vec![0u16; n.max(0) as usize];
        let n = MultiByteToWideChar(CP_ACP, MULTI_BYTE_TO_WIDE_CHAR_FLAGS(0), data, Some(&mut wide));
        if n > 0 { String::from_utf16_lossy(&wide[..n as usize]) } else { String::from_utf8_lossy(data).into_owned() }
    }
}

/// The one line break `echo` / `type` add at the end (the text's own blank lines stay).
fn strip_one_line_break(text: &str) -> &str {
    text.strip_suffix("\r\n").or_else(|| text.strip_suffix('\n')).unwrap_or(text)
}

fn read_stdin(ctx: &Context) -> Result<String, CliError> {
    ctx.progress(Fields::new().with("stage", "reading_stdin"));
    let limit = TEXT_MAX_CHARS as u64 * 4 + 4;
    let (tx, rx) = std::sync::mpsc::channel();
    // A thread of its own, so that Ctrl+C still works while the pipe is silent.
    std::thread::spawn(move || {
        let mut data = Vec::new();
        let read = std::io::stdin().lock().take(limit + 1).read_to_end(&mut data).map(|_| data);
        let _ = tx.send(read);
    });
    loop {
        ctx.check()?;
        match rx.recv_timeout(STEP) {
            Ok(Ok(data)) => return Ok(strip_one_line_break(&decode_stdin(&data)).to_string()),
            Ok(Err(e)) => return Err(CliError::job("stdin_failed", format!("stdin could not be read: {e}"))),
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
            Err(_) => return Err(CliError::job("stdin_failed", "stdin could not be read.")),
        }
    }
}

fn text(ctx: &Context) -> Result<Fields, CliError> {
    let given = ctx.args.first();
    let text = match (ctx.flag("stdin"), given) {
        (true, Some(_)) => return Err(CliError::usage("invalid_value", "Give the text as an argument or use --stdin, not both.")),
        (true, None) => read_stdin(ctx)?,
        (false, Some(text)) => text.clone(),
        (false, None) => return Err(CliError::usage("missing_argument", "'send-text' needs the text, or --stdin to read it from stdin.")),
    };
    let characters = text.chars().count();
    if text.trim().is_empty() {
        return Err(CliError::usage("empty_text", "The text is empty."));
    }
    if characters > TEXT_MAX_CHARS {
        return Err(CliError::usage("text_too_long", format!("The text is longer than {TEXT_MAX_CHARS} characters.")));
    }
    let here = here();
    let plan = locate(ctx, &here)?;
    ctx.progress(Fields::new().with("stage", "sending").with("device", plan.device(None)).with("characters", characters));

    let shared = open_shared(&here, Arc::new(|_| false))?;
    let id = tt_net::new_id();
    let stop = Arc::new(AtomicBool::new(false));
    let (tx, rx) = std::sync::mpsc::channel();
    let work = (shared.clone(), plan.target(), plan.policy(), id.clone(), stop.clone());
    std::thread::spawn(move || {
        let (shared, target, policy, id, stop) = work;
        let sent = send_text(&shared, &target, &policy, &id, &text, &(Arc::new(move || stop.load(Ordering::SeqCst)) as _));
        let error = sent.as_ref().err().map(SendError::user_text);
        shared.store.put_text(&id, &target.ip.to_string(), &target.name, "send", sent.is_ok(), error.as_deref(), &text);
        let _ = tx.send(sent);
    });
    let mut interrupted = false;
    let outcome = loop {
        match rx.recv_timeout(STEP) {
            Ok(outcome) => break Some(outcome),
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) if ctx.check().is_err() => {
                interrupted = true;
                stop.store(true, Ordering::SeqCst);
                let _ = rx.recv_timeout(Duration::from_secs(2));
                break None;
            }
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
            Err(_) => break None,
        }
    };
    ctx.finishing();
    let receiver = lock(&shared.receiver).clone();
    let common = Fields::new().with("device", plan.device(receiver.as_deref())).with("identity_pinned_now", pinned_now(&shared, &plan));
    if interrupted {
        return Err(CliError::job("cancelled", "Sending was interrupted; the text may or may not have arrived.").with_all(&common));
    }
    let error = match outcome {
        Some(Ok(())) => {
            return Ok(Fields::new()
                .with("device", plan.device(receiver.as_deref()))
                .with("characters", characters)
                .with("message_id", id)
                .with("identity_pinned_now", pinned_now(&shared, &plan)));
        }
        Some(Err(error)) => error,
        None => return Err(CliError::job("send_failed", "The text could not be sent.").with_all(&common)),
    };
    let (code, message) = explain(&error.failure(), &error.user_text(), &plan);
    let code = match (&error, code) {
        (SendError::TextNotSupported, _) => "text_not_supported",
        (SendError::TextNotConfirmed, _) => "not_confirmed",
        (SendError::Receiver(_) | SendError::Declined(_), _) => "receiver_error",
        (_, "transfer_failed") => "send_failed",
        (_, code) => code,
    };
    Err(CliError::job(code, message).with_all(&common))
}

trait WithAll {
    fn with_all(self, fields: &Fields) -> Self;
}

impl WithAll for CliError {
    /// The same fields a good result has.
    fn with_all(mut self, fields: &Fields) -> Self {
        self.data.extend(fields.clone());
        self
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io;
    use tt_core::admission::{DECLINED, UNANSWERED};

    fn os(a: &[&str]) -> Vec<OsString> {
        a.iter().map(OsString::from).collect()
    }

    fn device(name: &str, start: &str, ip: &str, pinned: bool) -> Trusted {
        Trusted {
            fingerprint: format!("{start:0<64}"),
            device_name: name.into(),
            custom_name: None,
            ip: ip.into(),
            trusted_at: None,
            last_seen: None,
            pinned,
            auto_accept: false,
        }
    }

    fn list() -> Vec<Trusted> {
        let mut laptop = device("Laptop", "3f9a1c0b7d2e", "192.168.1.20", true);
        laptop.custom_name = Some("Çalışma".into());
        vec![laptop, device("Ofis", "aa11bb22", "192.168.1.30", false), device("ofis", "cc33dd44", "192.168.1.31", true)]
    }

    fn code<T>(result: Result<T, CliError>) -> (String, i32) {
        let e = result.err().expect("an error");
        (e.code.to_string(), e.exit_code())
    }

    #[test]
    fn only_a_leading_cli_flag_is_a_command_line_run() {
        assert!(requested(&os(&["TransferTCP.exe", "--cli", "status"])));
        assert!(!requested(&os(&["TransferTCP.exe", "--minimized", "--cli"])));
        assert!(!requested(&os(&["TransferTCP.exe", "--send", "a.txt"])));
        assert!(!requested(&os(&["TransferTCP.exe"])));
    }

    #[test]
    fn the_command_line_branch_comes_before_everything_else() {
        let src = include_str!("lib.rs");
        let body = &src[src.find("\npub fn run() {").unwrap()..];
        let at = body.find("cli::from_env()").unwrap();
        for later in ["tektik::handle()", "start::begin()", "tauri::Builder"] {
            if let Some(there) = body.find(later) {
                assert!(at < there, "{later}");
            }
        }
    }

    #[test]
    fn targets_by_name_id_and_address() {
        let list = list();
        let one = |to: &str| resolve(to, &list).unwrap();
        assert_eq!(one(" laptop ").records[0].fingerprint, list[0].fingerprint);
        assert_eq!(one("3F:9A:1C").records[0].device_name, "Laptop");
        assert_eq!(one("aa11bb").records[0].device_name, "Ofis");
        // the name given in the window leads to the address it was given to
        let alias = one("çalışma");
        assert_eq!((alias.ip, alias.alias.as_deref()), (Some(Ipv4Addr::new(192, 168, 1, 20)), Some("çalışma")));
        let direct = one("10.0.0.5:38520");
        assert_eq!((direct.records.len(), direct.ip, direct.port), (0, Some(Ipv4Addr::new(10, 0, 0, 5)), Some(38520)));
        assert_eq!(one("192.168.1.30").records[0].device_name, "Ofis");
        assert_eq!(code(resolve("ofis", &list)), ("ambiguous_device".into(), 2));
        assert_eq!(code(resolve("aa1", &list)), ("device_not_found".into(), 2));
        assert_eq!(code(resolve("", &list)), ("missing_option".into(), 2));
        assert_eq!(code(resolve("300.1.1.1", &list)), ("invalid_value".into(), 2));
        assert_eq!(code(resolve("10.0.0.5:0", &list)), ("invalid_value".into(), 2));
        assert_eq!(code(resolve("10.0.0.5:70000", &list)), ("invalid_value".into(), 2));
    }

    #[test]
    fn an_unpinned_device_needs_pin_and_must_be_the_only_one() {
        let list = list();
        let (allowed, left) = may_answer(&list, false);
        assert_eq!((allowed.len(), left.len()), (2, 1));
        assert_eq!(may_answer(&list, true).0.len(), 3);
        let two = [list[1].clone(), device("X", "ee", "", false)];
        assert_eq!((may_answer(&two, true).0.len(), may_answer(&two, true).1.len()), (0, 2), "it cannot know which one to trust");
        assert!(not_pinned(&two, true, None).message.contains("cannot tell which one"));
    }

    #[test]
    fn failures_in_words() {
        let mut plan = Plan {
            ip: Ipv4Addr::new(192, 168, 1, 20),
            port: 38520,
            allowed: vec![list()[0].fingerprint.clone()],
            record: Some(list()[0].clone()),
            expected: true,
            trusted: list(),
            unpinned: vec![list()[1].fingerprint.clone()],
            pin: false,
        };
        let say = |plan: &Plan, e: SendError| explain(&e.failure(), &e.user_text(), plan);
        let identity = |problem, who: &Trusted| SendError::Identity(problem, Some(who.fingerprint.clone()));
        let (code, text) = say(&plan, identity(IdentityProblem::Certificate, &list()[0]));
        assert!(code == "identity_mismatch" && text.contains("'Çalışma'") && text.contains("certificate differs"), "{text}");
        let (code, text) = say(&plan, identity(IdentityProblem::Claim, &list()[1]));
        assert!(code == "identity_not_pinned" && text.contains("'Ofis'"), "{text}");
        assert_eq!(say(&plan, identity(IdentityProblem::Claim, &list()[2])).0, "identity_mismatch");
        plan.expected = false;
        assert_eq!(say(&plan, identity(IdentityProblem::Claim, &list()[2])).0, "not_trusted");
        assert_eq!(say(&plan, SendError::Declined(DECLINED)), ("declined_by_receiver", "The receiver declined the transfer.".into()));
        assert_eq!(say(&plan, SendError::Declined(UNANSWERED)).0, "no_answer_from_receiver");
        assert_eq!(say(&plan, SendError::Receiver("Diskte yeterli boş alan yok.".into())).1, "Receiver error: Not enough free disk space.");
    }

    #[test]
    fn every_sentence_a_send_can_end_with_is_there_in_english() {
        let network = |kind: io::ErrorKind| SendError::Network(kind.into());
        for e in [
            SendError::Cancelled,
            SendError::CancelledByReceiver,
            SendError::NotConfirmed,
            SendError::HandshakeRejected("unsupported_version".into()),
            SendError::HandshakeRejected("x".into()),
            SendError::BadAnswer("x"),
            SendError::IdentityChanged,
            SendError::EncryptionRequired,
            SendError::PinnedNotEncrypted,
            SendError::PlainDeclined,
            SendError::CertificateDeclined,
            SendError::TrustUnavailable,
            SendError::TextNotSupported,
            SendError::TextNotConfirmed,
            SendError::SourceMissing,
            SendError::SourceNotFile,
            SendError::SourceChanged,
            SendError::Tls("x".into()),
            SendError::Read(io::ErrorKind::PermissionDenied.into()),
            network(io::ErrorKind::TimedOut),
            network(io::ErrorKind::ConnectionRefused),
            network(io::ErrorKind::HostUnreachable),
            network(io::ErrorKind::ConnectionReset),
        ] {
            let (tr, en) = (e.user_text(), english(&e.user_text()));
            assert!(tr != en && en.is_ascii(), "{tr} -> {en}");
        }
    }

    #[test]
    fn device_rows_put_the_trusted_ones_that_are_here_first() {
        let seen = |name: &str, ip: &str, fingerprint: Option<&str>| Device {
            ip: ip.into(),
            port: 38520,
            name: name.into(),
            hostname: name.into(),
            fingerprint: fingerprint.map(str::to_string),
            online: true,
            manual: false,
        };
        let list = list();
        let found = [
            seen("Yabancı", "192.168.1.50", None),
            seen("LAPTOP", "10.8.0.2", Some(&list[0].fingerprint)),
            seen("LAPTOP", "192.168.1.20", Some(&list[0].fingerprint)),
        ];
        let rows = device_rows(&list, &found, true);
        let short: Vec<_> = rows.iter().map(|r| (r["name"].as_str().unwrap(), r["online"].as_bool(), r["ip"].as_str().unwrap())).collect();
        assert_eq!(
            short,
            [
                ("Çalışma", Some(true), "192.168.1.20"),
                ("Çalışma", Some(true), "10.8.0.2"),
                ("Ofis", Some(false), "192.168.1.30"),
                ("ofis", Some(false), "192.168.1.31"),
                ("Yabancı", Some(true), "192.168.1.50"),
            ]
        );
        assert_eq!(rows[0]["fingerprint"].as_str().unwrap().len(), 47);
        assert!(rows[4]["id"].is_null() && rows[4]["can_send"] == false);
        assert!(device_rows(&list, &[], false).iter().all(|r| r["online"].is_null()));
    }

    #[test]
    fn piped_text_is_decoded_and_loses_one_line_break() {
        assert_eq!(decode_stdin(b"\xEF\xBB\xBFmerhaba"), "merhaba");
        assert_eq!(decode_stdin("şğü".as_bytes()), "şğü");
        let utf16: Vec<u8> = [0xFF, 0xFE].into_iter().chain("çay".encode_utf16().flat_map(u16::to_le_bytes)).collect();
        assert_eq!(decode_stdin(&utf16), "çay");
        assert_eq!(strip_one_line_break("a\r\n"), "a");
        assert_eq!(strip_one_line_break("a\n\n"), "a\n");
        assert_eq!(strip_one_line_break("a"), "a");
    }

    #[test]
    fn paths_that_are_not_there_or_a_whole_drive_are_refused() {
        assert_eq!(code(check_paths(&[PathBuf::from("Z:\\yok\\boyle.txt")])), ("path_not_found".into(), 2));
        assert_eq!(code(check_paths(&[PathBuf::from("C:\\")])), ("invalid_value".into(), 2));
        assert!(check_paths(&[std::env::temp_dir()]).is_ok());
        assert!(full_path("~\\Belgeler").is_absolute() && !full_path("~\\Belgeler").display().to_string().contains('~'));
    }
}
