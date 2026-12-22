//! The tray icon. A single click opens the window; a right click opens the menu: (when an update is on offer, first and
//! with its own separator) "Güncelle · vX", then Göster/Gizle, Ayarlar, İndirme Klasörü, Tema, and Çıkış. Labels follow
//! the language setting ("auto" = the Windows display language). The tooltip says how many transfers are running.
//!
//! The menu is a small web view window of its own (`traymenu`, `src/routes/menu/+page.svelte`): Windows' own menu can
//! not follow the app's theme and look, so it is drawn like the window itself. The window is created hidden at
//! start-up and kept: a right click only places and shows it. While it is hidden its WebView2 is marked invisible
//! (`set_webview_visible`: a hidden page that keeps drawing burns a core), and after a minute hidden it is also asked
//! to give its memory back; the pointer on the tray icon wakes it up again. If that window could not be created, the
//! native menu is used instead (same entries, same actions).
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use crate::tf;
use serde::Serialize;
use tauri::image::Image;
use tauri::menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem, Submenu};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use windows::Win32::UI::WindowsAndMessaging::SM_CXSMICON;
use tauri::{AppHandle, Emitter, Manager, PhysicalPosition, PhysicalSize, WebviewWindow, Wry};

use crate::{AppState, set_webview_visible, window_visible};

/// The menu window (tauri.conf.json).
pub const MENU_LABEL: &str = "traymenu";
/// The menu's state, whenever it changed (also while the menu is hidden, so its size is known before it is shown).
pub const MENU_STATE_EVENT: &str = "tt://menu-state";
/// The menu is being shown (payload: its state): the page starts fresh (theme list closed, nothing selected).
pub const MENU_SHOWN_EVENT: &str = "tt://menu-shown";
/// Menu window size before the page has measured its card (logical pixels, the shadow frame included).
const MENU_DEFAULT_W: u32 = 252;
const MENU_DEFAULT_H: u32 = 300;
/// Transparent frame around the card (room for its shadow), logical pixels. Same number as PAD in menu/+page.svelte.
pub const MENU_PAD: f64 = 12.0;
/// How far the card keeps away from the edge of the work area (logical pixels).
const MENU_GAP: f64 = 8.0;
/// Hidden this long, the menu's web view is asked to give its memory back (reopening it stays instant).
const TRIM_AFTER: Duration = Duration::from_secs(60);
/// The pointer on the tray icon keeps the menu's web view awake this long (a right click may follow).
const WARM_FOR: Duration = Duration::from_secs(20);

/// The tray icon, one per Windows small-icon size (100 %-300 % scaling). Windows gets the size it draws, so it never
/// shrinks a big image into a blur.
const ICONS: [(i32, &[u8]); 6] = [
    (16, include_bytes!("../icons/tray_16.png")),
    (20, include_bytes!("../icons/tray_20.png")),
    (24, include_bytes!("../icons/tray_24.png")),
    (32, include_bytes!("../icons/tray_32.png")),
    (40, include_bytes!("../icons/tray_40.png")),
    (48, include_bytes!("../icons/tray_48.png")),
];

/// "Güncelle · v2.0.1" / "Update · v2.0.1".
pub fn update_label(version: &str) -> String {
    tf!("Güncelle · v{}", "Update · v{}", version)
}

// ------------------------------------------------------------------ what the menu shows

/// What the menu needs to know (the page draws it, `src/lib/traymenu.ts`; the native fallback is built from it too).
/// Sent as JSON (camelCase); api.ts `TrayMenuState` has the same fields.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct MenuState {
    /// The window is open: the first entry hides it ("Gizle"), otherwise it shows it ("Göster").
    pub window_visible: bool,
    /// Files on their way or waiting (the tooltip and a line in the menu say so).
    pub active: usize,
    /// The version of the update on offer.
    pub offer: Option<String>,
    /// The settings the page dresses itself in: "system" / "dark" / "light", "neumorphic" / "glass", "auto" / "tr" /
    /// "en", and the accent colour's name.
    pub theme: String,
    pub style: String,
    pub lang: String,
    pub accent: String,
}

/// The menu's state from the settings and what the app is doing.
pub fn menu_state(config: &tt_core::config::Config, active: usize, window_visible: bool, offer: Option<String>) -> MenuState {
    let ui = |key: &str, setting: &str| {
        let value = serde_json::Value::from(config.text("ui", key));
        crate::appstate::checked(setting, &value).unwrap_or_else(|_| tt_core::config::Config::default_of("ui", key)).as_str().unwrap_or_default().to_string()
    };
    MenuState {
        window_visible,
        active,
        offer: offer.filter(|v| !v.is_empty()),
        theme: ui("theme", "theme"),
        style: ui("design", "design"),
        lang: ui("language", "language"),
        accent: ui("accent", "accent"),
    }
}

/// One line of the menu. The page builds the same list (traymenu.ts, tested in tests/traymenu.test.mjs).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Row {
    Sep,
    Item { id: &'static str },
    /// "Tema" with its three choices (`THEMES`).
    Theme,
}

/// The theme choices, in the family's order (System, Dark, Light), with their entry ids.
pub const THEMES: [(&str, &str); 3] = [("theme:system", "system"), ("theme:dark", "dark"), ("theme:light", "light")];

/// The theme behind a "theme:<mode>" entry (anything else is not a theme choice).
pub fn theme_from_menu_id(id: &str) -> Option<&'static str> {
    THEMES.iter().find(|(i, _)| *i == id).map(|(_, m)| *m)
}

/// The entries, in order: [Güncelle · vX, --], Göster/Gizle, Ayarlar, --, İndirme Klasörü, --, Tema, --, Çıkış.
pub fn rows(ms: &MenuState) -> Vec<Row> {
    let mut rows = Vec::new();
    if ms.offer.is_some() {
        rows.push(Row::Item { id: "update" });
        rows.push(Row::Sep);
    }
    rows.push(Row::Item { id: if ms.window_visible { "hide" } else { "show" } });
    rows.push(Row::Item { id: "settings" });
    rows.push(Row::Sep);
    rows.push(Row::Item { id: "folder" });
    rows.push(Row::Sep);
    rows.push(Row::Theme);
    rows.push(Row::Sep);
    rows.push(Row::Item { id: "quit" });
    rows
}

/// The text of an entry (the native fallback; the page has the same texts in i18n.ts).
fn label(id: &str, ms: &MenuState) -> String {
    let t = crate::lang::t;
    match id {
        "update" => update_label(ms.offer.as_deref().unwrap_or("")),
        "show" => t("Göster", "Show").into(),
        "hide" => t("Gizle", "Hide").into(),
        "settings" => t("Ayarlar", "Settings").into(),
        "folder" => t("İndirme Klasörünü Aç", "Open Download Folder").into(),
        "quit" => t("Çıkış", "Exit").into(),
        other => other.into(),
    }
}

// ------------------------------------------------------------------ the menu window's bookkeeping

/// Kept in `AppState`.
pub struct MenuShared {
    /// The web view menu exists (false: the native menu is attached to the icon instead).
    custom: AtomicBool,
    /// Shown now (set by `show_menu` / `hide_menu`: no window query needed in the 100 ms loop).
    shown: AtomicBool,
    /// The card's size as the page measured it (logical px, the shadow frame included).
    width: AtomicU32,
    height: AtomicU32,
    /// Where the right click was (physical px): a size change while open places the menu again.
    cursor: Mutex<Option<(f64, f64)>>,
    /// The state the page has: a change goes out at once (see `update`).
    pushed: Mutex<Option<MenuState>>,
    hidden_since: Mutex<Option<Instant>>,
    warm_until: Mutex<Option<Instant>>,
    /// The web view gave its memory back (see `menu_tick`).
    trimmed: AtomicBool,
    /// What the tooltip says now.
    tooltip: Mutex<String>,
}

impl MenuShared {
    pub fn new() -> Self {
        Self {
            custom: AtomicBool::new(false),
            shown: AtomicBool::new(false),
            width: AtomicU32::new(MENU_DEFAULT_W),
            height: AtomicU32::new(MENU_DEFAULT_H),
            cursor: Mutex::new(None),
            pushed: Mutex::new(None),
            hidden_since: Mutex::new(None),
            warm_until: Mutex::new(None),
            trimmed: AtomicBool::new(false),
            tooltip: Mutex::default(),
        }
    }
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

/// The menu's state now.
fn current(app: &AppHandle, state: &AppState) -> MenuState {
    state.menu_state(window_visible(app))
}

/// Called once, right after the menu window was built (hidden): it closes when it loses the focus, like any menu, and
/// draws nothing until it is shown.
pub fn setup_menu_window(window: &WebviewWindow) {
    set_webview_visible(window, false);
    let app = window.app_handle().clone();
    window.on_window_event(move |e| match e {
        tauri::WindowEvent::Focused(false) => hide_menu(&app),
        tauri::WindowEvent::CloseRequested { api, .. } => {
            api.prevent_close();
            hide_menu(&app);
        }
        _ => {}
    });
}

/// Top-left corner (physical px) of the menu window so that the card opens next to the pointer like a native tray
/// menu: above the pointer when it is in the lower half of the work area, below it otherwise, and always inside the
/// work area (the monitor minus the taskbar). The window has a transparent frame of `pad` around the card; the card
/// keeps `gap` from the edge, so up to `pad - gap` of the frame may overhang. A card larger than the work area sticks
/// to its top-left corner.
pub fn menu_origin(
    (cx, cy): (f64, f64),
    (w, h): (f64, f64),
    pad: f64,
    gap: f64,
    (left, top, right, bottom): (f64, f64, f64, f64),
) -> (f64, f64) {
    let slack = (pad - gap).max(0.0);
    let x = (cx - pad).clamp(left - slack, (right - w + slack).max(left - slack));
    let y = if cy > (top + bottom) / 2.0 { cy - h + pad } else { cy - pad };
    (x, y.clamp(top - slack, (bottom - h + slack).max(top - slack)))
}

/// The size the page reports, kept sane (logical px).
pub fn clamp_menu_size(width: u32, height: u32) -> (u32, u32) {
    (width.clamp(120, 600), height.clamp(60, 700))
}

fn place_menu(window: &WebviewWindow, menu: &MenuShared, (cx, cy): (f64, f64)) {
    let app = window.app_handle();
    let Some(mon) = app.monitor_from_point(cx, cy).ok().flatten().or_else(|| app.primary_monitor().ok().flatten()) else {
        return;
    };
    // the monitor under the pointer decides the scale: the menu is as big as on any other window of that screen
    let scale = mon.scale_factor();
    let w = (menu.width.load(Ordering::Relaxed) as f64 * scale).round().max(1.0);
    let h = (menu.height.load(Ordering::Relaxed) as f64 * scale).round().max(1.0);
    let wa = mon.work_area();
    let (left, top) = (wa.position.x as f64, wa.position.y as f64);
    let work = (left, top, left + wa.size.width as f64, top + wa.size.height as f64);
    let (x, y) = menu_origin((cx, cy), (w, h), MENU_PAD * scale, MENU_GAP * scale, work);
    let pos = PhysicalPosition::new(x.round() as i32, y.round() as i32);
    // Move first (so the window is on the target monitor and takes its DPI), size it in physical pixels, then settle
    // the position again (a DPI change on the way may have moved it), like PulseTray's.
    let _ = window.set_position(pos);
    let _ = window.set_size(PhysicalSize::new(w as u32, h as u32));
    let _ = window.set_position(pos);
}

/// The web view's memory: low while it stays hidden, normal before it is used. A runtime too old for the setting
/// ignores it. (Drawing is switched by `set_webview_visible`, separately: never on while the window is hidden.)
fn set_memory_low(window: &WebviewWindow, low: bool) {
    use webview2_com::Microsoft::Web::WebView2::Win32::{
        ICoreWebView2_19, COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW, COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL,
    };
    use windows::core::Interface;
    let _ = window.with_webview(move |wv| unsafe {
        if let Ok(core) = wv.controller().CoreWebView2()
            && let Ok(core19) = core.cast::<ICoreWebView2_19>() {
                let level = if low { COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_LOW } else { COREWEBVIEW2_MEMORY_USAGE_TARGET_LEVEL_NORMAL };
                let _ = core19.SetMemoryUsageTargetLevel(level);
            }
    });
}

fn untrim(window: &WebviewWindow, menu: &MenuShared) {
    if menu.trimmed.swap(false, Ordering::SeqCst) {
        set_memory_low(window, false);
    }
}

/// Right click on the tray icon: the menu opens at the pointer, with the state of this moment.
pub fn show_menu(app: &AppHandle, cursor: (f64, f64)) {
    let (Some(w), Some(state)) = (app.get_webview_window(MENU_LABEL), app.try_state::<Arc<AppState>>()) else { return };
    let menu = &state.menu;
    let ms = current(app, &state);
    untrim(&w, menu);
    *lock(&menu.cursor) = Some(cursor);
    *lock(&menu.hidden_since) = None;
    menu.shown.store(true, Ordering::SeqCst);
    // the page gets the state first (it re-reads language, theme and entries), then the window is placed and shown
    *lock(&menu.pushed) = Some(ms.clone());
    let _ = app.emit_to(MENU_LABEL, MENU_SHOWN_EVENT, &ms);
    set_webview_visible(&w, true);
    place_menu(&w, menu, cursor);
    let _ = w.show();
    let _ = w.set_focus();
    // the emitter may have taken its snapshot just before this one and push it after: a tick later it compares
    // again with the state of now (a window closed with X or minimised does not bump the state's version)
    state.kick.fetch_add(1, Ordering::Relaxed);
}

/// Closes the menu (an entry was chosen, Esc, a click outside, the focus went elsewhere). Hidden, it draws nothing.
pub fn hide_menu(app: &AppHandle) {
    let Some(w) = app.get_webview_window(MENU_LABEL) else { return };
    let _ = w.hide();
    set_webview_visible(&w, false);
    if let Some(state) = app.try_state::<Arc<AppState>>() {
        state.menu.shown.store(false, Ordering::SeqCst);
        *lock(&state.menu.hidden_since) = Some(Instant::now());
    }
}

/// The page measured its card (logical px, shadow frame included). Open, the menu is placed again for the new size.
pub fn set_menu_size(app: &AppHandle, width: u32, height: u32) {
    let Some(state) = app.try_state::<Arc<AppState>>() else { return };
    let menu = &state.menu;
    let (w, h) = clamp_menu_size(width, height);
    let old = (menu.width.swap(w, Ordering::Relaxed), menu.height.swap(h, Ordering::Relaxed));
    if old == (w, h) || !menu.shown.load(Ordering::SeqCst) {
        return;
    }
    let cursor = *lock(&menu.cursor);
    if let (Some(cursor), Some(win)) = (cursor, app.get_webview_window(MENU_LABEL)) {
        place_menu(&win, menu, cursor);
    }
}

/// What the page asks for when it loads.
pub fn menu_state_now(app: &AppHandle) -> Option<MenuState> {
    let state = app.try_state::<Arc<AppState>>()?;
    Some(current(app, &state))
}

/// The pointer is on the tray icon: a click may follow, so the menu's web view gets its memory back now.
fn warm_up(app: &AppHandle) {
    let (Some(w), Some(state)) = (app.get_webview_window(MENU_LABEL), app.try_state::<Arc<AppState>>()) else { return };
    *lock(&state.menu.warm_until) = Some(Instant::now() + WARM_FOR);
    untrim(&w, &state.menu);
}

/// Every 100 ms from the emitter: a menu hidden for `TRIM_AFTER` (and not just woken by the pointer) gives its memory back.
pub fn menu_tick(app: &AppHandle, state: &AppState) {
    let menu = &state.menu;
    if !menu.custom.load(Ordering::Relaxed) || menu.shown.load(Ordering::SeqCst) || menu.trimmed.load(Ordering::SeqCst) {
        return;
    }
    let now = Instant::now();
    if lock(&menu.warm_until).is_some_and(|t| now < t) {
        *lock(&menu.hidden_since) = Some(now);
        return;
    }
    let since = *lock(&menu.hidden_since).get_or_insert(now);
    if now.duration_since(since) >= TRIM_AFTER
        && let Some(w) = app.get_webview_window(MENU_LABEL) {
            menu.trimmed.store(true, Ordering::SeqCst);
            set_memory_low(&w, true);
        }
}

// ------------------------------------------------------------------ the tray icon

/// The native menu (only when the web view menu could not be created): the same entries as the page's.
fn build(app: &AppHandle, ms: &MenuState) -> tauri::Result<Menu<Wry>> {
    let t = crate::lang::t;
    let menu = Menu::new(app)?;
    for row in rows(ms) {
        match row {
            Row::Sep => menu.append(&PredefinedMenuItem::separator(app)?)?,
            Row::Item { id } => menu.append(&MenuItem::with_id(app, id, label(id, ms), true, None::<&str>)?)?,
            Row::Theme => {
                let sub = Submenu::with_id(app, "theme", t("Tema", "Theme"), true)?;
                for (id, mode) in THEMES {
                    let text = match mode {
                        "dark" => t("Koyu", "Dark"),
                        "light" => t("Açık", "Light"),
                        _ => t("Sistem", "System"),
                    };
                    sub.append(&CheckMenuItem::with_id(app, id, text, true, ms.theme == mode, None::<&str>)?)?;
                }
                menu.append(&sub)?;
            }
        }
    }
    Ok(menu)
}

fn custom(app: &AppHandle) -> bool {
    app.try_state::<Arc<AppState>>().is_some_and(|s| s.menu.custom.load(Ordering::Relaxed))
}

fn icon() -> Option<Image<'static>> {
    // SAFETY: plain query.
    icon_for(unsafe { windows::Win32::UI::WindowsAndMessaging::GetSystemMetrics(SM_CXSMICON) })
}

/// The smallest icon at least `want` px (the biggest when none is).
fn icon_for(want: i32) -> Option<Image<'static>> {
    let (_, bytes) = ICONS.iter().find(|(s, _)| *s >= want).unwrap_or(&ICONS[ICONS.len() - 1]);
    Image::from_bytes(bytes).ok()
}

/// The tooltip: the name, and what is on its way.
pub fn tooltip(active: usize) -> String {
    if active == 0 { "TransferTCP".into() } else { tf!("TransferTCP — {} aktarım sürüyor", "TransferTCP — {} transfers running", active) }
}

pub fn create(app: &AppHandle) -> tauri::Result<()> {
    let custom_menu = app.get_webview_window(MENU_LABEL).is_some();
    let shared = app.try_state::<Arc<AppState>>();
    if let Some(s) = &shared {
        s.menu.custom.store(custom_menu, Ordering::Relaxed);
    }
    let mut b = TrayIconBuilder::with_id("main")
        .tooltip(tooltip(0))
        .show_menu_on_left_click(false)
        .on_tray_icon_event(|tray, e| match e {
            TrayIconEvent::Click { button: MouseButton::Left, button_state: MouseButtonState::Up, .. } => {
                crate::show_window(tray.app_handle());
            }
            // (with the native menu attached Windows opens that one by itself)
            TrayIconEvent::Click { button: MouseButton::Right, button_state: MouseButtonState::Up, position, .. }
                if custom(tray.app_handle()) =>
            {
                show_menu(tray.app_handle(), (position.x, position.y));
            }
            TrayIconEvent::Enter { .. } | TrayIconEvent::Move { .. } if custom(tray.app_handle()) => warm_up(tray.app_handle()),
            _ => {}
        })
        .on_menu_event(|app, e| run_action(app, e.id().as_ref(), true));
    if !custom_menu
        && let Some(s) = &shared {
            b = b.menu(&build(app, &s.menu_state(window_visible(app)))?);
        }
    if let Some(i) = icon().or_else(|| app.default_window_icon().cloned()) {
        b = b.icon(i);
    }
    b.build(app)?;
    Ok(())
}

/// Something the menu shows changed: the tooltip follows, and so does the menu (the page hears about it even while
/// hidden, so its size is right before it is shown; the native menu is rebuilt, cheap and only on changes).
pub fn update(app: &AppHandle) {
    let (Some(tray), Some(s)) = (app.tray_by_id("main"), app.try_state::<Arc<AppState>>()) else { return };
    let ms = s.menu_state(window_visible(app));
    let text = tooltip(ms.active);
    {
        let mut said = lock(&s.menu.tooltip);
        if *said != text {
            let _ = tray.set_tooltip(Some(&text));
            *said = text;
        }
    }
    if s.menu.custom.load(Ordering::Relaxed) {
        let mut pushed = lock(&s.menu.pushed);
        if pushed.as_ref() != Some(&ms) {
            let _ = app.emit_to(MENU_LABEL, MENU_STATE_EVENT, &ms);
            *pushed = Some(ms);
        }
    } else {
        let mut pushed = lock(&s.menu.pushed);
        if pushed.as_ref() != Some(&ms) {
            if let Ok(menu) = build(app, &ms) {
                let _ = tray.set_menu(Some(menu));
            }
            *pushed = Some(ms);
        }
    }
}

/// An entry of the menu window was chosen: close the menu, then do it.
pub fn menu_action(app: &AppHandle, id: &str) {
    hide_menu(app);
    run_action(app, id, false);
}

/// What an entry does. `native`: from the native menu, whose Göster/Gizle label may be older than the window's state
/// (it is built ahead), so there it toggles; the web view menu is built at the moment it opens.
fn run_action(app: &AppHandle, id: &str, native: bool) {
    let Some(state) = app.try_state::<Arc<AppState>>() else { return };
    match id {
        "show" | "hide" if native => crate::toggle_window(app),
        "show" => crate::show_window(app),
        "hide" => {
            if let Some(w) = app.get_webview_window("main") {
                crate::hide_window(&w);
            }
        }
        "settings" => crate::open_settings(app),
        "update" => crate::open_update(app),
        "folder" => crate::commands::open_downloads(&state),
        "quit" => crate::quit(app),
        other => {
            if let Some(theme) = theme_from_menu_id(other) {
                crate::set_setting(app, "theme", &serde_json::json!(theme));
            }
        }
    }
    // the Göster/Gizle label follows the window within a tick
    state.kick.fetch_add(1, Ordering::Relaxed);
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config(name: &str) -> tt_core::config::Config {
        let dir = std::env::temp_dir().join(format!("tt_tray_{}_{name}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        tt_core::config::Config::load(&dir.join("config.json"))
    }

    fn ids(ms: &MenuState) -> Vec<String> {
        rows(ms)
            .iter()
            .map(|r| match r {
                Row::Sep => "--".to_string(),
                Row::Item { id } => id.to_string(),
                Row::Theme => "theme".to_string(),
            })
            .collect()
    }

    #[test]
    fn the_entries_follow_the_window_and_the_offer() {
        let c = config("rows");
        let ms = menu_state(&c, 0, false, None);
        assert_eq!(ids(&ms), ["show", "settings", "--", "folder", "--", "theme", "--", "quit"]);
        let ms = menu_state(&c, 2, true, Some("2.0.1".into()));
        assert_eq!(ids(&ms)[..3], ["update", "--", "hide"]);
        assert!(["Güncelle · v2.0.1", "Update · v2.0.1"].contains(&label("update", &ms).as_str()));
        assert_eq!(menu_state(&c, 0, false, Some(String::new())).offer, None, "an empty version is no offer");
    }

    #[test]
    fn the_state_carries_the_look() {
        let mut c = config("look");
        for (k, v) in [("theme", "dark"), ("design", "glass"), ("language", "en"), ("accent", "violet")] {
            c.set("ui", k, v).unwrap();
        }
        let look = |c: &tt_core::config::Config| { let m = menu_state(c, 0, true, None); [m.theme, m.style, m.lang, m.accent] };
        assert_eq!(look(&c), ["dark", "glass", "en", "violet"]);
        // unknown values fall back to the defaults
        for k in ["theme", "design", "language", "accent"] {
            c.set("ui", k, "x").unwrap();
        }
        assert_eq!(look(&c), ["system", "neumorphic", "auto", "cyan"]);
    }

    #[test]
    fn only_the_three_themes_are_menu_choices() {
        assert_eq!(theme_from_menu_id("theme:dark"), Some("dark"));
        assert_eq!(theme_from_menu_id("theme:system"), Some("system"));
        assert_eq!(theme_from_menu_id("theme:blue"), None);
        assert_eq!(theme_from_menu_id("quit"), None);
    }

    #[test]
    fn the_tray_icons_decode_at_their_sizes() {
        assert!(icon().is_some());
        for (size, _) in ICONS {
            let i = icon_for(size).expect("decodes");
            assert_eq!((i.width(), i.height()), (size as u32, size as u32));
        }
        // in between: the next bigger one; beyond: the biggest
        assert_eq!(icon_for(18).unwrap().width(), 20);
        assert_eq!(icon_for(64).unwrap().width(), 48);
        assert!(tooltip(0) == "TransferTCP" && tooltip(3).contains('3'));
    }

    #[test]
    fn the_page_reports_its_size_within_sane_bounds() {
        assert_eq!(clamp_menu_size(220, 180), (220, 180));
        assert_eq!(clamp_menu_size(0, 0), (120, 60));
        assert_eq!(clamp_menu_size(99_999, 99_999), (600, 700));
    }

    // ---- placement (physical px; 1080p with a 40 px taskbar at the bottom)
    const WORK: (f64, f64, f64, f64) = (0.0, 0.0, 1920.0, 1040.0);
    const CARD: (f64, f64) = (236.0, 190.0);

    #[test]
    fn the_menu_opens_above_the_pointer_when_the_taskbar_is_at_the_bottom() {
        let (x, y) = menu_origin((800.0, 1060.0), CARD, 12.0, 8.0, WORK);
        assert_eq!(x, 788.0, "the card's left edge at the pointer");
        assert_eq!(y, 1040.0 - 190.0 + 4.0, "card bottom = work-area bottom - gap");
    }

    #[test]
    fn the_menu_stays_on_screen_near_the_right_edge() {
        let (x, _) = menu_origin((1915.0, 1060.0), CARD, 12.0, 8.0, WORK);
        assert_eq!(x, 1920.0 - 236.0 + 4.0, "card right edge = screen edge - gap");
    }

    #[test]
    fn the_menu_opens_below_the_pointer_when_the_taskbar_is_at_the_top() {
        let work = (0.0, 40.0, 1920.0, 1080.0);
        let (_, y) = menu_origin((1000.0, 20.0), CARD, 12.0, 8.0, work);
        assert_eq!(y, 40.0 - 4.0, "card top = work-area top + gap");
    }

    #[test]
    fn the_menu_keeps_off_a_taskbar_on_the_left_or_right() {
        // taskbar on the left (work area starts at x = 62): the pointer is on the taskbar
        let (x, _) = menu_origin((30.0, 500.0), CARD, 12.0, 8.0, (62.0, 0.0, 1920.0, 1080.0));
        assert_eq!(x, 62.0 - 4.0);
        // taskbar on the right
        let (x, _) = menu_origin((1890.0, 500.0), CARD, 12.0, 8.0, (0.0, 0.0, 1858.0, 1080.0));
        assert_eq!(x, 1858.0 - 236.0 + 4.0);
    }

    #[test]
    fn the_menu_follows_the_pointer_when_there_is_room() {
        let (x, y) = menu_origin((600.0, 300.0), CARD, 12.0, 8.0, WORK);
        assert_eq!((x, y), (588.0, 288.0), "the card's top-left corner is at the pointer");
    }

    #[test]
    fn the_menu_stays_on_a_monitor_left_of_or_above_the_primary_one() {
        // a second monitor to the left (negative x), its taskbar at the bottom
        let left = (-1920.0, 0.0, 0.0, 1040.0);
        let (x, y) = menu_origin((-10.0, 1060.0), CARD, 12.0, 8.0, left);
        assert_eq!(x, -236.0 + 4.0, "never spills over onto the primary monitor");
        assert_eq!(y, 1040.0 - 190.0 + 4.0);
        // a monitor above the primary one
        let above = (0.0, -1440.0, 2560.0, -40.0);
        let (_, y) = menu_origin((1200.0, -20.0), CARD, 12.0, 8.0, above);
        assert_eq!(y, -40.0 - 190.0 + 4.0);
    }

    #[test]
    fn the_menu_scales_with_the_monitor_dpi() {
        // 150 %: the card and its frame are 1.5x, the work area of a 4K screen with a 72 px taskbar
        let (card, pad, gap) = ((236.0 * 1.5, 190.0 * 1.5), 12.0 * 1.5, 8.0 * 1.5);
        let work = (0.0, 0.0, 3840.0, 2088.0);
        let (x, y) = menu_origin((3830.0, 2120.0), card, pad, gap, work);
        assert_eq!(x, 3840.0 - card.0 + (pad - gap));
        assert_eq!(y, 2088.0 - card.1 + (pad - gap));
        assert!(x + card.0 - (pad - gap) <= 3840.0 && y + card.1 - (pad - gap) <= 2088.0, "the card is inside");
    }

    #[test]
    fn a_menu_larger_than_the_work_area_does_not_panic() {
        let (x, y) = menu_origin((10.0, 10.0), (4000.0, 3000.0), 12.0, 8.0, WORK);
        assert_eq!((x, y), (-4.0, -4.0));
    }
}
