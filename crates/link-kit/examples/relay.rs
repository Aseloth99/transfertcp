//! A relay on this computer for trials with two windows: prints its address and runs until it is stopped.
//! `cargo run --offline --features testing --example relay`; its word is `testing::WORD`.

fn main() {
    tokio::runtime::Runtime::new().expect("runtime").block_on(async {
        println!("{} {}", link_kit::relay::testing::serve().await, link_kit::relay::testing::WORD);
        std::future::pending::<()>().await;
    });
}
