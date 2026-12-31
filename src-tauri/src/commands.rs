//! What the window asks for (contract: `src/lib/api.ts`). Errors are keys of the UI's dictionary, never sentences.
use std::net::Ipv4Addr;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::{Value, json};
use tauri::{AppHandle, State, WebviewWindow};
use tt_core::transfer::{Status, Transfer};
use tt_net::discovery::Device;
use tt_net::engine::Engine;
use tt_net::job::Job;

use crate::appstate::{AppState, lock, records_of};
use crate::groups::group_id;
use crate::{autostart, dialogs, system};

type S<'a> = State<'a, Arc<AppState>>;

/// Files of a card the window lists when it is opened.
const FILES_SHOWN: usize = 300;
/// Longest text that can be sent (1.x's limit, in characters).
pub const TEXT_MAX: usize = 100_000;
const HISTORY_PAGE: usize = 100;

fn engine(state: &AppState) -> Result<&Arc<Engine>, String> {
    state.engine.get().ok_or_else(|| "engine_not_ready".into())
}

fn device(engine: &Engine, key: &str) -> Result<Device, String> {
    if let Some(d) = engine.discovery.find(key) {
        return Ok(d);
    }
    // a starred device that is away now: its last address
    let known = engine.shared.store.devices().into_iter().find(|k| format!("{}:{}", k.ip, k.port) == key);
    let k = known.ok_or("device_gone")?;
    Ok(Device { ip: k.ip, port: k.port, name: k.name, hostname: k.hostname, fingerprint: None, online: false, manual: false })
}

fn jobs_of(engine: &Engine, group: &str) -> Vec<Arc<Job>> {
    engine.shared.jobs.all().into_iter().filter(|j| j.id == group || j.read(|t| group_id(t) == group)).collect()
}

// ------------------------------------------------------------------ state and settings

#[tauri::command(async)]
pub fn get_state(state: S) -> Value {
    state.view(autostart::is_enabled(), &state.cards())
}

#[tauri::command(async)]
pub fn set_setting(app: AppHandle, state: S, key: String, value: Value) -> Result<(), String> {
    state.set(&key, &value)?;
    if key == "startMinimized" && value.is_boolean() && autostart::is_enabled() {
        // the Run value carries the flag
        let _ = set_autostart(state, true);
    }
    app_shell::tray::update(&app);
    Ok(())
}

/// Everything as it was on the first day, except the device's name. Start at login and the entry in Explorer's menu are
/// settings of Windows and stay too; so do the known devices.
#[tauri::command(async)]
pub fn reset_settings(app: AppHandle, state: S) -> Result<(), String> {
    state.reset()?;
    if autostart::is_enabled() {
        let _ = set_autostart(state, true); // the Run value carries "start in the tray"
    }
    app_shell::tray::update(&app);
    Ok(())
}

#[tauri::command(async)]
pub fn set_autostart(state: S, enabled: bool) -> Result<bool, String> {
    let minimized = state.flag("general", "start_minimized");
    let on = autostart::set_enabled(enabled, minimized)?;
    state.set_raw("general", "auto_start", on.into());
    state.bump();
    Ok(on)
}

/// "TransferTCP ile Gönder" on Explorer's right click and in its Send To menu.
#[tauri::command(async)]
pub fn set_shell_menu(state: S, enabled: bool) -> Result<bool, String> {
    let on = crate::shellmenu::set(enabled)?;
    state.bump();
    Ok(on)
}

// ------------------------------------------------------------------ sending

/// Files and folders waiting for a device: dropped on the window, or handed over by "Gönder" in Explorer.
static OUTBOX: Mutex<Vec<String>> = Mutex::new(Vec::new());

pub fn put_outbox(paths: Vec<String>) {
    lock(&OUTBOX).extend(paths);
}

#[tauri::command]
pub fn take_outbox() -> Vec<String> {
    std::mem::take(&mut *lock(&OUTBOX))
}

/// Name, size and kind of what is about to be sent (a folder's size is counted while the user looks at it).
#[tauri::command(async)]
pub fn describe_paths(paths: Vec<String>) -> Vec<Value> {
    paths.iter().filter_map(|p| {
        let path = Path::new(p);
        let meta = std::fs::metadata(path).ok()?;
        let name = path.file_name().map_or_else(|| p.clone(), |n| n.to_string_lossy().into_owned());
        Some(json!({"path": p, "name": name, "folder": meta.is_dir(), "size": (!meta.is_dir()).then_some(meta.len())}))
    }).collect()
}

// ------------------------------------------------------------------ the phone's page

#[tauri::command(async)]
pub fn web_start(state: S) -> Result<(), String> {
    let web = &engine(&state)?.web;
    if web.is_on() {
        return Ok(());
    }
    web.start(state.web_port()).map_err(|e| format!("web_start_failed|{e}"))
}

#[tauri::command(async)]
pub fn web_stop(state: S) -> Result<(), String> {
    engine(&state)?.web.stop();
    Ok(())
}

#[tauri::command(async)]
pub fn web_add(state: S, paths: Vec<String>) -> Result<usize, String> {
    let paths: Vec<PathBuf> = paths.into_iter().map(PathBuf::from).collect();
    Ok(engine(&state)?.web.add(&paths))
}

#[tauri::command(async)]
pub fn web_remove(state: S, id: u32) -> Result<(), String> {
    engine(&state)?.web.remove(id);
    Ok(())
}

#[tauri::command(async)]
pub fn web_text(state: S, text: String) -> Result<(), String> {
    engine(&state)?.web.set_text(&text);
    Ok(())
}

// ------------------------------------------------------------------ Ctrl+V

/// Files copied in Explorer.
#[tauri::command(async)]
pub fn pasted_files() -> Vec<String> {
    let files: Vec<String> = system::copied_files().into_iter().filter(|p| p.exists()).map(|p| p.display().to_string()).collect();
    files
}

const PICTURE_MAX: usize = 100 * 1024 * 1024;

fn pasted_dir() -> PathBuf {
    crate::appstate::data_dir().join("pasted")
}

/// A picture from the clipboard (a screenshot) becomes a file, so that it can be sent like one.
#[tauri::command(async)]
pub fn paste_image(request: tauri::ipc::Request) -> Result<String, String> {
    let tauri::ipc::InvokeBody::Raw(png) = request.body() else { return Err("paste_failed".into()) };
    let word = if crate::lang::turkish() { "Görsel" } else { "Picture" };
    let file = save_picture(&pasted_dir(), word, png).ok_or("paste_failed")?;
    Ok(file.display().to_string())
}

fn save_picture(dir: &Path, word: &str, png: &[u8]) -> Option<PathBuf> {
    if !png.starts_with(b"\x89PNG\r\n\x1a\n") || png.len() > PICTURE_MAX {
        return None;
    }
    std::fs::create_dir_all(dir).ok()?;
    let name = format!("{word} {}.png", chrono::Local::now().format("%Y-%m-%d %H.%M.%S"));
    let file = tt_net::partfile::unique(&dir.join(name));
    std::fs::write(&file, png).ok()?;
    Some(file)
}

/// Pasted pictures are kept for a week (an unfinished send may still need one).
pub fn tidy_pasted() {
    let Ok(files) = std::fs::read_dir(pasted_dir()) else { return };
    for file in files.flatten().map(|f| f.path()).filter(|f| f.extension().is_some_and(|e| e == "png") && tt_net::shared::is_stale(f, 7)) {
        let _ = std::fs::remove_file(file);
    }
}

#[tauri::command(async)]
pub fn send_files(state: S, keys: Vec<String>, paths: Vec<String>) -> Result<usize, String> {
    let engine = engine(&state)?;
    let targets: Vec<Device> = keys.iter().map(|k| device(engine, k)).collect::<Result<_, _>>()?;
    let paths: Vec<PathBuf> = paths.into_iter().map(PathBuf::from).filter(|p| p.exists()).collect();
    if paths.is_empty() || targets.is_empty() {
        return Err("nothing_to_send".into());
    }
    // every device gets a card of its own: one that is away or says no does not hold up the others
    let jobs: Vec<_> = targets.iter().flat_map(|t| engine.send(t, &paths)).collect();
    if jobs.is_empty() {
        return Err("nothing_to_send".into());
    }
    state.bump();
    Ok(jobs.len())
}

#[tauri::command(async)]
pub fn send_text(state: S, key: String, text: String) -> Result<(), String> {
    if text.trim().is_empty() {
        return Err("text_empty".into());
    }
    if text.chars().count() > TEXT_MAX {
        return Err("text_too_long".into());
    }
    let engine = engine(&state)?;
    // the sentence comes from the protocol's own list (translated by the page like the cards' errors)
    engine.send_text(&device(engine, &key)?, &text).map_err(|e| e.user_text())
}

/// The Open dialog: files (several) or folders.
#[tauri::command(async)]
pub fn pick_paths(window: WebviewWindow, folder: bool) -> Vec<String> {
    let owner = window.hwnd().map(|h| h.0 as isize).unwrap_or(0);
    let title = if folder { crate::lang::t("Gönderilecek Klasörleri Seçin", "Choose Folders to Send") } else { crate::lang::t("Gönderilecek Dosyaları Seçin", "Choose Files to Send") };
    dialogs::open_many(title, &[], owner, folder).into_iter().map(|p| p.display().to_string()).collect()
}

#[tauri::command(async)]
pub fn pick_folder(window: WebviewWindow, purpose: String) -> Option<String> {
    let owner = window.hwnd().map(|h| h.0 as isize).unwrap_or(0);
    let title = match purpose.as_str() {
        "sync" => crate::lang::t("Eşitlenecek Klasörü Seçin", "Choose the Folder to Sync"),
        _ => crate::lang::t("İndirme Klasörünü Seçin", "Choose the Download Folder"),
    };
    dialogs::open(title, &[], owner, true).map(|p| p.display().to_string())
}

// ------------------------------------------------------------------ cards

#[tauri::command(async)]
pub fn cancel_transfer(state: S, id: String) -> Result<(), String> {
    let engine = engine(&state)?;
    let active: Vec<Arc<Job>> = jobs_of(engine, &id).into_iter().filter(|j| j.read(|t| t.status.is_active())).collect();
    for job in active {
        engine.cancel(&job.id);
    }
    state.bump();
    Ok(())
}

#[tauri::command(async)]
pub fn pause_transfer(state: S, id: String, paused: bool) -> Result<(), String> {
    for job in jobs_of(engine(&state)?, &id).iter().filter(|j| j.read(|t| t.status.is_active())) {
        job.set_paused(paused);
    }
    state.bump();
    Ok(())
}

/// "Yeniden Dene" / "Devam Et": every unfinished file of the card goes on from the byte where it stopped.
#[tauri::command(async)]
pub fn retry_transfer(state: S, id: String) -> Result<(), String> {
    let engine = engine(&state)?;
    let again = |t: &Transfer| matches!(t.status, Status::Failed | Status::Cancelled | Status::Waiting);
    let ids: Vec<String> = jobs_of(engine, &id).iter().filter(|j| j.read(again)).map(|j| j.id.clone()).collect();
    engine.retry(&ids);
    state.bump();
    Ok(())
}

/// Takes a finished card out of the list (it stays in the history); "" = every finished card.
#[tauri::command(async)]
pub fn clear_transfers(state: S, id: String) -> Result<(), String> {
    let engine = engine(&state)?;
    let jobs = if id.is_empty() { engine.shared.jobs.all() } else { jobs_of(engine, &id) };
    // a card with files still on their way stays whole
    let moving: std::collections::HashSet<String> = jobs.iter().filter_map(|j| j.read(|t| t.status.is_active().then(|| group_id(t).to_string()))).collect();
    let done: Vec<String> = jobs.iter().filter(|j| !j.read(|t| moving.contains(group_id(t)))).map(|j| j.id.clone()).collect();
    engine.shared.jobs.remove(&done);
    state.bump();
    Ok(())
}

#[tauri::command(async)]
pub fn transfer_files(state: S, id: String) -> Value {
    let (rows, total) = crate::groups::files(&state.transfers(), &id, FILES_SHOWN);
    json!({"rows": rows, "total": total})
}

/// The SHA-256 of a card's files (or of a line of the history): the bare hash of one file, else one line for each like
/// `sha256sum` writes them, so that a tool can check them.
#[tauri::command(async)]
pub fn copy_checksums(state: S, id: String) -> Result<usize, String> {
    let engine = engine(&state)?;
    let mut known: Vec<(String, String)> = jobs_of(engine, &id)
        .iter()
        .filter_map(|j| j.read(|t| Some((t.checksum.clone()?, t.relative_path.clone().unwrap_or_else(|| t.name.clone())))))
        .collect();
    if known.is_empty() {
        known.extend(engine.shared.store.history_row(&id).and_then(|r| Some((r.checksum?, r.filename))));
    }
    if known.is_empty() {
        return Err("item_gone".into());
    }
    system::copy_text(&checksum_text(&known)).map_err(|_| "copy_failed")?;
    Ok(known.len())
}

fn checksum_text(files: &[(String, String)]) -> String {
    match files {
        [(hash, _)] => hash.clone(),
        _ => files.iter().map(|(hash, name)| format!("{hash}  {}", name.replace('\\', "/"))).collect::<Vec<_>>().join("\r\n"),
    }
}

// ------------------------------------------------------------------ files on this computer

/// Programs and scripts are not started from here: Explorer shows them, and the user decides there.
pub fn is_program(path: &Path) -> bool {
    const RISKY: [&str; 27] = [
        "exe", "msi", "msix", "appx", "bat", "cmd", "com", "scr", "pif", "ps1", "psm1", "vbs", "vbe", "js", "jse", "wsf", "wsh", "hta", "lnk", "url",
        "reg", "cpl", "jar", "msc", "inf", "scf", "chm",
    ];
    // Windows ignores dots and spaces at the end of a name
    let name = path.file_name().map(|n| n.to_string_lossy().trim_end_matches(['.', ' ']).to_lowercase()).unwrap_or_default();
    name.rsplit_once('.').is_some_and(|(_, e)| RISKY.contains(&e)) || name.contains(':')
}

/// Opens a file with its program or a folder in Explorer. "shown" = a program: only selected in Explorer.
#[tauri::command(async)]
pub fn open_path(path: String) -> Result<&'static str, String> {
    let p = Path::new(&path);
    if !p.exists() {
        return Err("file_gone".into());
    }
    if p.is_file() && is_program(p) {
        system::select(p);
        return Ok("shown");
    }
    system::open(p).map(|()| "opened").map_err(|_| "open_failed".into())
}

#[tauri::command(async)]
pub fn show_in_folder(path: String) -> Result<(), String> {
    let p = Path::new(&path);
    if p.exists() {
        system::select(p);
        return Ok(());
    }
    // the file was moved or deleted: its folder at least
    let parent = p.parent().filter(|d| d.is_dir()).ok_or("file_gone")?;
    system::open(parent).map_err(|_| "open_failed".into())
}

pub fn open_downloads(state: &AppState) {
    let Some(engine) = state.engine.get() else { return };
    let folder = engine.shared.settings().folder.clone();
    let _ = std::fs::create_dir_all(&folder);
    let _ = system::open(&folder);
}

#[tauri::command(async)]
pub fn open_download_folder(state: S) {
    open_downloads(&state);
}

#[tauri::command(async)]
pub fn open_data_folder(state: S) {
    let _ = system::open(&state.dir);
}

#[tauri::command(async)]
pub fn open_link(url: String) -> bool {
    crate::updater::validate_url(&url) && system::open(Path::new(&url)).is_ok()
}

// ------------------------------------------------------------------ devices

static SCANNING: AtomicBool = AtomicBool::new(false);

/// "Yeniden Tara": asks every network again, and the known devices at their last address. The number in sight.
#[tauri::command(async)]
pub fn scan(state: S) -> Result<usize, String> {
    let engine = engine(&state)?;
    if SCANNING.swap(true, Ordering::SeqCst) {
        return Err("scan_running".into());
    }
    let known: Vec<Ipv4Addr> = engine.shared.store.devices().iter().filter(|k| !tt_net::remote::is_own_address(&k.ip)).filter_map(|k| k.ip.parse().ok()).collect();
    let found = engine.discovery.scan(Duration::from_secs(4), &known, true, false, |_| false);
    SCANNING.store(false, Ordering::SeqCst);
    state.bump();
    found.map(|_| engine.discovery.devices().iter().filter(|d| d.online).count()).map_err(|_| "scan_failed".into())
}

/// "192.168.1.20" or "192.168.1.20:38520".
pub fn parse_address(text: &str, port: u16) -> Option<(Ipv4Addr, u16)> {
    let text = text.trim();
    let (ip, port) = match text.split_once(':') {
        Some((ip, p)) => (ip, p.trim().parse().ok().filter(|p| *p > 0)?),
        None => (text, port),
    };
    let ip: Ipv4Addr = ip.trim().parse().ok()?;
    (!ip.is_unspecified() && !ip.is_broadcast() && !ip.is_multicast()).then_some((ip, port))
}

#[tauri::command(async)]
pub fn add_device(state: S, address: String) -> Result<String, String> {
    let engine = engine(&state)?;
    let (ip, port) = parse_address(&address, tt_core::config::DEFAULT_PORT).ok_or("invalid_address")?;
    let found = engine.add_by_address(ip, port).ok_or("device_not_found")?;
    state.bump();
    Ok(found.name)
}

fn address(key: &str) -> Result<(String, u16), String> {
    let (ip, port) = key.rsplit_once(':').ok_or("device_gone")?;
    Ok((ip.into(), port.parse().map_err(|_| "device_gone".to_string())?))
}

#[tauri::command(async)]
pub fn forget_device(state: S, key: String) -> Result<(), String> {
    let engine = engine(&state)?;
    let (ip, port) = address(&key)?;
    match engine.discovery.find(&key).filter(Device::remote).and_then(|d| d.fingerprint) {
        Some(fingerprint) => _ = engine.remote.remove(&fingerprint),
        None => engine.discovery.forget(&key),
    }
    engine.shared.store.remove_device(&ip, port);
    state.bump();
    Ok(())
}

#[tauri::command(async)]
pub fn star_device(state: S, key: String, on: bool) -> Result<(), String> {
    let engine = engine(&state)?;
    let d = device(engine, &key)?;
    engine.shared.store.put_device(&d.ip, d.port, &d.name, &d.hostname);
    for (ip, port) in records_of(engine, &d) {
        engine.shared.store.set_favorite(&ip, port, on);
    }
    state.bump();
    Ok(())
}

/// A name of the user's own; empty = the device's own name again.
#[tauri::command(async)]
pub fn rename_device(state: S, key: String, name: String) -> Result<(), String> {
    let engine = engine(&state)?;
    let d = device(engine, &key)?;
    let name = tt_core::names::clean_display_name(&name);
    engine.shared.store.put_device(&d.ip, d.port, &d.name, &d.hostname);
    for (ip, port) in records_of(engine, &d) {
        engine.shared.store.set_custom_name(&ip, port, (!name.is_empty() && name != d.name).then_some(name.as_str()));
    }
    state.bump();
    Ok(())
}

// ------------------------------------------------------------------ devices outside this network

/// A code for the other computer; until it is used, cancelled, a day old or was typed wrong three times. `own`: that one is
/// the user's as well: what it sends is taken without asking, and it gets the key of the way over the server.
#[tauri::command(async)]
pub fn remote_show(state: S, own: bool) -> Result<String, String> {
    let engine = engine(&state)?;
    if !state.flag("advanced", "remote_enabled") {
        state.set("remote", &true.into())?;
    }
    Ok(engine.remote.pair_show(own)?)
}

/// The code the other computer shows. How it goes stands in the state (`remote.pairing`).
#[tauri::command(async)]
pub fn remote_type(state: S, code: String, own: bool) -> Result<(), String> {
    let engine = engine(&state)?;
    if !state.flag("advanced", "remote_enabled") {
        state.set("remote", &true.into())?;
    }
    Ok(engine.remote.pair_type(&code, own)?)
}

#[tauri::command(async)]
pub fn remote_cancel(state: S) -> Result<(), String> {
    engine(&state)?.remote.pair_cancel();
    Ok(())
}

#[tauri::command(async)]
pub fn remote_retry(state: S, fingerprint: String) -> Result<(), String> {
    engine(&state)?.remote.retry(&fingerprint);
    Ok(())
}

/// The key of the way over the server (empty: forget it). It is not shown again; the state says only that there is one.
#[tauri::command(async)]
pub fn remote_relay_key(state: S, key: String) -> Result<(), String> {
    Ok(engine(&state)?.remote.relay_key(&key)?)
}

/// The device is the user's own computer: the key of the way over the server goes there by itself, and comes from there.
#[tauri::command(async)]
pub fn remote_own(state: S, fingerprint: String, on: bool) -> Result<bool, String> {
    Ok(engine(&state)?.remote.set_own(&fingerprint, on))
}

#[tauri::command(async)]
pub fn remote_remove(state: S, fingerprint: String) -> Result<bool, String> {
    let engine = engine(&state)?;
    let key = engine.discovery.devices().into_iter().find(|d| d.remote() && d.fingerprint.as_deref() == Some(&fingerprint)).map(|d| (d.ip, d.port));
    let gone = engine.remote.remove(&fingerprint);
    if let Some((ip, port)) = key {
        engine.shared.store.remove_device(&ip, port);
    }
    state.bump();
    Ok(gone)
}

// ------------------------------------------------------------------ questions and trust

#[tauri::command(async)]
pub fn answer(app: AppHandle, state: S, id: String, accept: bool, always: bool) -> bool {
    let answered = state.answer(&id, accept, always);
    crate::notice_follows(&app, &state);
    answered
}

#[tauri::command(async)]
pub fn copy_text(state: S, id: String, text: Option<String>) -> Result<(), String> {
    let text = text.or_else(|| state.text_of(&id)).ok_or("item_gone")?;
    system::copy_text(&text).map_err(|_| "copy_failed".into())
}

#[tauri::command(async)]
pub fn trust_auto(state: S, fingerprint: String, on: bool) -> Result<bool, String> {
    let shared = &engine(&state)?.shared;
    let done = shared.trust.edit(|l| { let c = l.set_auto_accept(&fingerprint, on); (c, c) });
    if !on {
        shared.forget(&fingerprint);
    }
    state.bump();
    done.map_err(|_| "trust_unreadable".into())
}

/// Unencrypted transfers with this device are asked about again; what comes encrypted stays as it was.
#[tauri::command(async)]
pub fn trust_plain_end(state: S, fingerprint: String) -> Result<bool, String> {
    let shared = &engine(&state)?.shared;
    let done = shared.trust.edit(|l| { let c = l.end_plain(&fingerprint); (c, c) });
    shared.forget(&fingerprint);
    state.bump();
    done.map_err(|_| "trust_unreadable".into())
}

/// The device is asked about again the next time, whatever it was allowed before.
#[tauri::command(async)]
pub fn trust_remove(state: S, fingerprint: String) -> Result<bool, String> {
    let shared = &engine(&state)?.shared;
    let done = shared.trust.edit(|l| { let c = l.remove(&fingerprint); (c, c) });
    shared.forget(&fingerprint);
    state.bump();
    done.map_err(|_| "trust_unreadable".into())
}

// ------------------------------------------------------------------ history

#[tauri::command(async)]
pub fn history(state: S, search: String, offset: usize) -> Result<Value, String> {
    let rows = engine(&state)?.shared.store.history(&search, HISTORY_PAGE + 1, offset);
    let more = rows.len() > HISTORY_PAGE;
    let rows: Vec<Value> = rows.iter().take(HISTORY_PAGE).map(|r| json!({
        "id": r.transfer_id, "name": r.filename, "path": r.filepath, "size": r.filesize, "ip": r.device_ip, "device": r.device_name,
        "direction": r.direction, "status": r.status, "done": r.done, "started": r.start_time, "ended": r.end_time, "speed": r.speed,
        "error": r.error, "verified": r.checksum.is_some(), "kind": r.kind, "text": r.body,
    })).collect();
    Ok(json!({"rows": rows, "more": more}))
}

/// These lines, or with an empty list the whole history. The files themselves stay.
#[tauri::command(async)]
pub fn remove_history(state: S, ids: Vec<String>) -> Result<(), String> {
    let store = &engine(&state)?.shared.store;
    if ids.is_empty() { store.clear_history() } else { store.remove_history(&ids) }
    Ok(())
}

// ------------------------------------------------------------------ folder sync

#[tauri::command(async)]
pub fn sync_add(state: S, folder: String, key: String) -> Result<(), String> {
    let engine = engine(&state)?;
    let d = device(engine, &key)?;
    let fingerprint = d.fingerprint.as_deref().ok_or("sync_needs_identity")?;
    let folder = Path::new(&folder);
    if !folder.is_dir() {
        return Err("folder_missing".into());
    }
    engine.syncer.add(folder, fingerprint, &d.name).ok_or("sync_exists")?;
    state.bump();
    Ok(())
}

#[tauri::command(async)]
pub fn sync_remove(state: S, id: String) -> Result<(), String> {
    engine(&state)?.syncer.remove(&id);
    state.bump();
    Ok(())
}

#[tauri::command(async)]
pub fn sync_enable(state: S, id: String, on: bool) -> Result<(), String> {
    engine(&state)?.syncer.set_enabled(&id, on);
    state.bump();
    Ok(())
}

#[tauri::command(async)]
pub fn sync_now(state: S, id: String) -> Result<(), String> {
    engine(&state)?.syncer.run_now(&id);
    state.bump();
    Ok(())
}

// ------------------------------------------------------------------ the desktop notice (app_shell::toast)

/// What the notice window shows: the message, and the questions while the main window is not on screen.
#[tauri::command]
pub fn notice_state(app: AppHandle, state: S) -> Value {
    crate::notice_view(&app, &state)
}

#[tauri::command]
pub fn notice_size(app: AppHandle, window: WebviewWindow, height: u32) {
    if window.label() == app_shell::toast::TOAST_LABEL {
        app_shell::toast::set_height(&app, height);
    }
}

#[tauri::command]
pub fn notice_hide(app: AppHandle, state: S, window: WebviewWindow) {
    if window.label() == app_shell::toast::TOAST_LABEL {
        state.toasts.clear();
        crate::notice_follows(&app, &state);
    }
}

/// The notice's button: "update" opens the update, "folder" what arrived, "show" the window.
#[tauri::command]
pub fn notice_action(app: AppHandle, state: S, window: WebviewWindow, action: String) {
    if window.label() != app_shell::toast::TOAST_LABEL {
        return;
    }
    let path = state.toasts.current().map(|t| t.path).unwrap_or_default();
    state.toasts.clear();
    crate::notice_follows(&app, &state);
    match action.as_str() {
        "update" => crate::open_update(&app),
        "folder" if !path.is_empty() => {
            std::thread::spawn(move || {
                let _ = show_in_folder(path);
            });
        }
        "folder" => open_downloads(&state),
        _ => crate::show_window(&app),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_hash_is_copied_bare_and_many_like_a_checksum_file() {
        let f = |hash: &str, name: &str| (hash.to_string(), name.to_string());
        assert_eq!(checksum_text(&[f("ab12", "rapor.pdf")]), "ab12");
        assert_eq!(checksum_text(&[f("ab", r"Tatil\a.jpg"), f("cd", "Tatil/b.jpg")]), "ab  Tatil/a.jpg\r\ncd  Tatil/b.jpg");
    }

    #[test]
    fn a_pasted_picture_becomes_a_file_of_its_own() {
        let dir = std::env::temp_dir().join(format!("tt_paste_{}", tt_net::new_id()));
        let png = b"\x89PNG\r\n\x1a\nrest";
        let first = save_picture(&dir, "Görsel", png).unwrap();
        let second = save_picture(&dir, "Görsel", png).unwrap();
        assert!(first != second && first.file_name().unwrap().to_string_lossy().starts_with("Görsel 20"));
        assert_eq!(std::fs::read(&first).unwrap(), png);
        assert!(save_picture(&dir, "Görsel", b"GIF89a").is_none() && save_picture(&dir, "Görsel", b"").is_none());
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn an_address_with_or_without_a_port() {
        let ip = Ipv4Addr::new(192, 168, 1, 20);
        assert_eq!(parse_address(" 192.168.1.20 ", 38520), Some((ip, 38520)));
        assert_eq!(parse_address("192.168.1.20:5000", 38520), Some((ip, 5000)));
        for bad in ["", "kasa", "192.168.1", "192.168.1.20:", "192.168.1.20:0", "192.168.1.20:99999", "0.0.0.0", "255.255.255.255", "224.0.0.1"] {
            assert_eq!(parse_address(bad, 38520), None, "{bad}");
        }
    }

    #[test]
    fn programs_are_shown_not_started() {
        for name in ["setup.exe", "SETUP.EXE", "a.pdf.bat", "x.exe.", "x.exe ", "k.lnk", "a.txt:b.exe", "s.ps1"] {
            assert!(is_program(Path::new(name)), "{name}");
        }
        for name in ["rapor.pdf", "exe", "foto.exe.jpg", "Tatil", "a.docx"] {
            assert!(!is_program(Path::new(name)), "{name}");
        }
    }

    #[test]
    fn sizes_are_counted_in_three_classes() {
    }
}
