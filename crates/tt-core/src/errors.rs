//! What went wrong, in words the user knows. The texts are the ones of 1.x: they are the keys of the dictionaries, and
//! some of them travel to the other device.

use crate::admission::{DECLINE_REASONS, DECLINED, UNANSWERED};
use std::io;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum OsKind {
    DiskFull,
    Locked,
    AccessDenied,
    InvalidName,
    NotFound,
    ConnReset,
    Timeout,
    Refused,
    Unreachable,
}

pub fn classify(error: &io::Error) -> Option<OsKind> {
    let by_code = match error.raw_os_error() {
        Some(39 | 112) => Some(OsKind::DiskFull),
        Some(32 | 33) => Some(OsKind::Locked),
        Some(5) => Some(OsKind::AccessDenied),
        Some(123 | 161 | 206) => Some(OsKind::InvalidName),
        Some(2 | 3) => Some(OsKind::NotFound),
        Some(10053 | 10054 | 10058) => Some(OsKind::ConnReset),
        Some(10060) => Some(OsKind::Timeout),
        Some(10061) => Some(OsKind::Refused),
        Some(10050 | 10051 | 10064 | 10065) => Some(OsKind::Unreachable),
        _ => None,
    };
    by_code.or(match error.kind() {
        io::ErrorKind::StorageFull | io::ErrorKind::QuotaExceeded => Some(OsKind::DiskFull),
        io::ErrorKind::PermissionDenied => Some(OsKind::AccessDenied),
        io::ErrorKind::InvalidFilename => Some(OsKind::InvalidName),
        io::ErrorKind::NotFound => Some(OsKind::NotFound),
        io::ErrorKind::ConnectionReset | io::ErrorKind::ConnectionAborted | io::ErrorKind::BrokenPipe | io::ErrorKind::UnexpectedEof => {
            Some(OsKind::ConnReset)
        }
        io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock => Some(OsKind::Timeout),
        io::ErrorKind::ConnectionRefused => Some(OsKind::Refused),
        io::ErrorKind::HostUnreachable | io::ErrorKind::NetworkUnreachable | io::ErrorKind::NetworkDown => Some(OsKind::Unreachable),
        _ => None,
    })
}

fn clip(text: &str) -> String {
    if text.chars().count() <= 200 { text.into() } else { format!("{}…", text.chars().take(199).collect::<String>()) }
}

/// Why a receiver is not the device it should be (command line).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum IdentityProblem {
    Claim,
    Certificate,
    NotTrusted,
    NotPinned,
}

/// A failed send for programs (the command line): a short name, and what the device at the other end claimed to be.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Failure {
    pub code: &'static str,
    pub problem: Option<IdentityProblem>,
    pub peer: Option<String>,
}

/// The receiver is still writing this very file: for somebody else, or for a connection that broke a moment ago and that it has
/// not let go of yet.
pub const BUSY: &str = "Bu dosya şu anda başka bir transferde alınıyor; biraz sonra tekrar deneyin.";

/// Everything a send can end with.
#[derive(Debug)]
pub enum SendError {
    Cancelled,
    /// The receiver ended it.
    CancelledByReceiver,
    /// The receiver said no (or did not answer): the reason is one of `DECLINE_REASONS`.
    Declined(&'static str),
    /// The receiver reported an error in its own words.
    Receiver(String),
    /// Everything was sent but the receiver never confirmed it.
    NotConfirmed,
    HandshakeRejected(String),
    BadAnswer(&'static str),
    /// The device at this address is not the one trusted there.
    IdentityChanged,
    Identity(IdentityProblem, Option<String>),
    EncryptionRequired,
    PinnedNotEncrypted,
    /// The receiver has encryption turned off and the user did not want to send like that.
    PlainDeclined,
    CertificateDeclined,
    TrustUnavailable,
    TextNotSupported,
    TextNotConfirmed,
    TextProblem(&'static str),
    SourceMissing,
    SourceNotFile,
    /// The file changed while it was being sent.
    SourceChanged,
    Read(io::Error),
    Tls(String),
    Connect(io::Error),
    Network(io::Error),
}

impl SendError {
    /// Text from a receiver: known refusals stay as they are, the rest is an error report.
    pub fn from_receiver(text: Option<&str>) -> Self {
        let text = text.unwrap_or("").trim();
        match DECLINE_REASONS.into_iter().find(|r| *r == text) {
            Some(reason) => SendError::Declined(reason),
            None => SendError::Receiver(if text.is_empty() { "Alıcı cihaz dosyayı kaydedemedi".into() } else { clip(text) }),
        }
    }

    /// An `offer_ack` without a yes: somebody else's text never becomes ours.
    pub fn offer_refused(reason: Option<&str>) -> Self {
        let reason = reason.unwrap_or("").trim();
        SendError::Declined(DECLINE_REASONS.into_iter().find(|r| *r == reason).unwrap_or(DECLINED))
    }

    /// "Try again in a moment", says the receiver: done by itself.
    pub fn is_busy(&self) -> bool {
        matches!(self, SendError::Receiver(text) if text == BUSY)
    }

    /// Worth another try by itself: only what the network (or a locked file, or a little time) may cure.
    pub fn retryable(&self) -> bool {
        self.is_busy() || matches!(
            self,
            SendError::Connect(_)
                | SendError::Network(_)
                | SendError::Tls(_)
                | SendError::BadAnswer(_)
                | SendError::TrustUnavailable
                | SendError::SourceChanged
                | SendError::Read(_)
        )
    }

    pub fn failure(&self) -> Failure {
        let code = match self {
            SendError::Cancelled => "cancelled",
            SendError::CancelledByReceiver => "cancelled_by_receiver",
            SendError::Declined(reason) if *reason == UNANSWERED => "no_answer_from_receiver",
            SendError::Declined(_) => "declined_by_receiver",
            SendError::Identity(IdentityProblem::NotPinned, _) => "identity_not_pinned",
            SendError::Identity(..) | SendError::IdentityChanged => "identity_mismatch",
            SendError::EncryptionRequired => "encryption_required",
            SendError::TrustUnavailable => "trust_store_unreadable",
            SendError::HandshakeRejected(reason) if reason != "unsupported_version" => "rejected",
            SendError::Connect(_) => "unreachable",
            SendError::SourceMissing => "file_not_found",
            _ => match self.os_kind() {
                Some(OsKind::Refused | OsKind::Unreachable) => "unreachable",
                _ => "transfer_failed",
            },
        };
        let (problem, peer) = match self {
            SendError::Identity(problem, peer) => (Some(*problem), peer.clone()),
            _ => (None, None),
        };
        Failure { code, problem, peer }
    }

    pub fn os_kind(&self) -> Option<OsKind> {
        match self {
            SendError::Read(e) | SendError::Connect(e) | SendError::Network(e) => classify(e),
            _ => None,
        }
    }

    pub fn user_text(&self) -> String {
        let fixed = match self {
            SendError::Cancelled => "Transfer iptal edildi",
            SendError::CancelledByReceiver => "Transfer alıcı tarafından iptal edildi",
            SendError::Declined(reason) => reason,
            SendError::Receiver(text) => return format!("Alıcı cihaz hatası: {text}"),
            SendError::NotConfirmed => {
                "Alıcıdan tamamlanma onayı alınamadı. Dosya karşıya ulaşmış olabilir; lütfen alıcı cihazı kontrol edin."
            }
            SendError::HandshakeRejected(reason) if reason == "unsupported_version" => {
                "Alıcı cihaz uyumsuz bir TransferTCP sürümü kullanıyor. İki cihazda da güncel sürüm olmalı."
            }
            SendError::HandshakeRejected(_) => "Transfer alıcı cihaz tarafından reddedildi.",
            SendError::BadAnswer(_) => "Bağlantı kurulamadı. Alıcı cihazla iletişim sağlanamadı.",
            SendError::IdentityChanged => "Bu adreste artık başka bir cihaz var. Cihaz listesini yenileyip tekrar deneyin.",
            SendError::Identity(..) => {
                "Alıcı cihazın kimliği değişti. Güvenilen cihazları temizleyip tekrar deneyin."
            }
            SendError::EncryptionRequired => "Alıcı şifreli bağlantıyı kabul etmedi; komut satırı yalnızca şifreli gönderir.",
            SendError::PinnedNotEncrypted => "Bu cihaz şifreli bağlantıyla doğrulanmıştı; şifreleme kapalı olduğu için gönderilmedi.",
            SendError::PlainDeclined => "Karşı cihazda şifreleme kapalı; şifresiz gönderim onaylanmadığı için gönderilmedi.",
            SendError::CertificateDeclined => "Kimliği onaylanmayan cihaza gönderilmedi.",
            SendError::TrustUnavailable => "Güvenilen cihaz listesi okunamadı.",
            SendError::TextNotSupported => "Karşı cihazdaki TransferTCP metin almayı bilmiyor; önce onu güncelleyin.",
            SendError::TextNotConfirmed => "Alıcıdan onay gelmedi; metin ulaşmamış olabilir.",
            SendError::TextProblem(problem) => problem,
            SendError::SourceMissing => "Dosya bulunamadı. Dosya silinmiş veya taşınmış olabilir.",
            SendError::SourceNotFile => "Seçilen yol bir dosya değil. Lütfen bir dosya seçin.",
            SendError::SourceChanged => "Dosya gönderilirken değişti; yeniden gönderin.",
            SendError::Tls(_) => "Şifreli oturum kurulamadı. Her iki tarafta da TransferTCP güncel olmalı.",
            SendError::Read(e) => match classify(e) {
                Some(OsKind::NotFound) => "Dosya bulunamadı. Dosya silinmiş veya taşınmış olabilir.",
                _ => "Dosyaya erişim engellendi (okuma izni yok veya başka bir program kilitledi).",
            },
            SendError::Connect(e) | SendError::Network(e) => match classify(e) {
                Some(OsKind::Timeout) => "Zaman aşımı. Alıcı cihaz çok yavaş yanıt veriyor veya ağ bağlantısı kesildi.",
                Some(OsKind::Refused) => "Alıcı cihaza bağlanılamadı: TransferTCP orada çalışmıyor veya bağlantı noktası kapalı.",
                Some(OsKind::Unreachable) => "Alıcı cihaza ulaşılamıyor. Aynı ağda olduğunuzdan emin olun.",
                _ => "Alıcı cihaz bağlantıyı kapattı.",
            },
        };
        fixed.into()
    }
}

/// Everything a receive can end with besides success.
#[derive(Debug)]
pub enum ReceiveError {
    Cancelled,
    /// The connection ended before the last byte: `(received, size)`. The partial file stays for a resume.
    Incomplete(u64, u64),
    /// A sender that must confirm the end did not.
    NoCompletion,
    Integrity,
    TooMuch(u64, u64),
    Disk(io::Error),
    /// The final name could not be written.
    Finalize(io::Error),
    Network(io::Error),
}

impl ReceiveError {
    pub fn user_text(&self) -> String {
        match self {
            ReceiveError::Cancelled => "Transfer iptal edildi".into(),
            ReceiveError::Incomplete(got, size) => format!("Eksik transfer: {got}/{size} byte alındı"),
            ReceiveError::NoCompletion => "Ağ bağlantısı koptu.".into(),
            ReceiveError::Integrity => "Dosya bütünlüğü doğrulanamadı (SHA-256 uyuşmuyor); dosya silindi, lütfen tekrar gönderin.".into(),
            ReceiveError::TooMuch(got, size) => format!("Gönderici bildirilen boyuttan fazla veri gönderdi ({got} > {size})"),
            ReceiveError::Finalize(e) if classify(e) != Some(OsKind::DiskFull) => {
                "Hedef dosya kilitli (başka bir program açık tutuyor olabilir).".into()
            }
            ReceiveError::Disk(e) | ReceiveError::Finalize(e) => match classify(e) {
                Some(OsKind::DiskFull) => "Diskte yeterli boş alan yok.".into(),
                Some(OsKind::Locked) => "Dosya başka bir program (veya antivirüs) tarafından kilitlendi.".into(),
                Some(OsKind::AccessDenied) => "Erişim engellendi (Yazma yetkisi yok).".into(),
                Some(OsKind::InvalidName) => "Dosya adı veya yolu bu sistemde geçersiz.".into(),
                Some(OsKind::NotFound) => "Hedef klasör bulunamadı veya erişilemiyor.".into(),
                _ => clip(&format!("Diske yazma hatası: {e}")),
            },
            ReceiveError::Network(e) => match classify(e) {
                Some(OsKind::Timeout) => "Zaman aşımı. Gönderici cihazdan yanıt alınamadı.".into(),
                Some(OsKind::ConnReset) => "Ağ bağlantısı koptu (Gönderici bağlantıyı kesti).".into(),
                _ => "Ağ bağlantısı koptu.".into(),
            },
        }
    }

    /// The text for the sender; a 1.0 sender only takes this wording as a failure.
    pub fn wire_text(&self, old_sender: bool) -> String {
        if old_sender { format!("Alıcı cihaz dosyayı kaydedemedi: {}", self.user_text()) } else { self.user_text() }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn os_codes_not_digits_in_texts() {
        assert_eq!(classify(&io::Error::from_raw_os_error(112)), Some(OsKind::DiskFull));
        assert_eq!(classify(&io::Error::from_raw_os_error(10061)), Some(OsKind::Refused));
        assert_eq!(classify(&io::Error::other("112 5 32")), None);
        assert_eq!(classify(&io::ErrorKind::UnexpectedEof.into()), Some(OsKind::ConnReset));
    }

    #[test]
    fn receiver_texts() {
        assert!(matches!(SendError::from_receiver(Some(UNANSWERED)), SendError::Declined(r) if r == UNANSWERED));
        assert_eq!(SendError::from_receiver(Some("Diskte yer yok")).user_text(), "Alıcı cihaz hatası: Diskte yer yok");
        assert_eq!(SendError::offer_refused(Some("<b>x</b>")).user_text(), DECLINED);
        assert!(!SendError::from_receiver(None).retryable());
        assert!(SendError::from_receiver(Some(BUSY)).retryable() && !SendError::from_receiver(Some("Diskte yer yok")).retryable());
        assert!(SendError::Network(io::ErrorKind::ConnectionReset.into()).retryable());
        assert!(!SendError::NotConfirmed.retryable());
    }

    #[test]
    fn failures_for_programs() {
        let code = |e: SendError| e.failure().code;
        assert_eq!(code(SendError::Declined(DECLINED)), "declined_by_receiver");
        assert_eq!(code(SendError::Declined(UNANSWERED)), "no_answer_from_receiver");
        assert_eq!(code(SendError::Connect(io::ErrorKind::TimedOut.into())), "unreachable");
        assert_eq!(code(SendError::Network(io::Error::from_raw_os_error(10061))), "unreachable");
        assert_eq!(code(SendError::Network(io::ErrorKind::ConnectionReset.into())), "transfer_failed");
        assert_eq!(code(SendError::HandshakeRejected("unsupported_version".into())), "transfer_failed");
        assert_eq!(code(SendError::HandshakeRejected("user_declined".into())), "rejected");
        let other = SendError::Identity(IdentityProblem::Certificate, Some("ab".into())).failure();
        assert_eq!((other.code, other.problem, other.peer.as_deref()), ("identity_mismatch", Some(IdentityProblem::Certificate), Some("ab")));
    }

    #[test]
    fn old_senders_get_their_wording() {
        let e = ReceiveError::Disk(io::Error::from_raw_os_error(112));
        assert_eq!(e.wire_text(true), "Alıcı cihaz dosyayı kaydedemedi: Diskte yeterli boş alan yok.");
        assert_eq!(e.wire_text(false), "Diskte yeterli boş alan yok.");
    }
}
