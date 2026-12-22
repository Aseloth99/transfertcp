//! File names from the network: what is written to disk is always a plain name inside the download folder. Same rules as
//! 1.x (the admission gate compares the very path the receiver writes).

use unicode_normalization::UnicodeNormalization;

const MAX_COMPONENT_BYTES: usize = 230;
const MAX_EXT_BYTES: usize = 32;
const DEFAULT_FILENAME: &str = "received_file";
pub const DISPLAY_NAME_MAX: usize = 64;

/// Never taken by the "a few more files" window: each one is asked about.
const EXECUTABLE: [&str; 27] = [
    "exe", "msi", "bat", "cmd", "ps1", "scr", "lnk", "vbs", "js", "com", "pif", "vbe", "jse", "wsf", "wsh", "hta", "cpl", "msc",
    "reg", "url", "appx", "msix", "appinstaller", "jar", "psm1", "dll", "sys",
];

fn is_control(c: char) -> bool {
    (c as u32) < 32 || c == '\u{7f}' || ('\u{80}'..='\u{9f}').contains(&c)
}

fn is_bidi(c: char) -> bool {
    matches!(c, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}' | '\u{200e}' | '\u{200f}' | '\u{61c}')
}

fn reserved(name: &str) -> bool {
    let stem = name.split('.').next().unwrap_or("").trim_end_matches(' ').to_uppercase();
    if matches!(stem.as_str(), "CON" | "PRN" | "AUX" | "NUL" | "CONIN$" | "CONOUT$") {
        return true;
    }
    let digit = stem.strip_prefix("COM").or_else(|| stem.strip_prefix("LPT"));
    digit.is_some_and(|d| matches!(d, "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9" | "¹" | "²" | "³"))
}

/// (stem, extension with its dot), like Python's `splitext`: leading dots belong to the name.
pub fn split_ext(name: &str) -> (&str, &str) {
    let body = name.trim_start_matches('.');
    let lead = name.len() - body.len();
    match body.rfind('.') {
        Some(at) => name.split_at(lead + at),
        None => (name, ""),
    }
}

fn truncate_bytes(text: &str, max: usize) -> &str {
    let mut end = max.min(text.len());
    while !text.is_char_boundary(end) {
        end -= 1;
    }
    &text[..end]
}

/// One file or folder name made safe for Windows; never empty, `.` or `..`.
pub fn sanitize_component(name: &str) -> String {
    let cleaned: String =
        name.chars().map(|c| if is_control(c) || is_bidi(c) || "<>:\"/\\|?*".contains(c) { '_' } else { c }).collect();
    let mut result = cleaned.trim().trim_end_matches([' ', '.']).to_string();
    if reserved(&result) {
        result.insert(0, '_');
    }
    if result.is_empty() || result == "." || result == ".." {
        result = "_".into();
    }
    if result.len() > MAX_COMPONENT_BYTES {
        let (mut root, mut ext) = split_ext(&result);
        if root.is_empty() || ext.len() > MAX_EXT_BYTES {
            (root, ext) = (&result, "");
        }
        let root = truncate_bytes(root, MAX_COMPONENT_BYTES - ext.len()).trim_end_matches([' ', '.']);
        let mut short = format!("{root}{ext}");
        if reserved(&short) {
            short.insert(0, '_');
        }
        result = if short.is_empty() { "_".into() } else { short };
    }
    result
}

/// The parts of a sender's relative path (both separators; empty, `.` and `..` dropped).
pub fn split_relative(path: Option<&str>) -> Vec<&str> {
    path.unwrap_or("").split(['/', '\\']).filter(|p| !matches!(p.trim(), "" | "." | "..")).collect()
}

/// Where a received file goes inside the download folder.
pub fn target_components(relative_path: Option<&str>, filename: &str) -> Vec<String> {
    let parts: Vec<String> = split_relative(relative_path).into_iter().map(sanitize_component).collect();
    if !parts.is_empty() {
        return parts;
    }
    let base = filename.rsplit(['/', '\\']).next().unwrap_or("").trim();
    vec![if base.is_empty() { DEFAULT_FILENAME.into() } else { sanitize_component(base) }]
}

/// The name an offer item is saved under (the question shows it, the files are matched with it).
pub fn offer_name(name: &str, folder: bool) -> String {
    let relative = if folder { Some(name) } else { None };
    target_components(relative, name).swap_remove(0)
}

/// Names are the same only when they are exactly the same (NFC): folding case or ligatures would let a file land under
/// a name that looks different from the one in the question.
pub fn name_key(name: &str) -> String {
    name.nfc().collect()
}

pub fn is_executable(name: &str) -> bool {
    let ext = split_ext(name).1.trim_start_matches('.').to_lowercase();
    EXECUTABLE.contains(&ext.as_str())
}

/// A device name from the network before it is shown anywhere: short, one line, no control or direction marks.
pub fn clean_display_name(value: &str) -> String {
    let kept: String = value
        .chars()
        .take(DISPLAY_NAME_MAX * 8)
        .filter_map(|c| match c {
            '\t' | '\r' | '\n' => Some(' '),
            '<' | '>' | '\u{2028}' | '\u{2029}' | '\u{feff}' => None,
            c if is_control(c) || is_bidi(c) => None,
            c => Some(c),
        })
        .collect();
    let joined = kept.split_whitespace().collect::<Vec<_>>().join(" ");
    joined.chars().take(DISPLAY_NAME_MAX).collect::<String>().trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn components_are_plain_names() {
        for (input, want) in [
            ("rapor.pdf", "rapor.pdf"),
            ("a:b?.txt", "a_b_.txt"),
            ("con.txt", "_con.txt"),
            ("LPT¹", "_LPT¹"),
            ("COM10", "COM10"),
            ("name. . ", "name"),
            ("..", "_"),
            ("", "_"),
            ("a\u{202e}gpj.exe", "a_gpj.exe"),
            ("a\0b", "a_b"),
            (".gitignore", ".gitignore"),
        ] {
            assert_eq!(sanitize_component(input), want, "{input:?}");
        }
    }

    #[test]
    fn long_names_keep_the_extension() {
        let short = sanitize_component(&format!("{}.pdf", "ş".repeat(300)));
        assert!(short.len() <= 230 && short.ends_with(".pdf"), "{}", short.len());
        assert_eq!(sanitize_component(&"a".repeat(400)).len(), 230);
        assert_eq!(sanitize_component(&format!("a.{}", "b".repeat(400))).len(), 230);
    }

    #[test]
    fn targets_never_leave_the_folder() {
        assert_eq!(target_components(Some("../../k/./a.txt"), "x"), ["k", "a.txt"]);
        assert_eq!(target_components(Some("C:\\Windows\\a.dll"), "x"), ["C_", "Windows", "a.dll"]);
        assert_eq!(target_components(Some("..\\.."), "dir/ad.txt"), ["ad.txt"]);
        assert_eq!(target_components(None, "klasör/"), ["received_file"]);
        assert_eq!(offer_name("a/b", true), "a");
        assert_eq!(offer_name("a.txt", false), "a.txt");
    }

    #[test]
    fn display_names() {
        assert_eq!(clean_display_name(" Ali'nin\n\tPC'si <b>\u{202e}"), "Ali'nin PC'si b");
        assert_eq!(clean_display_name(&"x".repeat(9000)).len(), 64);
    }

    #[test]
    fn executables() {
        assert!(is_executable("a.EXE") && is_executable("b.tar.ps1"));
        assert!(!is_executable("exe") && !is_executable(".exe") && !is_executable("a.pdf"));
    }
}
