//! TransferTCP 2.0: the window, the tray, the notices and the update around the engine (tt-net). The UI (Svelte, `src/`)
//! talks to the app through the commands below and in commands.rs (contract: `src/lib/api.ts`).
//!
//! Compatible with 1.x: the same settings file, database, identity and trusted devices, the same autostart value and
//! Explorer entries, the same update probation folder, the same flags (`--minimized`, `--send <path>…`, `--wait-pid`,
//! `--updated`, `--kaldir [--sessiz]`, `--cli …`) and the same AppUserModelID.
mod appstate;
mod autostart;
mod cli;
// The family's shared command line I/O (the same file as the other apps'): not every part of it is used here.
#[allow(dead_code)]
mod cli_io;
mod commands;
mod dialogs;
mod groups;
pub mod lang;
mod procs;
mod remote_notice;
mod shellmenu;
mod system;
mod tektik;
mod toast;
mod tray;
mod updater;
mod updatestate;

use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};

use serde_json::{Value, json};
use tauri::{AppHandle, Emitter, Manager, State, WebviewWindow};
use tt_core::transfer::{Direction, Status};
use tt_net::shared::Event;
use updatestate::{Moment, UpdateState, UpdateStatus};

pub use appstate::AppState;

/// tauri.conf.json's identifier (the single instance, the web view's data folder, the autostart value's name).
pub const IDENTIFIER: &str = "com.transfertcp.app";
/// The window's state (`AppView` in api.ts), whenever it changed.
pub const STATE_EVENT: &str = "tt://state";
/// Everything about updates (`UpdateStatus`), whenever it changed.
pub const UPDATE_EVENT: &str = "tt://update";
/// The tray's "Güncelle · vX": the window opens on Settings > Updates.
pub const OPEN_UPDATE_EVENT: &str = "tt://open-update";
/// The tray's "Ayarlar".
pub const OPEN_SETTINGS_EVENT: &str = "tt://open-settings";
/// The graph took a point and the running cards moved (`Pulse` in api.ts): lighter than the whole state.
pub const PULSE_EVENT: &str = "tt://pulse";
/// Files handed over by Explorer wait for a device (the window asks with `take_outbox`).
pub const OUTBOX_EVENT: &str = "tt://outbox";
/// A message for the window's own toast (payload: `toast::Toast`).
pub const NOTIFY_EVENT: &str = "tt://notify";

type S<'a> = State<'a, Arc<AppState>>;

/// When this process started (a clean exit after a while proves an updated version works).
static STARTED: OnceLock<Instant> = OnceLock::new();
/// The app is exiting to install an update: the exe on disk is already the NEW one, so this exit must not "confirm" it.
static EXITING_FOR_UPDATE: AtomicBool = AtomicBool::new(false);

// ------------------------------------------------------------------ windows

#[tauri::command]
fn window_minimize(window: WebviewWindow) {
    let _ = window.minimize();
    set_webview_visible(&window, false);
}

#[tauri::command]
fn window_toggle_maximize(window: WebviewWindow) {
    if window.is_maximized().unwrap_or(false) {
        let _ = window.unmaximize();
    } else {
        let _ = window.maximize();
    }
}

#[tauri::command]
fn window_hide(app: AppHandle, window: WebviewWindow) {
    hide_window(&window);
    if window.label() == "main" {
        tray_hint(&app);
    }
}

#[tauri::command]
fn window_start_drag(window: WebviewWindow) {
    let _ = window.start_dragging();
}

#[tauri::command]
fn quit_app(app: AppHandle) {
    quit(&app);
}

/// Tells the window's WebView2 whether anyone can see it. Marked invisible, Chromium stops drawing the page: CSS
/// animations and requestAnimationFrame pause and the WebView2 GPU process idles; events and timers still run, so the
/// page is up to date when it comes back (a hidden page that keeps drawing burns a core).
pub(crate) fn set_webview_visible(window: &WebviewWindow, visible: bool) {
    let _ = window.with_webview(move |wv| unsafe {
        let _ = wv.controller().SetIsVisible(visible);
    });
}

pub(crate) fn hide_window(window: &WebviewWindow) {
    let _ = window.hide();
    set_webview_visible(window, false);
}

pub fn window_visible(app: &AppHandle) -> bool {
    app.get_webview_window("main").map(|w| w.is_visible().unwrap_or(false) && !w.is_minimized().unwrap_or(false)).unwrap_or(false)
}

/// Shows the window (restoring a minimised one, keeping it maximised if it was) and brings it to the front.
pub fn show_window(app: &AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        set_webview_visible(&w, true);
        let _ = w.unminimize();
        let _ = w.show();
        let _ = w.set_focus();
    }
    if let Some(s) = app.try_state::<Arc<AppState>>() {
        s.kick.fetch_add(1, Ordering::Relaxed);
    }
}

pub fn toggle_window(app: &AppHandle) {
    match app.get_webview_window("main") {
        Some(w) if w.is_visible().unwrap_or(false) && !w.is_minimized().unwrap_or(false) => hide_window(&w),
        _ => show_window(app),
    }
}

/// The first close to the tray in a run says where TransferTCP went (1.x's rule: once per run).
fn tray_hint(app: &AppHandle) {
    if let Some(s) = app.try_state::<Arc<AppState>>()
        && !s.tray_hint_shown.swap(true, Ordering::Relaxed) {
            notify(app, "info", "running_in_tray", "", "", false);
        }
}

/// The tray's "Güncelle · vX": the window, on Settings > Updates. Nothing is installed by the click itself.
pub fn open_update(app: &AppHandle) {
    show_window(app);
    let _ = app.emit(OPEN_UPDATE_EVENT, ());
}

pub fn open_settings(app: &AppHandle) {
    show_window(app);
    let _ = app.emit(OPEN_SETTINGS_EVENT, ());
}

/// One setting from outside the window (the tray's theme list).
pub fn set_setting(app: &AppHandle, key: &str, value: &Value) {
    if let Some(s) = app.try_state::<Arc<AppState>>() {
        let _ = s.set(key, value);
        tray::update(app);
    }
}

pub fn autostart_on() -> bool {
    autostart::RegistryAutostart { identifier: IDENTIFIER.into() }.is_enabled()
}

/// A message for the user: in the window's own toast while the window is open, else the desktop notice (only with
/// "Bildirimler" on, unless `force`). The same message twice in a row shows once.
pub fn notify(app: &AppHandle, kind: &'static str, key: &str, arg: &str, action: &'static str, force: bool) {
    notify_path(app, kind, key, arg, action, "", force);
}

fn notify_path(app: &AppHandle, kind: &'static str, key: &str, arg: &str, action: &'static str, path: &str, force: bool) {
    let Some(state) = app.try_state::<Arc<AppState>>() else { return };
    let Some(mut t) = state.toasts.make(kind, key, arg, action, Instant::now()) else { return };
    t.path = path.into();
    if window_visible(app) {
        let _ = app.emit_to("main", NOTIFY_EVENT, &t);
    } else if force || state.flag("general", "notifications_enabled") {
        state.toasts.set(Some(t));
        notice_follows(app, &state);
    }
}

/// What the notice window shows now: the message, and every question while the main window is not on screen.
pub fn notice_view(app: &AppHandle, state: &AppState) -> Value {
    let visible = window_visible(app);
    let asks: Vec<Value> = if visible { Vec::new() } else { state.asks().iter().map(|(id, a)| appstate::ask_view(id, a)).collect() };
    let look = state.menu_state(visible);
    json!({
        "toast": if visible { None } else { state.toasts.current() },
        "asks": asks,
        "theme": look.theme, "style": look.style, "lang": look.lang, "accent": look.accent,
    })
}

/// Shows, updates or closes the notice window after a question came or went, a message was set, or the main window was
/// shown or hidden. Questions always show: somebody waits for the answer.
pub fn notice_follows(app: &AppHandle, state: &AppState) {
    let view = notice_view(app, state);
    if view["toast"].is_null() && view["asks"].as_array().is_none_or(Vec::is_empty) {
        toast::hide(app);
    } else {
        toast::show(app, &view);
    }
}

/// What the engine says (from its own threads). True = somebody got it.
fn on_event(app: &AppHandle, state: &Arc<AppState>, event: Event) -> bool {
    match event {
        Event::Question(question) => {
            state.ask(tt_net::new_id(), appstate::incoming(question));
            asked(app, state);
        }
        Event::Certificate(question) => {
            state.ask(question.id.clone(), appstate::Ask::Certificate(question));
            asked(app, state);
        }
        Event::Text { id, from, ip, text } => {
            state.ask(id, appstate::Ask::Text { from, ip, text });
            asked(app, state);
        }
        Event::PortChanged(port) => notify(app, "warn", "port_changed", &port.to_string(), "", true),
        Event::Finished(_) | Event::Job(_) | Event::Device(_) | Event::Trust | Event::Sync | Event::Web => {}
    }
    state.bump();
    true
}

/// A question came: a sound, the window's own dialog or the notice, and a flash of the taskbar button.
fn asked(app: &AppHandle, state: &AppState) {
    if state.flag("general", "play_sounds") {
        system::chime();
    }
    notice_follows(app, state);
    if let Some(w) = app.get_webview_window("main").filter(|w| w.is_visible().unwrap_or(false) && !w.is_focused().unwrap_or(true)) {
        let _ = w.request_user_attention(Some(tauri::UserAttentionType::Informational));
    }
}

/// Explorer handed files over (`--send`): the window opens and asks for the device.
fn hand_over(app: &AppHandle, args: &[String], cwd: &str) -> bool {
    let Some(paths) = shellmenu::send_paths(args, cwd) else { return false };
    commands::put_outbox(paths);
    show_window(app);
    let _ = app.emit_to("main", OUTBOX_EVENT, ());
    true
}

pub fn quit(app: &AppHandle) {
    let Some(s) = app.try_state::<Arc<AppState>>() else {
        app.exit(0);
        return;
    };
    if s.quitting.swap(true, Ordering::Relaxed) {
        return;
    }
    let (state, h) = (s.inner().clone(), app.clone());
    std::thread::spawn(move || {
        // if something does not end (a stuck web view, a disk that hangs), the process still does
        std::thread::spawn(|| {
            std::thread::sleep(Duration::from_secs(8));
            std::process::exit(0);
        });
        state.refuse_all();
        if let Some(e) = state.engine.get() {
            e.stop();
        }
        h.exit(0);
    });
}

// ------------------------------------------------------------------ the tray's menu window (tray.rs)

#[tauri::command(async)]
fn tray_menu_state(app: AppHandle) -> Option<tray::MenuState> {
    tray::menu_state_now(&app)
}

#[tauri::command]
fn tray_menu_action(app: AppHandle, window: WebviewWindow, id: String) {
    if window.label() == tray::MENU_LABEL {
        tray::menu_action(&app, &id);
    }
}

#[tauri::command]
fn tray_menu_size(app: AppHandle, window: WebviewWindow, width: u32, height: u32) {
    if window.label() == tray::MENU_LABEL {
        tray::set_menu_size(&app, width, height);
    }
}

#[tauri::command]
fn tray_menu_hide(app: AppHandle, window: WebviewWindow) {
    if window.label() == tray::MENU_LABEL {
        tray::hide_menu(&app);
    }
}

// ------------------------------------------------------------------ logging

/// Writes panics to `transfertcp.log` in the app folder (the default hook still prints them). Never a text that was sent.
fn install_panic_log(dir: std::path::PathBuf) {
    let default = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        use std::io::Write;
        let thread = std::thread::current().name().unwrap_or("?").to_string();
        let line = format!("{} [panic] in {thread}: {info}\n", updater::now_secs());
        if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(dir.join("transfertcp.log")) {
            let _ = f.write_all(line.as_bytes());
        }
        default(info);
    }));
}

/// Largest log before it starts again (the old one is kept as `transfertcp.log.old`).
const LOG_MAX: u64 = 512 * 1024;
static LOG_LOCK: Mutex<()> = Mutex::new(());

/// One line in `transfertcp.log` (rare events: updates, a listener that failed, saves that failed). Never a text that was sent.
pub(crate) fn log_tagged(dir: &Path, tag: &str, text: &str) {
    use std::io::Write;
    let _one = LOG_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let file = dir.join("transfertcp.log");
    if std::fs::metadata(&file).is_ok_and(|m| m.len() > LOG_MAX) {
        let _ = std::fs::rename(&file, dir.join("transfertcp.log.old"));
    }
    if let Ok(mut f) = std::fs::OpenOptions::new().create(true).append(true).open(&file) {
        let _ = writeln!(f, "{} [{tag}] {text}", updater::now_secs());
    }
}

fn log_line(dir: &Path, text: &str) {
    log_tagged(dir, "updater", text);
}

// ------------------------------------------------------------------ background loops

/// Ten times a second: sends the state to the window whenever it changed (at most four times a second while files run),
/// lets questions that ended go, says what was received, and keeps the tray current.
fn emitter(app: AppHandle, state: Arc<AppState>) {
    let mut last = (u64::MAX, u64::MAX);
    let mut last_update: Option<Value> = None;
    let mut last_offer: Option<String> = None;
    let mut last_visible = false;
    let mut sent_at = Instant::now() - Duration::from_secs(1);
    let mut cards = state.cards();
    while !state.quitting.load(Ordering::Relaxed) {
        std::thread::sleep(Duration::from_millis(100));
        tray::menu_tick(&app, &state);
        if state.prune_asks() {
            notice_follows(&app, &state);
        }
        let v = (state.rev.load(Ordering::Relaxed), state.kick.load(Ordering::Relaxed));
        let visible = window_visible(&app);
        if visible != last_visible {
            if visible {
                state.toasts.clear();
            }
            notice_follows(&app, &state);
        }
        let changed = v != last || visible != last_visible;
        if changed && (v.1 != last.1 || visible != last_visible || sent_at.elapsed() >= Duration::from_millis(250)) {
            let now = state.cards();
            for (old, new) in ended(&cards, &now) {
                finished(&app, &state, old, new);
            }
            cards = now;
            tray::update(&app);
            if visible {
                let _ = app.emit_to("main", STATE_EVENT, state.view(autostart_on(), &cards));
            }
            if v.1 != last.1 || visible != last_visible {
                last_update = None; // a window show sends the update status again too
            }
            last = v;
            last_visible = visible;
            sent_at = Instant::now();
        }
        if state.sample(&cards) && visible {
            state.kick_graph(&app);
        }
        let offer = state.update.offer().map(|o| o.version);
        if offer != last_offer {
            tray::update(&app);
            last_offer = offer;
        }
        let up = serde_json::to_value(update_status(&state, visible)).ok();
        if up != last_update {
            if let Some(u) = &up {
                let _ = app.emit(UPDATE_EVENT, u);
            }
            last_update = up;
        }
    }
}

/// Cards that were on their way at the last look and are over now.
fn ended<'a>(before: &'a [groups::Group], now: &'a [groups::Group]) -> Vec<(&'a groups::Group, &'a groups::Group)> {
    let find = |id: &str| before.iter().find(|g| g.id == id && g.status.is_active());
    now.iter().filter(|g| !g.status.is_active()).filter_map(|g| Some((find(&g.id)?, g))).collect()
}

/// A card is over: a sound and a message (a folder sync works quietly), and the received file opened if the user wants.
fn finished(app: &AppHandle, state: &AppState, _before: &groups::Group, card: &groups::Group) {
    let received = card.direction == Direction::Receive;
    if card.sync && card.status == Status::Completed || card.status == Status::Cancelled {
        return;
    }
    let what = if card.files > 1 && !card.folder { format!("{}|{}", card.title, card.files - 1) } else { card.title.clone() };
    let arg = format!("{what}\u{1}{}", card.device);
    let done = card.status == Status::Completed;
    if state.flag("general", "play_sounds") {
        system::chime();
    }
    let key = match (received, done) {
        (true, true) => "received",
        (true, false) => "receive_failed",
        (false, true) => "sent",
        (false, false) => "send_failed",
    };
    notify_path(app, if done { "success" } else { "error" }, key, &arg, if received && done { "folder" } else { "show" }, &card.path, false);
    if received && done && card.files == 1 && !card.folder && state.flag("transfer", "auto_open_file") {
        let path = std::path::PathBuf::from(&card.path);
        if path.is_file() && !commands::is_program(&path) {
            let _ = system::open(&path);
        }
    }
}

/// Every second: a settings file changed outside the app (the command line, an editor) is taken.
fn watcher(state: Arc<AppState>) {
    while !state.quitting.load(Ordering::Relaxed) {
        std::thread::sleep(Duration::from_secs(1));
        state.reload_external();
    }
}

// ------------------------------------------------------------------ self-update
//
// Like the family's other apps (updater.rs, updatestate.rs): the periodic check only OFFERS an update (the indicator
// in the title bar, the tray entry, Settings > Updates); the download starts when the user presses "Güncelle" or,
// with "Install Updates Automatically" on, by itself in the background; the install replaces the exe and restarts
// the app with the same arguments. TransferTCP's own rule: never while files are on their way or a question is open.

fn moment(state: &AppState, window: bool) -> Moment {
    // (an update would close the page a phone has open)
    let phone = state.engine.get().is_some_and(|e| e.web.is_on());
    Moment { session: state.busy() || phone, window }
}

fn update_status(state: &AppState, window: bool) -> UpdateStatus {
    state.update.status(moment(state, window), env!("CARGO_PKG_VERSION"), &state.updated_from, cfg!(debug_assertions))
}

/// Does an offer download and install by itself? Only with both "Check for Updates Automatically" and "Install
/// Updates Automatically" on, or when the server calls the update mandatory. Never without a checksum to verify
/// against, and not the version the user said "Later" to (unless it is mandatory).
fn automatic_install(auto_check: bool, auto_install: bool, mandatory: bool, has_checksum: bool, declined: bool) -> bool {
    ((auto_check && auto_install && !declined) || mandatory) && has_checksum
}

/// The first automatic check after start-up (the network may still be coming up at login).
const UPDATE_FIRST_CHECK: Duration = Duration::from_secs(45);
/// How often the background check asks the server.
const UPDATE_CHECK_EVERY: u64 = 4 * 3600;
/// After a check that failed, the next try comes this much later.
const UPDATE_CHECK_RETRY: u64 = 3600;

fn periodic_check_due(auto_check: bool, last: u64, now: u64) -> bool {
    auto_check && now.saturating_sub(last) >= UPDATE_CHECK_EVERY
}

fn check_stamp(ok: bool, now: u64) -> u64 {
    if ok { now } else { now.saturating_sub(UPDATE_CHECK_EVERY - UPDATE_CHECK_RETRY) }
}

fn apply_offer(app: &AppHandle, state: &AppState, offer: Option<updater::Offer>) -> Option<String> {
    let version = offer.as_ref().map(|o| o.version.clone());
    let (auto_check, auto_install) = (state.flag("advanced", "auto_update_check"), state.flag("advanced", "auto_update_install"));
    // A development build never replaces itself.
    let automatic = !cfg!(debug_assertions)
        && offer.as_ref().is_some_and(|o| {
            automatic_install(auto_check, auto_install, o.mandatory, o.sha256.is_some(), state.update.is_declined(&o.version, o.mandatory))
        });
    state.update.set_offer(offer);
    state.bump(); // the notice of the reply goes to the window too
    if automatic && state.update.start(false) == updatestate::Start::Spawn {
        spawn_update_job(app.clone());
    }
    version
}

/// One check at a time: a manual check during the periodic one would otherwise ask twice at once.
static UPDATE_CHECK: Mutex<()> = Mutex::new(());

fn run_update_check(app: &AppHandle) -> Result<Option<String>, String> {
    let _one_at_a_time = UPDATE_CHECK.lock().unwrap_or_else(|e| e.into_inner());
    let state = app.state::<Arc<AppState>>().inner().clone();
    let offer = updater::check(env!("CARGO_PKG_VERSION"))?;
    Ok(apply_offer(app, &state, offer))
}

fn fetch_update(state: &AppState, offer: &updater::Offer) -> Result<updater::Downloaded, updater::UpdErr> {
    if let Ok(exe) = std::env::current_exe() {
        updater::check_writable(&exe)?;
    }
    let cancel = state.update.cancel_flag();
    let mut throttle = updater::Throttle::new(Duration::from_millis(200));
    updater::download(offer, &cancel, |done, total| {
        if (total > 0 && done >= total) || throttle.due(Instant::now()) {
            state.update.set_progress(done, total);
        }
    })
}

fn spawn_update_job(app: AppHandle) {
    let _ = std::thread::Builder::new().name("TransferTCP-update-job".into()).spawn(move || run_update_job(&app));
}

/// The worker behind "Güncelle" and the automatic mode: download if there is no file for the offered version yet,
/// then install at the right moment. Only one runs at a time; the state machine says what to do next.
fn run_update_job(app: &AppHandle) {
    use updatestate::{Outcome, Step};
    let state = app.state::<Arc<AppState>>().inner().clone();
    loop {
        if state.quitting.load(Ordering::Relaxed) {
            return;
        }
        match state.update.next_step(moment(&state, window_visible(app))) {
            Step::Stop => {
                state.update.end_job();
                return;
            }
            Step::Wait => std::thread::sleep(Duration::from_millis(500)),
            Step::Download => {
                let Some(offer) = state.update.begin_download() else { continue };
                let result = fetch_update(&state, &offer);
                if let Err(e) = &result
                    && *e != updater::UpdErr::Cancelled {
                        log_line(&state.dir, &format!("download of {} failed: {e}", offer.version));
                    }
                if matches!(state.update.finish_download(result), Outcome::Cancelled | Outcome::Failed) {
                    return;
                }
            }
            Step::Install => {
                let Some(pkg) = state.update.begin_install() else { continue };
                match install_and_exit(app, &state, &pkg) {
                    Ok(()) => return,
                    Err(e) => {
                        log_line(&state.dir, &format!("install of {} failed: {e}", pkg.version));
                        state.update.install_failed(e.ui());
                        return;
                    }
                }
            }
        }
    }
}

fn install_and_exit(app: &AppHandle, state: &AppState, pkg: &updater::Downloaded) -> Result<(), updater::UpdErr> {
    log_line(&state.dir, &format!("installing {} over {}", pkg.version, env!("CARGO_PKG_VERSION")));
    EXITING_FOR_UPDATE.store(true, Ordering::SeqCst);
    // A hidden window comes back hidden (`--minimized`), an open one open.
    if let Err(e) = updater::install_and_relaunch(pkg, env!("CARGO_PKG_VERSION"), !window_visible(app)) {
        EXITING_FOR_UPDATE.store(false, Ordering::SeqCst);
        return Err(e);
    }
    quit(app);
    Ok(())
}

#[tauri::command]
fn get_update(app: AppHandle, state: S) -> UpdateStatus {
    update_status(&state, window_visible(&app))
}

/// "Güncellemeleri Denetle". Returns "up_to_date", "offer:<version>" or "dev" (a development build never updates).
#[tauri::command(async)]
fn check_update_now(app: AppHandle) -> Result<String, String> {
    if cfg!(debug_assertions) {
        return Ok("dev".into());
    }
    Ok(match run_update_check(&app)? {
        Some(v) => format!("offer:{v}"),
        None => "up_to_date".into(),
    })
}

/// "Güncelle": download (or join the download that is already running), then install and restart, as soon as nothing is
/// on its way.
#[tauri::command]
fn start_update(app: AppHandle, state: S) -> Result<(), String> {
    match state.update.start(true) {
        updatestate::Start::NoOffer => return Err("no_offer".into()),
        updatestate::Start::Spawn => spawn_update_job(app.clone()),
        updatestate::Start::Joined | updatestate::Start::Installing | updatestate::Start::Declined => {}
    }
    updater::write_declined(&state.declined_file, None);
    Ok(())
}

#[tauri::command]
fn install_update_now(state: S) -> bool {
    let forced = state.update.force_install();
    if forced {
        updater::write_declined(&state.declined_file, None);
    }
    forced
}

#[tauri::command]
fn cancel_update(state: S) -> bool {
    state.update.cancel()
}

#[tauri::command]
fn decline_update(state: S) -> bool {
    let declined = state.update.decline();
    if let Some(version) = &declined {
        updater::write_declined(&state.declined_file, Some(version));
    }
    declined.is_some()
}

fn spawn_update_loop(app: AppHandle, state: Arc<AppState>) {
    if cfg!(debug_assertions) {
        return;
    }
    let stamp = state.dir.join("update_check.txt");
    let _ = std::thread::Builder::new().name("TransferTCP-update-check".into()).spawn(move || {
        std::thread::sleep(UPDATE_FIRST_CHECK);
        let mut first = true;
        while !state.quitting.load(Ordering::Relaxed) {
            let last = std::fs::read_to_string(&stamp).ok().and_then(|t| t.trim().parse::<u64>().ok()).unwrap_or(0);
            let now = updater::now_secs();
            let auto = state.flag("advanced", "auto_update_check");
            if (first && auto) || periodic_check_due(auto, last, now) {
                let record = match run_update_check(&app) {
                    Ok(_) => check_stamp(true, now),
                    Err(e) => {
                        log_line(&state.dir, &format!("check failed: {e}"));
                        check_stamp(false, now)
                    }
                };
                let _ = std::fs::write(&stamp, record.to_string());
            }
            first = false;
            std::thread::sleep(Duration::from_secs(3600));
        }
    });
}

/// After an update the new exe is started with `--wait-pid <old pid>`: let the old process finish exiting first,
/// otherwise the single-instance guard would send our launch to it and quit.
fn wait_for_previous_instance() {
    let args: Vec<String> = std::env::args().collect();
    let Some(pid) = updater::arg_value(&args, "--wait-pid").and_then(|p| p.parse::<u32>().ok()) else {
        return;
    };
    // SAFETY: a handle we open and close here.
    unsafe {
        use windows::Win32::Foundation::CloseHandle;
        use windows::Win32::System::Threading::{OpenProcess, PROCESS_SYNCHRONIZE, WaitForSingleObject};
        if let Ok(h) = OpenProcess(PROCESS_SYNCHRONIZE, false, pid) {
            WaitForSingleObject(h, 15_000);
            let _ = CloseHandle(h);
        }
    }
}

/// The taskbar id of the app's windows (1.x's: a pinned icon and the installed shortcuts keep merging with them).
fn set_app_id() {
    use windows::Win32::UI::Shell::SetCurrentProcessExplicitAppUserModelID;
    use windows::core::w;
    // SAFETY: a constant string.
    let _ = unsafe { SetCurrentProcessExplicitAppUserModelID(w!("TransferTCP.App")) };
}

pub fn run() {
    if let Some(code) = cli::from_env() {
        std::process::exit(code);
    }
    // Unattended install: an exe named "...Katılımsız..." installs itself for this user and starts the installed copy;
    // `--kaldir` removes the installed copy (tektik.rs). Before the update probation and the single instance.
    if let Some(code) = tektik::handle() {
        std::process::exit(code);
    }
    STARTED.get_or_init(Instant::now);
    wait_for_previous_instance();
    let args: Vec<String> = std::env::args().collect();
    let minimized = args.iter().any(|a| a == "--minimized");
    // At sign-in (the Run value) the desktop is busy for a moment: 1.x waited 2 s too (not after an update).
    if minimized && updater::updated_from(&args).is_none() {
        std::thread::sleep(Duration::from_secs(2));
    }
    if !cfg!(debug_assertions) && updater::startup_guard() {
        return;
    }
    set_app_id();
    let mut context = tauri::generate_context!();
    let dir = appstate::data_dir();
    // A copy with a folder of its own is another app: the single instance must not hand it to the installed one.
    context.config_mut().identifier = appstate::identifier();
    let _ = std::fs::create_dir_all(&dir);
    install_panic_log(dir.clone());

    let app = tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, args, cwd| {
            // a second start from the Run value stays quiet; any other start shows the window
            if !hand_over(app, &args, &cwd) && !args.iter().any(|a| a == "--minimized") {
                show_window(app);
            }
        }))
        .invoke_handler(tauri::generate_handler![
            commands::get_state,
            commands::set_setting,
            commands::set_autostart,
            commands::reset_settings,
            commands::take_outbox,
            commands::describe_paths,
            commands::send_files,
            commands::send_text,
            commands::pick_paths,
            commands::pick_folder,
            commands::cancel_transfer,
            commands::pause_transfer,
            commands::retry_transfer,
            commands::clear_transfers,
            commands::transfer_files,
            commands::copy_checksums,
            commands::open_path,
            commands::show_in_folder,
            commands::open_download_folder,
            commands::open_data_folder,
            commands::open_link,
            commands::scan,
            commands::add_device,
            commands::forget_device,
            commands::star_device,
            commands::rename_device,
            commands::answer,
            commands::copy_text,
            commands::trust_auto,
            commands::trust_remove,
            commands::history,
            commands::remove_history,
            commands::sync_add,
            commands::sync_remove,
            commands::sync_enable,
            commands::sync_now,
            commands::notice_state,
            commands::notice_size,
            commands::notice_hide,
            commands::notice_action,
            commands::set_shell_menu,
            commands::web_start,
            commands::web_stop,
            commands::web_add,
            commands::web_remove,
            commands::web_text,
            commands::pasted_files,
            commands::paste_image,
            window_minimize,
            window_toggle_maximize,
            window_hide,
            window_start_drag,
            quit_app,
            get_update,
            check_update_now,
            start_update,
            install_update_now,
            cancel_update,
            decline_update,
            tray_menu_state,
            tray_menu_action,
            tray_menu_size,
            tray_menu_hide
        ])
        .setup(move |app| {
            let declined_file = dir.join(updater::DECLINED_FILE);
            let update = UpdateState::new();
            update.set_declined(updater::read_declined(&declined_file, env!("CARGO_PKG_VERSION")));
            let updated_from = updater::updated_from(&std::env::args().collect::<Vec<_>>())
                .filter(|v| v != env!("CARGO_PKG_VERSION"))
                .unwrap_or_default();
            if !updated_from.is_empty() {
                log_line(&dir, &format!("updated from {updated_from} to {}", env!("CARGO_PKG_VERSION")));
            }
            let state = Arc::new(AppState::load(update, declined_file, updated_from.clone()));
            app.manage(state.clone());
            // the windows are created only now (`"create": false`): their first commands find the state managed
            for cfg in app.config().app.windows.clone() {
                match cfg.label.as_str() {
                    // the tray's menu (hidden until a right click); without it the tray falls back to the native menu
                    tray::MENU_LABEL => match tauri::WebviewWindowBuilder::from_config(app.handle(), &cfg).and_then(|b| b.build()) {
                        Ok(w) => tray::setup_menu_window(&w),
                        Err(e) => log_tagged(&dir, "tray", &format!("menu window failed, using the native menu: {e}")),
                    },
                    // the desktop notice is made only when there is something to say (toast.rs)
                    toast::TOAST_LABEL => {}
                    _ => {
                        tauri::WebviewWindowBuilder::from_config(app.handle(), &cfg)?.build()?;
                    }
                }
            }
            if let Some(w) = app.get_webview_window("main") {
                // the X (and Alt+F4) hides to the tray; "Çıkış" ends the app
                let w2 = w.clone();
                w.on_window_event(move |e| match e {
                    tauri::WindowEvent::CloseRequested { api, .. } => {
                        api.prevent_close();
                        hide_window(&w2);
                        tray_hint(w2.app_handle());
                    }
                    tauri::WindowEvent::Resized(_) => {
                        set_webview_visible(&w2, w2.is_visible().unwrap_or(false) && !w2.is_minimized().unwrap_or(false));
                    }
                    _ => {}
                });
            }
            // the engine: the listener, the devices, the transfers (a slow start must not hold the window back)
            let (h, st) = (app.handle().clone(), state.clone());
            std::thread::Builder::new().name("TransferTCP-start".into()).spawn(move || {
                let (h2, st2) = (h.clone(), st.clone());
                st.start_engine(Arc::new(move |e| on_event(&h2, &st2, e)));
            })?;
            std::thread::spawn(shellmenu::refresh);
            std::thread::spawn(commands::tidy_pasted);
            tray::create(app.handle())?;

            // "Açılışta Başlat" stays off until the user turns it on (1.x's default; the welcome dialog offers it).
            let auto = autostart::RegistryAutostart { identifier: IDENTIFIER.into() };
            // A Run value that points at another exe (moved, or installed by Katılımsız) follows this one (a development
            // build never touches it).
            if !cfg!(debug_assertions) {
                auto.repair();
            }

            // Hidden only with `--minimized` (1.x's rule); a first run or `--show-window` always shows the window.
            if state.first_run || !minimized || args.iter().any(|a| a == "--show-window" || a == shellmenu::SEND_FLAG) {
                show_window(app.handle());
                let cwd = std::env::current_dir().map(|d| d.display().to_string()).unwrap_or_default();
                hand_over(app.handle(), &args, &cwd);
            } else if let Some(w) = app.get_webview_window("main") {
                set_webview_visible(&w, false);
            }
            if !updated_from.is_empty() {
                let h = app.handle().clone();
                std::thread::spawn(move || {
                    std::thread::sleep(Duration::from_millis(2500));
                    notify(&h, "success", "updated_to", env!("CARGO_PKG_VERSION"), "", false);
                });
            }
            let (h, st) = (app.handle().clone(), state.clone());
            std::thread::Builder::new().name("TransferTCP-emitter".into()).spawn(move || emitter(h, st))?;
            let st = state.clone();
            std::thread::Builder::new().name("TransferTCP-settings".into()).spawn(move || watcher(st))?;

            std::thread::spawn(updater::remove_stale_download);
            if !cfg!(debug_assertions) {
                // What the last update left behind is kept until this one has run for a minute.
                std::thread::spawn(|| {
                    std::thread::sleep(Duration::from_secs(60));
                    for _ in 0..30 {
                        if updater::confirm_healthy() {
                            break;
                        }
                        std::thread::sleep(Duration::from_secs(60));
                    }
                });
            }
            spawn_update_loop(app.handle().clone(), state);
            Ok(())
        })
        .build(context)
        .expect("TransferTCP could not start");
    app.run(|h, e| match e {
        tauri::RunEvent::ExitRequested { api, code, .. } => {
            // closing the last window must not end the app (it lives in the tray); `exit(0)` from quit() does
            if code.is_none() {
                api.prevent_exit();
            } else if let Some(s) = h.try_state::<Arc<AppState>>() {
                s.quitting.store(true, Ordering::Relaxed);
            }
        }
        tauri::RunEvent::Exit => {
            let up = STARTED.get().map(|t| t.elapsed()).unwrap_or_default();
            if !cfg!(debug_assertions) && updater::healthy_on_exit(up, EXITING_FOR_UPDATE.load(Ordering::SeqCst)) {
                updater::confirm_healthy();
            }
        }
        _ => {}
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_automatic_install_needs_both_settings_and_a_checksum() {
        assert!(automatic_install(true, true, false, true, false));
        assert!(!automatic_install(true, false, false, true, false));
        assert!(!automatic_install(false, true, false, true, false));
        assert!(!automatic_install(true, true, false, false, false), "nothing to verify against");
        assert!(!automatic_install(true, true, false, true, true), "the user said Later");
        assert!(automatic_install(false, false, true, true, true), "mandatory");
        assert!(!automatic_install(false, false, true, false, false));
    }

    #[test]
    fn the_periodic_check_and_its_retry() {
        assert!(periodic_check_due(true, 0, UPDATE_CHECK_EVERY));
        assert!(!periodic_check_due(false, 0, UPDATE_CHECK_EVERY * 9));
        assert!(!periodic_check_due(true, 100, 100 + UPDATE_CHECK_EVERY - 1));
        let now = 1_000_000;
        assert_eq!(check_stamp(true, now), now);
        assert!(periodic_check_due(true, check_stamp(false, now), now + UPDATE_CHECK_RETRY));
        assert!(!periodic_check_due(true, check_stamp(false, now), now + UPDATE_CHECK_RETRY - 1));
    }
}
