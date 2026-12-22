//! A transfer while it lives: its state for the window, and the user's wishes (pause, cancel) for the threads.

use crate::wire::StopCheck;
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use tt_core::errors::Failure;
use tt_core::transfer::{Direction, Status, Transfer};

/// Told with the id of every changed job.
pub type Watcher = Arc<dyn Fn(&str) + Send + Sync>;

pub fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

pub struct Job {
    pub id: String,
    state: Mutex<Transfer>,
    cancelled: AtomicBool,
    paused: AtomicBool,
    remote_paused: AtomicBool,
    /// A thread is working on it (or it is in a queue that will).
    pub busy: AtomicBool,
    /// Why the last attempt ended, for programs (the user reads `Transfer::error`).
    pub failure: Mutex<Option<Failure>>,
    watcher: Watcher,
}

impl Job {
    pub fn new(transfer: Transfer, watcher: Watcher) -> Arc<Self> {
        Arc::new(Self {
            id: transfer.id.clone(),
            state: Mutex::new(transfer),
            cancelled: AtomicBool::new(false),
            paused: AtomicBool::new(false),
            remote_paused: AtomicBool::new(false),
            busy: AtomicBool::new(false),
            failure: Mutex::default(),
            watcher,
        })
    }

    pub fn snapshot(&self) -> Transfer {
        lock(&self.state).clone()
    }

    pub fn read<T>(&self, read: impl FnOnce(&Transfer) -> T) -> T {
        read(&lock(&self.state))
    }

    pub fn update<T>(&self, change: impl FnOnce(&mut Transfer) -> T) -> T {
        let result = change(&mut lock(&self.state));
        (self.watcher)(&self.id);
        result
    }

    pub fn cancel(&self) {
        self.cancelled.store(true, Ordering::SeqCst);
        // A working thread says goodbye first and then settles the state itself.
        if !self.busy.load(Ordering::SeqCst) {
            self.finish(Status::Cancelled, None);
        }
    }

    pub fn is_cancelled(&self) -> bool {
        self.cancelled.load(Ordering::SeqCst)
    }

    /// The user's pause button.
    pub fn set_paused(&self, paused: bool) {
        self.paused.store(paused, Ordering::SeqCst);
        self.show_pause();
    }

    pub fn wants_pause(&self) -> bool {
        self.paused.load(Ordering::SeqCst)
    }

    pub fn set_remote_paused(&self, paused: bool) {
        if self.remote_paused.swap(paused, Ordering::SeqCst) != paused {
            self.show_pause();
        }
    }

    pub fn is_remote_paused(&self) -> bool {
        self.remote_paused.load(Ordering::SeqCst)
    }

    fn show_pause(&self) {
        let stopped = self.wants_pause() || self.is_remote_paused();
        self.update(|t| match (t.status, stopped) {
            (Status::Transferring, true) => {
                t.status = Status::Paused;
                t.speed = 0.0;
            }
            (Status::Paused, false) => t.status = Status::Transferring,
            _ => {}
        });
    }

    /// Bytes are moving (or waiting for a pause to end).
    pub fn begin(&self, resumed_from: u64) {
        self.update(|t| {
            t.awaiting_acceptance = false;
            t.queued = false;
            t.error = None;
            (t.done, t.resumed_from) = (resumed_from, resumed_from);
            t.advance(Status::Transferring)
        });
        self.show_pause();
    }

    pub fn finish(&self, status: Status, error: Option<String>) -> bool {
        self.remote_paused.store(false, Ordering::SeqCst);
        self.update(|t| {
            let changed = t.advance(status);
            if changed {
                t.speed = 0.0;
                t.error = error;
                if status == Status::Completed {
                    t.done = t.size;
                }
            }
            changed
        })
    }

    /// Back to the start of the line for another try.
    pub fn reopen(&self) {
        self.cancelled.store(false, Ordering::SeqCst);
        self.paused.store(false, Ordering::SeqCst);
        self.remote_paused.store(false, Ordering::SeqCst);
        *lock(&self.failure) = None;
        self.update(|t| {
            t.status = Status::Pending;
            (t.error, t.ended, t.speed, t.retry) = (None, None, 0.0, 0);
            (t.cancelled_by_receiver, t.verified, t.awaiting_acceptance) = (false, false, false);
        });
    }

    /// Ends every wait of this job's connection when it is cancelled or the program closes.
    pub fn stop_check(self: &Arc<Self>, closing: &Arc<AtomicBool>) -> StopCheck {
        let (job, closing) = (self.clone(), closing.clone());
        Arc::new(move || job.is_cancelled() || closing.load(Ordering::SeqCst))
    }
}

/// The jobs, and their ids in the order they came.
type ById = (HashMap<String, Arc<Job>>, Vec<String>);

/// Every job the window can show, in the order they came.
#[derive(Default)]
pub struct Jobs {
    inner: Mutex<ById>,
}

impl Jobs {
    pub fn add(&self, job: Arc<Job>) {
        let mut inner = lock(&self.inner);
        if inner.0.insert(job.id.clone(), job.clone()).is_none() {
            inner.1.push(job.id.clone());
        }
    }

    pub fn get(&self, id: &str) -> Option<Arc<Job>> {
        lock(&self.inner).0.get(id).cloned()
    }

    pub fn all(&self) -> Vec<Arc<Job>> {
        let inner = lock(&self.inner);
        inner.1.iter().filter_map(|id| inner.0.get(id).cloned()).collect()
    }

    /// Takes finished jobs off the list; running ones stay.
    pub fn remove(&self, ids: &[String]) {
        let mut inner = lock(&self.inner);
        let gone: Vec<&String> = ids.iter().filter(|id| inner.0.get(*id).is_some_and(|j| !j.busy.load(Ordering::SeqCst))).collect();
        for id in &gone {
            inner.0.remove(*id);
        }
        let (jobs, order) = &mut *inner;
        order.retain(|id| jobs.contains_key(id));
    }

    pub fn active(&self, direction: Option<Direction>) -> usize {
        self.all().iter().filter(|j| j.read(|t| t.status.is_active() && t.status != Status::Waiting && direction.is_none_or(|d| d == t.direction))).count()
    }
}
