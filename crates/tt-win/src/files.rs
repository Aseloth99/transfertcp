//! Folders and disk space.

use crate::wide;
use std::os::windows::ffi::OsStringExt;
use std::path::{Path, PathBuf};
use std::io;
use windows::Win32::Storage::FileSystem::{GetDiskFreeSpaceExW, MOVE_FILE_FLAGS, MoveFileExW};
use windows::Win32::System::Com::CoTaskMemFree;
use windows::Win32::UI::Shell::{FOLDERID_Downloads, KF_FLAG_DEFAULT, SHGetKnownFolderPath};
use windows::core::PCWSTR;

/// The user's Downloads folder (it may have been moved to another drive).
pub fn downloads() -> Option<PathBuf> {
    // SAFETY: Windows allocates the string; it is copied and freed once.
    unsafe {
        let text = SHGetKnownFolderPath(&FOLDERID_Downloads, KF_FLAG_DEFAULT, None).ok()?;
        let path = PathBuf::from(std::ffi::OsString::from_wide(text.as_wide()));
        CoTaskMemFree(Some(text.0.cast()));
        Some(path)
    }
}

/// Free bytes for this user on the drive of `path` (its nearest existing folder); `None` = cannot be measured.
pub fn free_space(path: &Path) -> Option<u64> {
    let folder = path.ancestors().find(|p| p.is_dir())?;
    let name = wide(&folder.to_string_lossy());
    let mut free = 0u64;
    // SAFETY: a NUL-terminated path and one output value.
    unsafe { GetDiskFreeSpaceExW(PCWSTR(name.as_ptr()), Some(&mut free), None, None) }.ok()?;
    Some(free)
}

/// Windows' own form for paths longer than MAX_PATH.
fn long(path: &Path) -> Vec<u16> {
    let text = path.to_string_lossy();
    if text.len() < 240 || text.starts_with(r"\\") { wide(&text) } else { wide(&format!(r"\\?\{text}")) }
}

/// Renames without ever replacing: an existing target is an `AlreadyExists` error.
pub fn rename_new(from: &Path, to: &Path) -> io::Result<()> {
    let (from, to) = (long(from), long(to));
    // SAFETY: two NUL-terminated paths; without flags the call neither copies nor replaces.
    unsafe { MoveFileExW(PCWSTR(from.as_ptr()), PCWSTR(to.as_ptr()), MOVE_FILE_FLAGS(0)) }
        .map_err(|e| io::Error::from_raw_os_error(e.code().0 & 0xFFFF))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn folders_and_space() {
        assert!(downloads().unwrap().is_absolute());
        let dir = std::env::temp_dir().join(format!("tt_win_{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("a"), "a").unwrap();
        std::fs::write(dir.join("b"), "b").unwrap();
        assert_eq!(rename_new(&dir.join("a"), &dir.join("b")).unwrap_err().kind(), io::ErrorKind::AlreadyExists);
        rename_new(&dir.join("a"), &dir.join("c")).unwrap();
        std::fs::remove_dir_all(&dir).unwrap();
        assert!(free_space(&std::env::temp_dir().join("yok").join("a.txt")).unwrap() > 0);
    }
}
