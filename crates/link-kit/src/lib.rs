//! Two computers that were paired once find each other on any network and hold a tunnel between them.
//!
//! 1. `keys`: one secret, from it everything else. The first secret comes from a code (`link::show`, `link::type_in`).
//! 2. `rendezvous`: sealed notes on a public board: "I am here, these are my addresses".
//! 3. `punch`, `stun`: a direct way between the two through their routers.
//! 4. `relay`: when a network lets no UDP out, the same packets through a server on port 443. It sees only cipher text.
//! 5. `tunnel`: QUIC over whichever way there is; both sides prove that they know the secret. It carries plain TCP
//!    connections: a door on the loopback here, the program's own port over there.
//! 6. `link`: keeps all this up for one pair, for as long as the program runs.

pub mod keys;
pub mod link;
pub mod punch;
pub mod relay;
pub mod rendezvous;
pub mod stun;
pub mod tunnel;

pub use rustls::pki_types;

/// Two ends on one computer: a board in memory, a relay of its own.
#[cfg(feature = "testing")]
pub mod testing;
