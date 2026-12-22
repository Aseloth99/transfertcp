//! Explorer (the same entries as 1.x, off until the user turns them on in Settings): "TransferTCP ile Gönder" on the
//! right click of a file or folder (`HKCU\Software\Classes\*\shell\TransferTCP.Send` and `Directory`), and
//! "TransferTCP" in the Send To menu, which hands over every selected item at once. Both run `TransferTCP.exe --send
//! <path>…`; a running copy gets the paths through the single instance.
use std::path::{Path, PathBuf};

use windows::Win32::Foundation::ERROR_SUCCESS;
use windows::Win32::System::Com::CoTaskMemFree;
use windows::Win32::System::Registry::{HKEY_CURRENT_USER, REG_SZ, RRF_RT_REG_SZ, RegDeleteTreeW, RegGetValueW, RegSetKeyValueW};
use windows::Win32::UI::Shell::{FOLDERID_SendTo, KF_FLAG_DEFAULT, SHGetKnownFolderPath};
use windows::core::{HSTRING, PCWSTR};

pub const SEND_FLAG: &str = "--send";
const TARGETS: [&str; 2] = ["*", "Directory"];

fn key(class: &str) -> String {
    format!(r"Software\Classes\{class}\shell\TransferTCP.Send")
}

fn command(exe: &Path) -> String {
    format!("\"{}\" {SEND_FLAG} \"%1\"", exe.display())
}

pub fn label() -> &'static str {
    crate::lang::t("TransferTCP ile Gönder", "Send with TransferTCP")
}

fn read(key: &str, name: &str) -> Option<String> {
    let (key, name) = (HSTRING::from(key), HSTRING::from(name));
    let mut buffer = [0u16; 2048];
    let mut size = size_of_val(&buffer) as u32;
    // SAFETY: the buffer and its size belong together; the call writes a terminated string.
    let code = unsafe { RegGetValueW(HKEY_CURRENT_USER, &key, &name, RRF_RT_REG_SZ, None, Some(buffer.as_mut_ptr().cast()), Some(&mut size)) };
    (code == ERROR_SUCCESS).then(|| String::from_utf16_lossy(&buffer[..buffer.iter().position(|c| *c == 0).unwrap_or(0)]))
}

fn write(key: &str, name: &str, value: &str) -> bool {
    let (key, name) = (HSTRING::from(key), HSTRING::from(name));
    let value: Vec<u16> = value.encode_utf16().chain([0]).collect();
    // SAFETY: the terminated string lives through the call; the key is made when it is missing.
    let code = unsafe { RegSetKeyValueW(HKEY_CURRENT_USER, &key, &name, REG_SZ.0, Some(value.as_ptr().cast()), (value.len() * 2) as u32) };
    code == ERROR_SUCCESS
}

fn send_to() -> Option<PathBuf> {
    // SAFETY: plain query; the string is freed after copying.
    unsafe {
        let p = SHGetKnownFolderPath(&FOLDERID_SendTo, KF_FLAG_DEFAULT, None).ok()?;
        let s = p.to_string().ok();
        CoTaskMemFree(Some(p.0 as *const _));
        s.map(|d| PathBuf::from(d).join("TransferTCP.lnk"))
    }
}

pub fn is_enabled() -> bool {
    read(&format!(r"{}\command", key(TARGETS[0])), "").is_some()
}

fn is_current(exe: &Path) -> bool {
    TARGETS.iter().all(|t| read(&format!(r"{}\command", key(t)), "").as_deref() == Some(command(exe).as_str()) && read(&key(t), "MUIVerb").as_deref() == Some(label()))
        && send_to().is_some_and(|l| l.is_file())
}

fn enable(exe: &Path) -> bool {
    let icon = format!("{},0", exe.display());
    let done = TARGETS.iter().all(|t| {
        let key = key(t);
        // one item only: for several, Explorer would start one program per item ("Gönder" is for those)
        [("MUIVerb", label()), ("Icon", icon.as_str()), ("MultiSelectModel", "Single")].iter().all(|(n, v)| write(&key, n, v))
            && write(&format!(r"{key}\command"), "", &command(exe))
    });
    if !done {
        disable();
        return false;
    }
    if let Some(link) = send_to() {
        // without the shortcut the right click entry still works
        let _ = crate::tektik::make_link(&link, exe, SEND_FLAG);
    }
    true
}

fn disable() -> bool {
    for target in TARGETS {
        // SAFETY: only our own key and what is under it.
        let _ = unsafe { RegDeleteTreeW(HKEY_CURRENT_USER, PCWSTR(HSTRING::from(key(target)).as_ptr())) };
    }
    if let Some(link) = send_to() {
        let _ = std::fs::remove_file(link);
    }
    !is_enabled()
}

/// The setting. Err = a key of the UI's dictionary.
pub fn set(on: bool) -> Result<bool, String> {
    if !crate::autostart::writes_allowed() {
        return Err("shell_menu_failed".into());
    }
    let exe = std::env::current_exe().map_err(|_| "shell_menu_failed")?;
    if if on { enable(&exe) } else { disable() } { Ok(on) } else { Err("shell_menu_failed".into()) }
}

/// On, but the exe moved, the language changed or the shortcut is gone: written again.
pub fn refresh() {
    if let Ok(exe) = std::env::current_exe()
        && crate::autostart::writes_allowed() && is_enabled() && !is_current(&exe) {
            enable(&exe);
        }
}

/// The paths after `--send` (relative ones belong to the folder the program was started in).
pub fn send_paths(args: &[String], cwd: &str) -> Option<Vec<String>> {
    let at = args.iter().position(|a| a == SEND_FLAG)?;
    let paths = args[at + 1..].iter().filter(|a| !a.is_empty() && !a.starts_with("--"));
    Some(paths.map(|p| Path::new(cwd).join(p).display().to_string()).collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn paths_after_the_flag() {
        let args = |list: &[&str]| list.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert_eq!(send_paths(&args(&["TransferTCP.exe", "--minimized"]), r"C:\a"), None);
        let got = send_paths(&args(&["TransferTCP.exe", "--send", r"D:\veri\x.txt", "alt\\y.txt", "", "--minimized"]), r"C:\a");
        assert_eq!(got.unwrap(), [r"D:\veri\x.txt", r"C:\a\alt\y.txt"]);
        assert_eq!(send_paths(&args(&["--send"]), r"C:\a"), Some(vec![]));
    }

    #[test]
    fn the_command_quotes_the_program_and_the_file() {
        assert_eq!(command(Path::new(r"C:\Program Files\T\TransferTCP.exe")), r#""C:\Program Files\T\TransferTCP.exe" --send "%1""#);
    }
}
