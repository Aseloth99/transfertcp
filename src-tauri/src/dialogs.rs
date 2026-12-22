//! Windows' own Open dialog: what to send, the download folder, a folder to sync. Each runs on a thread of its own (the dialog wants a single-threaded apartment) and belongs to the window
//! that asked (`owner`), so it opens over it and keeps it modal. None = the user cancelled.
use std::path::{Path, PathBuf};

use windows::Win32::Foundation::HWND;
use windows::Win32::System::Com::{
    CLSCTX_INPROC_SERVER, COINIT_APARTMENTTHREADED, COINIT_DISABLE_OLE1DDE, CoCreateInstance, CoInitializeEx,
    CoTaskMemFree, CoUninitialize,
};
use windows::Win32::UI::Shell::Common::COMDLG_FILTERSPEC;
use windows::Win32::UI::Shell::{
    FOS_ALLOWMULTISELECT, FOS_FORCEFILESYSTEM, FOS_PATHMUSTEXIST, FOS_PICKFOLDERS, FileOpenDialog, IFileDialog, IFileOpenDialog,
    IShellItem, SHCreateItemFromParsingName, SIGDN_FILESYSPATH,
};
use windows::core::{HSTRING, Interface, PCWSTR};

/// What the dialog offers: (name, pattern) pairs, e.g. ("JSON", "*.json").
pub type Filters<'a> = &'a [(&'a str, &'a str)];

fn on_sta_thread<T: Send + 'static>(f: impl FnOnce() -> T + Send + 'static) -> Option<T> {
    std::thread::Builder::new()
        .name("TransferTCP-dialog".into())
        .spawn(move || {
            // SAFETY: COM for this thread only, undone below.
            let inited = unsafe { CoInitializeEx(None, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE) }.is_ok();
            let out = f();
            if inited {
                unsafe { CoUninitialize() };
            }
            out
        })
        .ok()
        .and_then(|h| h.join().ok())
}

fn wide_filters(filters: Filters) -> Vec<(HSTRING, HSTRING)> {
    filters.iter().map(|(n, p)| (HSTRING::from(*n), HSTRING::from(*p))).collect()
}

/// SAFETY: `dlg` is a live dialog; the strings outlive the call (`SetFileTypes` copies them).
unsafe fn prepare(dlg: &IFileDialog, title: &str, filters: &[(HSTRING, HSTRING)], folder: Option<&Path>) -> windows::core::Result<()> {
    unsafe {
        dlg.SetTitle(&HSTRING::from(title))?;
        if !filters.is_empty() {
            let spec: Vec<COMDLG_FILTERSPEC> = filters
                .iter()
                .map(|(n, p)| COMDLG_FILTERSPEC { pszName: PCWSTR(n.as_ptr()), pszSpec: PCWSTR(p.as_ptr()) })
                .collect();
            dlg.SetFileTypes(&spec)?;
        }
        if let Some(dir) = folder.filter(|d| d.is_dir())
            && let Ok(item) = SHCreateItemFromParsingName::<_, _, IShellItem>(&HSTRING::from(dir.as_os_str()), None) {
                let _ = dlg.SetFolder(&item);
            }
    }
    Ok(())
}

/// SAFETY: `item` is a live shell item.
unsafe fn item_path(item: &IShellItem) -> Option<PathBuf> {
    unsafe {
        let name = item.GetDisplayName(SIGDN_FILESYSPATH).ok()?;
        let s = name.to_string().ok();
        CoTaskMemFree(Some(name.0 as *const _));
        s.map(PathBuf::from)
    }
}

/// One existing file (or a folder with `folder`).
pub fn open(title: &str, filters: Filters, owner: isize, folder: bool) -> Option<PathBuf> {
    let (title, filters) = (title.to_string(), wide_filters(filters));
    on_sta_thread(move || unsafe {
        let dlg: IFileOpenDialog = CoCreateInstance(&FileOpenDialog, None, CLSCTX_INPROC_SERVER).ok()?;
        let mut opts = dlg.GetOptions().ok()? | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST;
        if folder {
            opts |= FOS_PICKFOLDERS;
        }
        dlg.SetOptions(opts).ok()?;
        prepare(&dlg.cast().ok()?, &title, if folder { &[] } else { &filters }, None).ok()?;
        dlg.Show((owner != 0).then_some(HWND(owner as *mut _))).ok()?;
        item_path(&dlg.GetResult().ok()?)
    })
    .flatten()
}

/// Several files, or several folders with `folder`. Empty = cancelled.
pub fn open_many(title: &str, owner: isize, folder: bool) -> Vec<PathBuf> {
    let title = title.to_string();
    on_sta_thread(move || unsafe {
        let dlg: IFileOpenDialog = CoCreateInstance(&FileOpenDialog, None, CLSCTX_INPROC_SERVER).ok()?;
        let mut opts = dlg.GetOptions().ok()? | FOS_FORCEFILESYSTEM | FOS_PATHMUSTEXIST | FOS_ALLOWMULTISELECT;
        if folder {
            opts |= FOS_PICKFOLDERS;
        }
        dlg.SetOptions(opts).ok()?;
        prepare(&dlg.cast().ok()?, &title, &[], None).ok()?;
        dlg.Show((owner != 0).then_some(HWND(owner as *mut _))).ok()?;
        let items = dlg.GetResults().ok()?;
        let count = items.GetCount().ok()?;
        Some((0..count).filter_map(|i| item_path(&items.GetItemAt(i).ok()?)).collect())
    })
    .flatten()
    .unwrap_or_default()
}
