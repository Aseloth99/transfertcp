//! What a transfer looks like to the window, the history and the command line.

use chrono::{DateTime, Local};
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::time::{Duration, Instant};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Direction {
    Send,
    Receive,
}

impl Direction {
    pub const fn name(self) -> &'static str {
        match self {
            Direction::Send => "send",
            Direction::Receive => "receive",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Status {
    Pending,
    Connecting,
    Transferring,
    Paused,
    /// 2.0: the connection is gone, the send goes on by itself when the device is back.
    Waiting,
    Completed,
    Failed,
    Cancelled,
}

impl Status {
    pub const fn name(self) -> &'static str {
        match self {
            Status::Pending => "pending",
            Status::Connecting => "connecting",
            Status::Transferring => "transferring",
            Status::Paused => "paused",
            Status::Waiting => "waiting",
            Status::Completed => "completed",
            Status::Failed => "failed",
            Status::Cancelled => "cancelled",
        }
    }

    pub const fn is_active(self) -> bool {
        matches!(self, Status::Pending | Status::Connecting | Status::Transferring | Status::Paused | Status::Waiting)
    }
}

/// One file on its way. Folder files carry the folder's id so the window can group them.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Transfer {
    pub id: String,
    pub direction: Direction,
    pub path: String,
    pub name: String,
    pub size: u64,
    pub done: u64,
    pub device_name: String,
    pub device_ip: String,
    pub device_port: u16,
    pub status: Status,
    /// Bytes per second, smoothed.
    pub speed: f64,
    pub relative_path: Option<String>,
    pub folder_name: Option<String>,
    pub folder_id: Option<String>,
    pub folder_total: Option<i64>,
    /// Everything sent in one go to one device.
    pub batch_id: Option<String>,
    pub sync: bool,
    pub started: Option<DateTime<Local>>,
    pub ended: Option<DateTime<Local>>,
    /// User text (a Turkish key of the dictionaries).
    pub error: Option<String>,
    pub checksum: Option<String>,
    /// Both ends computed the same SHA-256.
    pub verified: bool,
    pub retry: u32,
    /// Waiting for a free slot ("Sırada").
    pub queued: bool,
    /// The receiver's user is looking at the question.
    pub awaiting_acceptance: bool,
    /// Byte the last attempt went on from.
    pub resumed_from: u64,
    pub cancelled_by_receiver: bool,
}

impl Transfer {
    pub fn new(id: String, direction: Direction, path: String, name: String, size: u64) -> Self {
        Self {
            id,
            direction,
            path,
            name,
            size,
            done: 0,
            device_name: String::new(),
            device_ip: String::new(),
            device_port: 0,
            status: Status::Pending,
            speed: 0.0,
            relative_path: None,
            folder_name: None,
            folder_id: None,
            folder_total: None,
            batch_id: None,
            sync: false,
            started: None,
            ended: None,
            error: None,
            checksum: None,
            verified: false,
            retry: 0,
            queued: false,
            awaiting_acceptance: false,
            resumed_from: 0,
            cancelled_by_receiver: false,
        }
    }

    /// Moves to `status`; a finished or cancelled transfer stays as it is (false).
    pub fn advance(&mut self, status: Status) -> bool {
        if matches!(self.status, Status::Cancelled | Status::Completed) {
            return false;
        }
        self.status = status;
        if status == Status::Transferring && self.started.is_none() {
            self.started = Some(Local::now());
        }
        if !status.is_active() {
            self.ended = Some(Local::now());
            self.queued = false;
            self.awaiting_acceptance = false;
        }
        true
    }

    /// Seconds left at the present speed.
    pub fn time_left(&self) -> Option<u64> {
        (self.speed > 1.0 && self.status == Status::Transferring).then(|| (self.size.saturating_sub(self.done) as f64 / self.speed) as u64)
    }
}

/// Speed over the last 2.5 seconds, smoothed so the number does not jump.
#[derive(Debug)]
pub struct SpeedMeter {
    started: Instant,
    first: u64,
    samples: VecDeque<(Instant, u64)>,
    smooth: f64,
}

impl SpeedMeter {
    const SPAN: Duration = Duration::from_millis(2500);
    const ALPHA: f64 = 0.15;

    pub fn new(now: Instant, done: u64) -> Self {
        Self { started: now, first: done, samples: VecDeque::from([(now, done)]), smooth: 0.0 }
    }

    /// Bytes per second now that `done` bytes are through.
    pub fn update(&mut self, now: Instant, done: u64) -> f64 {
        self.samples.push_back((now, done));
        while self.samples.len() > 2 && now.saturating_duration_since(self.samples[0].0) > Self::SPAN {
            self.samples.pop_front();
        }
        let (then, before) = self.samples[0];
        let seconds = now.saturating_duration_since(then).as_secs_f64();
        if seconds > 0.0 {
            let speed = done.saturating_sub(before) as f64 / seconds;
            self.smooth = if self.smooth > 0.0 { Self::ALPHA * speed + (1.0 - Self::ALPHA) * self.smooth } else { speed };
        }
        self.smooth
    }

    pub fn average(&self, now: Instant, done: u64) -> f64 {
        let seconds = now.saturating_duration_since(self.started).as_secs_f64();
        if seconds > 0.0 { done.saturating_sub(self.first) as f64 / seconds } else { 0.0 }
    }

    /// How long to wait so the average stays under `limit` bytes per second (0 = no limit), at most 30 s.
    pub fn limit_delay(&self, now: Instant, done: u64, limit: u64) -> Duration {
        if limit == 0 {
            return Duration::ZERO;
        }
        let due = done.saturating_sub(self.first) as f64 / limit as f64;
        let spent = now.saturating_duration_since(self.started).as_secs_f64();
        Duration::from_secs_f64((due - spent).clamp(0.0, 30.0))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_cancelled_transfer_stays_cancelled() {
        let mut t = Transfer::new("1".into(), Direction::Send, "a".into(), "a".into(), 10);
        assert!(t.advance(Status::Transferring) && t.started.is_some());
        assert!(t.advance(Status::Cancelled) && t.ended.is_some());
        assert!(!t.advance(Status::Completed));
        assert_eq!(t.status, Status::Cancelled);
        let mut failed = Transfer::new("2".into(), Direction::Send, "a".into(), "a".into(), 10);
        failed.advance(Status::Failed);
        assert!(failed.advance(Status::Connecting)); // "Tekrar Dene"
    }

    #[test]
    fn speed_and_time_left() {
        let start = Instant::now();
        let mut meter = SpeedMeter::new(start, 1000);
        for step in 1..=50u64 {
            meter.update(start + Duration::from_millis(step * 100), 1000 + step * 100);
        }
        let speed = meter.update(start + Duration::from_millis(5100), 1000 + 5100);
        assert!((speed - 1000.0).abs() < 1.0, "{speed}");
        assert!((meter.average(start + Duration::from_secs(5), 6000) - 1000.0).abs() < 1.0);
        let mut t = Transfer::new("1".into(), Direction::Send, "a".into(), "a".into(), 7100);
        (t.done, t.speed, t.status) = (6100, speed, Status::Transferring);
        assert!(matches!(t.time_left(), Some(0 | 1)));
    }

    #[test]
    fn the_limit_counts_only_this_attempt() {
        let start = Instant::now();
        let meter = SpeedMeter::new(start, 5000);
        assert_eq!(meter.limit_delay(start, 5000, 100), Duration::ZERO);
        assert_eq!(meter.limit_delay(start + Duration::from_secs(1), 5300, 100), Duration::from_secs(2));
        assert_eq!(meter.limit_delay(start, 1_000_000, 1), Duration::from_secs(30));
        assert_eq!(meter.limit_delay(start, 1_000_000, 0), Duration::ZERO);
    }
}
