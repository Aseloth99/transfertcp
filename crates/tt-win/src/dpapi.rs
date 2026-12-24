//! Secrets on disk that only this Windows account can read.

use windows::Win32::Foundation::{HLOCAL, LocalFree};
use windows::Win32::Security::Cryptography::{CRYPT_INTEGER_BLOB, CRYPTPROTECT_UI_FORBIDDEN, CryptProtectData, CryptUnprotectData};
use windows::core::w;

const ENTROPY: &[u8] = b"TransferTCP.link.v1";

fn blob_of(data: &[u8]) -> CRYPT_INTEGER_BLOB {
    CRYPT_INTEGER_BLOB { cbData: data.len() as u32, pbData: data.as_ptr().cast_mut() }
}

/// Copies what DPAPI allocated and frees it.
fn take(out: CRYPT_INTEGER_BLOB) -> Vec<u8> {
    if out.pbData.is_null() {
        return Vec::new();
    }
    // SAFETY: DPAPI returned `cbData` bytes at `pbData`; they are wiped and freed with LocalFree once copied.
    unsafe {
        let bytes = std::slice::from_raw_parts_mut(out.pbData, out.cbData as usize);
        let copy = bytes.to_vec();
        bytes.fill(0);
        let _ = LocalFree(Some(HLOCAL(out.pbData.cast())));
        copy
    }
}

pub fn protect(data: &[u8]) -> Option<Vec<u8>> {
    let (input, entropy) = (blob_of(data), blob_of(ENTROPY));
    let mut out = CRYPT_INTEGER_BLOB::default();
    // SAFETY: the inputs point at slices that outlive the call; `out` is filled by DPAPI.
    unsafe { CryptProtectData(&raw const input, w!("TransferTCP"), Some(&raw const entropy), None, None, CRYPTPROTECT_UI_FORBIDDEN, &raw mut out).ok()? };
    Some(take(out))
}

/// `None`: another account's or another computer's, or damaged.
pub fn unprotect(data: &[u8]) -> Option<Vec<u8>> {
    let (input, entropy) = (blob_of(data), blob_of(ENTROPY));
    let mut out = CRYPT_INTEGER_BLOB::default();
    // SAFETY: as above.
    unsafe { CryptUnprotectData(&raw const input, None, Some(&raw const entropy), None, None, CRYPTPROTECT_UI_FORBIDDEN, &raw mut out).ok()? };
    Some(take(out))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_what_was_protected_comes_back() {
        let sealed = protect(b"gizli").unwrap();
        assert!(!sealed.windows(5).any(|w| w == b"gizli"));
        assert_eq!(unprotect(&sealed).as_deref(), Some(b"gizli".as_slice()));
        let mut bad = sealed;
        let last = bad.len() - 1;
        bad[last] ^= 1;
        assert_eq!(unprotect(&bad), None);
        assert_eq!(unprotect(b"baska bir sey"), None);
    }
}
