//! CPace (draft-irtf-cfrg-cpace, ristretto255 with SHA-512): two sides that know the same short code come out with the same
//! strong key. Whoever listens learns nothing about the code, and whoever plays one of the two learns only whether the one
//! code he tried was right: a short code is as good as a long one, as long as the tries are counted.

use crate::keys::{Side, random};
use curve25519_dalek::ristretto::{CompressedRistretto, RistrettoPoint};
use curve25519_dalek::scalar::Scalar;
use curve25519_dalek::traits::IsIdentity;
use ring::digest::{SHA512, digest};

const DSI: &[u8] = b"CPaceRistretto255";
const DSI_ISK: &[u8] = b"CPaceRistretto255_ISK";
/// SHA-512 takes this many bytes at once: the code fills a block of its own.
const BLOCK: usize = 128;

/// Each part with its length before it (LEB128), so that nothing can be read in two ways.
fn joined(parts: &[&[u8]]) -> Vec<u8> {
    let mut out = Vec::with_capacity(BLOCK * 2);
    for p in parts {
        let mut n = p.len();
        while n > 0x7f {
            out.push(n as u8 | 0x80);
            n >>= 7;
        }
        out.push(n as u8);
        out.extend_from_slice(p);
    }
    out
}

fn sha512(data: &[u8]) -> [u8; 64] {
    digest(&SHA512, data).as_ref().try_into().expect("64 bytes")
}

fn generator(code: &[u8], channel: &[u8], sid: &[u8]) -> RistrettoPoint {
    let zeros = vec![0u8; BLOCK.saturating_sub(1 + joined(&[code]).len() + joined(&[DSI]).len())];
    RistrettoPoint::from_uniform_bytes(&sha512(&joined(&[DSI, code, &zeros, channel, sid])))
}

/// One side of one meeting; for one answer only.
pub struct Half {
    side: Side,
    sid: Vec<u8>,
    secret: Scalar,
    /// What the other side gets.
    pub share: [u8; 32],
}

impl Half {
    /// `channel`, `sid`: the same on both sides; `sid` is new for every meeting.
    pub fn new(side: Side, code: &[u8], channel: &[u8], sid: &[u8]) -> Half {
        Half::with(side, code, channel, sid, Scalar::from_bytes_mod_order_wide(&random::<64>()))
    }

    fn with(side: Side, code: &[u8], channel: &[u8], sid: &[u8], secret: Scalar) -> Half {
        let share = (generator(code, channel, sid) * secret).compress().to_bytes();
        Half { side, sid: sid.into(), secret, share }
    }

    /// The key of both; `names`: what A and B are called. `None`: that was no share.
    pub fn key(&self, theirs: &[u8; 32], names: [&[u8]; 2]) -> Option<[u8; 64]> {
        let point = CompressedRistretto(*theirs).decompress()? * self.secret;
        if point.is_identity() {
            return None;
        }
        let (a, b) = if self.side == Side::A { (&self.share, theirs) } else { (theirs, &self.share) };
        let mut all = joined(&[DSI_ISK, &self.sid, point.compress().as_bytes()]);
        all.extend(joined(&[a, names[0], b, names[1]]));
        Some(sha512(&all))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn unhex(t: &str) -> Vec<u8> {
        let t: String = t.split_whitespace().collect();
        (0..t.len()).step_by(2).map(|i| u8::from_str_radix(&t[i..i + 2], 16).unwrap()).collect()
    }

    fn b32(t: &str) -> [u8; 32] {
        unhex(t).try_into().unwrap()
    }

    /// Appendix B.3 of draft-irtf-cfrg-cpace-14.
    #[test]
    fn the_values_of_the_specification() {
        let (code, channel, sid) = (b"Password", unhex("6f630b425f726573706f6e6465720b415f696e69746961746f72"), unhex("7e4b4791d6a8ef019b936c79fb7f2c57"));
        let g = generator(code, &channel, &sid).compress().to_bytes();
        assert_eq!(g, b32("a6fc82c3b8968fbb2e06fee81ca858586dea50d248f0c7ca6a18b0902a30b36b"));
        let half = |side, y| Half::with(side, code, &channel, &sid, Scalar::from_bytes_mod_order(b32(y)));
        let a = half(Side::A, "da3d23700a9e5699258aef94dc060dfda5ebb61f02a5ea77fad53f4ff0976d08");
        let b = half(Side::B, "d2316b454718c35362d83d69df6320f38578ed5984651435e2949762d900b80d");
        assert_eq!(a.share, b32("d40fb265a7abeaee7939d91a585fe59f7053f982c296ec413c624c669308f87a"));
        assert_eq!(b.share, b32("08bcf6e9777a9c313a3db6daa510f2d398403319c2341bd506a92e672eb7e307"));
        let isk = unhex("4c5469a16b2364c4b944ebc1a79e51d1674ad47db26e8718154f59faebfaa52d8346f30aa58377117eb20d527f2cbc5c76381f7fd372e89df8239f87f2e02ed1");
        assert_eq!(a.key(&b.share, [b"ADa", b"ADb"]).unwrap().to_vec(), isk);
        assert_eq!(b.key(&a.share, [b"ADa", b"ADb"]).unwrap().to_vec(), isk);
    }

    #[test]
    fn only_the_same_code_in_the_same_meeting_gives_the_same_key() {
        let half = |side, code: &str, sid: &[u8]| Half::new(side, code.as_bytes(), b"here", sid);
        let key = |x: &Half, y: &Half| x.key(&y.share, [b"a", b"b"]).unwrap();
        let (a, b) = (half(Side::A, "K7QF29", b"1"), half(Side::B, "K7QF29", b"1"));
        assert_eq!(key(&a, &b), key(&b, &a));
        for other in [half(Side::B, "K7QF28", b"1"), half(Side::B, "K7QF29", b"2")] {
            assert!(key(&a, &other) != key(&other, &a));
        }
        // the other way round, or under another name, it is another meeting
        assert!(a.key(&b.share, [b"a", b"b"]) != b.key(&a.share, [b"a", b"c"]));
        assert!(half(Side::A, "K7QF29", b"1").share != a.share, "a new secret every time");
        // nothing that is no share, and not the one that makes every key the same
        assert_eq!(a.key(&[0; 32], [b"a", b"b"]), None);
        assert_eq!(a.key(&[0xff; 32], [b"a", b"b"]), None);
    }

    #[test]
    fn lengths_stand_before_the_parts() {
        assert_eq!(joined(&[b"1234", b"5", b"", b"678"]), b"\x041234\x015\x00\x03678");
        assert_eq!(joined(&[&[7; 128]])[..2], [0x80, 0x01]);
        assert_eq!(joined(&[&[7; 127]])[0], 127);
    }
}
