//! The device id: a SHA-256 over the same hardware identifiers, in the same order, as 1.x. It must never change:
//! other computers know this one by it.

use crate::wide;
use std::sync::OnceLock;
use windows::Win32::Storage::FileSystem::GetVolumeInformationW;
use windows::Win32::System::Registry::{HKEY_LOCAL_MACHINE, RRF_RT_REG_SZ, RegGetValueW};
use windows::Win32::System::SystemInformation::{ComputerNameDnsHostname, GetComputerNameExW};
use windows::core::{PCWSTR, PWSTR, w};

fn registry_text(key: &str, value: &str) -> Option<String> {
    let (key, value) = (wide(key), wide(value));
    let mut buffer = vec![0u16; 1024];
    let mut bytes = (buffer.len() * 2) as u32;
    // SAFETY: both names are NUL-terminated and the buffer size is passed in bytes.
    let status = unsafe {
        RegGetValueW(
            HKEY_LOCAL_MACHINE,
            PCWSTR(key.as_ptr()),
            PCWSTR(value.as_ptr()),
            RRF_RT_REG_SZ,
            None,
            Some(buffer.as_mut_ptr().cast()),
            Some(&mut bytes),
        )
    };
    status.ok().ok()?;
    let end = buffer.iter().position(|c| *c == 0).unwrap_or(buffer.len());
    Some(String::from_utf16_lossy(&buffer[..end])).filter(|s| !s.is_empty())
}

fn parts() -> Vec<String> {
    let mut parts = Vec::new();
    if let Some(guid) = registry_text(r"SOFTWARE\Microsoft\Cryptography", "MachineGuid") {
        parts.push(format!("guid:{guid}"));
    }
    if let Some(cpu) = registry_text(r"HARDWARE\DESCRIPTION\System\CentralProcessor\0", "Identifier") {
        parts.push(format!("cpu:{cpu}"));
    }
    let mut serial = 0u32;
    // SAFETY: the path is a literal and only the serial number is asked for. A failure leaves 0, as in 1.x.
    let _ = unsafe { GetVolumeInformationW(w!("C:\\"), None, Some(&mut serial), None, None, None) };
    parts.push(format!("vol:{serial}"));
    for name in ["BaseBoardProduct", "BaseBoardManufacturer", "SystemProductName", "SystemManufacturer"] {
        if let Some(value) = registry_text(r"HARDWARE\DESCRIPTION\System\BIOS", name) {
            parts.push(format!("{name}:{value}"));
        }
    }
    parts
}

pub fn fingerprint() -> &'static str {
    static VALUE: OnceLock<String> = OnceLock::new();
    VALUE.get_or_init(|| {
        let digest = aws_lc_rs::digest::digest(&aws_lc_rs::digest::SHA256, parts().join("|").as_bytes());
        digest.as_ref().iter().map(|b| format!("{b:02x}")).collect()
    })
}

pub fn hostname() -> String {
    let mut buffer = vec![0u16; 256];
    let mut len = buffer.len() as u32;
    // SAFETY: the buffer and its length in characters go together.
    let ok = unsafe { GetComputerNameExW(ComputerNameDnsHostname, Some(PWSTR(buffer.as_mut_ptr())), &mut len) }.is_ok();
    if ok { String::from_utf16_lossy(&buffer[..len as usize]) } else { std::env::var("COMPUTERNAME").unwrap_or_default() }
}
