//! One-way folder sync: what is new or changed in the source folder, and what the receiver may replace.
//! Nothing is ever deleted on the other side, and a file the receiver's user changed is never written over.

use crate::protocol::SyncEntry;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;

/// Files other programs are still writing, or that mean nothing on another computer.
pub fn is_skipped(name: &str) -> bool {
    let lower = name.to_lowercase();
    lower.starts_with("~$")
        || matches!(lower.as_str(), "desktop.ini" | "thumbs.db" | ".ds_store")
        || [".part", ".part.meta", ".tmp", ".crdownload", ".partial"].iter().any(|end| lower.ends_with(end))
}

/// Size and time of a file version.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct Stamp {
    pub size: u64,
    pub mtime_ns: i64,
}

/// Receiver: what a sync wrote. `source` = the version that came, `local` = the file as it was right after writing.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct Written {
    pub source: Stamp,
    pub local: Stamp,
}

/// Receiver: indexes of the files that are still needed. `local` looks up the file on disk now.
/// Only the sync's own journal answers: a sender never learns about files it did not send.
pub fn needed(files: &[SyncEntry], journal: &HashMap<String, Written>, mut local: impl FnMut(&str) -> Option<Stamp>) -> Vec<usize> {
    let have = |f: &SyncEntry, local: &mut dyn FnMut(&str) -> Option<Stamp>| {
        let written = journal.get(&f.path)?;
        let same = written.source == Stamp { size: f.size, mtime_ns: f.mtime_ns };
        // Deleted here: it comes again. Changed here: the source version was delivered already, leave it.
        (same && local(&f.path).is_some()).then_some(())
    };
    (0..files.len()).filter(|i| have(&files[*i], &mut local).is_none()).collect()
}

/// Receiver: a sync file may take the place of the one on disk only if that is still what the sync wrote.
pub fn may_replace(written: Option<&Written>, on_disk: Option<Stamp>) -> bool {
    match (written, on_disk) {
        (_, None) => true,
        (Some(written), Some(now)) => written.local == now,
        (None, Some(_)) => false,
    }
}

/// Sender to a 1.x receiver: what its own journal says was not sent yet.
pub fn changed(files: &[SyncEntry], sent: &HashMap<String, Stamp>) -> Vec<usize> {
    (0..files.len()).filter(|i| sent.get(&files[*i].path) != Some(&Stamp { size: files[*i].size, mtime_ns: files[*i].mtime_ns })).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entry(path: &str, size: u64, mtime_ns: i64) -> SyncEntry {
        SyncEntry { path: path.into(), size, mtime_ns }
    }

    #[test]
    fn only_new_changed_and_deleted_files_come() {
        let (v1, disk) = (Stamp { size: 1, mtime_ns: 10 }, Stamp { size: 1, mtime_ns: 99 });
        let journal = HashMap::from([
            ("k/a".to_string(), Written { source: v1, local: disk }),
            ("k/b".to_string(), Written { source: v1, local: disk }),
            ("k/c".to_string(), Written { source: v1, local: disk }),
        ]);
        let files = [entry("k/a", 1, 10), entry("k/b", 1, 11), entry("k/c", 1, 10), entry("k/new", 1, 1)];
        let need = needed(&files, &journal, |p| (p != "k/c").then_some(disk));
        assert_eq!(need, [1, 2, 3]);
    }

    #[test]
    fn local_edits_survive() {
        let (source, local) = (Stamp { size: 1, mtime_ns: 1 }, Stamp { size: 1, mtime_ns: 5 });
        let written = Written { source, local };
        assert!(may_replace(Some(&written), Some(local)));
        assert!(!may_replace(Some(&written), Some(Stamp { size: 1, mtime_ns: 6 })));
        assert!(!may_replace(None, Some(local)));
        assert!(may_replace(None, None));
    }

    #[test]
    fn sender_journal_for_old_receivers() {
        let sent = HashMap::from([("a".to_string(), Stamp { size: 1, mtime_ns: 1 })]);
        assert_eq!(changed(&[entry("a", 1, 1), entry("a", 2, 1), entry("b", 1, 1)], &sent), [1, 2]);
    }

    #[test]
    fn unfinished_files_are_skipped() {
        for name in ["~$rapor.docx", "film.mkv.crdownload", "a.PART", "a.part.meta", "Thumbs.db"] {
            assert!(is_skipped(name), "{name}");
        }
        assert!(!is_skipped("rapor.docx") && !is_skipped(".gitignore"));
    }
}
