//! TransferTCP 2.0: the window, the tray, the notices and the update around the engine (tt-net). The UI (Svelte, `src/`)
//! talks to the app through the commands below and in commands.rs (contract: `src/lib/api.ts`).
//!
//! Compatible with 1.x: the same settings file, database, identity and trusted devices, the same autostart value and
//! Explorer entries, the same update probation folder, the same flags (`--minimized`, `--send <path>…`, `--wait-pid`,
//! `--updated`, `--kaldir [--sessiz]`, `--cli …`) and the same AppUserModelID.
mod appstate;
mod cli;
mod commands;
mod groups;
#[cfg(test)]
mod kit_tests;
mod shell;
mod shellmenu;
mod system;
mod tray;

use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::{Duration, Instant};

use serde_json::{Value, json};
use tauri::{AppHandle, Emitter, Manager};
use tt_core::transfer::{Direction, Status};
use tt_net::shared::Event;

pub use appstate::AppState;

/// tauri.conf.json's identifier (the single instance, the web view's data folder, the autostart value's name).
pub const IDENTIFIER: &str = "com.transfertcp.app";

// The parts all the apps share: crates/app-kit, and what needs Tauri in crates/app-shell. The names are used as if they
// were this crate's own.
pub(crate) use app_kit::log::tagged as log_tagged;
pub(crate) use app_kit::{autostart, cli_io, dialogs, lang, remote_notice, tektik, tf, updater};
use app_shell::{start, toast, update, window};
pub(crate) use app_shell::window::{
    hide as hide_window, open_settings, open_update, set_webview_visible, show as show_window, toggle as toggle_window,
    visible as window_visible,
};

app_kit::app! {
    name: "TransferTCP",
    version: env!("CARGO_PKG_VERSION"),
    identifier: IDENTIFIER,
    shortcut_id: "TransferTCP.App",
    env: "TRANSFERTCP",
    events: "tt",
    language: || app_kit::lang::setting_in(&appstate::config_file(), &["ui", "language"]),
}

/// The window's state (`AppView` in api.ts), whenever it changed.
pub const STATE_EVENT: &str = "tt://state";
/// Everything about updates (`UpdateStatus`), whenever it changed.
pub const UPDATE_EVENT: &str = "tt://update";
/// The graph took a point and the running cards moved (`Pulse` in api.ts): lighter than the whole state.
pub const PULSE_EVENT: &str = "tt://pulse";
/// Files handed over by Explorer wait for a device (the window asks with `take_outbox`).
pub const OUTBOX_EVENT: &str = "tt://outbox";
/// A message for the window's own toast (payload: `toast::Toast`).
pub const NOTIFY_EVENT: &str = "tt://notify";

// ------------------------------------------------------------------ windows

/// One setting from outside the window (the tray's theme list).
pub fn set_setting(app: &AppHandle, key: &str, value: &Value) {
    if let Some(s) = app.try_state::<Arc<AppState>>() {
        let _ = s.set(key, value);
        app_shell::tray::update(app);
    }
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
        Event::Finished(_) | Event::Job(_) | Event::Device(_) | Event::Trust | Event::Sync | Event::Web | Event::Remote => {}
        Event::Paired(name) => notify(app, "success", "remote_paired", &name, "", true),
        Event::Unreached(name) => notify(app, "error", "remote_unreached", &name, "", true),
        Event::RelayKey(name) => notify(app, "success", "relay_came", &name, "", true),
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
        app_shell::tray::tick(&app);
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
            app_shell::tray::update(&app);
            if visible {
                let _ = app.emit_to("main", STATE_EVENT, state.view(autostart::is_enabled(), &cards));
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
            app_shell::tray::update(&app);
            last_offer = offer;
        }
        let up = serde_json::to_value(update::status(&*state, visible)).ok();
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

pub fn run() {
    if let Some(code) = cli::from_env() {
        std::process::exit(code);
    }
    // Unattended install: an exe named "...Katılımsız..." installs itself for this user and starts the installed copy;
    // `--kaldir` removes the installed copy (tektik.rs). Before the update probation and the single instance.
    if let Some(code) = tektik::handle() {
        std::process::exit(code);
    }
    start::begin();
    start::wait_for_previous_instance();
    let args: Vec<String> = std::env::args().collect();
    let minimized = args.iter().any(|a| a == "--minimized");
    // At sign-in (the Run value) the desktop is busy for a moment: 1.x waited 2 s too (not after an update).
    if minimized && updater::updated_from(&args).is_none() {
        std::thread::sleep(Duration::from_secs(2));
    }
    if !cfg!(debug_assertions) && updater::startup_guard(&appstate::identifier()) {
        return;
    }
    start::set_app_id();
    let mut context = tauri::generate_context!();
    let dir = appstate::data_dir();
    // A copy with a folder of its own is another app: the single instance must not hand it to the installed one.
    context.config_mut().identifier = appstate::identifier();
    let _ = std::fs::create_dir_all(&dir);
    app_kit::log::panics_go_to(&dir);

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
            commands::remote_show,
            commands::remote_type,
            commands::remote_cancel,
            commands::remote_retry,
            commands::remote_relay_key,
            commands::remote_own,
            commands::remote_remove,
            commands::star_device,
            commands::rename_device,
            commands::answer,
            commands::copy_text,
            commands::trust_auto,
            commands::trust_remove,
            commands::trust_plain_end,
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
            window::window_minimize,
            window::window_toggle_maximize,
            window::window_hide,
            window::window_start_drag,
            window::quit_app,
            update::get_update,
            update::check_update_now,
            update::start_update,
            update::install_update_now,
            update::cancel_update,
            update::decline_update,
            app_shell::tray::tray_menu_state,
            app_shell::tray::tray_menu_action,
            app_shell::tray::tray_menu_size,
            app_shell::tray::tray_menu_hide
        ])
        .setup(move |app| {
            let update = update::Updates::restore(&dir, &dir);
            let updated = !update.updated_from.is_empty();
            let state = Arc::new(AppState::load(update));
            app_shell::manage(app.handle(), &state);
            // the windows are created only now (`"create": false`): their first commands find the state managed
            for cfg in app.config().app.windows.clone() {
                match cfg.label.as_str() {
                    // the tray's menu (hidden until a right click); without it the tray falls back to the native menu
                    app_shell::tray::MENU_LABEL => app_shell::tray::make_menu_from(app.handle(), &cfg),
                    // the desktop notice is made only when there is something to say
                    toast::TOAST_LABEL => {}
                    _ => {
                        window::make(app.handle(), &cfg)?;
                    }
                }
            }
            if let Some(w) = app.get_webview_window("main") {
                window::stays_in_tray(&w);
            }
            // the engine: the listener, the devices, the transfers (a slow start must not hold the window back)
            let (h, st) = (app.handle().clone(), state.clone());
            std::thread::Builder::new().name("TransferTCP-start".into()).spawn(move || {
                let (h2, st2) = (h.clone(), st.clone());
                st.start_engine(Arc::new(move |e| on_event(&h2, &st2, e)));
            })?;
            std::thread::spawn(shellmenu::refresh);
            std::thread::spawn(commands::tidy_pasted);
            app_shell::tray::create(app.handle())?;

            // "Açılışta Başlat" stays off until the user turns it on (1.x's default; the welcome dialog offers it).
            // A Run value that points at another exe (moved, or installed by Katılımsız) follows this one (a development
            // build never touches it).
            if !cfg!(debug_assertions) {
                autostart::repair();
            }

            // Hidden only with `--minimized` (1.x's rule); a first run or `--show-window` always shows the window.
            if state.first_run || !minimized || args.iter().any(|a| a == "--show-window" || a == shellmenu::SEND_FLAG) {
                show_window(app.handle());
                let cwd = std::env::current_dir().map(|d| d.display().to_string()).unwrap_or_default();
                hand_over(app.handle(), &args, &cwd);
            } else if let Some(w) = app.get_webview_window("main") {
                set_webview_visible(&w, false);
            }
            if updated {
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
            start::confirm_after_a_minute();
            update::spawn_loop(app.handle());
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
            start::confirm_on_exit();
        }
        _ => {}
    });
}

