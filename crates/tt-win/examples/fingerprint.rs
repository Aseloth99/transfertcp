//! Prints the first 12 characters of the device id (compared with 1.x by hand; the whole id is private).
fn main() {
    println!("{} {}", &tt_win::hwid::fingerprint()[..12], tt_win::hwid::hostname().len());
}
