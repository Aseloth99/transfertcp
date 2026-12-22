//! This computer's certificate (`certs/identity.crt` + `.key`). The one 1.x made is used as it is: other computers
//! pinned it. Without one, a new one with the same parameters.

use rcgen::{
    BasicConstraints, CertificateParams, DistinguishedName, DnType, ExtendedKeyUsagePurpose, IsCa, KeyPair, KeyUsagePurpose,
    PKCS_ECDSA_P256_SHA256,
};
use aws_lc_rs::digest::{SHA256, digest};
use rustls::pki_types::pem::PemObject;
use rustls::pki_types::{CertificateDer, PrivateKeyDer};
use std::fs;
use std::io;
use std::path::Path;
use tt_core::config::atomic_write;

pub fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

pub fn cert_sha256(der: &[u8]) -> String {
    hex(digest(&SHA256, der).as_ref())
}

pub struct Identity {
    pub cert: CertificateDer<'static>,
    pub key: PrivateKeyDer<'static>,
    /// The certificate as text, as it is told to receivers.
    pub pem: String,
}

impl Identity {
    pub fn load_or_create(folder: &Path) -> io::Result<Self> {
        let (cert_path, key_path) = (folder.join("identity.crt"), folder.join("identity.key"));
        if !(cert_path.is_file() && key_path.is_file()) {
            fs::create_dir_all(folder)?;
            let (cert, key) = generate().map_err(io::Error::other)?;
            atomic_write(&key_path, key.as_bytes())?;
            atomic_write(&cert_path, cert.as_bytes())?;
        }
        Self::from_pem(&fs::read_to_string(&cert_path)?, &fs::read_to_string(&key_path)?)
    }

    pub fn from_pem(cert: &str, key: &str) -> io::Result<Self> {
        let parsed = CertificateDer::from_pem_slice(cert.as_bytes()).map_err(io::Error::other)?;
        let key = PrivateKeyDer::from_pem_slice(key.as_bytes()).map_err(io::Error::other)?;
        Ok(Self { cert: parsed, key, pem: cert.into() })
    }

    pub fn sha256(&self) -> String {
        cert_sha256(&self.cert)
    }
}

/// The one certificate in a peer's announcement; anything else (several, none, too long) is not used.
pub fn announced_cert(pem: &str) -> Option<CertificateDer<'static>> {
    if pem.len() > 8192 || pem.matches("-----BEGIN CERTIFICATE-----").count() != 1 {
        return None;
    }
    CertificateDer::from_pem_slice(pem.as_bytes()).ok()
}

fn generate() -> Result<(String, String), rcgen::Error> {
    let key = KeyPair::generate_for(&PKCS_ECDSA_P256_SHA256)?;
    let mut params = CertificateParams::new(vec!["transfertcp.local".to_string()])?;
    let mut name = DistinguishedName::new();
    name.push(DnType::CommonName, "TransferTCP");
    name.push(DnType::OrganizationName, "TransferTCP");
    params.distinguished_name = name;
    params.is_ca = IsCa::Ca(BasicConstraints::Constrained(0));
    params.key_usages = vec![KeyUsagePurpose::DigitalSignature, KeyUsagePurpose::KeyAgreement, KeyUsagePurpose::KeyCertSign];
    params.extended_key_usages = vec![ExtendedKeyUsagePurpose::ServerAuth, ExtendedKeyUsagePurpose::ClientAuth];
    let now = std::time::SystemTime::now();
    params.not_before = (now - std::time::Duration::from_secs(300)).into();
    params.not_after = (now + std::time::Duration::from_secs(3650 * 24 * 3600)).into();
    let cert = params.self_signed(&key)?;
    Ok((cert.pem(), key.serialize_pem()))
}
