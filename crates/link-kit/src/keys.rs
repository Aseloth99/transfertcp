//! What two paired computers know and nobody else: a secret of 32 bytes. Everything they need to find each other on any
//! network is derived from it: where they leave their notes, the key the notes are sealed with, the relay's room, and the
//! proof each gives inside the tunnel. For the first meeting the secret comes from a code one side shows and the other types.

use base64::Engine as _;
use base64::engine::general_purpose::STANDARD_NO_PAD;
use ring::aead::{Aad, CHACHA20_POLY1305, LessSafeKey, MAX_TAG_LEN, Nonce, UnboundKey};
use ring::rand::{SecureRandom, SystemRandom};
use ring::{hkdf, hmac, pbkdf2};
use std::num::NonZeroU32;

/// Crockford's letters: none of them is taken for another one when it is read aloud or typed.
const LETTERS: &[u8; 32] = b"0123456789ABCDEFGHJKMNPQRSTVWXYZ";
/// 16 letters of 5 bits: nobody finds the code by trying, not even with what passes over the meeting point.
pub const CODE_LEN: usize = 16;
const ROUNDS: NonZeroU32 = NonZeroU32::new(100_000).unwrap();
/// The meeting point takes at most 4 KB.
const MOST: usize = 3800;

pub fn random<const N: usize>() -> [u8; N] {
    let mut b = [0u8; N];
    // Windows' generator does not fail; a program that cannot get random numbers must not go on
    SystemRandom::new().fill(&mut b).expect("random numbers");
    b
}

/// A new code as it is shown: `K7QF-29MX-RT4B-8HWD`.
pub fn new_code() -> String {
    show_code(&random::<CODE_LEN>().map(|b| LETTERS[(b & 31) as usize] as char).iter().collect::<String>())
}

pub fn show_code(plain: &str) -> String {
    plain.as_bytes().chunks(4).map(|c| std::str::from_utf8(c).unwrap_or("")).collect::<Vec<_>>().join("-")
}

/// What the user typed, in its plain form. Dashes, blanks and small letters do not matter; I and L are 1, O is 0.
pub fn read_code(typed: &str) -> Option<String> {
    let mut code = String::with_capacity(CODE_LEN);
    for c in typed.trim().chars() {
        let c = match c {
            '-' | '–' | '—' | '.' | '_' | ' ' | '\u{a0}' => continue,
            'i' | 'I' | 'ı' | 'İ' | 'l' | 'L' => '1',
            'o' | 'O' => '0',
            c => c.to_ascii_uppercase(),
        };
        if code.len() >= CODE_LEN || !c.is_ascii() || !LETTERS.contains(&(c as u8)) {
            return None;
        }
        code.push(c);
    }
    (code.len() == CODE_LEN).then_some(code)
}

/// Not printable on purpose: it must not end up in a log.
#[derive(Clone, PartialEq, Eq)]
pub struct Secret(pub [u8; 32]);

impl Secret {
    /// `code`: in its plain form (`read_code`). Takes about 50 ms.
    pub fn of_code(code: &str) -> Secret {
        let mut out = [0u8; 32];
        pbkdf2::derive(pbkdf2::PBKDF2_HMAC_SHA256, ROUNDS, b"link-kit code v1", code.as_bytes(), &mut out);
        Secret(out)
    }
}

struct Len(usize);
impl hkdf::KeyType for Len {
    fn len(&self) -> usize {
        self.0
    }
}

#[derive(Clone)]
pub struct Keys {
    /// Where the two leave their notes.
    pub topic: String,
    /// The room on the relay; another name, so that the two servers cannot be matched.
    pub room: String,
    pub probe: hmac::Key,
    seal: [u8; 32],
    proof: hmac::Key,
}

/// RFC 4648 base32 without padding, small letters.
fn base32(b: &[u8]) -> String {
    let bits = b.iter().flat_map(|x| (0..8).rev().map(move |i| x >> i & 1)).collect::<Vec<u8>>();
    bits.chunks(5).map(|c| b"abcdefghijklmnopqrstuvwxyz234567"[(c.iter().fold(0usize, |a, b| a << 1 | *b as usize)) << (5 - c.len())] as char).collect()
}

impl Keys {
    pub fn of(secret: &Secret) -> Keys {
        let root = hkdf::Salt::new(hkdf::HKDF_SHA256, b"link-kit v1").extract(&secret.0);
        let part = |label: &str| -> [u8; 32] {
            let mut out = [0u8; 32];
            let info = [label.as_bytes()];
            // 32 bytes always fit
            root.expand(&info, Len(32)).and_then(|o| o.fill(&mut out)).expect("hkdf");
            out
        };
        let name = |label| base32(&part(label))[..26].to_string();
        Keys {
            topic: name("topic"),
            room: name("room"),
            probe: hmac::Key::new(hmac::HMAC_SHA256, &part("probe")),
            seal: part("notes"),
            proof: hmac::Key::new(hmac::HMAC_SHA256, &part("proof")),
        }
    }

    fn key(&self) -> LessSafeKey {
        LessSafeKey::new(UnboundKey::new(&CHACHA20_POLY1305, &self.seal).expect("32 bytes"))
    }

    pub fn seal(&self, plain: &[u8]) -> String {
        let nonce = random::<12>();
        let mut data = plain.to_vec();
        self.key().seal_in_place_append_tag(Nonce::assume_unique_for_key(nonce), Aad::from(self.topic.as_bytes()), &mut data).expect("short text");
        STANDARD_NO_PAD.encode([nonce.as_slice(), &data].concat())
    }

    /// `None`: not written with this secret.
    pub fn open(&self, text: &str) -> Option<Vec<u8>> {
        let text = text.trim();
        if text.len() > MOST {
            return None;
        }
        let raw = STANDARD_NO_PAD.decode(text).ok().filter(|r| r.len() >= 12 + MAX_TAG_LEN)?;
        let (nonce, body) = raw.split_at(12);
        let mut body = body.to_vec();
        let plain = self.key().open_in_place(Nonce::try_assume_unique_for_key(nonce).ok()?, Aad::from(self.topic.as_bytes()), &mut body).ok()?;
        Some(plain.to_vec())
    }

    /// What `side` shows in the tunnel. `session` belongs to this one connection, so nobody in between can pass it on.
    pub fn proof(&self, session: &[u8; 32], side: Side) -> [u8; 32] {
        let tag = hmac::sign(&self.proof, &[session.as_slice(), side.word().as_bytes()].concat());
        tag.as_ref().try_into().expect("32 bytes")
    }

    pub fn proven(&self, session: &[u8; 32], side: Side, tag: &[u8]) -> bool {
        hmac::verify(&self.proof, &[session.as_slice(), side.word().as_bytes()].concat(), tag).is_ok()
    }

    /// The lasting secret after the first meeting: both sides added to it.
    pub fn lasting(&self, a: &[u8; 32], b: &[u8; 32]) -> Secret {
        let tag = hmac::sign(&self.proof, &[b"lasting".as_slice(), a, b].concat());
        Secret(tag.as_ref().try_into().expect("32 bytes"))
    }
}

/// The two are not the same: A calls, B answers. Settled when they are paired.
#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Side {
    A,
    B,
}

impl Side {
    pub fn other(self) -> Side {
        if self == Side::A { Side::B } else { Side::A }
    }

    pub fn word(self) -> &'static str {
        if self == Side::A { "a" } else { "b" }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_code_survives_being_typed() {
        let code = new_code();
        assert_eq!((code.len(), code.matches('-').count()), (19, 3));
        let plain = read_code(&code).unwrap();
        assert_eq!(read_code(&code.to_lowercase().replace('-', " ")).unwrap(), plain);
        assert_eq!(show_code(&plain), code);
        assert_eq!(read_code("oO1l-iIıİ-2222-3333").unwrap(), "0011111122223333");
        for bad in ["", "K7QF-29MX-RT4B", "K7QF-29MX-RT4B-8HWDX", "K7QF-29MX-RT4B-8HWU", "K7QF-29MX-RT4B-8HWç"] {
            assert_eq!(read_code(bad), None, "{bad}");
        }
        assert_ne!(new_code(), new_code());
    }

    #[test]
    fn notes_open_only_with_the_same_secret() {
        let (k, other) = (Keys::of(&Secret([7; 32])), Keys::of(&Secret([8; 32])));
        let note = k.seal(b"here I am");
        assert_eq!(k.open(&note).as_deref(), Some(b"here I am".as_slice()));
        assert_eq!(other.open(&note), None);
        assert_eq!(k.open("AAAA"), None);
        assert_eq!(k.open(&"A".repeat(5000)), None);
        assert!(k.topic != other.topic && k.topic != k.room && k.topic.len() == 26 && k.room.len() == 26);
        assert!(k.topic.bytes().all(|b| b.is_ascii_lowercase() || (b'2'..=b'7').contains(&b)));
    }

    #[test]
    fn a_proof_counts_for_one_side_of_one_session() {
        let k = Keys::of(&Secret([1; 32]));
        let p = k.proof(&[5; 32], Side::A);
        assert!(k.proven(&[5; 32], Side::A, &p));
        assert!(!k.proven(&[5; 32], Side::B, &p) && !k.proven(&[6; 32], Side::A, &p) && !k.proven(&[5; 32], Side::A, &p[..31]));
        assert!(!Keys::of(&Secret([2; 32])).proven(&[5; 32], Side::A, &p));
        assert!(k.lasting(&[1; 32], &[2; 32]) != k.lasting(&[2; 32], &[1; 32]));
    }
}
