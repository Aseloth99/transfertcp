//! What the window shows of the running transfers: everything sent in one go is one card (a folder of ten thousand
//! files is not ten thousand rows), with the speed of the last minute for the graph.
use std::collections::{HashMap, VecDeque};
use std::time::{Duration, Instant};

use serde::Serialize;
use tt_core::transfer::{Direction, Status, Transfer};

/// One point of the speed graph every so often, for this many points.
pub const SAMPLE_EVERY: Duration = Duration::from_millis(500);
pub const SAMPLES: usize = 120;

#[derive(Serialize, Clone, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct Group {
    pub id: String,
    pub direction: Direction,
    pub device: String,
    pub ip: String,
    /// The folder's name, or the first file's.
    pub title: String,
    pub folder: bool,
    pub files: usize,
    pub completed: usize,
    pub failed: usize,
    pub cancelled: usize,
    pub size: u64,
    pub done: u64,
    /// Bytes per second of the whole card.
    pub speed: f64,
    /// Seconds left at this speed; none when it does not move.
    pub eta: Option<u64>,
    pub status: Status,
    pub queued: bool,
    pub awaiting: bool,
    pub sync: bool,
    pub verified: bool,
    /// The file on its way now (cards of more than one file).
    pub current: Option<String>,
    pub error: Option<String>,
    /// What "open" opens: the file, or the folder that holds everything.
    pub path: String,
    pub started: Option<i64>,
    pub ended: Option<i64>,
    pub retryable: bool,
}

/// The card a transfer belongs to.
pub fn group_id(t: &Transfer) -> &str {
    t.batch_id.as_deref().or(t.folder_id.as_deref()).unwrap_or(&t.id)
}

/// The one word for a card of many files: what moves wins, then what waits, then how it ended.
fn status_of(files: &[&Transfer]) -> Status {
    const ORDER: [Status; 5] = [Status::Transferring, Status::Paused, Status::Connecting, Status::Waiting, Status::Pending];
    if let Some(active) = ORDER.into_iter().find(|s| files.iter().any(|t| t.status == *s)) {
        return active;
    }
    if files.iter().any(|t| t.status == Status::Failed) {
        Status::Failed
    } else if files.iter().any(|t| t.status == Status::Completed) {
        Status::Completed
    } else {
        Status::Cancelled
    }
}

/// The folder a received or sent folder lies in: the file's path without its path inside the folder.
fn root_of(t: &Transfer) -> Option<String> {
    let (relative, name) = (t.relative_path.as_deref()?, t.folder_name.as_deref()?);
    let depth = relative.split(['/', '\\']).filter(|p| !p.is_empty()).count();
    // the relative path may or may not begin with the folder's own name
    let own = relative.split(['/', '\\']).next().is_some_and(|first| first == name);
    let up = if own { depth.saturating_sub(1) } else { depth };
    let root = std::path::Path::new(&t.path).ancestors().nth(up)?;
    Some(root.display().to_string())
}

fn card(id: &str, files: &[&Transfer]) -> Group {
    let first = files[0];
    let count = |s: Status| files.iter().filter(|t| t.status == s).count();
    let status = status_of(files);
    let folders: Vec<&str> = {
        let mut names: Vec<&str> = files.iter().filter_map(|t| t.folder_name.as_deref()).collect();
        names.dedup();
        names
    };
    let one_folder = folders.len() == 1 && files.iter().all(|t| t.folder_name.is_some());
    let (size, done) = files.iter().fold((0u64, 0u64), |(s, d), t| (s.saturating_add(t.size), d.saturating_add(t.done.min(t.size))));
    let speed: f64 = files.iter().filter(|t| t.status == Status::Transferring).map(|t| t.speed).sum();
    let left = files.iter().filter(|t| t.status.is_active()).map(|t| t.size.saturating_sub(t.done)).sum::<u64>();
    let moving = files.iter().find(|t| t.status == Status::Transferring);
    let ended = if status.is_active() { None } else { files.iter().filter_map(|t| t.ended).max() };
    let parent = || std::path::Path::new(&first.path).parent().map(|p| p.display().to_string());
    Group {
        id: id.into(),
        direction: first.direction,
        device: first.device_name.clone(),
        ip: first.device_ip.clone(),
        title: if one_folder { folders[0].into() } else { first.name.clone() },
        folder: one_folder,
        files: files.len().max(if one_folder { first.folder_total.unwrap_or(0).max(0) as usize } else { 0 }),
        completed: count(Status::Completed),
        failed: count(Status::Failed),
        cancelled: count(Status::Cancelled),
        size,
        done,
        speed,
        eta: (speed >= 1.0 && status == Status::Transferring).then(|| (left as f64 / speed).ceil() as u64),
        status,
        queued: status.is_active() && files.iter().filter(|t| t.status.is_active()).all(|t| t.queued),
        awaiting: files.iter().any(|t| t.awaiting_acceptance && t.status.is_active()),
        sync: first.sync,
        verified: status == Status::Completed && files.iter().all(|t| t.verified || t.status != Status::Completed),
        current: moving.filter(|_| files.len() > 1).map(|t| t.name.clone()),
        error: files.iter().rev().find_map(|t| t.error.clone().filter(|_| matches!(t.status, Status::Failed | Status::Waiting | Status::Cancelled))),
        path: if one_folder { root_of(first).unwrap_or_else(|| first.path.clone()) } else if files.len() > 1 { parent().unwrap_or_default() } else { first.path.clone() },
        started: files.iter().filter_map(|t| t.started).min().map(|t| t.timestamp_millis()),
        ended: ended.map(|t| t.timestamp_millis()),
        retryable: first.direction == Direction::Send && !first.sync
            && files.iter().any(|t| matches!(t.status, Status::Failed | Status::Cancelled | Status::Waiting) && !t.cancelled_by_receiver),
    }
}

/// The cards, newest first; what still moves stays above what ended.
pub fn groups(transfers: &[Transfer]) -> Vec<Group> {
    let mut order: Vec<&str> = Vec::new();
    let mut files: HashMap<&str, Vec<&Transfer>> = HashMap::new();
    for t in transfers {
        let id = group_id(t);
        let list = files.entry(id).or_default();
        if list.is_empty() {
            order.push(id);
        }
        list.push(t);
    }
    let mut cards: Vec<Group> = order.iter().rev().map(|id| card(id, &files[id])).collect();
    cards.sort_by_key(|g| !g.status.is_active());
    cards
}

/// One file inside a card, when the user opens it.
#[derive(Serialize, Clone, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct FileRow {
    pub id: String,
    pub name: String,
    pub relative: Option<String>,
    pub size: u64,
    pub done: u64,
    pub status: Status,
    pub error: Option<String>,
    pub path: String,
}

/// At most `limit` files of a card, the ones worth a look first: failed, moving, waiting, then the rest.
pub fn files(transfers: &[Transfer], id: &str, limit: usize) -> (Vec<FileRow>, usize) {
    let mut found: Vec<&Transfer> = transfers.iter().filter(|t| group_id(t) == id).collect();
    let total = found.len();
    found.sort_by_key(|t| match t.status {
        Status::Failed => 0,
        Status::Transferring => 1,
        Status::Connecting | Status::Paused => 2,
        Status::Waiting | Status::Pending => 3,
        Status::Cancelled => 4,
        Status::Completed => 5,
    });
    let rows = found.into_iter().take(limit).map(|t| FileRow {
        id: t.id.clone(),
        name: t.name.clone(),
        relative: t.relative_path.clone(),
        size: t.size,
        done: t.done,
        status: t.status,
        error: t.error.clone(),
        path: t.path.clone(),
    });
    (rows.collect(), total)
}

/// Bytes per second over the last minute, both ways: the graph.
#[derive(Default)]
pub struct Speed {
    pub sent: VecDeque<u64>,
    pub received: VecDeque<u64>,
    last: Option<Instant>,
}

impl Speed {
    /// Takes a point when it is time. True when the graph changed. After a minute without any traffic it is empty.
    pub fn sample(&mut self, cards: &[Group], now: Instant) -> bool {
        if self.last.is_some_and(|at| now.duration_since(at) < SAMPLE_EVERY) {
            return false;
        }
        self.last = Some(now);
        let total = |d: Direction| cards.iter().filter(|g| g.direction == d).map(|g| g.speed).sum::<f64>().max(0.0) as u64;
        let (sent, received) = (total(Direction::Send), total(Direction::Receive));
        if sent == 0 && received == 0 && self.sent.iter().chain(&self.received).all(|v| *v == 0) {
            let had = !self.sent.is_empty();
            self.sent.clear();
            self.received.clear();
            return had;
        }
        for (list, value) in [(&mut self.sent, sent), (&mut self.received, received)] {
            list.push_back(value);
            if list.len() > SAMPLES {
                list.pop_front();
            }
        }
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn file(id: &str, batch: Option<&str>, status: Status, size: u64, done: u64) -> Transfer {
        let mut t = Transfer::new(id.into(), Direction::Send, format!(r"C:\veri\{id}.bin"), format!("{id}.bin"), size);
        (t.batch_id, t.status, t.done, t.device_name) = (batch.map(Into::into), status, done, "Dizüstü".into());
        t
    }

    #[test]
    fn a_batch_is_one_card_with_its_own_speed_and_time() {
        let mut moving = file("b", Some("x"), Status::Transferring, 100, 40);
        moving.speed = 20.0;
        let list = [file("a", Some("x"), Status::Completed, 50, 50), moving, file("c", Some("x"), Status::Pending, 40, 0), file("d", None, Status::Completed, 5, 5)];
        let cards = groups(&list);
        assert_eq!(cards.iter().map(|g| g.id.as_str()).collect::<Vec<_>>(), ["x", "d"], "what moves is above what ended");
        let g = &cards[0];
        assert_eq!((g.files, g.completed, g.size, g.done, g.status), (3, 1, 190, 90, Status::Transferring));
        assert_eq!((g.eta, g.current.as_deref()), (Some(5), Some("b.bin")), "100 bytes left at 20 a second");
        assert_eq!((g.title.as_str(), g.folder, g.path.as_str()), ("a.bin", false, r"C:\veri"));
        assert_eq!(cards[1].path, r"C:\veri\d.bin");
    }

    #[test]
    fn a_folder_card_opens_the_folder_itself() {
        for relative in ["Tatil/2026/a.jpg", "2026/a.jpg"] {
            let mut t = file("a", Some("x"), Status::Completed, 5, 5);
            t.path = r"C:\İndirilenler\Tatil\2026\a.jpg".into();
            (t.folder_name, t.relative_path, t.folder_total) = (Some("Tatil".into()), Some(relative.into()), Some(12));
            let g = &groups(&[t])[0];
            assert_eq!((g.title.as_str(), g.folder, g.files), ("Tatil", true, 12));
            assert_eq!(g.path, r"C:\İndirilenler\Tatil", "{relative}");
        }
    }

    #[test]
    fn how_a_card_ended() {
        let all = |s: &[Status]| {
            let list: Vec<Transfer> = s.iter().enumerate().map(|(i, s)| file(&i.to_string(), Some("x"), *s, 1, 0)).collect();
            groups(&list)[0].status
        };
        assert_eq!(all(&[Status::Completed, Status::Failed]), Status::Failed);
        assert_eq!(all(&[Status::Completed, Status::Cancelled]), Status::Completed);
        assert_eq!(all(&[Status::Cancelled, Status::Cancelled]), Status::Cancelled);
        assert_eq!(all(&[Status::Failed, Status::Waiting]), Status::Waiting);
        assert_eq!(all(&[Status::Pending, Status::Paused, Status::Completed]), Status::Paused);
    }

    #[test]
    fn the_files_of_a_card_show_trouble_first() {
        let list = [file("a", Some("x"), Status::Completed, 1, 1), file("b", Some("x"), Status::Failed, 1, 0), file("c", Some("y"), Status::Failed, 1, 0), file("d", Some("x"), Status::Transferring, 1, 0)];
        let (rows, total) = files(&list, "x", 2);
        assert_eq!((rows.iter().map(|r| r.id.as_str()).collect::<Vec<_>>(), total), (vec!["b", "d"], 3));
    }

    #[test]
    fn the_graph_fills_and_empties() {
        let (mut speed, t0) = (Speed::default(), Instant::now());
        assert!(!speed.sample(&[], t0), "nothing to show");
        let mut t = file("a", None, Status::Transferring, 100, 0);
        t.speed = 10.0;
        let cards = groups(&[t]);
        assert!(speed.sample(&cards, t0 + SAMPLE_EVERY));
        assert!(!speed.sample(&cards, t0 + SAMPLE_EVERY + Duration::from_millis(100)), "too early");
        assert_eq!((speed.sent[0], speed.received[0]), (10, 0));
        for i in 2..=(SAMPLES as u32 + 1) {
            assert!(speed.sample(&[], t0 + SAMPLE_EVERY * i));
        }
        assert_eq!(speed.sent.len(), SAMPLES);
        assert!(speed.sample(&[], t0 + SAMPLE_EVERY * (SAMPLES as u32 + 2)), "the last trace leaves");
        assert!(speed.sent.is_empty() || !speed.sample(&[], t0 + SAMPLE_EVERY * (SAMPLES as u32 + 3)));
    }
}
