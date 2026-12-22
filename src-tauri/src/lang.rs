//! The language of the few texts Rust writes itself (tray tooltip, the unattended installer's boxes, autostart
//! errors). The UI translates everything else from keys (src/lib/i18n.ts). "auto" = the Windows display language:
//! Turkish when it is Turkish, English for every other language.
use std::sync::atomic::{AtomicBool, Ordering};

static TURKISH: AtomicBool = AtomicBool::new(true);

pub fn set_turkish(on: bool) {
    TURKISH.store(on, Ordering::Relaxed);
}

pub fn turkish() -> bool {
    TURKISH.load(Ordering::Relaxed)
}

/// The Windows display language is Turkish.
pub fn windows_turkish() -> bool {
    // SAFETY: plain query.
    let id = unsafe { windows::Win32::Globalization::GetUserDefaultUILanguage() };
    id & 0x3FF == 0x1F
}

/// The `language` setting ("auto", "tr", "en"; anything else counts as "auto") → Turkish?
pub fn ui_turkish(setting: &str) -> bool {
    match setting.trim().to_lowercase().as_str() {
        "tr" => true,
        "en" => false,
        _ => windows_turkish(),
    }
}

/// The Turkish or the English text, by the language shown now.
pub fn t(tr: &'static str, en: &'static str) -> &'static str {
    if turkish() { tr } else { en }
}

/// `format!` in the language shown now: `tf!("{} yok", "no {}", what)`. Both texts take the same arguments.
#[macro_export]
macro_rules! tf {
    ($tr:literal, $en:literal $(, $arg:expr)* $(,)?) => {
        if $crate::lang::turkish() {
            format!($tr $(, $arg)*)
        } else {
            format!($en $(, $arg)*)
        }
    };
}
