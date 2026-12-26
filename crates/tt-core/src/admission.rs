//! The gate for everything that comes in: who sends (identity + proven certificate), what they send, and whether the
//! user has to be asked. Rules of 1.x (docs/transfertcp1_spec.md, section 5). Nothing reaches the disk before a yes.

use crate::names::{clean_display_name, is_executable, name_key, offer_name, split_relative, target_components};
use crate::protocol::{FileInfo, Offer, OfferItem};
use crate::trust::{Record, TrustList, Update};
use chrono::Utc;
use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

pub const ASK_TIMEOUT: Duration = Duration::from_secs(120);
const DECLINE_MEMORY: Duration = Duration::from_secs(60);
const IP_COOLDOWN: Duration = Duration::from_secs(30);
const OFFER_IDLE: Duration = Duration::from_secs(30 * 60);
const FOLDER_WINDOW: Duration = Duration::from_secs(2 * 3600);
const FILE_WINDOW: Duration = Duration::from_secs(60);
const WINDOW_MORE_FILES: u64 = 5;
const WINDOW_BYTES: u64 = 2 * 1024 * 1024 * 1024;
const FOLDER_MAX_FILES: u64 = 100_000;
const MAX_GRANTS: usize = 256;
const MAX_QUESTIONS: usize = 3;
const ABANDON_LIMIT: usize = 3;
const ABANDON_SPAN: Duration = Duration::from_secs(60);
const MAX_WAITING_PER_IP: usize = 10;
const MAX_WAITING_STRANGERS: usize = 20;
/// How often "last seen" of a trusted record is written at most.
pub const TOUCH_SECONDS: i64 = 600;

pub const DECLINED: &str = "Alıcı gönderimi kabul etmedi.";
pub const UNANSWERED: &str = "Alıcı gönderime yanıt vermedi.";
pub const OUTSIDE_OFFER: &str = "Dosya alıcının kabul ettiği gönderimde yok.";
pub const TARGET_ESCAPE: &str = "Dosyanın hedef yolu indirme klasörünün dışına çıkıyor.";
/// Reasons a sender shows as they are; any other text from a receiver becomes `DECLINED`.
pub const DECLINE_REASONS: [&str; 3] = [DECLINED, UNANSWERED, OUTSIDE_OFFER];

/// The connected sender: what it claims and the certificate it proved (encrypted session only).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Peer {
    /// The announced name, cleaned; may be empty.
    pub announced: String,
    /// The name to show.
    pub name: String,
    pub ip: String,
    pub fingerprint: String,
    pub cert: Option<String>,
    /// We ask for encryption, this device has it turned off: what it sends can be read on the way, and nothing proves
    /// who it is.
    pub plain: bool,
}

/// Permissions belong to the proven certificate, or without one to fingerprint + address.
pub type Identity = (String, String);

impl Peer {
    pub fn new(name: &str, ip: &str, fingerprint: Option<&str>, cert: Option<&str>) -> Self {
        let announced = clean_display_name(name);
        Self {
            name: if announced.is_empty() { ip.into() } else { announced.clone() },
            announced,
            ip: ip.into(),
            fingerprint: fingerprint.filter(|f| !f.is_empty()).map_or_else(|| format!("legacy:{ip}"), str::to_lowercase),
            cert: cert.filter(|c| !c.is_empty()).map(str::to_lowercase),
            plain: false,
        }
    }

    pub fn unencrypted(mut self, plain: bool) -> Self {
        self.plain = plain && self.cert.is_none();
        self
    }

    /// A yes to an encrypted transfer is not one to an unencrypted one.
    pub fn identity(&self) -> Identity {
        let proof = self.cert.clone().unwrap_or_else(|| format!("{}:{}", if self.plain { "plain" } else { "ip" }, self.ip));
        (self.fingerprint.clone(), proof)
    }

    /// The key for what is kept about its files (half-received ones, a folder sync's journal): it does not depend on
    /// our own setting.
    pub fn origin(&self) -> Identity {
        (self.fingerprint.clone(), self.cert.clone().unwrap_or_else(|| format!("ip:{}", self.ip)))
    }

    /// Was this permission given to this device? When either side turns encryption on or off in the middle, what was
    /// accepted from an unproven device at this address still counts: nobody there could be told apart anyway. One given
    /// to a proven device counts only for the same proof.
    pub fn holds(&self, permission: &Identity) -> bool {
        let unproven = |kind: &str| permission.1 == format!("{kind}:{}", self.ip);
        *permission == self.identity() || (permission.0 == self.fingerprint && (unproven("ip") || unproven("plain")))
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PeerState {
    Verified,
    /// Trusted record without a pin, at its recorded address.
    Legacy,
    /// Trusted record without a pin, at another address.
    Moved,
    Unknown,
    /// Another device was trusted at this address.
    Mismatch,
    CertChanged,
    /// The record has a pin, this connection did not prove it.
    Unverified,
}

impl PeerState {
    pub const fn name(self) -> &'static str {
        match self {
            PeerState::Verified => "verified",
            PeerState::Legacy => "legacy",
            PeerState::Moved => "moved",
            PeerState::Unknown => "unknown",
            PeerState::Mismatch => "mismatch",
            PeerState::CertChanged => "cert_changed",
            PeerState::Unverified => "unverified",
        }
    }

    /// The question shows an identity warning.
    pub const fn warns(self) -> bool {
        matches!(self, PeerState::CertChanged | PeerState::Unverified | PeerState::Mismatch | PeerState::Moved)
    }
}

pub fn identify(list: &TrustList, peer: &Peer) -> (PeerState, Option<Record>) {
    let Some(record) = list.find(&peer.fingerprint) else {
        let taken = list.find_by_ip(&peer.ip).is_some_and(|r| r.fingerprint() != peer.fingerprint);
        return (if taken { PeerState::Mismatch } else { PeerState::Unknown }, None);
    };
    let state = match (record.pin(), &peer.cert) {
        (Some(pin), Some(cert)) if pin == *cert => PeerState::Verified,
        (Some(_), Some(_)) => PeerState::CertChanged,
        (Some(_), None) => PeerState::Unverified,
        (None, _) if record.ip() != peer.ip => PeerState::Moved,
        (None, _) => PeerState::Legacy,
    };
    (state, Some(record.clone()))
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RequestKind {
    Offer,
    File,
    Text,
}

/// One top-level name in a question. A folder without an offer has no known size.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Item {
    pub name: String,
    pub size: Option<u64>,
    pub files: u64,
    pub folder: bool,
}

#[derive(Debug, Clone)]
pub struct Request {
    pub kind: RequestKind,
    batch: String,
    pub items: Vec<Item>,
    pub total_files: u64,
    pub total_bytes: Option<u64>,
    pub sync: bool,
    offer_id: Option<String>,
    transfer_id: String,
    size: u64,
    top: String,
    in_folder: bool,
    target: String,
    name_consistent: bool,
    grant_files: u64,
}

impl Request {
    fn blank(kind: RequestKind, batch: String) -> Self {
        Self {
            kind,
            batch,
            items: Vec::new(),
            total_files: 0,
            total_bytes: None,
            sync: false,
            offer_id: None,
            transfer_id: String::new(),
            size: 0,
            top: String::new(),
            in_folder: false,
            target: String::new(),
            name_consistent: true,
            grant_files: 0,
        }
    }

    pub fn offer(offer: &Offer) -> Self {
        let items = offer
            .items
            .iter()
            .map(|OfferItem { name, size, files, folder }| Item { name: offer_name(name, *folder), size: Some(*size), files: *files, folder: *folder })
            .collect();
        Self {
            items,
            total_files: offer.total_files,
            total_bytes: Some(offer.total_bytes),
            sync: offer.sync,
            offer_id: Some(offer.offer_id.clone()),
            ..Self::blank(RequestKind::Offer, format!("offer:{}", offer.offer_id))
        }
    }

    pub fn file(info: &FileInfo) -> Self {
        let relative = info.relative_path.as_deref();
        let parts = target_components(relative, &info.filename);
        let in_folder = parts.len() > 1;
        // A single file either has no relative path or its own name there ("notes.txt" cannot be saved as "setup.exe").
        let name_consistent =
            split_relative(relative).is_empty() || (!in_folder && parts == target_components(None, &info.filename));
        let announced = info.folder_total.filter(|t| in_folder && *t > 0).map(i64::unsigned_abs);
        let item = Item {
            name: parts[0].clone(),
            size: (!in_folder).then_some(info.filesize),
            files: announced.unwrap_or(1).min(FOLDER_MAX_FILES),
            folder: in_folder,
        };
        let (batch, grant_files) = match (&info.offer_id, &info.folder_id) {
            (Some(offer), _) if !offer.is_empty() => (format!("offer:{offer}"), 0),
            (_, Some(folder)) if in_folder && !folder.is_empty() => {
                (format!("folder:{folder}"), announced.unwrap_or(WINDOW_MORE_FILES + 1).min(FOLDER_MAX_FILES))
            }
            _ => ("legacy".into(), WINDOW_MORE_FILES + 1),
        };
        Self {
            total_files: item.files,
            total_bytes: item.size,
            offer_id: info.offer_id.clone().filter(|o| !o.is_empty()),
            transfer_id: info.transfer_id.clone(),
            size: info.filesize,
            top: item.name.clone(),
            items: vec![item],
            in_folder,
            target: parts.join("/"),
            name_consistent,
            grant_files,
            ..Self::blank(RequestKind::File, batch)
        }
    }

    pub fn text(message_id: &str, chars: usize) -> Self {
        Self { size: chars as u64, ..Self::blank(RequestKind::Text, format!("text:{message_id}")) }
    }
}

/// What saying yes to a sender without offers (1.0) also lets through.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GrantNote {
    /// This many more files of the same folder.
    Folder(u64),
    /// This many more single files within this many seconds.
    Window(u64, u64),
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Answer {
    Open,
    Yes { always: bool },
    No,
    /// Time ran out or the sender gave up.
    Expired,
}

/// The question the user sees. Answered once; an expired one closes its window.
#[derive(Debug)]
pub struct Question {
    pub peer: Peer,
    pub state: PeerState,
    /// The name on the trusted list, when this device is (or says it is) one of them.
    pub known: Option<String>,
    pub kind: RequestKind,
    pub items: Vec<Item>,
    pub total_files: u64,
    pub total_bytes: Option<u64>,
    pub sync: bool,
    pub grant_note: Option<GrantNote>,
    /// "Always accept from this device" can be ticked.
    always: bool,
    answer: Mutex<Answer>,
    changed: Condvar,
}

impl Question {
    fn new(peer: &Peer, state: PeerState, record: Option<&Record>, request: &Request) -> Self {
        // It makes sense for a proven certificate; without encryption only for the address the device is known at.
        let always = if peer.plain {
            state != PeerState::Mismatch && record.is_none_or(|r| r.ip() == peer.ip)
        } else {
            peer.cert.is_some() && state != PeerState::Unverified
        };
        let grant_note = (request.kind == RequestKind::File && request.offer_id.is_none()).then(|| {
            let more = request.grant_files.saturating_sub(1);
            if request.batch.starts_with("folder:") { GrantNote::Folder(more) } else { GrantNote::Window(more, FILE_WINDOW.as_secs()) }
        });
        Self {
            peer: peer.clone(),
            state,
            known: record.map(|r| r.name().to_string()),
            kind: request.kind,
            items: request.items.clone(),
            total_files: request.total_files,
            total_bytes: request.total_bytes,
            sync: request.sync,
            grant_note,
            always,
            answer: Mutex::new(Answer::Open),
            changed: Condvar::new(),
        }
    }

    /// The name for the title: the one on the list, unless there is a doubt that it is this device.
    pub fn name(&self) -> &str {
        self.known.as_deref().filter(|k| !k.is_empty() && !self.state.warns()).unwrap_or(&self.peer.name)
    }

    /// The name it gives itself, when the title shows another one.
    pub fn announced(&self) -> Option<&str> {
        Some(self.peer.announced.as_str()).filter(|a| !a.is_empty() && *a != self.name())
    }

    pub fn offers_always(&self) -> bool {
        self.always
    }

    fn settle(&self, answer: Answer) {
        let mut slot = lock(&self.answer);
        if *slot == Answer::Open {
            *slot = answer;
            self.changed.notify_all();
        }
    }

    pub fn answer(&self, accept: bool, always: bool) {
        self.settle(if accept { Answer::Yes { always: always && self.offers_always() } } else { Answer::No });
    }

    pub fn expire(&self) {
        self.settle(Answer::Expired);
    }

    pub fn is_open(&self) -> bool {
        *lock(&self.answer) == Answer::Open
    }

    fn wait(&self, step: Duration) -> Answer {
        let slot = lock(&self.answer);
        if *slot != Answer::Open {
            return *slot;
        }
        *self.changed.wait_timeout(slot, step).unwrap_or_else(PoisonError::into_inner).0
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Decision {
    Accept,
    Reject(&'static str),
}

impl Decision {
    pub fn accepted(&self) -> bool {
        *self == Decision::Accept
    }
}

/// Where the trusted list lives.
pub trait TrustBook: Send + Sync {
    fn read(&self) -> TrustList;
    /// Runs the change and writes the file when it returns true. False: the list could not be read or written.
    fn change(&self, edit: &mut dyn FnMut(&mut TrustList) -> bool) -> bool;
}

/// Shows questions. `closed` is called for every question that was shown, however it ended.
pub trait Asker: Send + Sync {
    /// False: there is nobody to ask.
    fn ask(&self, question: &Arc<Question>) -> bool;
    fn closed(&self, _question: &Question) {}
}

struct OfferGrant {
    identity: Identity,
    files: HashMap<String, Vec<u64>>,
    /// name → (files left, bytes left)
    folders: HashMap<String, (u64, u64)>,
    /// 1.x adds up files of the same name from different places: name → (files left, bytes left)
    same_name: HashMap<String, (u64, u64)>,
    seen: HashMap<String, (String, u64)>,
    finished: HashSet<String>,
    last_used: Instant,
}

impl OfferGrant {
    fn new(identity: Identity, request: &Request, now: Instant) -> Self {
        let mut grant = Self {
            identity,
            files: HashMap::new(),
            folders: HashMap::new(),
            same_name: HashMap::new(),
            seen: HashMap::new(),
            finished: HashSet::new(),
            last_used: now,
        };
        for item in &request.items {
            let (key, size) = (name_key(&item.name), item.size.unwrap_or(0));
            if item.folder || item.files > 1 {
                let budget = if item.folder { &mut grant.folders } else { &mut grant.same_name };
                let left = budget.entry(key).or_default();
                *left = (left.0 + item.files, left.1.saturating_add(size));
            } else {
                grant.files.entry(key).or_default().push(size);
            }
        }
        grant
    }

    fn take(&mut self, request: &Request) -> bool {
        let id = &request.transfer_id;
        let this = (name_key(&request.target), request.size);
        if self.finished.contains(id) {
            return false;
        }
        if let Some(before) = self.seen.get(id) {
            return *before == this; // a retry of the same file
        }
        let top = name_key(&request.top);
        let spend = |left: &mut (u64, u64)| {
            let fits = left.0 >= 1 && request.size <= left.1;
            if fits {
                *left = (left.0 - 1, left.1 - request.size);
            }
            fits
        };
        let fits = if request.in_folder {
            self.folders.get_mut(&top).is_some_and(spend)
        } else if !request.name_consistent {
            false
        } else if let Some((sizes, at)) =
            self.files.get_mut(&top).and_then(|sizes| sizes.iter().position(|s| *s == request.size).map(|at| (sizes, at)))
        {
            sizes.swap_remove(at);
            true
        } else {
            self.same_name.get_mut(&top).is_some_and(spend)
        };
        if !fits {
            return false;
        }
        self.seen.insert(id.clone(), this);
        true
    }
}

/// After a yes to a sender without offers: a fixed time, a number of files, for folders one top folder.
struct WindowGrant {
    top: Option<String>,
    files_left: u64,
    bytes_left: Option<u64>,
    expires: Instant,
    seen: HashMap<String, (String, u64)>,
    finished: HashSet<String>,
}

impl WindowGrant {
    fn take(&mut self, request: &Request) -> bool {
        if self.finished.contains(&request.transfer_id) {
            return false;
        }
        let this = (name_key(&request.target), request.size);
        if let Some(before) = self.seen.get(&request.transfer_id) {
            return *before == this;
        }
        let fits = match &self.top {
            Some(top) => request.in_folder && name_key(&request.top) == *top,
            None => !request.in_folder && !is_executable(&request.target) && self.bytes_left.is_none_or(|b| request.size <= b),
        };
        if self.files_left == 0 || !fits {
            return false;
        }
        self.files_left -= 1;
        self.bytes_left = self.bytes_left.map(|b| b.saturating_sub(request.size));
        self.seen.insert(request.transfer_id.clone(), this);
        true
    }
}

#[derive(Default)]
struct State {
    offers: HashMap<String, OfferGrant>,
    windows: HashMap<(Identity, String), WindowGrant>,
    declined: HashMap<(Identity, String), Instant>,
    cooldown: HashMap<String, Instant>,
    turns: HashMap<String, Arc<Mutex<()>>>,
    waiting: HashMap<String, usize>,
    waiting_strangers: usize,
    abandons: HashMap<String, Vec<Instant>>,
    open_strangers: usize,
    open_known: usize,
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(PoisonError::into_inner)
}

/// How the server helps while the user thinks.
pub struct Waiting<'a> {
    /// False: the sender gave up.
    pub alive: &'a mut dyn FnMut() -> bool,
    /// Called once before the wait begins; false = the connection was thrown out meanwhile.
    pub begin: &'a mut dyn FnMut() -> bool,
}

pub struct Gate {
    trust: Arc<dyn TrustBook>,
    asker: Arc<dyn Asker>,
    state: Mutex<State>,
    ask_timeout: Duration,
    /// Tests move the clock forward.
    skew: Mutex<Duration>,
}

impl Gate {
    pub fn new(trust: Arc<dyn TrustBook>, asker: Arc<dyn Asker>) -> Self {
        Self { trust, asker, state: Mutex::default(), ask_timeout: ASK_TIMEOUT, skew: Mutex::default() }
    }

    pub fn with_timeout(mut self, timeout: Duration) -> Self {
        self.ask_timeout = timeout;
        self
    }

    fn now(&self) -> Instant {
        Instant::now() + *lock(&self.skew)
    }

    /// Decides about one request, asking the user when needed (blocks up to the ask limit).
    pub fn decide(&self, peer: &Peer, request: &Request, accept_anyone: bool, waiting: Waiting) -> Decision {
        if accept_anyone {
            let (state, record) = identify(&self.trust.read(), peer);
            if record.is_none() {
                self.trust_peer(peer, &peer.announced, true, Some(false), TOUCH_SECONDS);
            } else {
                self.touch(peer, state);
            }
            if request.kind == RequestKind::Offer {
                self.grant(peer, request);
            }
            return Decision::Accept;
        }
        let (state, record) = identify(&self.trust.read(), peer);
        if let Some(decision) = self.automatic(peer, request, state, record.as_ref()) {
            return decision;
        }
        let stranger = state != PeerState::Verified;
        let turn = {
            let mut s = lock(&self.state);
            let mine = s.waiting.get(&peer.ip).copied().unwrap_or(0);
            if mine >= MAX_WAITING_PER_IP || (stranger && s.waiting_strangers >= MAX_WAITING_STRANGERS) {
                return Decision::Reject(DECLINED);
            }
            s.waiting.insert(peer.ip.clone(), mine + 1);
            s.waiting_strangers += usize::from(stranger);
            if s.turns.len() > 4 * MAX_GRANTS {
                s.turns.retain(|_, turn| Arc::strong_count(turn) > 1);
            }
            s.turns.entry(peer.ip.clone()).or_default().clone()
        };
        let decision = if (waiting.begin)() {
            let _turn = lock(&turn);
            self.ask(peer, request, waiting.alive)
        } else {
            Decision::Reject(DECLINED)
        };
        let mut s = lock(&self.state);
        match s.waiting.get_mut(&peer.ip) {
            Some(count) if *count > 1 => *count -= 1,
            _ => {
                s.waiting.remove(&peer.ip);
            }
        }
        s.waiting_strangers -= usize::from(stranger);
        decision
    }

    fn automatic(&self, peer: &Peer, request: &Request, state: PeerState, record: Option<&Record>) -> Option<Decision> {
        if let Some(decision) = self.use_grant(peer, request) {
            if decision.accepted() {
                self.touch(peer, state);
            }
            return Some(decision);
        }
        let plain = peer.plain && record.is_some_and(|r| r.plain_from() == peer.ip);
        if (state == PeerState::Verified || plain) && record.is_some_and(Record::auto_accept) {
            self.touch(peer, state);
            if request.kind == RequestKind::Offer {
                self.grant(peer, request); // the files stay within the offer
            }
            return Some(Decision::Accept);
        }
        let now = self.now();
        let s = lock(&self.state);
        let refused = s.declined.get(&(peer.identity(), request.batch.clone())).is_some_and(|until| now < *until);
        let cooling = s.cooldown.get(&peer.ip).is_some_and(|until| now < *until);
        (refused || cooling).then_some(Decision::Reject(DECLINED))
    }

    fn ask(&self, peer: &Peer, request: &Request, alive: &mut dyn FnMut() -> bool) -> Decision {
        // Things may have changed while another question of the same address was open.
        let (state, record) = identify(&self.trust.read(), peer);
        if let Some(decision) = self.automatic(peer, request, state, record.as_ref()) {
            return decision;
        }
        if !alive() {
            return Decision::Reject(DECLINED);
        }
        // Strangers cannot use up the questions of known devices.
        let known = state == PeerState::Verified;
        {
            let mut s = lock(&self.state);
            let open = if known { &mut s.open_known } else { &mut s.open_strangers };
            if *open >= MAX_QUESTIONS {
                return Decision::Reject(DECLINED);
            }
            *open += 1;
        }
        let decision = self.ask_open(peer, request, state, record.as_ref(), alive);
        let mut s = lock(&self.state);
        if known {
            s.open_known -= 1;
        } else {
            s.open_strangers -= 1;
        }
        decision
    }

    fn ask_open(&self, peer: &Peer, request: &Request, state: PeerState, record: Option<&Record>, alive: &mut dyn FnMut() -> bool) -> Decision {
        let question = Arc::new(Question::new(peer, state, record, request));
        if !self.asker.ask(&question) {
            return Decision::Reject(DECLINED);
        }
        let deadline = Instant::now() + self.ask_timeout;
        let answer = loop {
            match question.wait(Duration::from_millis(250)) {
                Answer::Open => {}
                answer => break answer,
            }
            if !alive() {
                question.expire();
                self.asker.closed(&question);
                self.note_abandon(peer);
                return Decision::Reject(DECLINED); // not a "no": not remembered
            }
            if Instant::now() >= deadline {
                question.expire();
                self.asker.closed(&question);
                self.remember_decline(peer, request);
                return Decision::Reject(UNANSWERED);
            }
        };
        self.asker.closed(&question);
        match answer {
            Answer::Yes { always } => {
                self.apply_approval(peer, state, always);
                self.grant(peer, request);
                Decision::Accept
            }
            Answer::No => {
                self.remember_decline(peer, request);
                Decision::Reject(DECLINED)
            }
            Answer::Open | Answer::Expired => Decision::Reject(DECLINED),
        }
    }

    // ---- permissions

    fn prune(s: &mut State, now: Instant) {
        s.offers.retain(|_, g| now.saturating_duration_since(g.last_used) <= OFFER_IDLE);
        s.windows.retain(|_, g| now < g.expires);
        s.declined.retain(|_, until| now < *until);
        s.cooldown.retain(|_, until| now < *until);
        while s.offers.len() >= MAX_GRANTS {
            let Some(oldest) = s.offers.iter().min_by_key(|(_, g)| g.last_used).map(|(k, _)| k.clone()) else { break };
            s.offers.remove(&oldest);
        }
        while s.windows.len() >= MAX_GRANTS {
            let Some(oldest) = s.windows.iter().min_by_key(|(_, g)| g.expires).map(|(k, _)| k.clone()) else { break };
            s.windows.remove(&oldest);
        }
    }

    fn grant(&self, peer: &Peer, request: &Request) {
        let now = self.now();
        let mut s = lock(&self.state);
        Self::prune(&mut s, now);
        match (request.kind, &request.offer_id) {
            (RequestKind::Offer, Some(id)) => {
                s.offers.insert(id.clone(), OfferGrant::new(peer.identity(), request, now));
            }
            (RequestKind::File, _) => {
                let folder = request.batch.starts_with("folder:");
                let mut grant = WindowGrant {
                    top: folder.then(|| name_key(&request.top)),
                    files_left: request.grant_files.saturating_sub(1),
                    bytes_left: (!folder).then_some(WINDOW_BYTES),
                    expires: now + if folder { FOLDER_WINDOW } else { FILE_WINDOW },
                    seen: HashMap::new(),
                    finished: HashSet::new(),
                };
                grant.seen.insert(request.transfer_id.clone(), (name_key(&request.target), request.size));
                s.windows.insert((peer.identity(), Self::window_key(request)), grant);
            }
            _ => {}
        }
    }

    fn window_key(request: &Request) -> String {
        if request.batch.starts_with("folder:") { request.batch.clone() } else { "legacy".into() }
    }

    /// Yes / no from a permission given before; `None` = no permission, decide normally.
    fn use_grant(&self, peer: &Peer, request: &Request) -> Option<Decision> {
        if request.kind != RequestKind::File {
            return None;
        }
        let now = self.now();
        let mut s = lock(&self.state);
        Self::prune(&mut s, now);
        if let Some(grant) = request.offer_id.as_ref().and_then(|id| s.offers.get_mut(id)) {
            if !peer.holds(&grant.identity) || !grant.take(request) {
                return Some(Decision::Reject(OUTSIDE_OFFER));
            }
            grant.last_used = now;
            return Some(Decision::Accept);
        }
        let window = s.windows.get_mut(&(peer.identity(), Self::window_key(request)))?;
        window.take(request).then_some(Decision::Accept)
    }

    /// A transfer finished: its id cannot be used again with the same permission.
    pub fn finish(&self, peer: &Peer, offer_id: Option<&str>, transfer_id: &str) {
        let mut s = lock(&self.state);
        if let Some(grant) = offer_id.and_then(|id| s.offers.get_mut(id)) {
            if peer.holds(&grant.identity) {
                grant.finished.insert(transfer_id.into());
            }
            return;
        }
        for ((owner, _), window) in &mut s.windows {
            if peer.holds(owner) && window.seen.contains_key(transfer_id) {
                window.finished.insert(transfer_id.into());
            }
        }
    }

    /// True when this peer's accepted offer is still open (folder sync questions are answered only then).
    pub fn holds_offer(&self, peer: &Peer, offer_id: &str) -> bool {
        lock(&self.state).offers.get(offer_id).is_some_and(|g| peer.holds(&g.identity))
    }

    /// The device was removed or must be asked again: its permissions end now.
    pub fn forget(&self, fingerprint: &str) {
        let fp = fingerprint.to_lowercase();
        let mut s = lock(&self.state);
        s.offers.retain(|_, g| g.identity.0 != fp);
        s.windows.retain(|(owner, _), _| owner.0 != fp);
    }

    fn remember_decline(&self, peer: &Peer, request: &Request) {
        let now = self.now();
        let mut s = lock(&self.state);
        s.declined.insert((peer.identity(), request.batch.clone()), now + DECLINE_MEMORY);
        s.cooldown.insert(peer.ip.clone(), now + IP_COOLDOWN);
    }

    fn note_abandon(&self, peer: &Peer) {
        let now = self.now();
        let mut s = lock(&self.state);
        s.abandons.retain(|_, times| times.last().is_some_and(|t| now.saturating_duration_since(*t) < ABANDON_SPAN));
        let times = s.abandons.entry(peer.ip.clone()).or_default();
        times.retain(|t| now.saturating_duration_since(*t) < ABANDON_SPAN);
        times.push(now);
        if times.len() >= ABANDON_LIMIT {
            s.abandons.remove(&peer.ip);
            let until = s.cooldown.entry(peer.ip.clone()).or_insert(now);
            *until = (*until).max(now + ABANDON_SPAN);
        }
    }

    // ---- the trusted list

    fn trust_peer(&self, peer: &Peer, name: &str, with_cert: bool, auto_accept: Option<bool>, touch: i64) {
        let cert = peer.cert.as_deref().filter(|_| with_cert);
        self.trust.change(&mut |list| {
            let update = Update { fingerprint: &peer.fingerprint, name, ip: &peer.ip, cert, auto_accept, touch_seconds: touch };
            list.trust(&update, Utc::now())
        });
    }

    /// Address and "last seen" of a device that proved its pin; the name never changes without the user.
    fn touch(&self, peer: &Peer, state: PeerState) {
        if state == PeerState::Verified {
            self.trust_peer(peer, "", false, None, TOUCH_SECONDS);
        }
    }

    fn apply_approval(&self, peer: &Peer, state: PeerState, always: bool) {
        let proven = peer.cert.is_some();
        if peer.plain && always {
            self.trust.change(&mut |list| {
                if list.find(&peer.fingerprint).is_none() {
                    let new = Update { fingerprint: &peer.fingerprint, name: &peer.announced, ip: &peer.ip, ..Default::default() };
                    list.trust(&new, Utc::now());
                }
                list.take_plain_from(&peer.fingerprint, &peer.ip)
            });
            return;
        }
        match state {
            PeerState::Unknown | PeerState::Mismatch => self.trust_peer(peer, &peer.announced, proven, Some(always && proven), 0),
            _ if !proven => {}
            PeerState::Verified => self.trust_peer(peer, "", false, Some(always), 0),
            PeerState::Legacy => self.trust_peer(peer, "", true, Some(always), 0),
            PeerState::Moved | PeerState::CertChanged if always => {
                if let Some(cert) = peer.cert.as_deref().filter(|_| state == PeerState::CertChanged) {
                    self.trust.change(&mut |list| list.repin(&peer.fingerprint, cert, None, Utc::now()));
                }
                self.trust_peer(peer, &peer.announced, true, Some(true), 0);
            }
            _ => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicUsize, Ordering};

    #[derive(Default)]
    struct Book(Mutex<TrustList>);
    impl TrustBook for Book {
        fn read(&self) -> TrustList {
            lock(&self.0).clone()
        }
        fn change(&self, edit: &mut dyn FnMut(&mut TrustList) -> bool) -> bool {
            edit(&mut lock(&self.0));
            true
        }
    }

    /// Answers every question at once: Some((accept, always)) or leaves it open.
    struct Auto {
        answer: Mutex<Option<(bool, bool)>>,
        asked: AtomicUsize,
        last: Mutex<Option<Arc<Question>>>,
    }
    impl Asker for Auto {
        fn ask(&self, question: &Arc<Question>) -> bool {
            self.asked.fetch_add(1, Ordering::SeqCst);
            *lock(&self.last) = Some(question.clone());
            if let Some((accept, always)) = *lock(&self.answer) {
                question.answer(accept, always);
            }
            true
        }
    }

    struct Bench {
        gate: Gate,
        book: Arc<Book>,
        user: Arc<Auto>,
    }

    impl Bench {
        fn new(answer: Option<(bool, bool)>) -> Self {
            let book = Arc::new(Book::default());
            let user = Arc::new(Auto { answer: Mutex::new(answer), asked: AtomicUsize::new(0), last: Mutex::default() });
            let gate = Gate::new(book.clone(), user.clone()).with_timeout(Duration::from_millis(300));
            Self { gate, book, user }
        }
        fn decide(&self, peer: &Peer, request: &Request) -> Decision {
            self.gate.decide(peer, request, false, Waiting { alive: &mut || true, begin: &mut || true })
        }
        fn asked(&self) -> usize {
            self.user.asked.load(Ordering::SeqCst)
        }
        fn later(&self, by: Duration) {
            *lock(&self.gate.skew) += by;
        }
        fn record(&self, fp: &str) -> Option<Record> {
            self.book.read().find(fp).cloned()
        }
        fn trust(&self, fp: &str, ip: &str, cert: Option<&str>, auto: bool) {
            self.book.change(&mut |l| {
                l.trust(&Update { fingerprint: fp, name: "Kayıtlı", ip, cert, auto_accept: Some(auto), touch_seconds: 0 }, Utc::now())
            });
        }
    }

    fn peer(cert: Option<&str>) -> Peer {
        Peer::new("Ali PC", "10.0.0.5", Some("AB"), cert)
    }

    fn file(id: &str, name: &str, size: u64) -> FileInfo {
        FileInfo { transfer_id: id.into(), filename: name.into(), filesize: size, ..Default::default() }
    }

    fn in_folder(id: &str, path: &str, size: u64, total: i64) -> FileInfo {
        let name = path.rsplit('/').next().unwrap();
        FileInfo { relative_path: Some(path.into()), folder_id: Some("f1".into()), folder_total: Some(total), ..file(id, name, size) }
    }

    fn offer() -> Offer {
        Offer {
            offer_id: "o1".into(),
            items: vec![
                OfferItem { name: "a.txt".into(), size: 5, files: 1, folder: false },
                OfferItem { name: "Klasör".into(), size: 100, files: 2, folder: true },
            ],
            total_files: 3,
            total_bytes: 105,
            sync: false,
        }
    }

    fn offered(info: FileInfo) -> Request {
        Request::file(&FileInfo { offer_id: Some("o1".into()), ..info })
    }

    #[test]
    fn unknown_device_is_asked_once_and_recorded() {
        let b = Bench::new(Some((true, false)));
        assert_eq!(b.decide(&peer(Some("c1")), &Request::offer(&offer())), Decision::Accept);
        let record = b.record("ab").unwrap();
        assert_eq!((record.pin().unwrap().as_str(), record.auto_accept(), record.name()), ("c1", false, "Ali PC"));
        // Without "always" the next offer asks again.
        let next = Offer { offer_id: "o2".into(), ..offer() };
        assert_eq!(b.decide(&peer(Some("c1")), &Request::offer(&next)), Decision::Accept);
        assert_eq!(b.asked(), 2);
    }

    #[test]
    fn always_needs_a_proven_certificate() {
        let b = Bench::new(Some((true, true)));
        b.decide(&peer(None), &Request::text("m", 3));
        assert!(!b.record("ab").unwrap().auto_accept());
        let b = Bench::new(Some((true, true)));
        b.decide(&peer(Some("c1")), &Request::text("m", 3));
        assert!(b.record("ab").unwrap().auto_accept());
        assert_eq!(b.decide(&peer(Some("c1")), &Request::text("m2", 3)), Decision::Accept);
        assert_eq!(b.asked(), 1);
        // The same fingerprint without the proof is asked.
        assert_eq!(b.decide(&peer(None), &Request::text("m3", 3)), Decision::Accept);
        assert_eq!(b.asked(), 2);
        assert_eq!(lock(&b.user.last).as_ref().unwrap().state, PeerState::Unverified);
    }

    #[test]
    fn offer_files_stay_within_the_offer() {
        let b = Bench::new(Some((true, false)));
        let p = peer(Some("c1"));
        b.decide(&p, &Request::offer(&offer()));
        let yes = |r: Request| assert_eq!(b.decide(&p, &r), Decision::Accept);
        let no = |r: Request| assert_eq!(b.decide(&p, &r), Decision::Reject(OUTSIDE_OFFER));
        yes(offered(file("t1", "a.txt", 5)));
        yes(offered(file("t1", "a.txt", 5))); // retry
        no(offered(file("t1", "a.txt", 6)));
        no(offered(file("t2", "a.txt", 5))); // used once
        no(offered(FileInfo { relative_path: Some("setup.exe".into()), ..file("t3", "a.txt", 5) }));
        yes(offered(in_folder("t4", "Klasör/x/1", 60, 2)));
        no(offered(in_folder("t5", "Klasör/2", 41, 2)));
        yes(offered(in_folder("t6", "Klasör/2", 40, 2)));
        no(offered(in_folder("t7", "Klasör/3", 0, 2)));
        no(offered(in_folder("t8", "klasör/3", 0, 2)));
        b.gate.finish(&p, Some("o1"), "t1");
        no(offered(file("t1", "a.txt", 5)));
        // Somebody else cannot use the offer id.
        assert_eq!(b.decide(&Peer::new("X", "10.0.0.9", Some("cc"), Some("c9")), &offered(file("z", "a.txt", 5))), Decision::Reject(OUTSIDE_OFFER));
        assert_eq!(b.asked(), 1);
        assert!(b.gate.holds_offer(&p, "o1"));
        b.gate.forget("AB");
        assert!(!b.gate.holds_offer(&p, "o1"));
    }

    #[test]
    fn same_named_files_of_a_1x_offer() {
        let b = Bench::new(Some((true, false)));
        let p = peer(Some("c1"));
        let both = OfferItem { name: "a.txt".into(), size: 12, files: 2, folder: false };
        b.decide(&p, &Request::offer(&Offer { items: vec![both], total_files: 2, total_bytes: 12, ..offer() }));
        assert_eq!(b.decide(&p, &offered(file("t1", "a.txt", 5))), Decision::Accept);
        assert_eq!(b.decide(&p, &offered(file("t2", "a.txt", 8))), Decision::Reject(OUTSIDE_OFFER));
        assert_eq!(b.decide(&p, &offered(file("t2", "a.txt", 7))), Decision::Accept);
        assert_eq!(b.decide(&p, &offered(file("t3", "a.txt", 0))), Decision::Reject(OUTSIDE_OFFER));
    }

    #[test]
    fn single_file_window_of_old_senders() {
        let b = Bench::new(Some((true, false)));
        let p = peer(None);
        assert_eq!(b.decide(&p, &Request::file(&file("1", "a.txt", 5))), Decision::Accept);
        for id in 2..=6 {
            assert_eq!(b.decide(&p, &Request::file(&file(&id.to_string(), "b.txt", 5))), Decision::Accept);
        }
        assert_eq!(b.asked(), 1);
        b.decide(&p, &Request::file(&file("7", "c.txt", 5)));
        assert_eq!(b.asked(), 2);
        b.decide(&p, &Request::file(&file("8", "kur.exe", 5)));
        assert_eq!(b.asked(), 3);
        b.decide(&p, &Request::file(&in_folder("9", "k/a", 5, 0)));
        assert_eq!(b.asked(), 4);
        b.later(FILE_WINDOW);
        b.decide(&p, &Request::file(&file("10", "d.txt", 5)));
        assert_eq!(b.asked(), 5);
    }

    #[test]
    fn folder_of_an_old_sender_is_one_question() {
        let b = Bench::new(Some((true, false)));
        let p = peer(None);
        for id in 0..4 {
            assert_eq!(b.decide(&p, &Request::file(&in_folder(&id.to_string(), &format!("k/{id}"), 5, 4))), Decision::Accept);
        }
        assert_eq!(b.asked(), 1);
        assert_eq!(lock(&b.user.last).as_ref().unwrap().grant_note, Some(GrantNote::Folder(3)));
        b.decide(&p, &Request::file(&in_folder("9", "k/9", 5, 4)));
        assert_eq!(b.asked(), 2);
    }

    #[test]
    fn a_no_is_remembered_for_the_batch_and_the_address() {
        let b = Bench::new(Some((false, false)));
        let p = peer(Some("c1"));
        assert_eq!(b.decide(&p, &Request::offer(&offer())), Decision::Reject(DECLINED));
        assert_eq!(b.decide(&p, &Request::text("m", 1)), Decision::Reject(DECLINED));
        assert_eq!(b.asked(), 1);
        b.later(IP_COOLDOWN + Duration::from_secs(1));
        b.decide(&p, &Request::offer(&offer()));
        assert_eq!(b.asked(), 1);
        b.decide(&p, &Request::text("m", 1));
        assert_eq!(b.asked(), 2);
        assert!(b.record("ab").is_none());
    }

    #[test]
    fn no_answer_and_giving_up() {
        let b = Bench::new(None);
        let p = peer(Some("c1"));
        assert_eq!(b.decide(&p, &Request::text("m", 1)), Decision::Reject(UNANSWERED));
        assert!(!lock(&b.user.last).as_ref().unwrap().is_open());
        b.later(DECLINE_MEMORY);
        for round in 1..=3 {
            let mut calls = 0;
            let mut alive = || {
                calls += 1;
                calls < 2
            };
            let request = Request::text(&format!("x{round}"), 1);
            b.gate.decide(&p, &request, false, Waiting { alive: &mut alive, begin: &mut || true });
            assert_eq!(b.asked(), 1 + round);
        }
        // Three times opened and dropped: no more questions for a while.
        assert_eq!(b.decide(&p, &Request::text("y", 1)), Decision::Reject(DECLINED));
        assert_eq!(b.asked(), 4);
    }

    #[test]
    fn changed_identity_needs_always_to_be_stored() {
        for (always, pin) in [(false, "c1"), (true, "c2")] {
            let b = Bench::new(Some((true, always)));
            b.trust("ab", "10.0.0.5", Some("c1"), true);
            assert_eq!(b.decide(&peer(Some("c2")), &Request::text("m", 1)), Decision::Accept);
            assert_eq!(lock(&b.user.last).as_ref().unwrap().state, PeerState::CertChanged);
            assert_eq!(b.record("ab").unwrap().pin().unwrap(), pin);
        }
        // A record without a pin at another address: the one-time yes leaves it alone.
        let b = Bench::new(Some((true, false)));
        b.trust("ab", "10.0.0.77", None, true);
        b.decide(&peer(Some("c2")), &Request::text("m", 1));
        assert_eq!((b.record("ab").unwrap().ip(), b.record("ab").unwrap().pin()), ("10.0.0.77", None));
    }

    #[test]
    fn unencrypted_senders_are_asked_about_even_when_trusted() {
        let mut list = TrustList::default();
        list.trust(&Update { fingerprint: "ab", name: "Ev", ip: "10.0.0.2", cert: Some("c1"), auto_accept: Some(true), touch_seconds: 0 }, Utc::now());
        let plain = |ip: &str, cert: Option<&str>| Peer::new("Ev", ip, Some("ab"), cert).unencrypted(true);
        let request = Request::text("1", 5);
        let ask = |peer: &Peer, list: &TrustList| {
            let (state, record) = identify(list, peer);
            (state, Question::new(peer, state, record.as_ref(), &request))
        };
        let named = |cert: Option<&str>| ask(&Peer::new("Başka Ad", "10.0.0.2", Some("ab"), cert), &list).1;
        let (sure, doubt) = (named(Some("c1")), named(None));
        assert_eq!((sure.name(), sure.announced(), sure.known.as_deref()), ("Ev", Some("Başka Ad"), Some("Ev")));
        assert_eq!((doubt.name(), doubt.announced(), doubt.known.as_deref()), ("Başka Ad", None, Some("Ev")));
        let (state, q) = ask(&plain("10.0.0.2", None), &list);
        assert!(state == PeerState::Unverified && q.peer.plain && q.offers_always());
        assert!(!ask(&plain("10.0.0.9", None), &list).1.offers_always()); // it says it is ours, from another address
        assert!(!Peer::new("Ev", "10.0.0.2", Some("ab"), Some("c1")).unencrypted(true).plain); // a certificate came: encrypted
        let other = Peer::new("X", "10.0.0.2", Some("cd"), None).unencrypted(true);
        assert!(!ask(&other, &list).1.offers_always()); // at the address of a known one
        // without the warning nothing changes for unproven devices
        assert!(!ask(&Peer::new("Ev", "10.0.0.2", Some("ab"), None), &list).1.offers_always());
        assert_ne!(plain("10.0.0.2", None).identity(), Peer::new("Ev", "10.0.0.2", Some("ab"), None).identity());
        // the permission to send: this address only, and it lets nothing in
        assert!(list.send_plain_to("AB", "10.0.0.2") && list.plain_allowed("ab", "10.0.0.2"));
        assert!(!list.plain_allowed("ab", "10.0.0.3") && !list.plain_allowed("ab", "") && !list.send_plain_to("zz", "10.0.0.2"));
        assert!(!list.send_plain_to("ab", "10.0.0.7") && !list.take_plain_from("ab", "10.0.0.7")); // not its address
        let gate = |list: &TrustList| {
            struct Fixed(TrustList);
            impl TrustBook for Fixed {
                fn read(&self) -> TrustList {
                    self.0.clone()
                }
                fn change(&self, _: &mut dyn FnMut(&mut TrustList) -> bool) -> bool {
                    true
                }
            }
            struct Nobody;
            impl Asker for Nobody {
                fn ask(&self, _: &Arc<Question>) -> bool {
                    false // asked: nobody is there, so it is a no
                }
            }
            Gate::new(Arc::new(Fixed(list.clone())), Arc::new(Nobody))
        };
        let gets_in = |list: &TrustList, peer: &Peer| matches!(gate(list).decide(peer, &request, false, Waiting { alive: &mut || true, begin: &mut || true }), Decision::Accept);
        assert!(gets_in(&list, &Peer::new("Ev", "10.0.0.2", Some("ab"), Some("c1")))); // verified, automatic
        assert!(!gets_in(&list, &plain("10.0.0.2", None)));
        // the permission to receive: only what comes from there
        list.end_plain("ab");
        assert!(list.take_plain_from("ab", "10.0.0.2") && gets_in(&list, &plain("10.0.0.2", None)));
        assert!(!list.plain_allowed("ab", "10.0.0.2") && !gets_in(&list, &plain("10.0.0.9", None)));
        // both end with "ask me again" and when the device gets another address
        for end in 0..3 {
            let mut l = list.clone();
            l.send_plain_to("ab", "10.0.0.2");
            match end {
                0 => _ = l.set_auto_accept("ab", false),
                1 => _ = l.release_ip("10.0.0.2", "ff"),
                _ => _ = l.trust(&Update { fingerprint: "ab", ip: "10.0.0.5", ..Default::default() }, Utc::now()),
            }
            let record = l.find("ab").unwrap();
            assert_eq!((record.plain_from(), record.plain_to()), ("", ""), "{end}");
        }
        // turned on while it sends: the permission stays its own; never the other way round, never another device's
        let proven = Peer::new("Ev", "10.0.0.2", Some("ab"), Some("c1"));
        assert!(proven.holds(&plain("10.0.0.2", None).identity()) && !plain("10.0.0.2", None).holds(&proven.identity()));
        assert!(!Peer::new("Ev", "10.0.0.3", Some("ab"), Some("c1")).holds(&plain("10.0.0.2", None).identity()));
        // our own encryption is switched in the middle of what was accepted: that goes on, both ways
        let open = Peer::new("Ev", "10.0.0.2", Some("ab"), None);
        assert!(plain("10.0.0.2", None).holds(&open.identity()) && open.holds(&plain("10.0.0.2", None).identity()));
        assert!(!plain("10.0.0.3", None).holds(&open.identity()) && !open.holds(&proven.identity()));
        assert!(!Peer::new("X", "10.0.0.2", Some("cd"), Some("c2")).holds(&plain("10.0.0.2", None).identity()));
        assert_eq!(plain("10.0.0.2", None).origin(), Peer::new("Ev", "10.0.0.2", Some("ab"), None).identity());
    }

    #[test]
    fn accept_from_anyone_does_not_give_lasting_trust() {
        let b = Bench::new(Some((false, false)));
        let waiting = || Waiting { alive: Box::leak(Box::new(|| true)), begin: Box::leak(Box::new(|| true)) };
        assert_eq!(b.gate.decide(&peer(Some("c1")), &Request::offer(&offer()), true, waiting()), Decision::Accept);
        assert_eq!(b.asked(), 0);
        assert!(!b.record("ab").unwrap().auto_accept());
    }
}
