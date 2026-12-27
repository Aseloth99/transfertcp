/**
 * The sentences the transfer core writes itself. They are Turkish because they also travel to the other device (an old
 * version shows them as they come), so they are only translated where they are shown. A sentence without a translation
 * (Windows' own words) is shown as it is. The same list as TransferTCP 1.x, plus the new ones.
 */
import type { Lang } from "./i18n";

const EXACT: Record<string, string> = {
  "Alıcı cihaz dosyayı kaydedemedi": "The receiving device could not save the file",
  "Alıcıdan tamamlanma onayı alınamadı. Dosya karşıya ulaşmış olabilir; lütfen alıcı cihazı kontrol edin.": "No completion confirmation from the receiver. The file may have arrived; please check the receiving device.",
  "Alıcı cihaz uyumsuz bir TransferTCP sürümü kullanıyor. İki cihazda da güncel sürüm olmalı.": "The receiving device runs an incompatible TransferTCP version. Both devices need the latest version.",
  "Bağlantı kesildi. Alıcı cihaz yanıt vermiyor.": "Connection lost. The receiving device is not responding.",
  "Zaman aşımı. Alıcı cihaz çok yavaş yanıt veriyor veya ağ bağlantısı kesildi.": "Timed out. The receiving device is responding too slowly or the network connection dropped.",
  "Alıcı cihaza bağlanılamadı: TransferTCP orada çalışmıyor veya bağlantı noktası kapalı.": "Could not connect to the receiving device: TransferTCP is not running there or the port is closed.",
  "Alıcı cihaza ulaşılamıyor. Aynı ağda olduğunuzdan emin olun.": "The receiving device is unreachable. Make sure you are on the same network.",
  "Alıcı cihaz bağlantıyı kapattı.": "The receiving device closed the connection.",
  "Dosyaya erişim engellendi (okuma izni yok veya başka bir program kilitledi).": "Access to the file was denied (no read permission, or another program has it locked).",
  "Zaman aşımı. Alıcı cihaz çok yavaş yanıt veriyor.": "Timed out. The receiving device is responding too slowly.",
  "Ağ bağlantısı koptu.": "The network connection was lost.",
  "Alıcı cihaz dosya bilgisini onaylamadı.": "The receiving device did not acknowledge the file information.",
  "Seçilen yol bir dosya değil. Lütfen bir dosya seçin.": "The selected path is not a file. Please choose a file.",
  "Dosya bulunamadı. Dosya silinmiş veya taşınmış olabilir.": "File not found. It may have been deleted or moved.",
  "Transfer alıcı cihaz tarafından reddedildi.": "The transfer was rejected by the receiving device.",
  "Bu adreste artık başka bir cihaz var. Cihaz listesini yenileyip tekrar deneyin.": "Another device has this address now. Refresh the device list and try again.",
  "Alıcı cihazın kimliği değişti. Güvenilen cihazları temizleyip tekrar deneyin.": "The receiving device's identity changed. Clear the trusted devices and try again.",
  "Şifreli oturum kurulamadı. Her iki tarafta da TransferTCP güncel olmalı.": "Could not establish an encrypted session. TransferTCP must be up to date on both sides.",
  "Bağlantı kurulamadı. Alıcı cihazla iletişim sağlanamadı.": "Could not connect. Communication with the receiving device failed.",
  "Transfer alıcı tarafından iptal edildi": "The transfer was cancelled by the receiver",
  "Alıcı şifreli bağlantıyı kabul etmedi; komut satırı yalnızca şifreli gönderir.": "The receiver does not accept an encrypted connection; the command line sends only encrypted.",
  "Güvenilen cihaz listesi okunamadı.": "The list of trusted devices could not be read.",
  "Karşı cihazda şifreleme kapalı; şifresiz gönderim onaylanmadığı için gönderilmedi.": "Encryption is off on the other device; nothing was sent because you did not allow an unencrypted send.",
  "Bu cihaz şifreli bağlantıyla doğrulanmıştı; şifreleme kapalı olduğu için gönderilmedi.": "This device was verified over an encrypted connection; nothing was sent because encryption is off.",
  "Kimliği onaylanmayan cihaza gönderilmedi.": "Nothing was sent to the device whose identity you did not accept.",
  "El sıkışma yanıtı alınamadı": "No handshake response received",
  "Alıcı gönderimi kabul etmedi.": "The receiver declined the transfer.",
  "Alıcı gönderime yanıt vermedi.": "The receiver did not answer the transfer request.",
  "Dosya alıcının kabul ettiği gönderimde yok.": "The file is not part of the transfer the receiver accepted.",
  "Dosyanın hedef yolu indirme klasörünün dışına çıkıyor.": "The file's destination path leads outside the download folder.",
  "Geçersiz gönderim teklifi.": "Invalid transfer request.",
  "Gönderim teklifine yanıt alınamadı": "No answer to the transfer request",
  "Geçersiz gönderim teklifi yanıtı": "Invalid answer to the transfer request",
  "Geçersiz el sıkışma yanıtı": "Invalid handshake response",
  "Dosya bilgisi yanıtı alınamadı (zaman aşımı veya bağlantı kapandı)": "No file information response (timed out or the connection closed)",
  "Geçersiz dosya bilgisi yanıtı": "Invalid file information response",
  "Ağ bağlantısı koptu": "The network connection was lost",
  "Dosya bütünlüğü doğrulanamadı (SHA-256 uyuşmuyor); dosya silindi, lütfen tekrar gönderin.": "File integrity could not be verified (SHA-256 mismatch); the file was deleted, please send it again.",
  "Diskte yeterli boş alan yok.": "Not enough free disk space.",
  "Dosya başka bir program (veya antivirüs) tarafından kilitlendi.": "The file is locked by another program (or antivirus).",
  "Erişim engellendi (Yazma yetkisi yok).": "Access denied (no write permission).",
  "Dosya adı veya yolu bu sistemde geçersiz.": "The file name or path is not valid on this system.",
  "Hedef klasör bulunamadı veya erişilemiyor.": "The destination folder was not found or is inaccessible.",
  "Ağ bağlantısı koptu (Gönderici bağlantıyı kesti).": "The network connection was lost (the sender disconnected).",
  "Zaman aşımı. Gönderici cihazdan yanıt alınamadı.": "Timed out. No response from the sending device.",
  "Hedef dosya kilitli (başka bir program açık tutuyor olabilir).": "The target file is locked (another program may be holding it open).",
  "Geçersiz transfer kimliği.": "Invalid transfer ID.",
  "Geçersiz dosya adı.": "Invalid file name.",
  "Geçersiz dosya boyutu.": "Invalid file size.",
  "Geçersiz dosya boyutu (negatif veya izin verilen üst sınırı aşıyor).": "Invalid file size (negative or above the allowed limit).",
  "Bu dosya şu anda başka bir transferde alınıyor; biraz sonra tekrar deneyin.": "This file is currently being received in another transfer; try again in a moment.",
  "Gönderici tamamlanma bildirimini göndermedi (bağlantı koptu)": "The sender did not send the completion notice (connection lost)",
  "Benzersiz dosya adı üretilemedi (hedef kilitli olabilir)": "Could not generate a unique file name (the target may be locked)",
  "Karşı cihazdaki TransferTCP metin almayı bilmiyor; önce onu güncelleyin.": "TransferTCP on the other device cannot receive texts yet; update it first.",
  "Alıcıdan onay gelmedi; metin ulaşmamış olabilir.": "No confirmation from the receiver; the text may not have arrived.",
  "Alıcı cihaz metni almadı.": "The receiving device did not accept the text.",
  "Alıcı cihaz metni gösteremedi.": "The receiving device could not show the text.",
  "Geçersiz metin iletisi.": "Invalid text message.",
  "Metin boş.": "The text is empty.",
  "Metin çok uzun.": "The text is too long.",
  "Bilinmeyen hata": "Unknown error",
  "Bağlantı kapandı": "Connection closed",
  "Sunucunun verdiği sağlama toplamı geçersiz biçimde.": "The checksum given by the server is malformed.",
  "İndirme eksik kaldı (boyut uyuşmuyor).": "The download is incomplete (size mismatch).",
  "İndirilen dosyanın boyutu beklenenle uyuşmuyor.": "The downloaded file's size does not match the expected size.",
  "İndirilen dosya boş.": "The downloaded file is empty.",
  "Dosya bütünlüğü doğrulanamadı (checksum).": "File integrity could not be verified (checksum).",
  "Otomatik kurulum yalnızca Windows'ta var. İndirilen dosyayı uygulama klasörüyle değiştirin.": "Automatic installation is only available on Windows. Replace the app folder with the downloaded file.",
  "İndirilen dosya bir exe ya da zip değil": "The downloaded file is neither an exe nor a zip",
  "Transfer iptal edildi": "The transfer was cancelled",
  "Dosya gönderilirken değişti; yeniden gönderin.": "The file changed while it was being sent; please send it again.",
  "Program kapandığı için tamamlanmadı.": "Not finished because the program was closed.",
  "İptal edildi.": "Cancelled.",
  "Klasör bulunamadı.": "The folder was not found.",
};

/** Sentences with a changing part: the pattern, the English text, and whether `x` is translated too. */
const PATTERNS: [RegExp, string, boolean][] = [
  [/^Alıcı cihaz hatası: (?<x>.+)$/s, "Receiver error: {x}", true],
  [/^Alıcı cihaz dosyayı kaydedemedi: (?<x>.+)$/s, "The receiving device could not save the file: {x}", true],
  [/^Diskte yeterli boş alan yok \(gerekli: (?<need>.+?), boş: (?<free>.+?)\)\.$/s, "Not enough free disk space (needed: {need}, free: {free}).", false],
  [/^Geçersiz alan: (?<x>.+?)\.$/s, "Invalid field: {x}.", false],
  [/^Diske yazma hatası: (?<x>.+)$/s, "Disk write error: {x}", false],
  [/^Dosya alınamadı: (?<x>.+)$/s, "Could not receive the file: {x}", true],
  [/^Transfer başarısız: (?<x>.+)$/s, "Transfer failed: {x}", true],
  [/^Eksik transfer: (?<a>\d+)\/(?<b>\d+) byte alındı$/s, "Incomplete transfer: {a}/{b} bytes received", false],
  [/^Gönderici bildirilen boyuttan fazla veri gönderdi \((?<a>\d+) > (?<b>\d+)\)$/s, "The sender sent more data than declared ({a} > {b})", false],
  [/^Dosya klasörü oluşturulamadı: (?<x>.+)$/s, "Could not create the file folder: {x}", false],
  [/^Dosya bulunamadı: (?<x>.+)$/s, "File not found: {x}", false],
  [/^Yol bir dosya değil: (?<x>.+)$/s, "Path is not a file: {x}", false],
  [/^Parça onayı alınamadı \(parça (?<a>\d+)\/(?<b>\d+)\)$/s, "No chunk acknowledgement received (chunk {a}/{b})", false],
  [/^Parça onayı için zaman aşımı \(parça (?<a>\d+)\/(?<b>\d+)\)$/s, "Timed out waiting for the chunk acknowledgement (chunk {a}/{b})", false],
  [/^Geçersiz yanıt türü: (?<x>.+)$/s, "Invalid response type: {x}", false],
  [/^Dosya beklenenden kısa: (?<p>.+) \((?<a>\d+)\/(?<b>\d+) bayt\)$/s, "File shorter than expected: {p} ({a}/{b} bytes)", false],
  [/^Uygulamanın bulunduğu klasöre yazılamıyor \((?<folder>.+)\): (?<x>.+)$/s, "Cannot write to the folder the app is in ({folder}): {x}", false],
];

export function errorIn(lang: Lang, text: string | null | undefined, depth = 0): string {
  const s = (text ?? "").trim();
  // the sizes come with a point from the other device; Turkish writes them with a comma
  if (lang === "tr") return s.replace(/^(.*Diskte yeterli boş alan yok )(\(gerekli: .+)$/s, (_, start: string, sizes: string) => start + sizes.replace(/(\d)\.(\d)/g, "$1,$2"));
  if (!s) return s;
  if (EXACT[s]) return EXACT[s];
  if (depth < 3) {
    for (const [pattern, english, nested] of PATTERNS) {
      const m = pattern.exec(s);
      if (!m?.groups) continue;
      const g = m.groups;
      return english.replace(/\{(\w+)\}/g, (_, k: string) => (nested && k === "x" ? errorIn(lang, g[k], depth + 1) : g[k]));
    }
  }
  return s;
}
