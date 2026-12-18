"""TCP Client for sending files"""

import hashlib
import select
import socket
import ssl
import os
import stat
import time
import threading
import struct
import queue
import uuid
from typing import Optional, Callable
from collections import deque


from . import admission
from .crypto import (
    TrustStoreUnavailable,
    confirm_trusted_peer,
    evaluate_peer,
    find_trusted,
    fingerprint_from_socket,
    get_local_fingerprint,
    is_encryption_enabled,
    local_cert_pem,
    repin_device,
    trust_device,
    wrap_client_socket,
)
from .netio import (
    CONNECT_TIMEOUT,
    HANDSHAKE_TIMEOUT,
    TLS_CHUNK,
    TRANSFER_TIMEOUT,
    tls_chunk_for,
    configure_socket,
    recv_exact,
    send_all,
    socket_has_data,
)
from .protocol import Protocol, MessageType
from .transfer import TransferManager
from ..models.transfer import Transfer, TransferStatus
from ..utils.logger import get_logger
from ..utils import oserr
from ..utils.config import configured_chunk_size, configured_max_concurrent, get_config
from ..utils.fileio import hash_file_prefix
from ..utils.oserr import classify_os_error
from ..utils.ports import DEFAULT_TRANSFER_PORT
from ..utils.helpers import get_hostname


class ReceiverReportedError(Exception):
    """Alıcı cihaz açıkça hata bildirdi (TRANSFER_ERROR, FILE_INFO_REJECT, ACK success=False).

    Kalıcı hatadır: yeniden denenmez; mesaj alıcının kullanıcıya dönük metnidir.
    """

    def __init__(self, message: str):
        self.reported_message = (message or "").strip() or "Alıcı cihaz dosyayı kaydedemedi"
        super().__init__(self.reported_message)


class CompletionNotConfirmed(Exception):
    """Alıcıdan TRANSFER_COMPLETE_ACK alınamadı (zaman aşımı/bağlantı koptu): başarı SAYILMAZ.

    Dosya karşıya ulaşmış olabilir; kopya oluşmaması için otomatik yeniden denenmez.
    """


class TextNotSupported(Exception):
    """Karşı cihaz el sıkışmada "text" özelliğini ilan etmedi (eski sürüm): metin hiç gönderilmez."""


class TextNotConfirmed(Exception):
    """Metin gönderildi ama alıcıdan TEXT_ACK gelmedi (bağlantı koptu / zaman aşımı)."""


class TextSendError(Exception):
    """Metin gönderilemedi; `str(hata)` kullanıcıya dönük (Türkçe çekirdek) metindir, arayüz dilinde gösterilir."""


IDENTITY_CHANGED_TEXT = ("Cihaz kimliği değişti. Bu bir güvenlik uyarısı olabilir; "
                         "alıcı TransferTCP'yi yeniden kurduysa Ayarlar'dan güvenilen cihazları temizleyin.")
CERT_PROMPT_TIMEOUT = 30 * 60.0  # pencere: sertifika değişikliği sorusu en çok bu kadar beklenir (sn); sonra "hayır"
CERT_DECLINE_MEMORY = 60.0  # "hayır" denen sertifika bu kadar sn (her denemede yenilenir) yeniden sorulmaz


class PeerIdentityMismatch(Exception):
    """Alıcı beklenen (önceden güvenilen) cihaz değil (komut satırı). `reason`: "claim" (bildirdiği kimlik
    beklenenlerden değil ya da hiç bildirmedi), "certificate" (TLS sertifikası sabitlenenden farklı),
    "not_trusted" (kimlik artık güvenilenlerde yok) ya da "not_pinned" (kayıtta sabit sertifika yok ve --pin
    verilmedi: kimlik doğrulanamaz).

    Kalıcıdır, yeniden denenmez; hiçbir şey gönderilmeden ve alıcı güvenilenlere eklenmeden bağlantı kapanır.
    """

    def __init__(self, peer_fingerprint: Optional[str] = None, reason: str = "claim"):
        self.peer_fingerprint = peer_fingerprint
        self.reason = reason
        super().__init__("Cihaz kimliği değişti: alıcı, güvenilen cihaz değil.")


# Alıcının kabul kapısından gelen ret gerekçeleri: "Alıcı cihaz hatası:" öneki olmadan gösterilir
_DECLINE_REASONS = (admission.DECLINED_TEXT, admission.TIMEOUT_TEXT, admission.OUTSIDE_OFFER_TEXT)


class OfferDeclined(Exception):
    """Alıcı gönderim teklifini kabul etmedi ya da süresinde yanıt vermedi. Kalıcıdır, yeniden denenmez; hiçbir dosya
    gönderilmez. `str(hata)` gerekçedir: yalnızca bilinen (çevirisi olan) metinlerden biri; alıcı başka bir şey
    yazdıysa "kabul etmedi" sayılır (karşı tarafın metni göndericinin arayüzüne olduğu gibi konmaz)."""

    def __init__(self, reason: Optional[str] = None):
        reason = (reason or "").strip()
        self.reason_text = reason if reason in _DECLINE_REASONS else admission.DECLINED_TEXT
        super().__init__(self.reason_text)
OFFER_ANSWER_WAIT = admission.ASK_TIMEOUT + 30.0  # alıcı en çok ASK_TIMEOUT sn karar bekler; ağ payı
TRUST_TOUCH_SECONDS = admission.TOUCH_SECONDS


class SendCancelled(Exception):
    """Gönderim, alıcının yanıtı beklenirken iptal edildi (kullanıcı ya da komut satırının zaman aşımı/Ctrl+C)."""

    def __init__(self):
        super().__init__("Gönderim iptal edildi")


class EncryptionRequired(Exception):
    """Komut satırı yalnızca TLS ile gönderir (alıcının kimliği sertifikasıyla doğrulanır); alıcı şifreli
    bağlantıyı kabul etmedi. Kalıcıdır, yeniden denenmez; hiçbir şey gönderilmez."""

    def __init__(self):
        super().__init__("Alıcı şifreli bağlantıyı kabul etmedi; komut satırı yalnızca şifreli gönderir.")


class PinnedPeerNotEncrypted(Exception):
    """Pencere: alıcının sertifikası sabitlenmiş (kimliği şifreli oturumda doğrulanmıştı) ama bu oturum şifresiz
    (karşı taraf şifrelemeyi kabul etmedi ya da bu PC'de şifreleme kapalı): sabit sertifika denetlenemez, gönderilmez.
    Kalıcıdır, yeniden denenmez."""

    MESSAGE = "Bu cihaz şifreli bağlantıyla doğrulanmıştı; şifreleme kapalı olduğu için gönderilmedi."

    def __init__(self):
        super().__init__(self.MESSAGE)


class CertificateChangeDeclined(Exception):
    """Pencere: güvenilen cihazın sertifikası değişti ve kullanıcı yeni sertifikaya güvenmedi (ya da soru
    yanıtlanmadı). Dosya gönderimi iptal edilir, metin gönderilmez; yeniden denenmez."""

    MESSAGE = "Sertifikası değişen cihaza gönderilmedi."

    def __init__(self):
        super().__init__(self.MESSAGE)


class _AskCertificateFirst(Exception):
    """İç sinyal: alıcının sabitlenmiş sertifikası değişti ve kullanıcıya sorulacak. Bağlantı soru sürerken tutulmaz
    (alıcı ilk isteği yalnızca birkaç sn bekler); kapatılır, sorulur, onaylanırsa yeniden bağlanılır."""

    def __init__(self, fingerprint: str, cert: str, device_name: str):
        super().__init__("certificate question")
        self.fingerprint, self.cert, self.device_name = fingerprint, cert, device_name


class CertificateChangeRequest:
    """Gönderim iş parçacığından arayüze: güvenilen cihazın sabitlenmiş sertifikası değişti, yeni sertifikaya güvenilip
    gönderime devam edilsin mi? Arayüz (GUI iş parçacığında) `answer(evet_mi)` çağırır. Evet: YALNIZCA bu kaydın
    sertifikası yenisiyle değiştirilir (`repin_device`) ve "sormadan kabul" kapanır (gönderme onayı, o cihazdan
    sorulmadan dosya almaya onay değildir; alıcı tarafında da değişen sertifika yalnızca "her zaman" ile buna döner). Aynı cihaz + sertifika için bekleyen bütün gönderimler aynı
    soruyu paylaşır (klasördeki her dosya ayrı sorulmaz)."""

    def __init__(self, fingerprint: str, cert_sha256: str, device_name: str, ip: str,
                 on_answer: Optional[Callable[["CertificateChangeRequest"], None]] = None):
        self.fingerprint = (fingerprint or "").lower()
        self.cert_sha256 = (cert_sha256 or "").lower()
        self.device_name = device_name or ip
        self.ip = ip
        self.event = threading.Event()
        self.approved = False
        self.repinned = False
        self._on_answer = on_answer
        self._lock = threading.Lock()
        self._answered = False

    @property
    def key(self) -> tuple:
        return self.fingerprint, self.cert_sha256

    def answer(self, approved: bool) -> None:
        with self._lock:
            if self._answered:
                return
            self._answered = True
        self.approved = bool(approved)
        if self.approved:
            try:
                self.repinned = repin_device(self.fingerprint, self.cert_sha256, auto_accept=False)
            except Exception:  # noqa: BLE001 - yazılamadıysa bu oturum yine sürer (bkz. TCPClient._certificate_answered)
                self.repinned = False
        try:
            if self._on_answer is not None:
                self._on_answer(self)
        finally:
            self.event.set()


class SendFailure:
    """Başarısız gönderimin özeti (komut satırı hata kodunu buradan çıkarır). İstisnanın kendisi tutulmaz: geri
    izleme (traceback) ve onun çerçeveleri transfer nesnesiyle birlikte bellekte kalmasın."""

    __slots__ = ("kind", "text", "os_category", "reason", "peer_fingerprint")

    def __init__(self, kind: type, text: str, os_category: Optional[str] = None, reason: Optional[str] = None,
                 peer_fingerprint: Optional[str] = None):
        self.kind, self.text, self.os_category, self.reason = kind, text, os_category, reason
        self.peer_fingerprint = peer_fingerprint

    @classmethod
    def from_error(cls, error: BaseException) -> "SendFailure":
        try:
            category = classify_os_error(error)
        except Exception:
            category = None
        return cls(type(error), str(error), category, getattr(error, "reason", None),
                   getattr(error, "peer_fingerprint", None))

    def is_a(self, kind: type) -> bool:
        return issubclass(self.kind, kind)


class _ChunkReader(threading.Thread):
    """Dosyayı sırayla parçalara okuyup (ve akış SHA-256'sına katıp) en fazla 2 parçayı önden hazır tutar.

    Ağ gönderimi ve alıcı onayı beklenirken disk okuması + özet hesabı paralel yürür; parçalar sırayla
    üretildiği için özet, gönderim sırasıyla aynıdır. `get()` dosya sonunda b"" döndürür; okuma hatasında
    önceki parçalar teslim edildikten sonra özgün hatayı fırlatır (errno'ya göre sınıflandırılsın diye).
    """

    def __init__(self, handle, remaining: int, piece_size: int, hasher):
        super().__init__(daemon=True, name="chunk-reader")
        self._fh = handle
        self._remaining = max(0, remaining)
        self._piece = max(1, piece_size)
        self._hasher = hasher
        self._queue: "queue.Queue[bytes]" = queue.Queue(maxsize=2)
        self._stop_event = threading.Event()
        self._error: Optional[BaseException] = None

    def run(self) -> None:
        try:
            while self._remaining > 0 and not self._stop_event.is_set():
                chunk = self._fh.read(min(self._piece, self._remaining))
                if not chunk:
                    break
                self._remaining -= len(chunk)
                if self._hasher is not None:
                    self._hasher.update(chunk)
                while not self._stop_event.is_set():
                    try:
                        self._queue.put(chunk, timeout=0.2)
                        break
                    except queue.Full:
                        continue
        except Exception as exc:  # okuma hatası (USB çıkarıldı, paylaşım koptu...): get() bunu yeniden fırlatır
            self._error = exc
        finally:
            while not self._stop_event.is_set():
                try:
                    self._queue.put(b"", timeout=0.2)
                    break
                except queue.Full:
                    continue

    def get(self) -> bytes:
        while True:
            try:
                chunk = self._queue.get(timeout=0.5)
            except queue.Empty:
                if not self.is_alive() and self._queue.empty():
                    chunk = b""
                else:
                    continue
            if not chunk and self._error is not None:
                raise self._error
            return chunk

    def stop(self) -> None:
        self._stop_event.set()


class SendAttemptDiag:
    """Tek bir gönderim denemesinin tanı bilgisi (kopma anında günlüğe yazılır).

    Kopmaların nedenini sonradan çözebilmek için: deneme ne kadar sürdü, hangi aşamadaydı,
    kaçıncı parçada/kaç bayttaydı ve alıcıdan gelen son ACK'in gecikmesi/yaşı nedir.
    (Gerçek kopmaların karşı uygulamanın yeniden başlatılmasıyla aynı saniyede toplandığı
    günlükten görülmüştü; bu satırlar o ayrımı kolaylaştırır.)
    """

    def __init__(self):
        self.started = time.monotonic()
        self.stage = "connect"
        self.chunk_index = 0          # sıradaki (henüz ACK'lenmemiş) parça no (0 tabanlı)
        self.total_chunks = 0
        self.bytes_sent = 0
        self.last_ack_latency: Optional[float] = None  # parça gönderiminden ACK'e geçen süre (sn)
        self.last_ack_at: Optional[float] = None       # son ACK'in monotonic zamanı

    def describe(self, filesize: int = 0) -> str:
        now = time.monotonic()
        parts = [
            f"süre={now - self.started:.1f}s",
            f"aşama={self.stage}",
            f"parça={self.chunk_index}/{self.total_chunks}",
            f"gönderilen={self.bytes_sent}" + (f"/{filesize}" if filesize else "") + " B",
        ]
        if self.last_ack_latency is None:
            parts.append("son ACK gecikmesi=yok")
        else:
            parts.append(f"son ACK gecikmesi={self.last_ack_latency * 1000:.0f}ms")
        if self.last_ack_at is not None:
            parts.append(f"son ACK={now - self.last_ack_at:.1f}s önce")
        return ", ".join(parts)


class TCPClient:
    """TCP client for sending file transfers"""

    def __init__(self, transfer_manager: TransferManager):
        """
        Initialize TCP client
        
        Args:
            transfer_manager: Transfer manager instance
        """
        self.transfer_manager = transfer_manager
        self.config = get_config()
        self.logger = get_logger()
        
        self._retry_delays = (1, 5, 10, 30)
        
        # Concurrency semaphore: prevent simultaneous sends from choking router/switch
        max_concurrent = configured_max_concurrent(self.config)
        self._max_concurrent = max_concurrent
        self._send_semaphore = threading.Semaphore(max_concurrent)
        
        # Track active sends to prevent duplicates
        self._active_sends = set()
        
        # Callbacks
        self.on_transfer_started: Optional[Callable] = None
        self.on_transfer_complete: Optional[Callable] = None
        # Pencere: sabitlenmiş sertifika değişti -> kullanıcıya sor (gönderim iş parçacığından çağrılır; arayüz
        # `request.answer(...)` ile yanıtlar). None ise sorulmaz, "Cihaz kimliği değişti" hatası verilir.
        self.on_certificate_changed: Optional[Callable[[CertificateChangeRequest], None]] = None
        self._cert_lock = threading.Lock()
        self._cert_requests: dict = {}   # (kimlik, sertifika) -> bekleyen soru
        self._cert_declined: dict = {}   # (kimlik, sertifika) -> "hayır" kararının geçerli olduğu son an (monotonic)
        self._cert_approved: set = set()  # onaylandı ama kayda yazılamadı (bu süreç boyunca yeniden sorulmaz)

    @property
    def chunk_size(self) -> int:
        """Şifresiz gönderimin parça boyutu: her gönderimde ayardan okunur (değişiklik yeniden başlatmadan geçerli)."""
        return configured_chunk_size(self.config)

    def active_send_count(self) -> int:
        """Henüz bitmemiş gönderim iş parçacıklarının sayısı (komut satırı iptalde bunların bitmesini bekler)."""
        return len(self._active_sends)

    def send_file(self, transfer: Transfer) -> bool:
        """
        Send a file to remote device
        
        Args:
            transfer: Transfer object
            
        Returns:
            True if successful, False otherwise
        """
        # Check if already being sent
        if transfer.transfer_id in self._active_sends:
            self.logger.warning(f"Transfer already in progress: {transfer.filename}")
            return False
        
        # Mark as active
        self._active_sends.add(transfer.transfer_id)
        self._start_send_thread(transfer)
        return True

    def _start_send_thread(self, transfer: Transfer) -> None:
        """Gönderim iş parçacığını başlatır (kimlik `_active_sends`te olmalı; iş parçacığı bitince çıkarır)."""
        thread = threading.Thread(
            target=self._send_file_thread,
            args=(transfer,),
            daemon=True
        )
        thread.start()

    # ------------------------------------------------------------------ toplu gönderim (teklif + dosyalar)
    @staticmethod
    def offer_items(transfers: list) -> tuple:
        """Aktarımlardan teklifin üst düzey öğeleri: tek dosyalar adıyla, klasör dosyaları klasörün adı altında
        toplanır. (öğeler, toplam dosya, toplam bayt) döner."""
        order: list = []
        groups: dict = {}
        for transfer in transfers:
            relative = str(getattr(transfer, "relative_path", None) or "").strip("/")
            if relative and "/" in relative:
                key, name, folder = ("d", relative.split("/", 1)[0]), relative.split("/", 1)[0], True
            else:
                key, name, folder = ("f", transfer.filename), transfer.filename, False
            entry = groups.get(key)
            if entry is None:
                entry = groups[key] = {"name": name, "size": 0, "files": 0, "folder": folder}
                order.append(key)
            entry["size"] += int(transfer.filesize or 0)
            entry["files"] += 1
        items = [groups[key] for key in order]
        return items, sum(i["files"] for i in items), sum(i["size"] for i in items)

    def send_offer(self, ip: str, port: int, device_name: str, items: list, total_files: int, total_bytes: int,
                   expected_fingerprints: Optional[frozenset] = None, session: Optional[dict] = None,
                   allow_pin: bool = False) -> Optional[str]:
        """Alıcıya gönderim teklifi (dosya listesi) iletir ve kararını bekler (alıcının kullanıcısı onaylayabilir).

        Kabulde teklif kimliğini döner; alıcı teklifi bilmiyorsa (eski sürüm) None. Ret ya da yanıtsızlık:
        `OfferDeclined`; beklerken iptal (`session["should_stop"]`): `SendCancelled`. Kimlik/şifreleme hataları
        `_open_session`teki gibi yükselir."""
        offer_id = uuid.uuid4().hex
        session = session if session is not None else {}
        sock = None
        try:
            sock, features = self._open_session(ip, port, device_name, expected_fingerprints=expected_fingerprints,
                                                session=session, allow_pin=allow_pin)
            if Protocol.FEATURE_OFFER not in features:
                return None
            self._send_message(sock, Protocol.create_offer(offer_id, items, total_files, total_bytes))
            waiting = session.get("offer_waiting")
            if waiting is not None:
                waiting(True)  # teklif alıcıda: kartlar "alıcının onayı bekleniyor" der
            try:
                sock.settimeout(OFFER_ANSWER_WAIT)
            except OSError:
                pass
            if not self._wait_readable(sock, session.get("should_stop")):
                raise SendCancelled()
            response = self._receive_message(sock)
            if not response:
                raise Exception("Gönderim teklifine yanıt alınamadı")
            msg_type, data = Protocol.parse_message(response)
            if msg_type != MessageType.OFFER_ACK or data.get('offer_id') != offer_id:
                raise Exception("Geçersiz gönderim teklifi yanıtı")
            if data.get('accepted') is True:
                self.logger.info(f"Gönderim teklifi kabul edildi: {ip}:{port} ({total_files} dosya)")
                return offer_id
            raise OfferDeclined(str(data.get('reason') or ''))
        finally:
            waiting = session.get("offer_waiting")
            if waiting is not None:
                waiting(False)
            session.pop("socket", None)
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def send_batch(self, transfers: list) -> bool:
        """Aynı cihaza giden aktarımları tek gönderim olarak başlatır: önce alıcıya dosya listesi (teklif), kabul
        edilirse dosyalar (her biri kendi iş parçacığında, aynı anda en fazla N). Arka planda yürür; hemen döner.

        Alıcı teklifi bilmiyorsa (eski sürüm) dosyalar doğrudan gönderilir. Ret / yanıtsızlık: bütün aktarımlar
        "kabul edilmedi" hatasıyla biter (hiçbir dosya gitmez). Kimlik/şifreleme hatası da hepsine yazılır. Geçici
        hatada (kopan bağlantı) teklif dosya gönderimiyle aynı aralıklarla yeniden denenir; yine olmazsa hata bütün
        aktarımlara yazılır (teklifsiz gönderime düşülmez: alıcının sorusu atlanmasın). Teklif beklenirken iptal
        edilen aktarım gönderilmez."""
        batch = [t for t in transfers if t is not None and t.transfer_id not in self._active_sends]
        if not batch:
            return False
        for transfer in batch:
            self._active_sends.add(transfer.transfer_id)
        threading.Thread(target=self._batch_thread, args=(batch,), daemon=True, name="send-batch").start()
        return True

    def _batch_thread(self, batch: list) -> None:
        first = batch[0]
        def offer_waiting(on: bool) -> None:
            for transfer in batch:
                transfer.awaiting_acceptance = on

        session = {"should_stop": lambda: all(t.status == TransferStatus.CANCELLED for t in batch),
                   "offer_waiting": offer_waiting, "batch": batch}
        for transfer in batch:
            transfer.session = session  # komut satırı kesmede teklif soketini kapatabilsin (`abort`)
        error: Optional[BaseException] = None
        try:
            port = getattr(first, "device_port", None) or self.config.get('transfer', 'port', DEFAULT_TRANSFER_PORT)
            for part in self._offer_parts(batch):
                items, files, size = self.offer_items(part)
                offer_id = self._offer_with_retries(first, port, items, files, size, session)
                for transfer in part:
                    transfer.offer_id = offer_id
                pinned_now = bool(session.get("pinned_now"))
                if pinned_now:
                    for transfer in batch:
                        transfer.identity_pinned_now = True
        except SendCancelled:
            error = None
        except Exception as failed:  # noqa: BLE001 - ret, kimlik, ağ: teklif kabul edilmeden hiçbir dosya gitmez
            error = failed
        finally:
            for transfer in batch:
                transfer.awaiting_acceptance = False
        if isinstance(error, CertificateChangeDeclined):
            for transfer in batch:  # pencere: değişen sertifikaya güvenilmedi -> gönderim iptal (tek dosyadaki gibi)
                self._active_sends.discard(transfer.transfer_id)
                if transfer.status != TransferStatus.CANCELLED:
                    self.transfer_manager.cancel_transfer(transfer.transfer_id)
            return
        for transfer in batch:
            if transfer.status == TransferStatus.CANCELLED:
                self._active_sends.discard(transfer.transfer_id)
                continue
            if error is not None:
                self._active_sends.discard(transfer.transfer_id)
                transfer.failure = SendFailure.from_error(error)
                self.transfer_manager.complete_transfer(transfer.transfer_id, success=False,
                                                        error_message=self._user_error(error))
                continue
            self._start_send_thread(transfer)
        if error is not None:
            self.logger.info(f"{first.device_ip}: toplu gönderim başlamadı: {error}")

    def _offer_with_retries(self, first: Transfer, port: int, items: list, files: int, size: int,
                            session: dict) -> Optional[str]:
        """Teklifi gönderir; kopan bağlantı / kilitli güven listesi gibi geçici hatalarda dosya gönderimiyle aynı
        aralıklarla yeniden dener. Ret, kimlik ve şifreleme hataları ile iptal hemen yükselir."""
        delays = list(self._retry_delays)
        attempt = 0
        while True:
            try:
                return self.send_offer(
                    first.device_ip, port, first.device_name or first.device_ip, items, files, size,
                    expected_fingerprints=getattr(first, "expected_fingerprints", None), session=session,
                    allow_pin=bool(getattr(first, "allow_pin", False)),
                )
            except SendCancelled:
                raise
            except Exception as error:  # noqa: BLE001
                should_stop = session.get("should_stop") or (lambda: False)
                if should_stop() or not delays or not self._is_retryable(error, first):
                    raise
                attempt += 1
                delay = delays.pop(0)
                self.logger.warning(f"{first.device_ip}: gönderim teklifi iletilemedi ({error}); {delay}s sonra "
                                    f"deneme {attempt}/{len(self._retry_delays)}")
                for transfer in session.get("batch") or ():
                    transfer.retry_attempt = attempt  # kart "Yeniden deneniyor (n)" der
                    transfer.advance(TransferStatus.CONNECTING)
                deadline = time.monotonic() + delay
                while time.monotonic() < deadline:
                    if should_stop():
                        raise SendCancelled() from error
                    time.sleep(0.1)

    @staticmethod
    def _offer_parts(batch: list) -> list:
        """Teklif başına en çok OFFER_MAX_ITEMS üst düzey öğe: aynı klasörün dosyaları aynı parçada kalır."""
        parts: list = []
        current: list = []
        names: set = set()
        for transfer in batch:
            relative = str(getattr(transfer, "relative_path", None) or "").strip("/")
            key = ("d", relative.split("/", 1)[0]) if relative and "/" in relative else ("f", transfer.transfer_id)
            if key not in names and len(names) >= Protocol.OFFER_MAX_ITEMS:
                parts.append(current)
                current, names = [], set()
            names.add(key)
            current.append(transfer)
        if current:
            parts.append(current)
        return parts
    
    def _is_retryable(self, error: Exception, transfer: Transfer) -> bool:
        if transfer.status == TransferStatus.CANCELLED:
            return False
        if isinstance(error, (NameError, TypeError, AttributeError)):
            return False
        # Alıcının bildirdiği hata, onaysız tamamlanma ve kimlik/şifreleme reddi kalıcıdır (aynı sonucu tekrar alırız).
        # Okunamayan güven deposu (TrustStoreUnavailable) geçicidir (kilit): yeniden denenir.
        if isinstance(error, (ReceiverReportedError, CompletionNotConfirmed, PeerIdentityMismatch,
                              EncryptionRequired, PinnedPeerNotEncrypted, CertificateChangeDeclined,
                              SendCancelled, OfferDeclined)):
            return False
        message = str(error)
        fatal = (
            "Transfer reddedildi",
            "Transfer rejected",
            "Cihaz kimliği değişti",
            "Yol bir dosya değil",
            "Dosya bulunamadı",
            "Path is not a file",
            "File not found",
        )
        return not any(token in message for token in fatal)

    def _wait_retry(self, transfer: Transfer, delay: float) -> bool:
        deadline = time.time() + delay
        while time.time() < deadline:
            if transfer.status == TransferStatus.CANCELLED:
                return False
            time.sleep(0.2)
        return transfer.status != TransferStatus.CANCELLED

    def _user_error(self, error: Exception) -> str:
        error_msg = str(error)
        if isinstance(error, OfferDeclined):
            return error.reason_text
        if isinstance(error, ReceiverReportedError):
            if error.reported_message in _DECLINE_REASONS:
                return error.reported_message
            return f"Alıcı cihaz hatası: {error.reported_message}"
        if isinstance(error, TextNotSupported):
            return "Karşı cihazdaki TransferTCP metin almayı bilmiyor; önce onu güncelleyin."
        if isinstance(error, TextNotConfirmed):
            return "Alıcıdan onay gelmedi; metin ulaşmamış olabilir."
        if isinstance(error, EncryptionRequired):
            return "Alıcı şifreli bağlantıyı kabul etmedi; komut satırı yalnızca şifreli gönderir."
        if isinstance(error, TrustStoreUnavailable):
            return "Güvenilen cihaz listesi okunamadı."
        if isinstance(error, PinnedPeerNotEncrypted):
            return "Bu cihaz şifreli bağlantıyla doğrulanmıştı; şifreleme kapalı olduğu için gönderilmedi."
        if isinstance(error, CertificateChangeDeclined):
            return "Sertifikası değişen cihaza gönderilmedi."
        if isinstance(error, CompletionNotConfirmed):
            return ("Alıcıdan tamamlanma onayı alınamadı. Dosya karşıya ulaşmış olabilir; "
                    "lütfen alıcı cihazı kontrol edin.")
        if "unsupported_version" in error_msg:
            return "Alıcı cihaz uyumsuz bir TransferTCP sürümü kullanıyor. İki cihazda da güncel sürüm olmalı."
        if "Parça onayı alınamadı" in error_msg or "No chunk ack received" in error_msg:
            return "Bağlantı kesildi. Alıcı cihaz yanıt vermiyor."
        # Gerçek errno/winerror/istisna türüne göre (socket.timeout mesajı yalnızca "timed out" der)
        category = classify_os_error(error)
        if category == oserr.TIMEOUT:
            return "Zaman aşımı. Alıcı cihaz çok yavaş yanıt veriyor veya ağ bağlantısı kesildi."
        if category == oserr.REFUSED:
            return "Alıcı cihaza bağlanılamadı: TransferTCP orada çalışmıyor veya bağlantı noktası kapalı."
        if category == oserr.UNREACHABLE:
            return "Alıcı cihaza ulaşılamıyor. Aynı ağda olduğunuzdan emin olun."
        if category == oserr.CONN_RESET:
            return "Alıcı cihaz bağlantıyı kapattı."
        if category == oserr.ACCESS_DENIED:
            return "Dosyaya erişim engellendi (okuma izni yok veya başka bir program kilitledi)."
        if "zaman aşımı" in error_msg.lower() or "timeout" in error_msg.lower() or "timed out" in error_msg.lower():
            return "Zaman aşımı. Alıcı cihaz çok yavaş yanıt veriyor."
        if "Ağ bağlantısı koptu" in error_msg or "Connection may be broken" in error_msg:
            return "Ağ bağlantısı koptu."
        if "Dosya bilgisi yanıtı alınamadı" in error_msg or "No file info response" in error_msg:
            return "Alıcı cihaz dosya bilgisini onaylamadı."
        if "WinError 10054" in error_msg or "forcibly closed" in error_msg or "bağlantıyı kapattı" in error_msg:
            return "Alıcı cihaz bağlantıyı kapattı."
        if "Yol bir dosya değil" in error_msg or "Path is not a file" in error_msg:
            return "Seçilen yol bir dosya değil. Lütfen bir dosya seçin."
        if "Dosya bulunamadı" in error_msg or "File not found" in error_msg:
            return "Dosya bulunamadı. Dosya silinmiş veya taşınmış olabilir."
        if "Transfer reddedildi" in error_msg or "Transfer rejected" in error_msg:
            return "Transfer alıcı cihaz tarafından reddedildi."
        if "Cihaz kimliği değişti" in error_msg:
            return "Alıcı cihazın kimliği değişti. Güvenilen cihazları temizleyip tekrar deneyin."
        import ssl
        if isinstance(error, ssl.SSLError) or "tls 1.3" in error_msg.lower() or "ssl" in error_msg.lower():
            return "Şifreli oturum kurulamadı. Her iki tarafta da TransferTCP güncel olmalı."
        if "El sıkışma" in error_msg or "handshake" in error_msg.lower():
            return "Bağlantı kurulamadı. Alıcı cihazla iletişim sağlanamadı."
        # Eskiden 50 karakterde kesiliyordu; arayüzde taşmayacak makul bir üst sınır
        return f"Transfer başarısız: {error_msg if len(error_msg) <= 200 else error_msg[:199] + '…'}"

    def _fail_send(self, transfer: Transfer, error: Exception) -> None:
        self.logger.exception(f"Error sending file {transfer.filename}: {error}")
        self.logger.error(
            f"Transfer details: filepath={transfer.filepath}, filesize={transfer.filesize}, "
            f"relative_path={getattr(transfer, 'relative_path', None)}"
        )
        self.logger.error(f"{transfer.filename}: son deneme tanısı: {self._diag_text(transfer)}")
        if transfer.status == TransferStatus.CANCELLED:
            return
        transfer.failure = SendFailure.from_error(error)  # komut satırı hata kodunu buradan çıkarır
        self.transfer_manager.complete_transfer(
            transfer.transfer_id,
            success=False,
            error_message=self._user_error(error),
        )

    def _diag_text(self, transfer: Transfer) -> str:
        """Son gönderim denemesinin tanı satırı (deneme hiç başlamadıysa kısa bir not)."""
        diag = getattr(transfer, "_attempt_diag", None)
        if diag is None:
            return "deneme başlamadı"
        return diag.describe(getattr(transfer, "filesize", 0) or 0)

    def _acquire_send_slot(self, transfer: Transfer) -> bool:
        """Gönderici yuvasını (aynı anda en fazla N gönderim) alır.

        Yuva doluysa transfer açıkça "sırada" işaretlenir (arayüzde 0 B'de sessiz "Bekliyor..."
        yerine "Sırada (aynı anda en fazla N)" görünür). Beklerken iptal edilirse False döner.
        """
        if self._send_semaphore.acquire(blocking=False):
            return True
        transfer.queue_limit = self._max_concurrent
        transfer.queued_for_slot = True
        queued_at = time.monotonic()
        self.logger.info(
            f"{transfer.filename}: sırada (aynı anda en fazla {self._max_concurrent} gönderim); "
            f"yuva bekleniyor"
        )
        try:
            while True:
                if transfer.status == TransferStatus.CANCELLED:
                    return False
                if self._send_semaphore.acquire(timeout=0.2):
                    break
        finally:
            transfer.queued_for_slot = False
        self.logger.info(
            f"{transfer.filename}: sıradan çıktı ({time.monotonic() - queued_at:.1f}s bekledi)"
        )
        return True

    def _send_file_thread(self, transfer: Transfer):
        """Send file in separate thread, retrying on dropped connections."""
        if not self._acquire_send_slot(transfer):
            self._active_sends.discard(transfer.transfer_id)
            return
        try:
            delays = (0,) + self._retry_delays
            try:
                self.logger.info(
                    f"Starting transfer thread for: {transfer.filename} "
                    f"(path: {transfer.filepath}, size: {transfer.filesize}, "
                    f"relative_path={getattr(transfer, 'relative_path', None)})"
                )
                for attempt, delay in enumerate(delays):
                    if transfer.status == TransferStatus.CANCELLED:
                        return
                    transfer.retry_attempt = attempt
                    if delay:
                        if not transfer.advance(TransferStatus.CONNECTING):
                            return
                        self.logger.warning(
                            f"{transfer.filename}: bağlantı koptu, {delay}s sonra deneme "
                            f"{attempt}/{len(self._retry_delays)}"
                        )
                        if not self._wait_retry(transfer, delay):
                            return
                    try:
                        self._send_file_once(transfer)
                        return
                    except Exception as error:
                        if transfer.status == TransferStatus.CANCELLED:
                            return
                        if not self._is_retryable(error, transfer) or attempt >= len(delays) - 1:
                            self._fail_send(transfer, error)
                            return
                        self.logger.warning(
                            f"{transfer.filename}: deneme {attempt + 1}/{len(delays)} başarısız "
                            f"({error}); {self._diag_text(transfer)}; yeniden denenecek"
                        )
            finally:
                self._active_sends.discard(transfer.transfer_id)
        finally:
            self._send_semaphore.release()


    def _open_session(self, ip: str, port: int, trust_name: str,
                      diag: Optional["SendAttemptDiag"] = None,
                      expected_fingerprints: Optional[frozenset] = None,
                      session: Optional[dict] = None,
                      allow_pin: bool = False):
        """Bağlan, el sıkış, TLS'e geç ve alıcının kimliğini denetle (bkz. `_open_session_once`). Sabitlenmiş sertifika
        değiştiyse bağlantı kapatılır, kullanıcıya sorulur ve onaylanırsa yeniden bağlanılır: alıcı, kullanıcı
        düşünürken ilk isteği beklemez (birkaç sn sonra bağlantıyı kapatırdı). Art arda üç kez farklı sertifika
        gelirse gönderilmez."""
        session = session if session is not None else {}
        for _round in range(3):
            try:
                return self._open_session_once(ip, port, trust_name, diag, expected_fingerprints, session, allow_pin)
            except _AskCertificateFirst as question:
                self._confirm_certificate_change(question.fingerprint, question.cert, question.device_name, ip,
                                                 session.get("should_stop"))
        self.logger.warning(f"{ip}: sertifika onaydan sonra yine değişti; gönderilmedi")
        raise Exception(IDENTITY_CHANGED_TEXT)

    def _open_session_once(self, ip: str, port: int, trust_name: str,
                           diag: Optional["SendAttemptDiag"] = None,
                           expected_fingerprints: Optional[frozenset] = None,
                           session: Optional[dict] = None,
                           allow_pin: bool = False):
        """Bağlan, el sıkış, (iki taraf destekliyorsa) TLS'e geç ve alıcının kimliğini denetle.

        Dosya ve metin gönderimi aynı yolu kullanır. (soket, ortak özellikler) döner; bir adım başarısız olursa
        soket kapatılır ve istisna aynen yükselir (mesajlar `_user_error` ile kullanıcı metnine çevrilir).

        Pencere: alıcı ilk görüşte güvenilir; ilk TLS oturumunda sunduğu sertifika güvenilen kayda sabitlenir.
        Sertifikası sabitlenmiş cihaza şifresiz gönderilmez (`PinnedPeerNotEncrypted`). Sonraki bir oturumda farklı
        sertifika gelirse kullanıcıya sorulur (`on_certificate_changed`, arayüz iş parçacığında): evet ise yalnızca o
        kaydın sertifikası değişir ve gönderim sürer, hayır ise `CertificateChangeDeclined`.

        `expected_fingerprints` verilirse (komut satırı) daha sıkı ve hiç sormaz: TLS zorunludur
        (`EncryptionRequired`), alıcının bildirdiği kimlik bu kümeden olmalı ve sunduğu sertifika o kimliğin
        sabitlenmiş sertifikasıyla aynı olmalıdır; değilse `PeerIdentityMismatch` yükselir ve hiçbir şey gönderilmez.
        Sabit sertifika yoksa da gönderilmez (`PeerIdentityMismatch`, reason "not_pinned"); yalnızca `allow_pin`
        (--pin) ile sunulan sertifika sabitlenir (`session["pinned_now"]`). Güvenilenlere yeni kayıt eklenmez, cihaz
        adı değişmez.

        `session` (sözlük): açılan soket (`socket`; kesmede bloke iş parçacığını çözmek için) ile doğrulanan
        kimlik (`fingerprint`, `cert_sha256`, `pinned_now`) buraya yazılır; `session["should_stop"]` (çağrılabilir)
        doğru dönerse alıcının yanıtı (ya da kullanıcının sertifika yanıtı) beklenirken `SendCancelled` yükselir.
        """
        diag = diag if diag is not None else SendAttemptDiag()
        session = session if session is not None else {}
        strict = expected_fingerprints is not None
        allowed = frozenset(str(fp).lower() for fp in (expected_fingerprints or ()))
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        session["socket"] = sock
        try:
            sock.settimeout(CONNECT_TIMEOUT)  # Hızlı LAN bağlantı zaman aşımı: 21 sn Windows takılmasını önler
            self.logger.info(f"Connecting to {ip}:{port}")

            sock.connect((ip, port))
            configure_socket(sock, HANDSHAKE_TIMEOUT)
            diag.stage = "handshake"

            # Send handshake with encryption capabilities (STARTTLS negotiation)
            device_name = self.config.get('general', 'device_name', get_hostname())
            hostname = get_hostname()
            supports_enc = True if strict else is_encryption_enabled()
            local_fp = get_local_fingerprint()
            # Şifreli oturumda alıcı göndericinin kimliğini bu sertifikayla doğrular (karşılıklı TLS)
            cert_pem = None
            if supports_enc:
                try:
                    cert_pem = local_cert_pem()
                except Exception as cert_error:  # noqa: BLE001 - kimlik okunamazsa eski biçimle devam
                    self.logger.warning(f"Kimlik sertifikası el sıkışmaya eklenemedi: {cert_error}")

            handshake = Protocol.create_handshake(
                device_name,
                hostname,
                fingerprint=local_fp,
                supports_encryption=supports_enc,
                proto=Protocol.PROTO_VERSION,
                features=Protocol.LOCAL_FEATURES,
                cert=cert_pem,
            )
            self._send_message(sock, handshake)

            # Wait for handshake ack (alıcı kullanıcısına onay sorabilir: beklerken iptal hemen fark edilir)
            if not self._wait_readable(sock, session.get("should_stop")):
                raise SendCancelled()
            response = self._receive_message(sock)
            if not response:
                raise Exception("El sıkışma yanıtı alınamadı")

            msg_type, data = Protocol.parse_message(response)
            if msg_type == MessageType.HANDSHAKE_REJECT:
                raise Exception(f"Transfer reddedildi: {data.get('reason', 'Bilinmeyen')}")
            if msg_type != MessageType.HANDSHAKE_ACK:
                raise Exception("Geçersiz el sıkışma yanıtı")
            if not Protocol.is_compatible_version(response):
                raise Exception("Transfer reddedildi: unsupported_version")

            peer_claim = str(data.get('fingerprint') or '').lower()
            remote_supports_enc = bool(data.get('supports_encryption', False))
            if strict:
                if peer_claim not in allowed:
                    raise PeerIdentityMismatch(peer_claim or None, "claim")
                if not remote_supports_enc:
                    raise EncryptionRequired()

            # Karşı taraf proto/features ilan etmiyorsa (eski sürüm) boş küme: eski davranış
            features = Protocol.negotiate_features(data)
            self.logger.info(f"Peer proto={data.get('proto', 1)}, features={sorted(features)}")

            use_tls = supports_enc and remote_supports_enc
            diag.stage = "tls" if use_tls else "plain"
            if use_tls:
                sock = wrap_client_socket(sock)
                session["socket"] = sock
                configure_socket(sock, TRANSFER_TIMEOUT)
                self.logger.info("TLS 1.3 session established")
            else:
                configure_socket(sock, TRANSFER_TIMEOUT)
                self.logger.info("Transferring over plain TCP (remote device does not support TLS or encryption disabled)")

            cert = (fingerprint_from_socket(sock) or "").lower() if use_tls else ""
            if strict:
                if not cert:
                    raise PeerIdentityMismatch(peer_claim, "certificate")
                verdict = confirm_trusted_peer(peer_claim, cert, ip, allow_pin=allow_pin)
                if verdict == "mismatch":
                    self.logger.warning(f"{ip}: TLS sertifikası sabitlenenden farklı; gönderilmedi")
                    raise PeerIdentityMismatch(peer_claim, "certificate")
                if verdict == "missing":
                    raise PeerIdentityMismatch(peer_claim, "not_trusted")
                if verdict == "not_pinned":
                    self.logger.warning(f"{ip}: güvenilen cihazın sabit sertifikası yok (--pin verilmedi); gönderilmedi")
                    raise PeerIdentityMismatch(peer_claim, "not_pinned")
                session.update(fingerprint=peer_claim, cert_sha256=cert, pinned_now=verdict == "pinned")
                return sock, features

            if peer_claim:
                status, _previous = evaluate_peer(peer_claim, ip)
                if status == "mismatch":
                    raise Exception(IDENTITY_CHANGED_TEXT)
                # Sıkı okuma: kilitli dosya "kayıt yok" sanılıp sabit sertifika denetimi atlanmasın (geçici; yeniden denenir)
                record = find_trusted(peer_claim, strict=True)
                pinned = str((record or {}).get("cert_sha256") or "").lower()
                if pinned and not use_tls:
                    self.logger.warning(f"{ip}: sertifikası sabitlenmiş cihaz şifresiz oturum açtı; gönderilmedi")
                    raise PinnedPeerNotEncrypted()
                if pinned and pinned != cert:
                    if not cert:
                        raise Exception(IDENTITY_CHANGED_TEXT)
                    with self._cert_lock:
                        approved = (peer_claim.lower(), cert) in self._cert_approved
                    if not approved:
                        # Soru sürerken bağlantı tutulmaz: kapanır (aşağıda), sorulur, onaylanırsa yeniden bağlanılır
                        raise _AskCertificateFirst(peer_claim, cert, trust_name or ip)
                self._record_receiver(peer_claim, record, pinned, trust_name or ip, ip, cert)
            return sock, features
        except BaseException:
            try:
                sock.close()
            except OSError:
                pass
            raise

    def _record_receiver(self, fingerprint: str, record: Optional[dict], pinned: str, name: str, ip: str,
                         cert: Optional[str]) -> None:
        """Gönderilen alıcının güven kaydı. Aynı güven listesini bu bilgisayarın alıcısı da kullandığı için, alıcının
        yalnızca İDDİA ettiği kimlik kayda güç vermez:

        * kayıt yok: ad, adres ve sunduğu sertifika kaydedilir; "sormadan kabul" ALMAZ (kullanıcı ilk gelen gönderimde
          kendisi seçer)
        * sabit sertifikası eşleşti (ya da kullanıcı değişikliği onayladı): ad, adres, son görülme güncellenir
        * sertifikası sabitlenmemiş eski kayıt, KAYITLI adresinden cevap verdi: ilk kanıt sabitlenir ama "sormadan
          kabul" KAPANIR (alıcı tarafıyla aynı kural: ilk kanıt kendiliğinden sormadan kabul vermez; o adreste
          başka bir cihaz da olabilir. Bu cihazdan ilk gelen gönderim bir kez, "her zaman" kutusuyla sorulur)
        * sertifikası sabitlenmemiş eski kayıt, BAŞKA adresten cevap verdi: kayda dokunulmaz (kimlik yayından
          kopyalanmış olabilir; aksi hâlde taklitçinin sertifikası sabitlenir ve bize sorulmadan gönderebilirdi)
        """
        if record is None:
            trust_device(fingerprint, name, ip, cert_sha256=cert or None, auto_accept=False,
                         min_touch_seconds=TRUST_TOUCH_SECONDS)
        elif pinned:
            trust_device(fingerprint, name, ip, min_touch_seconds=TRUST_TOUCH_SECONDS)
        elif str(record.get("ip") or "") == ip:
            trust_device(fingerprint, name, ip, cert_sha256=cert or None,
                         auto_accept=False if cert else None, min_touch_seconds=TRUST_TOUCH_SECONDS)
        else:
            self.logger.warning(
                f"{ip}: alıcının bildirdiği kimlik başka adreste ({record.get('ip')}) kayıtlı ve sertifikası sabit "
                f"değil; güvenilen kayıt değiştirilmedi"
            )

    def _confirm_certificate_change(self, fingerprint: str, cert: str, device_name: str, ip: str,
                                    should_stop: Optional[Callable[[], bool]] = None) -> None:
        """Pencere: sabitlenmiş sertifika değişti. Kullanıcıya sorar ve yanıtı bekler; onaylanırsa döner.

        Aynı (kimlik, sertifika) için bekleyen gönderimler tek soruyu paylaşır; "hayır" `CERT_DECLINE_MEMORY` sn
        hatırlanır (klasörün kalan dosyaları yeniden sormadan iptal olur). Hayır / yanıtsız: `CertificateChangeDeclined`;
        beklerken gönderim iptal edilirse `SendCancelled`; soracak arayüz yoksa "Cihaz kimliği değişti" hatası."""
        key = ((fingerprint or "").lower(), (cert or "").lower())
        callback = self.on_certificate_changed
        with self._cert_lock:
            if key in self._cert_approved:
                return
            until = self._cert_declined.get(key)
            if until is not None and time.monotonic() < until:
                raise CertificateChangeDeclined()  # süreyi uzatmaz: yanlışlıkla "hayır" diyen 60 sn sonra yeniden sorulur
            if callback is None:
                self.logger.warning(f"{ip}: TLS sertifikası sabitlenenden farklı; soracak arayüz yok, gönderilmedi")
                raise Exception(IDENTITY_CHANGED_TEXT)
            request = self._cert_requests.get(key)
            owner = request is None
            if owner:
                request = CertificateChangeRequest(key[0], key[1], device_name, ip, on_answer=self._certificate_answered)
                self._cert_requests[key] = request
        if owner:
            self.logger.warning(f"{ip}: TLS sertifikası sabitlenenden farklı; kullanıcıya soruluyor")
            try:
                callback(request)
            except Exception as error:  # noqa: BLE001 - sorulamadıysa "hayır"
                self.logger.error(f"Sertifika değişikliği sorulamadı: {error}")
                request.answer(False)
        deadline = time.monotonic() + CERT_PROMPT_TIMEOUT
        while not request.event.wait(0.25):
            if should_stop is not None and should_stop():
                raise SendCancelled()
            if time.monotonic() >= deadline:
                self.logger.warning(f"{ip}: sertifika değişikliği sorusu yanıtlanmadı; gönderilmedi")
                with self._cert_lock:
                    self._cert_declined[key] = time.monotonic() + CERT_DECLINE_MEMORY
                raise CertificateChangeDeclined()
        if not request.approved:
            raise CertificateChangeDeclined()
        self.logger.info(f"{ip}: yeni sertifika kullanıcı onayıyla kabul edildi")

    def _certificate_answered(self, request: CertificateChangeRequest) -> None:
        """Sertifika sorusu yanıtlandı (arayüz iş parçacığında): bekleyen soru kaldırılır, karar hatırlanır."""
        with self._cert_lock:
            if self._cert_requests.get(request.key) is request:
                del self._cert_requests[request.key]
            if request.approved:
                self._cert_declined.pop(request.key, None)
                if not request.repinned:  # kayda yazılamadı: bu süreçte aynı sertifika yeniden sorulmasın
                    self._cert_approved.add(request.key)
            else:
                self._cert_declined[request.key] = time.monotonic() + CERT_DECLINE_MEMORY

    def verify_identity(self, ip: str, port: int, allowed: frozenset, allow_pin: bool = False) -> dict:
        """Komut satırı: yalnızca bağlanıp alıcının kimliğini doğrular (TLS + sabitlenmiş sertifika), hiçbir şey
        göndermeden kapatır. Doğrulanan kimliği döndürür (`fingerprint`, `cert_sha256`, `pinned_now`)."""
        session: dict = {}
        sock, _features = self._open_session(ip, port, "", expected_fingerprints=frozenset(allowed), session=session,
                                             allow_pin=allow_pin)
        try:
            sock.close()
        except OSError:
            pass
        session.pop("socket", None)
        return session

    def is_sending(self, transfer_id: str) -> bool:
        """Bu aktarımın gönderim iş parçacığı hâlâ çalışıyor mu?"""
        return transfer_id in self._active_sends

    @staticmethod
    def abort(target) -> bool:
        """Kesmede (komut satırı) iptal edilmiş ama bloke kalmış gönderimin soketini işletim sistemi düzeyinde
        kapatır: bekleyen okuma/yazma hemen döner ve iş parçacığı biter. `target`: aktarım ya da `send_text`e
        verilen oturum sözlüğü. Soketin TLS durumuna dokunulmaz (o nesneyi kullanan iş parçacığıyla yarışmamak
        için `socket.socket.shutdown`); alıcıya iptal iletisini gönderim iş parçacığı kendisi yollar."""
        session = target if isinstance(target, dict) else (getattr(target, "session", None) or {})
        sock = session.get("socket")
        if sock is None:
            return False
        try:
            socket.socket.shutdown(sock, socket.SHUT_RDWR)
            return True
        except OSError:
            return False

    def send_text(self, ip: str, port: int, device_name: str, text: str,
                  expected_fingerprints: Optional[frozenset] = None, session: Optional[dict] = None,
                  allow_pin: bool = False) -> str:
        """Kısa metni/bağlantıyı karşıya iletir ve alındı onayını bekler (tek deneme, çağıran iş parçacığında).

        Başarıda ileti kimliğini döner. Hata olursa `TextSendError` yükselir; `str(hata)` kullanıcıya dönük metindir.
        Onay gelmezse hata sayılır (metin karşıya ulaşmış olabilir; kullanıcı isterse yeniden gönderir).
        `expected_fingerprints` / `session` / `allow_pin`: bkz. `_open_session` (komut satırı).
        """
        problem = Protocol.validate_text_message({'message_id': 'x', 'text': text})
        if problem:
            raise TextSendError(problem)
        message_id = uuid.uuid4().hex
        sock = None
        try:
            sock, features = self._open_session(ip, port, device_name, expected_fingerprints=expected_fingerprints,
                                                session=session, allow_pin=allow_pin)
            if Protocol.FEATURE_TEXT not in features:
                raise TextNotSupported()
            self._send_message(sock, Protocol.create_text_message(message_id, text))
            if not self._wait_readable(sock, (session or {}).get("should_stop")):
                raise SendCancelled()
            response = self._receive_message(sock)
            if not response:
                raise TextNotConfirmed()
            msg_type, data = Protocol.parse_message(response)
            if msg_type != MessageType.TEXT_ACK or data.get('message_id') != message_id:
                raise TextNotConfirmed()
            if data.get('success') is not True:
                raise ReceiverReportedError(str(data.get('error') or '') or "Alıcı cihaz metni almadı.")
            self.logger.info(f"Metin gönderildi: {ip}:{port} ({len(text)} karakter)")
            return message_id
        except Exception as error:
            self.logger.warning(f"Metin gönderilemedi ({ip}:{port}): {error!r}")
            raise TextSendError(self._user_error(error)) from error
        finally:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def _send_file_once(self, transfer: Transfer):
        """Single send attempt. Raises on retryable/fatal errors."""
        diag = SendAttemptDiag()
        transfer._attempt_diag = diag  # kopmada günlüğe yazılacak tanı (bkz. _diag_text)
        sock = None
        reader: Optional[_ChunkReader] = None
        session = transfer.session = {"should_stop": lambda: transfer.status == TransferStatus.CANCELLED}
        try:
            # İptal (kullanıcı, komut satırının zaman aşımı/Ctrl+C) başka iş parçacığından gelir: ezilmemeli
            if not transfer.advance(TransferStatus.CONNECTING):
                return
            transfer.bytes_transferred = 0
            transfer.speed = 0.0

            target_port = getattr(transfer, "device_port", None) or self.config.get('transfer', 'port', DEFAULT_TRANSFER_PORT)
            try:
                sock, features = self._open_session(
                    transfer.device_ip, target_port, transfer.device_name or transfer.device_ip, diag,
                    expected_fingerprints=getattr(transfer, "expected_fingerprints", None),
                    session=session,
                    allow_pin=bool(getattr(transfer, "allow_pin", False)),
                )
            except CertificateChangeDeclined:
                # Pencere: kullanıcı değişen sertifikaya güvenmedi -> bu gönderim iptal (hiçbir şey gönderilmedi)
                self.logger.info(f"{transfer.filename}: sertifikası değişen cihaza gönderilmedi (iptal)")
                self.transfer_manager.cancel_transfer(transfer.transfer_id)
                return
            # Önceki bir denemede sabitlendiyse (sonra bağlantı koptu) yeniden denemede doğrulanan sonuç bunu ezmesin
            transfer.identity_pinned_now = bool(getattr(transfer, "identity_pinned_now", False))
            transfer.identity_pinned_now |= bool(session.get("pinned_now"))
            use_tls = isinstance(sock, ssl.SSLSocket)
            self.logger.info("Handshake successful")
            if not transfer.advance(TransferStatus.CONNECTING):
                # El sıkışma sürerken iptal edildi: alıcıya dosya bilgisi bile gitmeden bağlantı kapanır
                self.logger.info(f"Transfer cancelled during the handshake: {transfer.filename}")
                return
            transfer.checksum = ""

            use_sha = Protocol.FEATURE_SHA256 in features
            use_meta = Protocol.FEATURE_RESUME_META in features

            # Kaynağı duyurmadan önce doğrula; boyut/değişiklik zamanı resume doğrulamasına gider
            try:
                source_stat = os.stat(transfer.filepath)
            except OSError:
                raise Exception(f"Dosya bulunamadı: {transfer.filepath}")
            if not stat.S_ISREG(source_stat.st_mode):
                raise Exception(f"Yol bir dosya değil: {transfer.filepath}")
            if source_stat.st_size != transfer.filesize:
                # Kuyruğa alındıktan sonra dosya değişmiş: başlıkta GERÇEK boyut bildirilmeli
                self.logger.warning(
                    f"{transfer.filename}: boyut değişti ({transfer.filesize} → {source_stat.st_size}), güncelleniyor"
                )
                transfer.filesize = source_stat.st_size

            # Send file info with relative path and folder metadata if available
            file_info = Protocol.create_file_info(
                transfer.transfer_id,
                transfer.filename,
                transfer.filesize,
                "",
                is_folder=False,
                relative_path=getattr(transfer, 'relative_path', None),
                folder_name=getattr(transfer, 'folder_name', None),
                folder_total=getattr(transfer, 'folder_total', None),
                folder_id=getattr(transfer, 'folder_id', None),
                mtime_ns=source_stat.st_mtime_ns if use_meta else None,
                offer_id=getattr(transfer, 'offer_id', None),
            )
            diag.stage = "file_info"
            self._send_message(sock, file_info)
            
            # Wait for file info ack (with better error handling)
            self.logger.info("Waiting for file info acknowledgment...")
            if not self._wait_readable(sock, session["should_stop"]):
                self._send_cancel_notice(sock, transfer)
                return
            response = self._receive_message(sock)
            if not response:
                raise Exception("Dosya bilgisi yanıtı alınamadı (zaman aşımı veya bağlantı kapandı)")
            
            msg_type, data = Protocol.parse_message(response)
            if msg_type in (MessageType.FILE_INFO_REJECT, MessageType.TRANSFER_ERROR):
                # Alıcının gerekçesi (ör. disk dolu) gönderici arayüzünde gösterilir
                raise ReceiverReportedError(data.get('reason') or data.get('error') or "Transfer reddedildi")
            elif msg_type != MessageType.FILE_INFO_ACK:
                raise Exception("Geçersiz dosya bilgisi yanıtı")
            
            resumed_chunk = data.get('resumed_from_chunk', 0)
            resumed_bytes = data.get('resumed_bytes', 0)
            valid_resume = (
                isinstance(resumed_bytes, int) and not isinstance(resumed_bytes, bool)
                and isinstance(resumed_chunk, int) and not isinstance(resumed_chunk, bool)
                and 0 <= resumed_bytes <= transfer.filesize and resumed_chunk >= 0
            )
            if not valid_resume:
                self.logger.warning(
                    f"Alıcının devam bilgisi geçersiz ({resumed_chunk}/{resumed_bytes}); baştan gönderiliyor"
                )
                resumed_chunk, resumed_bytes = 0, 0

            self.logger.info("Starting file transfer...")
            transfer.start()
            
            if self.on_transfer_started:
                self.on_transfer_started(transfer)
            
            # Send file data in chunks
            piece_size = tls_chunk_for(transfer.device_ip) if use_tls else self.chunk_size
            total_chunks = (transfer.filesize + piece_size - 1) // piece_size if piece_size else 1
            
            bytes_sent = resumed_bytes
            chunk_index = resumed_chunk
            diag.stage = "chunks"
            diag.total_chunks = total_chunks
            diag.chunk_index = chunk_index
            diag.bytes_sent = bytes_sent
            if bytes_sent > 0:
                transfer.bytes_transferred = bytes_sent
                self.logger.info(
                    f"Resuming {transfer.filename} from chunk {chunk_index}/{total_chunks} "
                    f"({bytes_sent}/{transfer.filesize} bytes)"
                )
            
            start_time = time.time()
            last_update_time = start_time
            
            # Speed calculation tracking - store last N measurements
            speed_samples = deque()  # deque of (time, bytes) tuples
            speed_window = 2.5  # Calculate speed over last 2.5 seconds for smooth readout
            
            # Verify file exists and is readable
            if not os.path.exists(transfer.filepath):
                raise Exception(f"Dosya bulunamadı: {transfer.filepath}")
            
            if not os.path.isfile(transfer.filepath):
                raise Exception(f"Yol bir dosya değil: {transfer.filepath}")
            
            # Akış SHA-256: okunan her parça özete girer; devam edilen önek önceden okunup özete katılır
            hasher = hashlib.sha256() if use_sha else None
            if hasher is not None and bytes_sent > 0:
                hash_file_prefix(
                    hasher, transfer.filepath, bytes_sent,
                    should_stop=lambda: transfer.status == TransferStatus.CANCELLED,
                )

            with open(transfer.filepath, 'rb', buffering=2 * 1024 * 1024) as f:
                if bytes_sent > 0:
                    f.seek(bytes_sent)
                # Sonraki parça, önceki parçanın ağ gönderimi/onayı beklenirken okunup özetlenir
                reader = _ChunkReader(f, transfer.filesize - bytes_sent, piece_size, hasher)
                reader.start()
                sender_paused_notified = False
                paused_by_remote = False
                while bytes_sent < transfer.filesize:

                    # Check if paused or cancelled
                    if transfer.status == TransferStatus.PAUSED:
                        if not paused_by_remote and not sender_paused_notified:
                            try:
                                pause_msg = Protocol.create_message(MessageType.PAUSE, {'transfer_id': transfer.transfer_id})
                                self._send_message(sock, pause_msg)
                                sender_paused_notified = True
                                self.logger.info("Transfer paused (notified remote peer)")
                            except Exception as pe:
                                self.logger.debug(f"Failed to send pause notice: {pe}")
                        time.sleep(0.2)
                        continue
                    elif sender_paused_notified:
                        try:
                            resume_msg = Protocol.create_message(MessageType.RESUME, {'transfer_id': transfer.transfer_id})
                            self._send_message(sock, resume_msg)
                            sender_paused_notified = False
                            self.logger.info("Transfer resumed (notified remote peer)")
                        except Exception as re:
                            self.logger.debug(f"Failed to send resume notice: {re}")
                    
                    if transfer.status == TransferStatus.CANCELLED:
                        self.logger.info("Transfer cancelled (local)")
                        try:
                            cancel_msg = Protocol.create_cancel(transfer.transfer_id)
                            self._send_message(sock, cancel_msg)
                            self.logger.info("Sent cancel notice to receiver")
                        except Exception as ce:
                            self.logger.debug(f"Failed to send cancel notice: {ce}")
                        break
                    
                    # Read chunk (bildirilen boyutu aşma: dosya gönderim sırasında büyümüş olabilir)
                    chunk = reader.get()
                    if not chunk:
                        # End of file reached
                        if bytes_sent < transfer.filesize:
                            self.logger.error(f"Unexpected end of file: {bytes_sent}/{transfer.filesize} bytes read")
                        break

                    # Send chunk header
                    chunk_header = Protocol.create_chunk_data(
                        transfer.transfer_id,
                        chunk_index,
                        total_chunks
                    )
                    chunk_sent_at = time.monotonic()
                    try:
                        self._send_message(sock, chunk_header)

                        # Send chunk size (4 bytes) and chunk data together
                        chunk_size_data = struct.pack('!I', len(chunk))
                        send_all(sock, chunk_size_data + chunk)
                    except OSError as send_error:
                        if transfer.status == TransferStatus.CANCELLED:
                            raise
                        # Alıcı hata yüzünden bağlantıyı kapatmış olabilir; bıraktığı
                        # TRANSFER_ERROR varsa gerçek nedeni kullanıcıya göster.
                        reported = self._pending_receiver_error(sock)
                        if reported:
                            raise ReceiverReportedError(reported) from send_error
                        raise

                    # Wait for chunk ack (with better error handling)
                    try:
                        response = self._receive_chunk_ack(sock, transfer)
                        if not response:
                            if transfer.status == TransferStatus.CANCELLED:
                                break
                            self.logger.error(f"No ACK for chunk {chunk_index + 1}/{total_chunks} - Connection may be broken")
                            raise Exception(f"Parça onayı alınamadı (parça {chunk_index + 1}/{total_chunks})")
                        
                        msg_type, ack_data = Protocol.parse_message(response)
                        if msg_type == MessageType.CANCEL:
                            self.logger.info(f"Transfer cancelled by remote receiver: {transfer.filename}")
                            transfer.cancelled_by = "receiver"
                            transfer.cancel()
                            self.transfer_manager.complete_transfer(
                                transfer.transfer_id,
                                success=False,
                                error_message="Transfer alıcı tarafından iptal edildi"
                            )
                            return
                        if msg_type == MessageType.TRANSFER_ERROR:
                            # Alıcı hatası kalıcıdır: "geçersiz yanıt" diye yeniden denenmez
                            self.logger.error(f"Receiver reported error: {ack_data.get('error')}")
                            raise ReceiverReportedError(ack_data.get('error'))
                        if msg_type != MessageType.CHUNK_ACK:
                            self.logger.error(f"Expected CHUNK_ACK, got {msg_type}")
                            raise Exception(f"Geçersiz yanıt türü: {msg_type}")
                            
                    except socket.timeout:
                        if transfer.status == TransferStatus.CANCELLED:
                            break
                        self.logger.error(f"Timeout waiting for ACK {chunk_index + 1}/{total_chunks}")
                        raise Exception(f"Parça onayı için zaman aşımı (parça {chunk_index + 1}/{total_chunks})")
                    except Exception as e:
                        if transfer.status == TransferStatus.CANCELLED:
                            break
                        raise
                    
                    bytes_sent += len(chunk)
                    chunk_index += 1
                    ack_at = time.monotonic()
                    diag.last_ack_latency = ack_at - chunk_sent_at
                    diag.last_ack_at = ack_at
                    diag.bytes_sent = bytes_sent
                    diag.chunk_index = chunk_index

                    # If receiver requested pause, pause cleanly after this chunk
                    if ack_data.get('pause_requested'):
                        self.logger.info("Remote receiver requested pause (clean chunk boundary)")
                        paused_by_remote = True
                        transfer.pause()
                        # Wait for remote resume
                        while transfer.status == TransferStatus.PAUSED:
                            if socket_has_data(sock, timeout=0.2):
                                try:
                                    r = self._receive_message(sock)
                                    if r:
                                        rmt, _ = Protocol.parse_message(r)
                                        if rmt == MessageType.RESUME:
                                            paused_by_remote = False
                                            transfer.resume()
                                            self.logger.info("Remote receiver resumed transfer")
                                            break
                                        elif rmt == MessageType.CANCEL:
                                            transfer.cancel()
                                            break
                                except Exception:
                                    pass
                            time.sleep(0.05)
                    
                    # Calculate speed using O(1) sliding window (last 1.5 seconds)
                    current_time = time.time()
                    speed_samples.append((current_time, bytes_sent))
                    cutoff = current_time - speed_window
                    while speed_samples and speed_samples[0][0] < cutoff:
                        speed_samples.popleft()
                    
                    if len(speed_samples) >= 2:
                        oldest_time, oldest_bytes = speed_samples[0]
                        newest_time, newest_bytes = speed_samples[-1]
                        time_diff = newest_time - oldest_time
                        bytes_diff = newest_bytes - oldest_bytes
                        speed = bytes_diff / time_diff if time_diff > 0 else 0
                    else:
                        elapsed = current_time - start_time
                        speed = bytes_sent / elapsed if elapsed > 0 else 0

                    
                    # Update progress (throttle updates to every 100ms for UI performance)
                    transfer.bytes_transferred = bytes_sent
                    if current_time - last_update_time >= 0.1 or bytes_sent >= transfer.filesize:
                        self.transfer_manager.update_progress(transfer.transfer_id, bytes_sent, speed)
                        last_update_time = current_time
                    
                    # Apply speed limit if set. Süre her parçada yeniden ölçülür ve yalnızca bu denemede
                    # gönderilen bayt sayılır (devam edilen önek değil); eskiden ilk parçanın süresi kalıyordu,
                    # bekleme her parçada büyüyüp alıcıyı zaman aşımına düşürüyordu.
                    speed_limit = self.config.get('transfer', 'speed_limit', 0)
                    if speed_limit > 0 and speed > speed_limit:
                        elapsed = current_time - start_time
                        sleep_time = ((bytes_sent - resumed_bytes) / speed_limit) - elapsed
                        if sleep_time > 0:
                            time.sleep(sleep_time)
            
            # Check if complete
            if bytes_sent >= transfer.filesize and transfer.status != TransferStatus.CANCELLED:
                # Alıcıya transferin bittiğini bildir ve alıcının diske yazma/tamamlama onayını bekle.
                # Yeni sürüm alıcıda (complete_ack) onay ZORUNLU: yoksa başarı sayılmaz.
                strict = Protocol.FEATURE_COMPLETE_ACK in features
                diag.stage = "complete"
                if hasher is not None:
                    transfer.checksum = hasher.hexdigest()  # alıcı akış özetiyle karşılaştırır
                complete_msg = Protocol.create_transfer_complete(transfer.transfer_id, transfer.checksum or "")
                try:
                    self._send_message(sock, complete_msg)
                except OSError as send_error:
                    if not strict:
                        self.logger.debug(f"Transfer tamamlama mesajı gönderilemedi (eski alıcı): {send_error}")
                    else:
                        reported = self._pending_receiver_error(sock)
                        if reported:
                            raise ReceiverReportedError(reported) from send_error
                        raise CompletionNotConfirmed(str(send_error)) from send_error
                else:
                    self._await_completion(sock, transfer, strict)
                    # Alıcı (complete_ack + sha256) özeti kendi akış özetiyle karşılaştırıp onayladı
                    transfer.integrity_verified = bool(strict and hasher is not None)

                elapsed = time.time() - start_time
                final_speed = bytes_sent / elapsed if elapsed > 0 else 0
                transfer.bytes_transferred = bytes_sent
                transfer.speed = final_speed
                transfer.complete()
                self.transfer_manager.update_progress(transfer.transfer_id, bytes_sent, final_speed)
                self.transfer_manager.complete_transfer(transfer.transfer_id, success=True)
                self.logger.info(f"File sent successfully: {transfer.filename} ({bytes_sent}/{transfer.filesize} bytes)")
                if self.on_transfer_complete:
                    self.on_transfer_complete(transfer)

            elif transfer.status == TransferStatus.CANCELLED:
                self.logger.info(f"Transfer cancelled: {transfer.filename}")
                self.transfer_manager.complete_transfer(
                    transfer.transfer_id,
                    success=False,
                    error_message="Transfer iptal edildi"
                )
            else:
                self.logger.error(
                    f"Transfer incomplete: {transfer.filename} - "
                    f"bytes_sent={bytes_sent}, filesize={transfer.filesize}, status={transfer.status}"
                )
                raise Exception("Ağ bağlantısı koptu")
        finally:
            # Oturum kaydında yalnızca doğrulanan kimlik kalır (kapanan soket ve iptal denetimi tutulmaz)
            session.pop("socket", None)
            session.pop("should_stop", None)
            if reader is not None:
                reader.stop()
            if sock:
                try:
                    sock.shutdown(socket.SHUT_WR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
    
    def _receive_chunk_ack(self, sock, transfer: Transfer):
        """Parça onayını bekler (en çok soketin zaman aşımı kadar). Beklerken aktarım iptal edilirse alıcıya CANCEL
        gönderir ve None döner: onay vermeyen (takılan) bir alıcıda iptal, uzun zaman aşımını beklemez ve alıcı yarım
        dosyayı siler. Soketi yalnızca bu iş parçacığı kullanır (TLS nesnesi iş parçacıkları arasında paylaşılmaz)."""
        if not self._wait_readable(sock, lambda: transfer.status == TransferStatus.CANCELLED):
            self._send_cancel_notice(sock, transfer)
            return None
        return self._receive_message(sock)

    def _send_cancel_notice(self, sock, transfer: Transfer) -> None:
        try:
            self._send_message(sock, Protocol.create_cancel(transfer.transfer_id))
            self.logger.info("Sent cancel notice to receiver (while waiting for its answer)")
        except Exception as error:
            self.logger.debug(f"Failed to send cancel notice: {error}")

    @staticmethod
    def _wait_readable(sock, should_stop: Optional[Callable[[], bool]] = None) -> bool:
        """Okunacak veri gelene kadar bekler (True); `should_stop()` doğru olursa False döner. En çok soketin zaman
        aşımı kadar bekler, sonra `socket.timeout` (engelleyici okumayla aynı süre). 0,25 sn'lik adımlarla beklenir:
        başka iş parçacığından gelen iptal hemen fark edilir (Windows'ta bekleyen okuma, soketi başka iş
        parçacığından kapatmakla uyanmaz)."""
        limit = sock.gettimeout()
        deadline = time.monotonic() + limit if limit else None
        while True:
            try:
                if (hasattr(sock, "pending") and sock.pending()) or select.select([sock], [], [], 0.25)[0]:
                    return True
            except (OSError, ValueError):
                return True  # soket bozuk/kapalı: gerçek hatayı okuma bildirsin
            if should_stop is not None and should_stop():
                return False
            if deadline is not None and time.monotonic() >= deadline:
                raise socket.timeout("timed out")

    def _await_completion(self, sock: socket.socket, transfer: Transfer, strict: bool) -> None:
        """TRANSFER_COMPLETE'ten sonra alıcının nihai yanıtını bekler.

        strict=True (alıcı `complete_ack` ilan etti): TRANSFER_COMPLETE_ACK(success=True)
        gelmezse CompletionNotConfirmed; TRANSFER_ERROR / success=False ise
        ReceiverReportedError (alıcının metniyle) fırlatılır.
        strict=False (eski alıcı): onay gelmezse eski davranış (başarı varsayımı) korunur,
        ancak alıcının AÇIKÇA bildirdiği hata her zaman iletilir.
        """
        for _ in range(50):  # PAUSE/RESUME gibi sızan kontrol mesajlarını atla
            try:
                response = self._receive_message(sock)
            except socket.timeout as timeout_error:
                if strict:
                    raise CompletionNotConfirmed("tamamlanma onayı için zaman aşımı") from timeout_error
                self.logger.warning("Eski alıcıdan tamamlanma onayı gelmedi; başarı varsayılıyor (eski sürüm uyumu)")
                return
            except OSError as recv_error:
                if strict:
                    raise CompletionNotConfirmed(str(recv_error)) from recv_error
                self.logger.warning(f"Eski alıcıda tamamlanma onayı okunamadı ({recv_error}); başarı varsayılıyor")
                return

            if not response:
                if strict:
                    raise CompletionNotConfirmed("bağlantı kapandı")
                self.logger.warning("Eski alıcı onay göndermeden bağlantıyı kapattı; başarı varsayılıyor (eski sürüm uyumu)")
                return

            msg_type, data = Protocol.parse_message(response)
            if msg_type == MessageType.TRANSFER_COMPLETE_ACK:
                success = data.get('success')
                if success is True or (not strict and success is None):
                    return
                raise ReceiverReportedError(data.get('error'))
            if msg_type == MessageType.TRANSFER_ERROR:
                raise ReceiverReportedError(data.get('error'))
            if msg_type == MessageType.CANCEL:
                transfer.cancelled_by = "receiver"
                raise ReceiverReportedError("Transfer alıcı tarafından iptal edildi")
            if msg_type in (MessageType.PAUSE, MessageType.RESUME, MessageType.PING, MessageType.PONG):
                continue
            if strict:
                raise CompletionNotConfirmed(f"beklenmeyen yanıt türü: {msg_type}")
            self.logger.warning(f"Eski alıcıdan beklenmeyen son yanıt ({msg_type}); başarı varsayılıyor")
            return
        if strict:
            raise CompletionNotConfirmed("tamamlanma onayı gelmedi")

    def _pending_receiver_error(self, sock: socket.socket) -> Optional[str]:
        """Gönderim hatasından sonra alıcının bıraktığı TRANSFER_ERROR metnini (varsa) okur."""
        try:
            sock.settimeout(1.5)
            for _ in range(8):
                response = self._receive_message(sock)
                if not response:
                    return None
                msg_type, data = Protocol.parse_message(response)
                if msg_type == MessageType.TRANSFER_ERROR:
                    return str(data.get('error') or '') or None
                if msg_type == MessageType.TRANSFER_COMPLETE_ACK and data.get('success') is False:
                    return str(data.get('error') or '') or None
        except Exception:
            return None
        return None

    def _send_message(self, sock: socket.socket, message: dict):
        """Send a protocol message"""
        send_all(sock, Protocol.encode_message(message))

    def _receive_message(self, sock: socket.socket) -> Optional[dict]:
        """Receive a protocol message"""
        try:
            length_data = recv_exact(sock, Protocol.HEADER_SIZE)
            if not length_data:
                return None
            length = int.from_bytes(length_data, byteorder='big')
            if length <= 0 or length > 8 * 1024 * 1024:
                return None
            message_data = recv_exact(sock, length)
            if not message_data:
                return None
            return Protocol.decode_message(message_data)
        except socket.timeout:
            raise
        except Exception as e:
            self.logger.error(f"Error receiving message: {e}")
            return None

