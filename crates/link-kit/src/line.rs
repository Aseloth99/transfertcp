//! A line to one topic of the board, on a thread of its own, and what makes it die without a word: the computer slept, or has
//! another network now.

use crate::rendezvous::{Heard, Rendezvous};
use std::io;
use std::net::Ipv4Addr;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant, SystemTime};
use tokio::sync::mpsc;
use tokio::time::sleep;

/// An older note is not answered: whoever wrote it does not wait any more.
pub(crate) const FRESH: Duration = Duration::from_secs(18);
/// So many notes may wait for us. Nobody honest writes that many; what comes on top is lost.
const QUEUE: usize = 256;
/// How often we look whether the network is still the same.
pub(crate) const TICK: Duration = Duration::from_secs(5);

type Read<T> = Arc<dyn Fn(&str) -> Option<T> + Send + Sync>;

/// Brings the notes `read` makes something of, with their age.
pub(crate) struct Line<T> {
    rx: mpsc::Receiver<(T, Duration)>,
    /// The thread could not be started; since when.
    dead: Option<Instant>,
    pub stop: Arc<AtomicBool>,
    /// It stands again after a gap: something may have gone past us.
    pub missed: Arc<AtomicBool>,
    stands: Arc<AtomicBool>,
    board: Arc<dyn Rendezvous>,
    topic: String,
    read: Read<T>,
}

impl<T> Drop for Line<T> {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
    }
}

impl<T: Send + 'static> Line<T> {
    pub fn new(board: &Arc<dyn Rendezvous>, topic: &str, read: impl Fn(&str) -> Option<T> + Send + Sync + 'static) -> Line<T> {
        let mut l = Line { rx: mpsc::channel(1).1, dead: None, stop: Arc::default(), missed: Arc::default(), stands: Arc::default(), board: board.clone(), topic: topic.into(), read: Arc::new(read) };
        l.renew();
        l
    }

    /// The board can be reached: the line stands at this moment.
    pub fn stands(&self) -> bool {
        self.stands.load(Ordering::SeqCst)
    }

    /// A new one in place of one that may be dead.
    pub fn renew(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
        let (tx, rx) = mpsc::channel(QUEUE);
        self.dead = None;
        (self.rx, self.stop, self.missed, self.stands) = (rx, Arc::default(), Arc::default(), Arc::default());
        let (board, topic, read) = (self.board.clone(), self.topic.clone(), self.read.clone());
        let (stop, missed, stands) = (self.stop.clone(), self.missed.clone(), self.stands.clone());
        let work = move || {
            let mut pause = 2;
            let mut gap: Option<Instant> = None;
            while !stop.load(Ordering::SeqCst) {
                let begun = Instant::now();
                let end = board.listen(&topic, &mut |heard| {
                    match heard {
                        Heard::Open => {
                            stands.store(true, Ordering::SeqCst);
                            if gap.take().is_some_and(|since| since.elapsed() > FRESH) {
                                missed.store(true, Ordering::SeqCst);
                            }
                        }
                        Heard::Alive => {}
                        Heard::Note(text, age) => {
                            if let Some(n) = read(&text)
                                && matches!(tx.try_send((n, age)), Err(mpsc::error::TrySendError::Closed(_)))
                            {
                                return false;
                            }
                        }
                    }
                    !stop.load(Ordering::SeqCst)
                });
                gap = gap.or(Some(Instant::now()));
                if begun.elapsed() > Duration::from_secs(30) {
                    pause = 2;
                }
                if let Err(e) = end {
                    stands.store(false, Ordering::SeqCst);
                    log::debug!("link: the board: {e}");
                    let until = Instant::now() + Duration::from_secs(pause);
                    while Instant::now() < until && !stop.load(Ordering::SeqCst) {
                        std::thread::sleep(Duration::from_millis(200));
                    }
                    pause = (pause * 3).min(120);
                }
            }
        };
        if let Err(e) = std::thread::Builder::new().name("link-notes".into()).spawn(work) {
            log::error!("link: no thread: {e}");
        }
    }

    /// A new line brings the last two minutes again: the caller knows what it has seen.
    pub async fn next(&mut self) -> (T, Duration) {
        loop {
            if let Some(n) = self.rx.recv().await {
                return n;
            }
            // the thread could not be started; try again in a while (whoever waits for us may give up in between)
            if self.dead.get_or_insert_with(Instant::now).elapsed() > Duration::from_secs(30) {
                self.renew();
            }
            sleep(Duration::from_secs(1)).await;
        }
    }
}

pub(crate) async fn publish(board: &Arc<dyn Rendezvous>, topic: &str, text: &str) -> io::Result<()> {
    let mut last = io::Error::from(io::ErrorKind::TimedOut);
    for wait in [0, 1, 3] {
        sleep(Duration::from_secs(wait)).await;
        let (board, topic, text) = (board.clone(), topic.to_string(), text.to_string());
        match tokio::task::spawn_blocking(move || board.publish(&topic, &text)).await {
            Ok(Ok(())) => return Ok(()),
            // asking again would not help today
            Ok(Err(e)) if e.kind() == io::ErrorKind::QuotaExceeded => return Err(e),
            Ok(Err(e)) => last = e,
            Err(e) => last = io::Error::other(e),
        }
    }
    Err(last)
}

/// Notices that the computer slept or has other addresses now.
pub(crate) struct Watch {
    locals: fn() -> Vec<(Ipv4Addr, u8)>,
    before: Vec<(Ipv4Addr, u8)>,
    at: SystemTime,
    changed: bool,
}

fn sorted(mut l: Vec<(Ipv4Addr, u8)>) -> Vec<(Ipv4Addr, u8)> {
    l.sort();
    l
}

impl Watch {
    pub fn new(locals: fn() -> Vec<(Ipv4Addr, u8)>) -> Watch {
        Watch { locals, before: sorted(locals()), at: SystemTime::now(), changed: false }
    }

    /// Something came in: the time until now was no sleep.
    pub fn awake(&mut self) {
        self.at = SystemTime::now();
    }

    /// After waiting for `step`. Without any network it stays quiet until there is one.
    pub fn moved(&mut self, step: Duration) -> bool {
        let now = sorted((self.locals)());
        self.changed |= self.at.elapsed().unwrap_or(Duration::MAX) > step + Duration::from_secs(25) || now != self.before;
        self.at = SystemTime::now();
        if !self.changed || now.iter().all(|(ip, _)| ip.is_loopback()) {
            return false;
        }
        (self.before, self.changed) = (now, false);
        true
    }
}
