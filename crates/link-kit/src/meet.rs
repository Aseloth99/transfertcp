//! The first meeting of two computers. One shows a code of six letters, the user types it on the other, and both write
//! notes on the board until each has the other's certificate and words:
//!
//! ```text
//! typed there (A)                      shown here (B)
//! ask    {id, share}              →
//!                                 ←    answer {id, to, share}
//! prove  {id, to, tag, sealed}    →
//!                                 ←    done {id, to, tag, sealed}   or   wrong {id, to}
//! ```
//!
//! The first two letters are the place: everybody can work out the topic, so whoever likes may read and write there. The
//! code itself never passes, and nothing that could be tried out at home does: `cpace` makes a strong key of it, and A shows
//! first that it has the same one. Whoever plays A finds out whether one code was right, and the third wrong one ends ours;
//! whoever plays B gets one try for every question we ask, and we ask a handful of times. The other four letters are a
//! million possibilities.
//!
//! No tunnel is needed for it. Two computers are a pair even when their networks do not let them reach each other yet;
//! `link` then has all the time to find a way, and a reason to show.

use crate::cpace::Half;
use crate::keys::{Keys, PLACE_LEN, Secret, Side, base32, parts, random};
use crate::line::{FRESH, Line, TICK, Watch, publish};
use crate::link::{Env, State, Trouble, hex};
use crate::tunnel::Papers;
use base64::Engine as _;
use base64::engine::general_purpose::STANDARD_NO_PAD as B64;
use ring::digest::{SHA256, digest};
use rustls::pki_types::CertificateDer;
use serde::{Deserialize, Serialize};
use std::collections::VecDeque;
use std::io;
use std::time::{Duration, Instant};
use tokio::time::timeout;

/// What the two told each other, and their lasting secret.
pub struct Met {
    /// The other side's words as they came.
    pub other: Vec<u8>,
    /// The other program's certificate (DER); it proved that it holds the key.
    pub cert: Vec<u8>,
    pub secret: Secret,
    pub side: Side,
}

const VERSION: u8 = 1;
/// Of the board; a longer note becomes a file there.
const MOST: usize = 4000;
/// So many wrong codes end ours.
const WRONG: usize = 3;
/// And so many questions, of whomever. Who mistypes twice and is heard badly needs about seven.
const ASKED: usize = 12;
/// Conversations at the same time.
const TALKS: usize = 6;
/// So long the other side may take for each of its two notes.
const WAIT: Duration = Duration::from_secs(15);
/// "Wrong" can be written by anybody. Only when nothing better comes for this long do we believe it.
const DOUBT: Duration = Duration::from_secs(3);
/// Questions we ask for one typed code.
const ASKS: usize = 4;
/// The board out of reach for this long is told.
const PATIENCE: Duration = Duration::from_secs(15);

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
enum Kind {
    Ask,
    Answer,
    Prove,
    Done,
    Wrong,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct Msg {
    v: u8,
    kind: Kind,
    /// 32 hex digits, new for every note.
    id: String,
    /// The note this one answers.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    to: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    share: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    tag: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    sealed: String,
    /// Of an answer: whose. Two codes may stand at the same place.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    who: String,
    /// Of a question: whoever showed another code.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    not: Vec<String>,
}

fn is_id(t: &str) -> bool {
    t.len() == 32 && t.bytes().all(|b| b.is_ascii_hexdigit())
}

impl Msg {
    fn new(kind: Kind, to: &str) -> Msg {
        Msg { v: VERSION, kind, id: hex(&random::<16>()), to: to.into(), share: String::new(), tag: String::new(), sealed: String::new(), who: String::new(), not: Vec::new() }
    }

    fn read(text: &str) -> Option<Msg> {
        let m: Msg = serde_json::from_str(Some(text).filter(|t| t.len() <= MOST)?).ok()?;
        let named = (is_id(&m.to) || m.to.is_empty() && m.kind == Kind::Ask) && (is_id(&m.who) || m.who.is_empty());
        (m.v == VERSION && is_id(&m.id) && named && m.not.len() <= ASKS && m.not.iter().all(|w| is_id(w))).then_some(m)
    }

    fn share(&self) -> Option<[u8; 32]> {
        B64.decode(&self.share).ok()?.try_into().ok()
    }
}

/// Where the two meet, and what both put into the key besides the code.
struct Place {
    topic: String,
    channel: Vec<u8>,
}

fn place(code: &str) -> Place {
    let topic = base32(digest(&SHA256, &[b"link-kit place v1 ".as_slice(), code.get(..PLACE_LEN).unwrap_or(code).as_bytes()].concat()).as_ref())[..26].to_string();
    let channel = [b"link-kit meet v1 ".as_slice(), topic.as_bytes()].concat();
    Place { topic, channel }
}

/// What the other side gets inside the sealed part.
#[derive(Serialize, Deserialize)]
struct Hello {
    cert: String,
    scheme: u16,
    sig: String,
    /// JSON, signed as it stands here.
    words: String,
}

/// The two have the same key now, or only think so: the tag tells.
struct Session {
    keys: Keys,
    bound: [u8; 32],
    lasting: Secret,
}

impl Session {
    /// `ask`, `answer`: the ids of the two notes with the shares.
    fn new(half: Half, theirs: &[u8; 32], ask: &str, answer: &str) -> Option<Session> {
        let part = parts(b"link-kit meet v1", &half.key(theirs, [ask.as_bytes(), answer.as_bytes()])?);
        Some(Session { keys: Keys::of(&Secret(part("meeting"))), bound: part("signature"), lasting: Secret(part("lasting")) })
    }

    /// What a side signs: only this meeting, this side and these words.
    fn signed(&self, side: Side, words: &str) -> Vec<u8> {
        [b"link-kit meet v1 ".as_slice(), side.word().as_bytes(), &self.bound, digest(&SHA256, words.as_bytes()).as_ref()].concat()
    }

    fn say(&self, side: Side, papers: &Papers, words: &serde_json::Value, m: &mut Msg) -> io::Result<()> {
        let words = words.to_string();
        let key = papers.crypto.key_provider.load_private_key(papers.key.clone_key()).map_err(io::Error::other)?;
        let signer = key.choose_scheme(&papers.crypto.signature_verification_algorithms.supported_schemes()).ok_or(io::ErrorKind::Unsupported)?;
        let sig = signer.sign(&self.signed(side, &words)).map_err(io::Error::other)?;
        let hello = Hello { cert: B64.encode(&papers.cert), scheme: signer.scheme().into(), sig: B64.encode(sig), words };
        m.sealed = self.keys.seal(&serde_json::to_vec(&hello)?);
        m.tag = B64.encode(self.keys.proof(&sum(&m.sealed), side));
        if serde_json::to_string(m)?.len() > MOST {
            return Err(io::ErrorKind::FileTooLarge.into());
        }
        Ok(())
    }

    /// The tag comes first: nothing is opened that was not sealed with this very key.
    fn proven(&self, side: Side, m: &Msg) -> bool {
        B64.decode(&m.tag).is_ok_and(|tag| self.keys.proven(&sum(&m.sealed), side, &tag))
    }

    fn hear(&self, side: Side, papers: &Papers, m: &Msg) -> Option<Met> {
        if !self.proven(side, m) {
            return None;
        }
        let hello: Hello = serde_json::from_slice(&self.keys.open(&m.sealed)?).ok()?;
        let cert = CertificateDer::from(B64.decode(&hello.cert).ok()?);
        let sig = B64.decode(&hello.sig).ok()?;
        let end = webpki::EndEntityCert::try_from(&cert).ok()?;
        let all = papers.crypto.signature_verification_algorithms.mapping.iter().filter(|(s, _)| u16::from(*s) == hello.scheme);
        let what = self.signed(side, &hello.words);
        if !all.flat_map(|(_, a)| a.iter()).any(|a| end.verify_signature(*a, &what, &sig).is_ok()) {
            return None;
        }
        Some(Met { other: hello.words.into_bytes(), cert: cert.to_vec(), secret: self.lasting.clone(), side: side.other() })
    }
}

fn sum(text: &str) -> [u8; 32] {
    digest(&SHA256, text.as_bytes()).as_ref().try_into().expect("32 bytes")
}

/// A line that gives each note once, and says what we write.
struct Desk<'a> {
    env: &'a Env,
    at: Place,
    line: Line<Msg>,
    seen: VecDeque<String>,
}

impl Desk<'_> {
    fn new<'a>(env: &'a Env, code: &str) -> Desk<'a> {
        let at = place(code);
        let line = Line::new(&env.board, &at.topic, Msg::read);
        Desk { env, at, line, seen: VecDeque::new() }
    }

    async fn next(&mut self) -> (Msg, Duration) {
        loop {
            let (m, age) = self.line.next().await;
            if !self.seen.contains(&m.id) {
                self.seen.push_back(m.id.clone());
                if self.seen.len() > 256 {
                    self.seen.pop_front();
                }
                return (m, age);
            }
        }
    }

    async fn say(&self, m: &Msg) -> Result<(), Trouble> {
        self.env.budget.take();
        let text = serde_json::to_string(m).map_err(|_| Trouble::Board)?;
        publish(&self.env.board, &self.at.topic, &text).await.map_err(|e| {
            log::info!("link: the board took no note: {e}");
            Trouble::of_board(&e)
        })
    }
}

/// The side that shows the code. Ends with the first who knows it, after too many wrong ones, or when `limit` is over.
/// `State::Failed` is told while the board cannot be reached; we go on trying.
pub async fn show(env: &Env, code: &str, words: &serde_json::Value, limit: Duration, step: &(dyn Fn(State) + Sync)) -> Result<Met, Trouble> {
    timeout(limit, shown(env, code, words, step)).await.unwrap_or(Err(Trouble::Nobody))
}

async fn shown(env: &Env, code: &str, words: &serde_json::Value, step: &(dyn Fn(State) + Sync)) -> Result<Met, Trouble> {
    let mut desk = Desk::new(env, code);
    let me = hex(&random::<16>());
    let mut talks: VecDeque<(String, Session)> = VecDeque::new();
    let (mut wrong, mut asked) = (0, 0);
    let mut watch = Watch::new(env.locals);
    let mut stood = Instant::now();
    let mut told = None;
    let mut step = |s: State| {
        if told.as_ref() != Some(&s) {
            step(s.clone());
            told = Some(s);
        }
    };
    step(State::Waiting);
    loop {
        let Ok((m, age)) = timeout(TICK, desk.next()).await else {
            // the laptop with the code on it was closed for a while
            if watch.moved(TICK) {
                desk.line.renew();
                stood = Instant::now();
            }
            if desk.line.stands() {
                stood = Instant::now();
            }
            step(if stood.elapsed() > PATIENCE { State::Failed(Trouble::Board) } else { State::Waiting });
            continue;
        };
        watch.awake();
        stood = Instant::now();
        match m.kind {
            Kind::Ask if age < FRESH && !m.not.contains(&me) => {
                let Some(theirs) = m.share() else { continue };
                asked += 1;
                if asked > ASKED {
                    return Err(Trouble::Burned);
                }
                if !env.budget.stranger() {
                    log::warn!("link: enough strangers for one day");
                    return Err(Trouble::Many);
                }
                let half = Half::new(Side::B, code.as_bytes(), &desk.at.channel, m.id.as_bytes());
                let mut a = Msg::new(Kind::Answer, &m.id);
                (a.share, a.who) = (B64.encode(half.share), me.clone());
                let Some(session) = Session::new(half, &theirs, &m.id, &a.id) else { continue };
                talks.push_back((a.id.clone(), session));
                if talks.len() > TALKS {
                    talks.pop_front();
                }
                // (a note that did not get out is the other side's to miss: it asks again)
                if desk.say(&a).await == Err(Trouble::Full) {
                    return Err(Trouble::Full);
                }
            }
            Kind::Prove => {
                // one try for every answer of ours: it is over with this
                let Some((_, session)) = talks.iter().position(|(id, _)| *id == m.to).and_then(|i| talks.remove(i)) else { continue };
                if let Some(met) = session.hear(Side::A, &env.papers, &m) {
                    step(State::Connecting);
                    let mut done = Msg::new(Kind::Done, &m.id);
                    session.say(Side::B, &env.papers, words, &mut done).map_err(|e| {
                        log::error!("link: no words for the other side: {e}");
                        Trouble::Broken
                    })?;
                    desk.say(&done).await?;
                    return Ok(met);
                }
                wrong += 1;
                log::info!("link: a wrong code, the {wrong}. one");
                _ = desk.say(&Msg::new(Kind::Wrong, &m.id)).await;
                if wrong >= WRONG {
                    return Err(Trouble::Burned);
                }
            }
            _ => {}
        }
    }
}

/// Every conversation in which we have shown that we know the code: whichever is answered, we are a pair. An answer to an
/// earlier one may come late, and the other side is gone after it.
struct Shown<'a>(&'a Papers, Vec<(String, Session)>);

impl Shown<'_> {
    fn done(&self, m: &Msg) -> Option<Met> {
        let (_, session) = self.1.iter().find(|(id, _)| m.kind == Kind::Done && *id == m.to)?;
        session.hear(Side::B, self.0, m)
    }
}

/// The side where the code was typed.
pub async fn type_in(env: &Env, code: &str, words: &serde_json::Value, step: &(dyn Fn(State) + Sync)) -> Result<Met, Trouble> {
    let mut desk = Desk::new(env, code);
    // who shows another code at the same place
    let mut not: Vec<String> = Vec::new();
    let mut shown = Shown(&env.papers, Vec::new());
    let mut silent = 0;
    for _ in 0..ASKS {
        step(State::Waiting);
        let mut ask = Msg::new(Kind::Ask, "");
        let half = Half::new(Side::A, code.as_bytes(), &desk.at.channel, ask.id.as_bytes());
        (ask.share, ask.not) = (B64.encode(half.share), not.clone());
        desk.say(&ask).await?;
        let end = Instant::now() + WAIT;
        let answer = loop {
            match timeout(end.saturating_duration_since(Instant::now()), desk.next()).await {
                Ok((m, _)) if m.kind == Kind::Answer && m.to == ask.id && !not.contains(&m.who) => break Some(m),
                Ok((m, _)) => {
                    if let Some(met) = shown.done(&m) {
                        return Ok(met);
                    }
                }
                Err(_) => break None,
            }
        };
        let Some(answer) = answer else {
            // somebody was there, with another code
            if !not.is_empty() {
                return Err(Trouble::Wrong);
            }
            silent += 1;
            if silent == 2 {
                break;
            }
            continue;
        };
        step(State::Connecting);
        let Some(session) = answer.share().and_then(|s| Session::new(half, &s, &ask.id, &answer.id)) else {
            not.push(answer.who);
            continue;
        };
        let mut prove = Msg::new(Kind::Prove, &answer.id);
        session.say(Side::A, &env.papers, words, &mut prove).map_err(|e| {
            log::error!("link: no words for the other side: {e}");
            Trouble::Broken
        })?;
        shown.1.push((prove.id.clone(), session));
        desk.say(&prove).await?;
        let mut end = Instant::now() + WAIT;
        let (mut others, mut wrong) = (false, false);
        while let Ok((m, _)) = timeout(end.saturating_duration_since(Instant::now()), desk.next()).await {
            if let Some(met) = shown.done(&m) {
                return Ok(met);
            }
            others |= m.kind == Kind::Answer && m.to == ask.id && m.who != answer.who;
            if m.kind == Kind::Wrong && m.to == prove.id && !wrong {
                (wrong, end) = (true, end.min(Instant::now() + DOUBT));
            }
        }
        if wrong && !others {
            return Err(Trouble::Wrong);
        }
        if wrong {
            not.push(answer.who);
            continue;
        }
        silent += 1;
        if silent == 2 {
            break;
        }
    }
    Err(match (not.is_empty(), shown.1.is_empty()) {
        (false, _) => Trouble::Wrong,
        (true, true) => Trouble::Nobody,
        (true, false) => Trouble::Broken,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::papers;
    use serde_json::json;

    fn two(a: &str, b: &str) -> (Session, Session, String, String) {
        let (ask, answer) = (hex(&random::<16>()), hex(&random::<16>()));
        let half = |side, code: &str| Half::new(side, code.as_bytes(), &place(code).channel, ask.as_bytes());
        let (x, y) = (half(Side::A, a), half(Side::B, b));
        let (sx, sy) = (x.share, y.share);
        (Session::new(x, &sy, &ask, &answer).unwrap(), Session::new(y, &sx, &ask, &answer).unwrap(), ask, answer)
    }

    #[test]
    fn who_has_the_code_is_believed_and_nobody_else() {
        let (p, q) = (papers(), papers());
        let (a, b, _, answer) = two("K7QF29", "K7QF29");
        let mut m = Msg::new(Kind::Prove, &answer);
        a.say(Side::A, &p, &json!({ "name": "Okul" }), &mut m).unwrap();
        let met = b.hear(Side::A, &q, &m).unwrap();
        assert!(met.cert == p.cert.to_vec() && met.other == br#"{"name":"Okul"}"# && met.side == Side::B);
        assert!(met.secret == a.lasting && met.secret == b.lasting);
        // not thrown back at the one who said it, and not with anything changed
        assert!(a.hear(Side::B, &p, &m).is_none());
        let mut other = m.clone();
        other.sealed.replace_range(30..31, if &m.sealed[30..31] == "A" { "B" } else { "A" });
        assert!(b.hear(Side::A, &q, &other).is_none());
        // another code, even at the same place, and even the same code in another conversation
        for (_, stranger, ..) in [two("K7QF29", "K7QF28"), two("K7QF29", "K7QF29")] {
            assert!(!stranger.proven(Side::A, &m));
        }
        // somebody who knows the code still cannot come with a certificate that is not his
        let mut stolen = papers();
        stolen.cert = p.cert.clone();
        let mut m = Msg::new(Kind::Prove, &answer);
        a.say(Side::A, &stolen, &json!({}), &mut m).unwrap();
        assert!(b.proven(Side::A, &m) && b.hear(Side::A, &q, &m).is_none());
    }

    #[test]
    fn notes_are_read_strictly() {
        let mut m = Msg::new(Kind::Ask, "");
        let read = |m: &Msg| Msg::read(&serde_json::to_string(m).unwrap());
        assert!(read(&m).is_some());
        m.kind = Kind::Prove;
        assert!(read(&m).is_none(), "answers nothing");
        m.to = "x".repeat(32);
        assert!(read(&m).is_none());
        m.to = "a".repeat(32);
        assert!(read(&m).is_some());
        m.who = "x".repeat(3000);
        assert!(read(&m).is_none(), "is said again in our next question");
        m.who = "b".repeat(32);
        assert!(read(&m).is_some());
        m.not = vec!["y".into()];
        assert!(read(&m).is_none());
        m.not.clear();
        m.sealed = "A".repeat(MOST);
        assert!(read(&m).is_none());
        assert!(Msg::read("").is_none() && Msg::read("{}").is_none() && Msg::read("hello").is_none());
        assert_eq!(place("K7QF29").topic, place("K7AAAA").topic, "the place is known to all");
        assert!(place("K7QF29").topic != place("K8QF29").topic && place("K7QF29").topic.len() == 26);
    }
}
