//! A relay and a board on this computer for trials with two windows: prints the relay's address, its word
//! (`testing::WORD`) and the board's address, and runs until it is stopped.
//! `cargo run --offline --features testing --example relay`

fn main() {
    tokio::runtime::Runtime::new().expect("runtime").block_on(async {
        println!("{} {} {}", link_kit::relay::testing::serve().await, link_kit::relay::testing::WORD, link_kit::rendezvous::testing::serve(usize::MAX));
        std::future::pending::<()>().await;
    });
}
