//! Everything of TransferTCP that touches the network or the disk.

pub mod client;
pub mod discovery;
pub mod engine;
pub mod identity;
pub mod job;
pub mod partfile;
pub mod receive;
pub mod remote;
pub mod send;
pub mod server;
pub mod shared;
pub mod slots;
pub mod store;
pub mod syncer;
pub mod tls;
pub mod trust_store;
pub mod web;
pub mod wire;

/// 32 random hex digits, like 1.x's ids.
pub fn new_id() -> String {
    let mut bytes = [0u8; 16];
    aws_lc_rs::rand::fill(&mut bytes).expect("the system's random source");
    identity::hex(&bytes)
}
