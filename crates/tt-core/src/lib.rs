//! TransferTCP's rules without sockets or Windows calls: messages, file names, who may send, what a transfer looks like.

pub mod admission;
pub mod config;
pub mod errors;
pub mod names;
pub mod protocol;
pub mod sync;
pub mod transfer;
pub mod trust;
