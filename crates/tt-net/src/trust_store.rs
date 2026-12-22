//! `trusted_devices.json` on disk. A list that cannot be read is never overwritten: a locked file must not look like
//! "nobody is trusted yet".

use std::fs;
use std::io;
use std::path::PathBuf;
use std::sync::{Mutex, PoisonError};
use std::time::Duration;
use tt_core::admission::TrustBook;
use tt_core::config::{put_aside, write_json};
use tt_core::trust::TrustList;

#[derive(Debug)]
pub struct Unavailable;

pub struct TrustStore {
    path: PathBuf,
    /// Serialises read-change-write; holds the last list that could be read.
    last: Mutex<TrustList>,
}

impl TrustStore {
    pub fn new(folder: &std::path::Path) -> Self {
        Self { path: folder.join("trusted_devices.json"), last: Mutex::default() }
    }

    fn load(&self) -> Result<TrustList, Unavailable> {
        for wait in [50, 100, 200, 400, 0] {
            match fs::read_to_string(&self.path) {
                Ok(text) => {
                    return match TrustList::parse(&text) {
                        Some(list) => Ok(list),
                        // Damaged: kept next to the new one.
                        None if put_aside(&self.path) => Ok(TrustList::default()),
                        None => Err(Unavailable),
                    };
                }
                Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(TrustList::default()),
                Err(e) if e.kind() == io::ErrorKind::InvalidData => {
                    return if put_aside(&self.path) { Ok(TrustList::default()) } else { Err(Unavailable) };
                }
                Err(_) if wait > 0 => std::thread::sleep(Duration::from_millis(wait)),
                Err(_) => {}
            }
        }
        Err(Unavailable)
    }

    /// The list as it is on disk now.
    pub fn try_read(&self) -> Result<TrustList, Unavailable> {
        let mut last = self.last.lock().unwrap_or_else(PoisonError::into_inner);
        let list = self.load()?;
        last.clone_from(&list);
        Ok(list)
    }

    /// Changes the list; the edit returns its result and whether to write.
    pub fn edit<T>(&self, edit: impl FnOnce(&mut TrustList) -> (T, bool)) -> Result<T, Unavailable> {
        let mut last = self.last.lock().unwrap_or_else(PoisonError::into_inner);
        let mut list = self.load()?;
        let (result, write) = edit(&mut list);
        if write {
            if let Some(dir) = self.path.parent() {
                let _ = fs::create_dir_all(dir);
            }
            write_json(&self.path, &list.to_value()).map_err(|_| Unavailable)?;
        }
        *last = list;
        Ok(result)
    }
}

impl TrustBook for TrustStore {
    fn read(&self) -> TrustList {
        self.try_read().unwrap_or_else(|_| self.last.lock().unwrap_or_else(PoisonError::into_inner).clone())
    }

    fn change(&self, edit: &mut dyn FnMut(&mut TrustList) -> bool) -> bool {
        self.edit(|list| ((), edit(list))).is_ok()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::Utc;
    use tt_core::trust::Update;

    #[test]
    fn a_locked_list_is_not_replaced() {
        use std::os::windows::fs::OpenOptionsExt;
        let dir = std::env::temp_dir().join(format!("tt_trust_{}", std::process::id()));
        let store = TrustStore::new(&dir);
        let add = |fp: &'static str| store.change(&mut |l| l.trust(&Update { fingerprint: fp, ..Default::default() }, Utc::now()));
        assert!(add("aa"));
        {
            let _lock = fs::OpenOptions::new().read(true).share_mode(0).open(dir.join("trusted_devices.json")).unwrap();
            assert!(!add("bb"));
            assert!(store.read().find("aa").is_some()); // the last good copy
        }
        assert!(add("cc"));
        assert_eq!(store.read().devices().len(), 2);
        fs::write(dir.join("trusted_devices.json"), "bozuk").unwrap();
        assert!(store.read().devices().is_empty());
        assert_eq!(fs::read_dir(&dir).unwrap().count(), 1); // only the damaged one, aside
        fs::remove_dir_all(dir).unwrap();
    }
}
