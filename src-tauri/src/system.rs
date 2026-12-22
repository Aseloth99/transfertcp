//! Small things asked of Windows: open a file or folder, select it in Explorer, the clipboard, a sound.
use std::io;
use std::path::Path;
use std::time::Duration;

use windows::Win32::Foundation::{HANDLE, HWND};
use windows::Win32::System::Com::{COINIT_APARTMENTTHREADED, COINIT_DISABLE_OLE1DDE, CoInitializeEx, CoUninitialize};
use windows::Win32::System::DataExchange::{CloseClipboard, EmptyClipboard, OpenClipboard, SetClipboardData};
use windows::Win32::System::Memory::{GMEM_MOVEABLE, GlobalAlloc, GlobalLock, GlobalUnlock};
use windows::Win32::UI::Shell::{ILCreateFromPathW, ILFree, SHOpenFolderAndSelectItems, ShellExecuteW};
use windows::Win32::UI::WindowsAndMessaging::SW_SHOWNORMAL;
use windows::core::{HSTRING, PCWSTR, w};

/// Opens a file with its program, a folder in Explorer, or an address in the browser.
pub fn open(what: &Path) -> io::Result<()> {
    let target = HSTRING::from(what.as_os_str());
    // SAFETY: the strings live through the call.
    let code = unsafe { ShellExecuteW(None, w!("open"), &target, PCWSTR::null(), PCWSTR::null(), SW_SHOWNORMAL) };
    if code.0 as isize > 32 { Ok(()) } else { Err(io::Error::other(format!("ShellExecute {}", code.0 as isize))) }
}

/// Explorer with this file or folder selected. Not `explorer /select,`: a comma in the name breaks that.
pub fn select(path: &Path) {
    let path = HSTRING::from(path.as_os_str());
    std::thread::spawn(move || unsafe {
        // SAFETY: COM for this thread only; the item list is freed after use.
        let com = CoInitializeEx(None, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE).is_ok();
        let item = ILCreateFromPathW(&path);
        if !item.is_null() {
            let _ = SHOpenFolderAndSelectItems(item, None, 0);
            ILFree(Some(item));
        }
        if com {
            CoUninitialize();
        }
    });
}

/// Puts plain text on the clipboard. Another program may hold it for a moment.
pub fn copy_text(text: &str) -> io::Result<()> {
    const CF_UNICODETEXT: u32 = 13;
    let wide: Vec<u16> = text.replace("\r\n", "\n").replace('\n', "\r\n").encode_utf16().chain([0]).collect();
    for _ in 0..10 {
        // SAFETY: the memory is ours until SetClipboardData takes it.
        unsafe {
            if OpenClipboard(None::<HWND>).is_err() {
                std::thread::sleep(Duration::from_millis(30));
                continue;
            }
            let put = (|| {
                EmptyClipboard()?;
                let memory = GlobalAlloc(GMEM_MOVEABLE, wide.len() * 2)?;
                let to = GlobalLock(memory).cast::<u16>();
                if to.is_null() {
                    return Err(windows::core::Error::from_thread());
                }
                std::ptr::copy_nonoverlapping(wide.as_ptr(), to, wide.len());
                let _ = GlobalUnlock(memory);
                SetClipboardData(CF_UNICODETEXT, Some(HANDLE(memory.0))).map(|_| ())
            })();
            let _ = CloseClipboard();
            return put.map_err(io::Error::other);
        }
    }
    Err(io::ErrorKind::ResourceBusy.into())
}

/// The files somebody copied in Explorer (empty for anything else on the clipboard).
pub fn copied_files() -> Vec<std::path::PathBuf> {
    use std::os::windows::ffi::OsStringExt;
    use windows::Win32::System::DataExchange::GetClipboardData;
    use windows::Win32::UI::Shell::{DragQueryFileW, HDROP};
    const CF_HDROP: u32 = 15;
    let mut found = Vec::new();
    for _ in 0..10 {
        // SAFETY: the clipboard stays open while its data is read; the handle belongs to the clipboard.
        unsafe {
            if OpenClipboard(None::<HWND>).is_err() {
                std::thread::sleep(Duration::from_millis(30));
                continue;
            }
            if let Ok(data) = GetClipboardData(CF_HDROP) {
                let drop = HDROP(data.0);
                for i in 0..DragQueryFileW(drop, u32::MAX, None) {
                    let mut name = vec![0u16; DragQueryFileW(drop, i, None) as usize + 1];
                    let n = DragQueryFileW(drop, i, Some(&mut name)) as usize;
                    found.push(std::ffi::OsString::from_wide(&name[..n]).into());
                }
            }
            let _ = CloseClipboard();
        }
        break;
    }
    found
}

/// The sound Windows plays for a notification (nothing when the user turned it off there).
pub fn chime() {
    use windows::Win32::Media::Audio::{PlaySoundW, SND_ALIAS, SND_ASYNC, SND_NODEFAULT};
    // SAFETY: a constant string.
    let _ = unsafe { PlaySoundW(w!("SystemNotification"), None, SND_ALIAS | SND_ASYNC | SND_NODEFAULT) };
}
