//! What the tray's menu holds: (when an update is on offer, first and with its own separator) "Güncelle · vX", then
//! Göster/Gizle, Ayarlar, İndirme Klasörü, Tema, and Çıkış. Labels follow the language setting ("auto" = the Windows
//! display language). The tooltip says how many transfers are running. The icon and the menu's window themselves are
//! app-shell's.
use app_shell::tray::{Icons, Look, Row, first_rows};
use serde::Serialize;

use crate::lang::t;
use crate::tf;

/// The tray icon.
const ICONS: &Icons = &[
    (16, include_bytes!("../icons/tray_16.png")),
    (20, include_bytes!("../icons/tray_20.png")),
    (24, include_bytes!("../icons/tray_24.png")),
    (32, include_bytes!("../icons/tray_32.png")),
    (40, include_bytes!("../icons/tray_40.png")),
    (48, include_bytes!("../icons/tray_48.png")),
];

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

/// The entries, in order: [Güncelle · vX, --], Göster/Gizle, Ayarlar, --, İndirme Klasörü, --, Tema, --, Çıkış.
/// (The page builds the same list: src/lib/traymenu.ts.)
fn rows(ms: &MenuState) -> Vec<Row> {
    let mut rows = first_rows(ms.offer.as_deref(), ms.window_visible);
    rows.push(Row::settings());
    rows.push(Row::Sep);
    rows.push(Row::item("folder", t("İndirme Klasörünü Aç", "Open Download Folder")));
    rows.push(Row::Sep);
    rows.push(Row::Theme);
    rows.push(Row::Sep);
    rows.push(Row::quit());
    rows
}

/// The tooltip: the name, and what is on its way.
pub fn tooltip(active: usize) -> String {
    if active == 0 { "TransferTCP".into() } else { tf!("TransferTCP — {} aktarım sürüyor", "TransferTCP — {} transfers running", active) }
}

/// The icon and its menu as they should be now.
pub fn look(ms: MenuState) -> Look {
    Look {
        rows: rows(&ms),
        theme: ms.theme.clone(),
        tooltip: tooltip(ms.active),
        icons: ICONS,
        state: serde_json::to_value(ms).unwrap_or_default(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn config(name: &str) -> tt_core::config::Config {
        let dir = std::env::temp_dir().join(format!("tt_tray_{}_{name}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        tt_core::config::Config::load(&dir.join("config.json"))
    }

    fn ids(ms: &MenuState) -> Vec<&'static str> {
        rows(ms).iter().map(Row::id).collect()
    }

    fn label(id: &str, ms: &MenuState) -> String {
        rows(ms).into_iter().find_map(|r| match r { Row::Item { id: i, label, .. } if i == id => Some(label), _ => None }).unwrap()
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
    fn the_tray_icons_decode_at_their_sizes() {
        for (size, png) in ICONS {
            let i = tauri::image::Image::from_bytes(png).expect("decodes");
            assert_eq!((i.width(), i.height()), (*size as u32, *size as u32));
        }
        assert!(tooltip(0) == "TransferTCP" && tooltip(3).contains('3'));
    }
}
