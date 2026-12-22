//! Who may hold a connection: a crowd of strangers must not keep known devices out.

use crate::job::lock;
use crate::wire::Breaker;
use std::collections::HashMap;
use std::net::Ipv4Addr;
use std::sync::Mutex;
use std::time::{Duration, Instant};

const MAX_OPEN: usize = 32;
const PER_STRANGER: usize = 4;
const PER_KNOWN: usize = 12;
const STRANGERS: usize = 16;
const KNOWN_FOR: Duration = Duration::from_secs(600);

struct Pending {
    ip: Ipv4Addr,
    since: Instant,
    /// Proved to be a trusted device: not counted among the strangers.
    trusted: bool,
    breaker: Breaker,
}

#[derive(Default)]
struct State {
    next: u64,
    /// Everybody who is connected, by ticket.
    open: usize,
    /// Those that no user or trust has let in yet.
    pending: HashMap<u64, Pending>,
    admitted: HashMap<Ipv4Addr, Instant>,
}

#[derive(Default)]
pub struct Slots(Mutex<State>);

pub struct Ticket<'a> {
    slots: &'a Slots,
    id: u64,
    ip: Ipv4Addr,
}

impl State {
    fn is_known(&self, ip: Ipv4Addr) -> bool {
        self.admitted.get(&ip).is_some_and(|at| at.elapsed() < KNOWN_FOR)
    }

    fn strangers(&self) -> impl Iterator<Item = (&u64, &Pending)> {
        self.pending.iter().filter(|(_, p)| !p.trusted && !self.is_known(p.ip))
    }

    /// Makes room among the strangers by closing the oldest connection of the address that holds the most.
    fn evict_for(&mut self, newcomer: Ipv4Addr) -> bool {
        let mut held: HashMap<Ipv4Addr, usize> = HashMap::new();
        for (_, p) in self.strangers() {
            *held.entry(p.ip).or_default() += 1;
        }
        let mine = held.get(&newcomer).copied().unwrap_or(0);
        let most = held.values().copied().max().unwrap_or(0);
        if mine >= most && mine > 0 {
            return false;
        }
        let victim = self
            .strangers()
            .filter(|(_, p)| held.get(&p.ip) == Some(&most))
            .filter(|(_, p)| most > mine + 1 || p.since.elapsed() > Duration::from_secs(1))
            .min_by_key(|(_, p)| p.since)
            .map(|(id, _)| *id);
        let Some(gone) = victim.and_then(|id| self.pending.remove(&id)) else { return false };
        gone.breaker.trip();
        true
    }
}

impl Slots {
    pub fn enter(&self, ip: Ipv4Addr, breaker: Breaker) -> Option<Ticket<'_>> {
        let mut state = lock(&self.0);
        let known = state.is_known(ip);
        let mine = state.pending.values().filter(|p| p.ip == ip).count();
        if state.open >= MAX_OPEN || mine >= if known { PER_KNOWN } else { PER_STRANGER } {
            return None;
        }
        if !known && state.strangers().count() >= STRANGERS && !state.evict_for(ip) {
            return None;
        }
        state.next += 1;
        state.open += 1;
        let id = state.next;
        state.pending.insert(id, Pending { ip, since: Instant::now(), trusted: false, breaker });
        Some(Ticket { slots: self, id, ip })
    }

    /// Half of the strangers' places are taken: handshakes must be quicker.
    pub fn is_crowded(&self) -> bool {
        lock(&self.0).strangers().count() * 2 >= STRANGERS
    }
}

impl Ticket<'_> {
    /// The connection proved a pinned certificate.
    pub fn trusted(&self) {
        if let Some(p) = lock(&self.slots.0).pending.get_mut(&self.id) {
            p.trusted = true;
        }
    }

    /// Its request goes before the user (or was decided): no longer pending. False = it was thrown out meanwhile.
    pub fn leave_pending(&self) -> bool {
        lock(&self.slots.0).pending.remove(&self.id).is_some()
    }

    pub fn admitted(&self) {
        let mut state = lock(&self.slots.0);
        state.pending.remove(&self.id);
        state.admitted.retain(|_, at| at.elapsed() < KNOWN_FOR);
        state.admitted.insert(self.ip, Instant::now());
    }
}

impl Drop for Ticket<'_> {
    fn drop(&mut self) {
        let mut state = lock(&self.slots.0);
        state.pending.remove(&self.id);
        state.open -= 1;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::wire::Wire;
    use std::net::TcpStream;
    use std::sync::Arc;

    fn breaker() -> Breaker {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let stream = TcpStream::connect(listener.local_addr().unwrap()).unwrap();
        Wire::new(stream, Duration::from_secs(1), Arc::new(|| false)).breaker().unwrap()
    }

    #[test]
    fn a_crowd_gives_way_to_a_newcomer() {
        let slots = Slots::default();
        let ip = |n| Ipv4Addr::new(10, 0, 0, n);
        let mut held = Vec::new();
        for n in 1..=4 {
            for _ in 0..4 {
                held.push(slots.enter(ip(n), breaker()).unwrap());
            }
            assert!(slots.enter(ip(n), breaker()).is_none()); // at most four each
        }
        assert!(slots.is_crowded());
        let new = slots.enter(ip(9), breaker()).unwrap(); // somebody's oldest had to go
        assert_eq!(held.iter().filter(|t| !lock(&slots.0).pending.contains_key(&t.id)).count(), 1);
        new.admitted();
        for _ in 0..12 {
            held.push(slots.enter(ip(9), breaker()).unwrap()); // known now
        }
        assert!(slots.enter(ip(9), breaker()).is_none());
        held.clear();
        drop(new);
        assert_eq!(lock(&slots.0).open, 0);
    }
}
