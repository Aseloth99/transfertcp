//! `transfertcp.db`: history and known devices in the tables of 1.x, plus 2.0's own (unfinished sends, sync journals).
//! 1.x can still open the same file.

use crate::job::lock;
use chrono::Local;
use rusqlite::{Connection, OptionalExtension, Row, params};
use serde::Serialize;
use std::collections::HashMap;
use std::path::Path;
use std::sync::Mutex;
use tt_core::sync::{Stamp, Written};
use tt_core::transfer::Transfer;

const SCHEMA: &str = "
CREATE TABLE IF NOT EXISTS transfer_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT, transfer_id TEXT UNIQUE NOT NULL, filename TEXT NOT NULL, filepath TEXT,
    filesize INTEGER NOT NULL, device_ip TEXT NOT NULL, device_name TEXT NOT NULL, direction TEXT NOT NULL,
    status TEXT NOT NULL, bytes_transferred INTEGER DEFAULT 0, start_time TEXT, end_time TEXT, speed REAL DEFAULT 0,
    error_message TEXT, checksum TEXT);
CREATE TABLE IF NOT EXISTS devices (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ip TEXT NOT NULL, port INTEGER NOT NULL, name TEXT NOT NULL, hostname TEXT NOT NULL,
    is_favorite INTEGER DEFAULT 0, custom_name TEXT, last_seen TEXT, UNIQUE(ip, port));
CREATE INDEX IF NOT EXISTS idx_transfer_device ON transfer_history(device_ip);
CREATE INDEX IF NOT EXISTS idx_transfer_time ON transfer_history(start_time);
CREATE TABLE IF NOT EXISTS pending_sends (transfer_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_received (
    sender TEXT NOT NULL, sync_id TEXT NOT NULL, path TEXT NOT NULL, src_size INTEGER NOT NULL, src_mtime INTEGER NOT NULL,
    size INTEGER NOT NULL, mtime INTEGER NOT NULL, PRIMARY KEY(sender, sync_id, path)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sync_pairs (id TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS sync_sent (
    sync_id TEXT NOT NULL, path TEXT NOT NULL, size INTEGER NOT NULL, mtime INTEGER NOT NULL,
    PRIMARY KEY(sync_id, path)) WITHOUT ROWID;
";

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct HistoryRow {
    pub transfer_id: String,
    pub filename: String,
    pub filepath: Option<String>,
    pub filesize: u64,
    pub device_ip: String,
    pub device_name: String,
    pub direction: String,
    pub status: String,
    pub done: u64,
    pub start_time: Option<String>,
    pub end_time: Option<String>,
    pub speed: f64,
    pub error: Option<String>,
    pub checksum: Option<String>,
    /// "file" or "text".
    pub kind: String,
    pub body: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct KnownDevice {
    pub ip: String,
    pub port: u16,
    pub name: String,
    pub hostname: String,
    pub favorite: bool,
    pub custom_name: Option<String>,
    pub last_seen: Option<String>,
}

pub struct Store {
    db: Mutex<Connection>,
}

fn stamp() -> String {
    Local::now().format("%Y-%m-%dT%H:%M:%S%.6f").to_string()
}

fn history_row(row: &Row) -> rusqlite::Result<HistoryRow> {
    Ok(HistoryRow {
        transfer_id: row.get(0)?,
        filename: row.get(1)?,
        filepath: row.get(2)?,
        filesize: row.get::<_, i64>(3)?.max(0).unsigned_abs(),
        device_ip: row.get(4)?,
        device_name: row.get(5)?,
        direction: row.get(6)?,
        status: row.get(7)?,
        done: row.get::<_, Option<i64>>(8)?.unwrap_or(0).max(0).unsigned_abs(),
        start_time: row.get(9)?,
        end_time: row.get(10)?,
        speed: row.get::<_, Option<f64>>(11)?.unwrap_or(0.0),
        error: row.get(12)?,
        checksum: row.get(13)?,
        kind: row.get(14)?,
        body: row.get(15)?,
    })
}

const HISTORY_COLUMNS: &str = "transfer_id, filename, filepath, filesize, device_ip, device_name, direction, status, \
    bytes_transferred, start_time, end_time, speed, error_message, checksum, kind, body";

/// SQLite numbers are signed.
fn signed(value: u64) -> i64 {
    i64::try_from(value).unwrap_or(i64::MAX)
}

fn note<T>(what: &str, result: rusqlite::Result<T>) -> Option<T> {
    result.map_err(|e| log::error!("{what}: {e}")).ok()
}

/// One line of a longer text (history list).
pub fn preview(text: &str) -> String {
    let line = text.split_whitespace().collect::<Vec<_>>().join(" ");
    if line.chars().count() > 120 { line.chars().take(119).chain(['…']).collect() } else { line }
}

impl Store {
    /// Opens the file; a damaged one is put aside, and without any file the program still works (in memory).
    pub fn open(path: &Path) -> Self {
        let db = Self::prepare(Connection::open(path)).or_else(|e| {
            log::error!("{}: {e}", path.display());
            if matches!(e.sqlite_error_code(), Some(rusqlite::ErrorCode::DatabaseCorrupt | rusqlite::ErrorCode::NotADatabase)) {
                tt_core::config::put_aside(path);
                return Self::prepare(Connection::open(path));
            }
            Err(e)
        });
        let db = db.or_else(|_| Self::prepare(Connection::open_in_memory())).expect("SQLite in memory");
        Self { db: Mutex::new(db) }
    }

    fn prepare(db: rusqlite::Result<Connection>) -> rusqlite::Result<Connection> {
        let db = db?;
        db.busy_timeout(std::time::Duration::from_secs(5))?;
        let _ = db.execute_batch("PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;");
        db.execute_batch(SCHEMA)?;
        for (column, sql) in [
            ("kind", "ALTER TABLE transfer_history ADD COLUMN kind TEXT NOT NULL DEFAULT 'file'"),
            ("body", "ALTER TABLE transfer_history ADD COLUMN body TEXT"),
        ] {
            let there = db.prepare("SELECT 1 FROM pragma_table_info('transfer_history') WHERE name = ?1")?.exists([column])?;
            if !there {
                db.execute(sql, [])?;
            }
        }
        Ok(db)
    }

    // ---- history

    pub fn put_transfers<'a>(&self, transfers: impl IntoIterator<Item = &'a Transfer>) {
        let mut db = lock(&self.db);
        let write = |db: &mut Connection| -> rusqlite::Result<()> {
            let work = db.transaction()?;
            {
                let mut insert = work.prepare_cached(
                    "INSERT OR REPLACE INTO transfer_history (transfer_id, filename, filepath, filesize, device_ip, device_name, direction, \
                     status, bytes_transferred, start_time, end_time, speed, error_message, checksum) \
                     VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9,?10,?11,?12,?13,?14)",
                )?;
                for t in transfers {
                    let time = |at: Option<chrono::DateTime<Local>>| at.map(|a| a.format("%Y-%m-%dT%H:%M:%S%.6f").to_string());
                    insert.execute(params![
                        t.id, t.name, t.path, signed(t.size), t.device_ip, t.device_name, t.direction.name(), t.status.name(),
                        signed(t.done), time(t.started).unwrap_or_else(stamp), time(t.ended), t.speed, t.error, t.checksum
                    ])?;
                }
            }
            work.commit()
        };
        note("history", write(&mut db));
    }

    #[allow(clippy::too_many_arguments)] // one row, one value after another
    pub fn put_text(&self, id: &str, ip: &str, name: &str, direction: &str, ok: bool, error: Option<&str>, text: &str) {
        let (now, size) = (stamp(), signed(text.len() as u64));
        note("history", lock(&self.db).execute(
            "INSERT OR REPLACE INTO transfer_history (transfer_id, filename, filepath, filesize, device_ip, device_name, direction, status, \
             bytes_transferred, start_time, end_time, speed, error_message, checksum, kind, body) \
             VALUES (?1,?2,NULL,?3,?4,?5,?6,?7,?8,?9,?9,0,?10,NULL,'text',?11)",
            params![format!("text-{direction}-{id}"), preview(text), size, ip, name, direction,
                if ok { "completed" } else { "failed" }, if ok { size } else { 0 }, now, error, text],
        ));
    }

    /// Newest first. `search` looks in the names, the device and the texts.
    pub fn history(&self, search: &str, limit: usize, offset: usize) -> Vec<HistoryRow> {
        let db = lock(&self.db);
        let pattern = format!("%{}%", search.replace('\\', "\\\\").replace('%', "\\%").replace('_', "\\_"));
        let read = || -> rusqlite::Result<Vec<HistoryRow>> {
            let mut query = db.prepare_cached(&format!(
                "SELECT {HISTORY_COLUMNS} FROM transfer_history WHERE ?1 = '%%' OR filename LIKE ?1 ESCAPE '\\' \
                 OR device_name LIKE ?1 ESCAPE '\\' OR body LIKE ?1 ESCAPE '\\' ORDER BY start_time DESC, id DESC LIMIT ?2 OFFSET ?3"
            ))?;
            query.query_map(params![pattern, signed(limit as u64), signed(offset as u64)], history_row)?.collect()
        };
        note("history", read()).unwrap_or_default()
    }

    pub fn history_row(&self, id: &str) -> Option<HistoryRow> {
        let sql = format!("SELECT {HISTORY_COLUMNS} FROM transfer_history WHERE transfer_id = ?1");
        note("history", lock(&self.db).query_row(&sql, [id], history_row).optional()).flatten()
    }

    pub fn remove_history(&self, ids: &[String]) {
        let mut db = lock(&self.db);
        let write = |db: &mut Connection| -> rusqlite::Result<()> {
            let work = db.transaction()?;
            {
                let mut delete = work.prepare_cached("DELETE FROM transfer_history WHERE transfer_id = ?1")?;
                for id in ids {
                    delete.execute([id])?;
                }
            }
            work.commit()
        };
        note("history", write(&mut db));
    }

    /// Deletes everything that is over; what still runs keeps its row.
    pub fn clear_history(&self) {
        note("history", lock(&self.db).execute("DELETE FROM transfer_history WHERE status IN ('completed','failed','cancelled')", []));
    }

    /// Rows left "running" by a program that ended: nobody works on them any more.
    pub fn settle_history(&self, keep: &[String], error: &str) {
        let db = lock(&self.db);
        let read = || -> rusqlite::Result<Vec<String>> {
            db.prepare("SELECT transfer_id FROM transfer_history WHERE status IN ('pending','connecting','transferring','paused','waiting')")?
                .query_map([], |r| r.get(0))?.collect()
        };
        for id in note("history", read()).unwrap_or_default().iter().filter(|id| !keep.contains(id)) {
            note("history", db.execute("UPDATE transfer_history SET status='failed', error_message=?2 WHERE transfer_id=?1", params![id, error]));
        }
    }

    // ---- devices

    /// Seen on the network: name and time are refreshed, favourite and custom name stay.
    pub fn put_device(&self, ip: &str, port: u16, name: &str, hostname: &str) {
        note("devices", lock(&self.db).execute(
            "INSERT INTO devices (ip, port, name, hostname, last_seen) VALUES (?1,?2,?3,?4,?5) \
             ON CONFLICT(ip, port) DO UPDATE SET name=?3, hostname=?4, last_seen=?5",
            params![ip, port, name, hostname, stamp()],
        ));
    }

    pub fn devices(&self) -> Vec<KnownDevice> {
        let db = lock(&self.db);
        let read = || -> rusqlite::Result<Vec<KnownDevice>> {
            db.prepare_cached("SELECT ip, port, name, hostname, is_favorite, custom_name, last_seen FROM devices ORDER BY last_seen DESC")?
                .query_map([], |r| {
                    Ok(KnownDevice {
                        ip: r.get(0)?,
                        port: r.get(1)?,
                        name: r.get(2)?,
                        hostname: r.get(3)?,
                        favorite: r.get::<_, Option<i64>>(4)?.unwrap_or(0) != 0,
                        custom_name: r.get::<_, Option<String>>(5)?.filter(|n| !n.trim().is_empty()),
                        last_seen: r.get(6)?,
                    })
                })?
                .collect()
        };
        note("devices", read()).unwrap_or_default()
    }

    pub fn set_favorite(&self, ip: &str, port: u16, favorite: bool) {
        note("devices", lock(&self.db).execute("UPDATE devices SET is_favorite=?3 WHERE ip=?1 AND port=?2", params![ip, port, favorite]));
    }

    pub fn set_custom_name(&self, ip: &str, port: u16, name: Option<&str>) {
        note("devices", lock(&self.db).execute("UPDATE devices SET custom_name=?3 WHERE ip=?1 AND port=?2", params![ip, port, name]));
    }

    pub fn remove_device(&self, ip: &str, port: u16) {
        note("devices", lock(&self.db).execute("DELETE FROM devices WHERE ip=?1 AND port=?2", params![ip, port]));
    }

    // ---- unfinished sends

    pub fn put_pending<'a>(&self, fingerprint: &str, transfers: impl IntoIterator<Item = &'a Transfer>) {
        let mut db = lock(&self.db);
        let write = |db: &mut Connection| -> rusqlite::Result<()> {
            let work = db.transaction()?;
            {
                let mut insert = work.prepare_cached("INSERT OR REPLACE INTO pending_sends (transfer_id, fingerprint, body) VALUES (?1,?2,?3)")?;
                for t in transfers {
                    insert.execute(params![t.id, fingerprint, serde_json::to_string(t).unwrap_or_default()])?;
                }
            }
            work.commit()
        };
        note("pending", write(&mut db));
    }

    pub fn drop_pending(&self, id: &str) {
        note("pending", lock(&self.db).execute("DELETE FROM pending_sends WHERE transfer_id = ?1", [id]));
    }

    /// `(receiver's device id, transfer)` in the order they were queued.
    pub fn pending(&self) -> Vec<(String, Transfer)> {
        let db = lock(&self.db);
        let read = || -> rusqlite::Result<Vec<(String, String)>> {
            db.prepare("SELECT fingerprint, body FROM pending_sends ORDER BY rowid")?.query_map([], |r| Ok((r.get(0)?, r.get(1)?)))?.collect()
        };
        let rows = note("pending", read()).unwrap_or_default();
        rows.into_iter().filter_map(|(fp, body)| Some((fp, serde_json::from_str(&body).ok()?))).collect()
    }

    // ---- folder sync

    /// What is known of these files. Only they are looked up: a long list comes in parts, and each part would read it all.
    pub fn received_journal<'a>(&self, sender: &str, sync_id: &str, paths: impl IntoIterator<Item = &'a str>) -> HashMap<String, Written> {
        let db = lock(&self.db);
        let read = || -> rusqlite::Result<HashMap<String, Written>> {
            let mut query = db.prepare_cached("SELECT src_size, src_mtime, size, mtime FROM sync_received WHERE sender=?1 AND sync_id=?2 AND path=?3")?;
            let stamp = |size: i64, mtime_ns: i64| Stamp { size: size.max(0).unsigned_abs(), mtime_ns };
            let mut found = HashMap::new();
            for path in paths {
                let row = query.query_row([sender, sync_id, path], |r| {
                    Ok(Written { source: stamp(r.get(0)?, r.get(1)?), local: stamp(r.get(2)?, r.get(3)?) })
                });
                if let Some(written) = row.optional()? {
                    found.insert(path.to_string(), written);
                }
            }
            Ok(found)
        };
        note("sync", read()).unwrap_or_default()
    }

    pub fn written(&self, sender: &str, sync_id: &str, path: &str) -> Option<Written> {
        let row = lock(&self.db)
            .query_row("SELECT src_size, src_mtime, size, mtime FROM sync_received WHERE sender=?1 AND sync_id=?2 AND path=?3", [sender, sync_id, path], |r| {
                Ok((r.get::<_, i64>(0)?, r.get(1)?, r.get::<_, i64>(2)?, r.get(3)?))
            })
            .optional();
        let (a, b, c, d) = note("sync", row).flatten()?;
        Some(Written { source: Stamp { size: a.unsigned_abs(), mtime_ns: b }, local: Stamp { size: c.unsigned_abs(), mtime_ns: d } })
    }

    pub fn put_written(&self, sender: &str, sync_id: &str, path: &str, w: &Written) {
        note("sync", lock(&self.db).execute(
            "INSERT OR REPLACE INTO sync_received VALUES (?1,?2,?3,?4,?5,?6,?7)",
            params![sender, sync_id, path, signed(w.source.size), w.source.mtime_ns, signed(w.local.size), w.local.mtime_ns],
        ));
    }

    pub fn sent_journal(&self, sync_id: &str) -> HashMap<String, Stamp> {
        let db = lock(&self.db);
        let read = || -> rusqlite::Result<HashMap<String, Stamp>> {
            db.prepare_cached("SELECT path, size, mtime FROM sync_sent WHERE sync_id=?1")?
                .query_map([sync_id], |r| Ok((r.get(0)?, Stamp { size: r.get::<_, i64>(1)?.max(0).unsigned_abs(), mtime_ns: r.get(2)? })))?
                .collect()
        };
        note("sync", read()).unwrap_or_default()
    }

    pub fn put_sent<'a>(&self, sync_id: &str, files: impl IntoIterator<Item = (&'a str, Stamp)>) {
        let mut db = lock(&self.db);
        let write = |db: &mut Connection| -> rusqlite::Result<()> {
            let work = db.transaction()?;
            {
                let mut insert = work.prepare_cached("INSERT OR REPLACE INTO sync_sent VALUES (?1,?2,?3,?4)")?;
                for (path, stamp) in files {
                    insert.execute(params![sync_id, path, signed(stamp.size), stamp.mtime_ns])?;
                }
            }
            work.commit()
        };
        note("sync", write(&mut db));
    }

    pub fn put_pair(&self, id: &str, pair: &impl serde::Serialize) {
        let body = serde_json::to_string(pair).unwrap_or_default();
        note("sync", lock(&self.db).execute("INSERT OR REPLACE INTO sync_pairs VALUES (?1,?2)", [id, &body]));
    }

    pub fn drop_pair(&self, id: &str) {
        note("sync", lock(&self.db).execute("DELETE FROM sync_pairs WHERE id=?1", [id]));
    }

    pub fn pairs<T: serde::de::DeserializeOwned>(&self) -> Vec<T> {
        let db = lock(&self.db);
        let read = || -> rusqlite::Result<Vec<String>> { db.prepare("SELECT body FROM sync_pairs ORDER BY rowid")?.query_map([], |r| r.get(0))?.collect() };
        note("sync", read()).unwrap_or_default().iter().filter_map(|b| serde_json::from_str(b).ok()).collect()
    }

    pub fn forget_sync(&self, sync_id: &str) {
        note("sync", lock(&self.db).execute("DELETE FROM sync_sent WHERE sync_id=?1", [sync_id]));
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tt_core::transfer::{Direction, Status};

    #[test]
    fn a_1x_file_is_upgraded_and_kept() {
        let dir = std::env::temp_dir().join(format!("tt_store_{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("transfertcp.db");
        {
            let old = Connection::open(&path).unwrap();
            old.execute_batch(
                "CREATE TABLE transfer_history (id INTEGER PRIMARY KEY AUTOINCREMENT, transfer_id TEXT UNIQUE NOT NULL, filename TEXT NOT NULL, \
                 filepath TEXT, filesize INTEGER NOT NULL, device_ip TEXT NOT NULL, device_name TEXT NOT NULL, direction TEXT NOT NULL, \
                 status TEXT NOT NULL, bytes_transferred INTEGER DEFAULT 0, start_time TEXT, end_time TEXT, speed REAL DEFAULT 0, error_message TEXT, checksum TEXT);
                 INSERT INTO transfer_history (transfer_id, filename, filesize, device_ip, device_name, direction, status, start_time)
                 VALUES ('old', 'eski%.txt', 5, '10.0.0.1', 'HP', 'send', 'transferring', '2026-01-01T10:00:00');",
            )
            .unwrap();
        }
        let store = Store::open(&path);
        let mut t = Transfer::new("new".into(), Direction::Receive, "C:\\a".into(), "a".into(), 9);
        t.status = Status::Completed;
        store.put_transfers([&t]);
        store.put_text("1", "10.0.0.1", "HP", "send", true, None, "bir\n  iki");
        assert_eq!(store.history("", 10, 0).len(), 3);
        assert_eq!(store.history("eski%", 10, 0)[0].kind, "file");
        assert_eq!(store.history("iki", 10, 0)[0].filename, "bir iki");
        store.settle_history(&[], "x");
        assert_eq!(store.history_row("old").unwrap().status, "failed");
        store.clear_history();
        assert!(store.history("", 10, 0).is_empty());

        store.put_device("10.0.0.1", 38520, "HP", "hp");
        store.set_favorite("10.0.0.1", 38520, true);
        store.put_device("10.0.0.1", 38520, "HP2", "hp");
        let known = store.devices();
        assert!(known.len() == 1 && known[0].favorite && known[0].name == "HP2");

        store.put_pending("fp", [&t]);
        assert_eq!(store.pending(), [("fp".to_string(), t.clone())]);
        store.drop_pending("new");
        assert!(store.pending().is_empty());

        let w = Written { source: Stamp { size: 1, mtime_ns: 2 }, local: Stamp { size: 1, mtime_ns: 3 } };
        store.put_written("s", "p", "k/a", &w);
        assert_eq!(store.written("s", "p", "k/a"), Some(w));
        assert_eq!(store.received_journal("s", "p", ["k/a", "k/b"]), HashMap::from([("k/a".to_string(), w)]));
        assert_eq!(store.received_journal("other", "p", ["k/a"]).len(), 0);
        let (old, new) = (Stamp { size: 1, mtime_ns: 1 }, Stamp { size: 2, mtime_ns: 2 });
        store.put_sent("p", [("k/a", old), ("k/b", old)]);
        store.put_sent("p", [("k/a", new)]);
        assert_eq!(store.sent_journal("p"), HashMap::from([("k/a".to_string(), new), ("k/b".to_string(), old)]));
        drop(store);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
