use crate::link::Env;
use crate::rendezvous::Board;
use crate::tunnel::Papers;
use std::net::Ipv4Addr;
use std::sync::Arc;

/// A certificate made on the spot; it opens nothing.
#[allow(deprecated)]
pub fn papers() -> Papers {
    let made = rcgen::generate_simple_self_signed(vec!["link-kit.test".to_string()]).unwrap();
    Papers {
        crypto: rustls::crypto::ring::default_provider().into(),
        cert: made.cert.der().clone(),
        key: rustls::pki_types::PrivateKeyDer::Pkcs8(made.signing_key.serialize_der().into()),
    }
}

/// `relay`: its address, or empty.
pub fn env(board: &Board, relay: &str) -> Env {
    Env {
        board: Arc::new(board.clone()),
        stun: Vec::new(),
        relay: Arc::new(crate::relay::testing::guest_of(relay)),
        udp: |ip, port| std::net::UdpSocket::bind((ip, port)),
        locals: || vec![(Ipv4Addr::LOCALHOST, 8)],
        host: Ipv4Addr::LOCALHOST,
        papers: papers(),
        budget: Arc::default(),
        again: &[],
        held: std::time::Duration::from_secs(3),
    }
}
