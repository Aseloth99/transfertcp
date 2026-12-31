//! Two computers that were paired once find each other on any network and hold a tunnel between them.
//!
//! 1. `meet`: the first time, with a short code one side shows and the other types; `cpace` makes a strong secret of it.
//!    `keys`: from that secret everything else.
//! 2. `rendezvous`: sealed notes on a public board: "I am here, these are my addresses".
//! 3. `punch`, `stun`: a direct way between the two through their routers.
//! 4. `relay`: when a network lets no UDP out, the same packets through a server on port 443. It sees only cipher text.
//! 5. `tunnel`: QUIC over whichever way there is; both sides prove that they know the secret. It carries plain TCP
//!    connections: a door on the loopback here, the program's own port over there.
//! 6. `link`: keeps all this up for one pair, for as long as the program runs. `ways`: from the server to a direct way as
//!    soon as there is one, without cutting anything off.

mod cpace;
pub mod keys;
mod line;
pub mod link;
pub mod meet;
pub mod punch;
pub mod relay;
pub mod rendezvous;
pub mod stun;
pub mod tunnel;
mod ways;

pub use rustls::pki_types;

/// Two ends on one computer: a board in memory, a relay of its own.
#[cfg(feature = "testing")]
pub mod testing;
