//! The Windows calls of TransferTCP. Windows only, like the app.

pub mod dpapi;
pub mod files;
pub mod hwid;
pub mod netif;
pub mod sockets;

fn wide(text: &str) -> Vec<u16> {
    text.encode_utf16().chain([0]).collect()
}
