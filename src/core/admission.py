"""Gelen isteklerin kabul kapısı: kim gönderiyor (kimlik), ne gönderiyor (istek) ve sorulmadan kabul edilir mi?

Kimlik durumları (göndericinin bildirdiği kimlik + şifreli oturumda kanıtladığı sertifika):

* ``verified``     güvenilen cihaz, kayıttaki SABİT sertifikayı kanıtladı (adres değişmiş olabilir)
* ``legacy``       güvenilen ama sertifikası henüz sabitlenmemiş (eski sürümden kalma) kayıt, kayıtlı adresinden geliyor;
                   kanıt getirse de getirmese de yalnızca adrese güvenilmez: sorulur. Kanıtla onaylanırsa sertifika
                   sabitlenir (bundan sonra ``verified``); kanıtsız onay yalnızca bu seferliktir
* ``moved``        sertifikası sabitlenmemiş kayıt BAŞKA bir adresten geliyor (kimlik kopyalanmış olabilir): uyarıyla
                   sorulur; yalnızca "bundan sonra sormadan kabul et" ile onaylanırsa (ve kanıt varsa) sertifika
                   sabitlenir, adres güncellenir; tek seferlik onay kaydı değiştirmez
* ``unknown``      güvenilenlerde yok (ilk görüş)
* ``mismatch``     bu IP'de daha önce başka kimlikli bir cihaz güvenilmişti
* ``cert_changed`` güvenilen kimlik ama kanıtladığı sertifika sabitlenenden farklı (yeniden kurulum ya da taklit);
                   yeni sertifika yalnızca "bundan sonra sormadan kabul et" ile onaylanırsa sabitlenir
* ``unverified``   kayıtta sabit sertifika var ama bu bağlantı onu kanıtlamadı: asla sorulmadan kabul edilmez

Kural: yalnızca ``verified`` cihaz, "sormadan kabul et" açıksa sorulmaz (metin de dosya gibi). Sertifika kanıtlamayan
bağlantıya "bundan sonra sormadan kabul et" hiç sunulmaz. Sorulmadan kabul edilen bağlantı kaydın adını değiştirmez;
adresi yalnızca sabit sertifikasını kanıtlayan cihaz günceller. "Herkesten kabul" açıkken oluşan yeni kayıtlar "sormadan
kabul" ALMAZ (ayar kapanınca sorulur).

Kabul edilen teklif (``offer``) bir izin bırakır: aynı kimlikten gelen her dosya, diske yazılacağı GERÇEK göreli yol
(`filenames.target_components`, sunucunun kaydettiği yolla aynı kural) teklifteki bir öğeyle BİREBİR (NFC) eşleşirse ve
o öğenin boyut/dosya bütçesi içinde kalırsa sorulmaz. Her aktarım kimliği tek bir yol + boyuta bağlanır; biten aktarım
kimliği (aynı kimlik için) yeniden kullanılamaz. Teklifsiz (eski sürüm) istek onaylanırsa: klasör aktarımında yalnızca o
klasörün (en çok bildirilen sayıda) dosyası; tek dosyada sabit 60 sn içinde en çok 5 dosya / 2 GB daha sorulmaz
(çalıştırılabilir dosyalar bu pencereyle hiç geçmez, kendi sorusunu açar).

"Reddet" ve yanıtsız kalan soru o toplu gönderim için hatırlanır; ayrıca o adresten kısa süre yeni soru açılmaz.
Gönderici soru beklenirken vazgeçerse ret hatırlanmaz; ama aynı adres kısa sürede 3 kez vazgeçerse (soru açtırıp
kapatma) bir süre soru açamaz. Aynı adresten aynı anda tek soru açılır; tanımadığınız cihazlar için en çok
`MAX_OPEN_QUESTIONS`, her seferinde sorulan güvenilen cihazlar için ayrıca `MAX_OPEN_KNOWN_QUESTIONS` soru açık olur.

"Herkesten soru sormadan kabul et" ayarı açıksa hiçbir şey sorulmaz (eski davranış).
"""

from __future__ import annotations

import os
import threading
import time
import unicodedata
from typing import Callable, Dict, List, Optional, Tuple

from . import crypto
from ..utils.filenames import clean_display_name, split_relative, target_components
from ..utils.logger import get_logger

VERIFIED = "verified"
LEGACY = "legacy"
MOVED = "moved"
UNKNOWN = "unknown"
MISMATCH = "mismatch"
CERT_CHANGED = "cert_changed"
UNVERIFIED = "unverified"

KIND_OFFER = "offer"
KIND_FILE = "file"
KIND_TEXT = "text"

ASK_TIMEOUT = 120.0          # kullanıcının kararı en çok bu kadar beklenir (sn); sonra "hayır"
DECLINE_MEMORY = 60.0        # reddedilen / yanıtsız kalan toplu gönderim bu kadar sn sorulmadan reddedilir
IP_COOLDOWN = 30.0           # bir adresten gelen soru reddedilince / yanıtsız kalınca o adresten bu kadar sn soru açılmaz
OFFER_GRANT_IDLE = 30 * 60.0  # kabul edilen teklif son kullanımdan bu kadar sn sonra düşer
FOLDER_GRANT_WINDOW = 2 * 3600.0  # onaylanan teklifsiz klasörün kalan dosyaları en çok bu süre içinde (sabit)
LEGACY_GRANT_WINDOW = 60.0   # onaylanan teklifsiz tek dosyadan sonra aynı kimliğin teklifsiz dosyaları: sabit pencere
LEGACY_GRANT_MORE_FILES = 5  # ... o pencerede en çok bu kadar dosya daha
LEGACY_GRANT_BYTES = 2 * 1024 ** 3  # ... ve toplam en çok bu kadar bayt
LEGACY_GRANT_FILES = LEGACY_GRANT_MORE_FILES + 1  # onaylanan dosya dahil
# Pencereyle sessizce geçmeyen (her biri ayrıca sorulan) uzantılar
EXECUTABLE_EXTENSIONS = frozenset((".exe", ".msi", ".bat", ".cmd", ".ps1", ".scr", ".lnk", ".vbs", ".js", ".com",
                                   ".pif", ".vbe", ".jse", ".wsf", ".wsh", ".hta", ".cpl", ".msc", ".reg", ".url",
                                   ".appx", ".msix", ".appinstaller", ".jar", ".psm1", ".dll", ".sys"))
FOLDER_GRANT_MAX_FILES = 100_000
MAX_GRANTS = 256             # bellekte tutulan izin sayısı üst sınırı (eskiler atılır)
MAX_OPEN_QUESTIONS = 3       # tanımadığınız cihazlar için aynı anda açık soru (pencere) üst sınırı
MAX_OPEN_KNOWN_QUESTIONS = 3  # her seferinde sorulan güvenilen (sabit sertifikalı) cihazlar için ayrı sınır
ABANDON_LIMIT = 3            # bir adres soru açtırıp bu kadar kez vazgeçerse ...
ABANDON_WINDOW = 60.0        # ... (bu süre içinde) ...
ABANDON_COOLDOWN = 60.0      # ... o adresten bu kadar sn soru açılmaz (ret hatırlanmaz)
MAX_WAITING_PER_IP = 10      # aynı adresin sırada bekleyen istekleri (gönderici en çok 10 paralel; fazlası reddedilir)
MAX_WAITING_STRANGERS = 20   # sabit sertifikasını kanıtlamamış göndericilerin toplam bekleyen istekleri
TOUCH_SECONDS = 600.0        # güvenilen kaydın "son görülme"si en sık bu aralıkla yazılır (her dosyada değil)

# Kullanıcıya dönük (göndericiye giden, Türkçe çekirdek) ret gerekçeleri; çevirileri utils/error_text.py'de
DECLINED_TEXT = "Alıcı gönderimi kabul etmedi."
TIMEOUT_TEXT = "Alıcı gönderime yanıt vermedi."
OUTSIDE_OFFER_TEXT = "Dosya alıcının kabul ettiği gönderimde yok."
TARGET_ESCAPE_TEXT = "Dosyanın hedef yolu indirme klasörünün dışına çıkıyor."


def offer_name(name: str, folder: bool) -> str:
    """Teklifteki üst düzey adın diske yazılacağı hâli (sunucunun kaydettiği yolla aynı kural): dosyada adın son
    parçası, klasörde ilk parçası; her ikisi de temizlenmiş. Pencere bu adı gösterir, dosyalar bu adla eşleşir."""
    return target_components(name, name)[0] if folder else target_components(None, name)[0]


def _key(name: str) -> str:
    """Ad karşılaştırma anahtarı: BİREBİR (yalnızca NFC). Dürüst gönderici teklifte ve dosyada aynı adı yollar; büyük /
    küçük harf ya da Unicode katlama (casefold: "ß" = "ss", "ſ" = "s", "ﬁ" = "fi") ile eşleştirmek, pencerede
    gösterilenden farklı görünen bir adın kaydedilmesine yol açardı."""
    return unicodedata.normalize("NFC", name)


def is_executable(name: str) -> bool:
    return os.path.splitext(name or "")[1].lower() in EXECUTABLE_EXTENSIONS


class Peer:
    """Bağlanan gönderici: bildirdiği ad/kimlik ve (şifreli oturumda) kanıtladığı sertifika özeti."""

    __slots__ = ("announced", "name", "ip", "fingerprint", "cert")

    def __init__(self, name: str, ip: str, fingerprint: Optional[str], cert: Optional[str] = None):
        # `announced`: göndericinin bildirdiği ad, temizlenmiş (boş olabilir: güven kaydındaki ad o zaman değişmez);
        # `name`: gösterilecek ad (boşsa adres)
        self.announced = clean_display_name(name)
        self.name = self.announced or ip
        self.ip = ip
        self.fingerprint = (fingerprint or f"legacy:{ip}").lower()
        self.cert = (cert or "").lower() or None

    @property
    def identity(self) -> Tuple[str, str]:
        """İzin/ret anahtarı: kanıtlanan sertifika varsa ona, yoksa kimlik + IP'ye bağlı."""
        return (self.fingerprint, self.cert) if self.cert else (self.fingerprint, f"ip:{self.ip}")


class Request:
    """Göndericinin isteği. `items`: üst düzey öğeler (`{'name','size','files','folder'}`, ad diske yazılacağı
    hâliyle temizlenmiş); dosya isteğinde tek öğe. Dosya isteğinde `target` dosyanın indirme klasöründeki gerçek
    göreli yoludur (sunucu tam olarak buraya yazar)."""

    def __init__(self, kind: str, batch: str, items: Optional[List[dict]] = None, total_files: int = 0,
                 total_bytes: Optional[int] = None, offer_id: Optional[str] = None, transfer_id: Optional[str] = None,
                 filename: Optional[str] = None, filesize: int = 0, top_name: Optional[str] = None,
                 in_folder: bool = False, target: Optional[str] = None, name_consistent: bool = True,
                 folder_total: Optional[int] = None, grant_files: int = 0):
        self.kind = kind
        self.batch = batch
        self.items = list(items or [])
        self.total_files = total_files
        self.total_bytes = total_bytes
        self.offer_id = offer_id
        self.transfer_id = transfer_id
        self.filename = filename
        self.filesize = filesize
        self.top_name = top_name
        self.in_folder = in_folder
        self.target = target
        self.name_consistent = name_consistent
        self.folder_total = folder_total
        self.grant_files = grant_files  # teklifsiz onayın izni: kaç dosya (bu dosya dahil)

    @property
    def target_key(self) -> str:
        return _key(self.target or "")

    @classmethod
    def offer(cls, data: dict) -> "Request":
        items = [{"name": offer_name(str(i["name"]), bool(i.get("folder", False))), "size": int(i["size"]),
                  "files": int(i.get("files", 1)), "folder": bool(i.get("folder", False))} for i in data["items"]]
        return cls(KIND_OFFER, "offer:" + data["offer_id"], items, int(data["total_files"]),
                   int(data["total_bytes"]), offer_id=data["offer_id"])

    @classmethod
    def file(cls, data: dict) -> "Request":
        """FILE_INFO'dan (doğrulanmış). Hedef yol sunucunun kaydedeceği yolla aynı kuralla hesaplanır; klasör
        dosyasında üst düzey ad o yolun ilk parçasıdır."""
        filename = data["filename"]
        relative = data.get("relative_path")
        components = target_components(relative, filename)
        in_folder = len(components) > 1
        top = components[0]
        # Tek dosyada göreli yol ya yoktur ya da dosya adının kendisidir ("notes.txt" diye teklif edilip
        # relative_path="setup.exe" ile başka ada yazılamasın)
        name_consistent = not split_relative(relative) or (
            not in_folder and components == target_components(None, filename))
        offer_id = data.get("offer_id") if isinstance(data.get("offer_id"), str) else None
        folder_id = data.get("folder_id") if isinstance(data.get("folder_id"), str) else None
        folder_total = data.get("folder_total")
        folder_total = folder_total if isinstance(folder_total, int) and not isinstance(folder_total, bool) \
            and folder_total > 0 else None
        if in_folder:
            files = min(folder_total or 1, FOLDER_GRANT_MAX_FILES)
            item = {"name": top, "size": None, "files": files, "folder": True}
            total_bytes = None  # klasörün toplam boyutu teklifsiz bilinmez
        else:
            item = {"name": top, "size": data["filesize"], "files": 1, "folder": False}
            total_bytes = data["filesize"]
        if offer_id:
            batch, grant_files = "offer:" + offer_id, 0
        elif folder_id and in_folder:
            # klasörün bildirilen dosya sayısı kadar (bildirilmediyse tek dosyalardaki sınır kadar)
            batch, grant_files = "folder:" + folder_id, min(folder_total or LEGACY_GRANT_FILES, FOLDER_GRANT_MAX_FILES)
        else:
            batch, grant_files = "legacy", LEGACY_GRANT_FILES
        return cls(KIND_FILE, batch, [item], item["files"], total_bytes, offer_id=offer_id,
                   transfer_id=data["transfer_id"], filename=filename, filesize=data["filesize"], top_name=top,
                   in_folder=in_folder, target="/".join(components), name_consistent=name_consistent,
                   folder_total=folder_total if in_folder else None, grant_files=grant_files)

    @classmethod
    def text(cls, message_id: str, length: int) -> "Request":
        return cls(KIND_TEXT, "text:" + message_id, [], 0, None, filesize=length)


class IncomingRequest(crypto.ApprovalRequest):
    """Arayüze giden soru: cihaz, kimlik durumu ve istenen öğeler. Arayüz `answer(kabul, her_zaman)` çağırır.

    `always`: "bu cihazdan bundan sonra sormadan kabul et" (yalnızca `offers_always` ise anlamlı; kutu her zaman
    boş gelir, kullanıcı isterse işaretler). Süre dolar ya da gönderici vazgeçerse `expired` kurulur; açık pencere
    kendini kapatır."""

    def __init__(self, peer: Peer, state: str, request: Request, record: Optional[dict]):
        super().__init__(peer.name, peer.ip, peer.fingerprint)
        self.state = state
        self.kind = request.kind
        self.items = request.items
        self.total_files = request.total_files
        self.total_bytes = request.total_bytes
        self.cert_sha256 = peer.cert
        self.known = record is not None
        self.always_default = False  # varsayılan hep "yalnızca bu sefer": kalıcı güven kullanıcının bilinçli seçimi
        self.always = False
        # Teklifsiz (eski sürüm) onayın bırakacağı izin: ("folder", dosya sayısı) / ("window", dosya, sn) / None
        if request.kind == KIND_FILE and not request.offer_id:
            if request.batch.startswith("folder:"):
                self.grant_note: Optional[tuple] = ("folder", max(0, request.grant_files - 1))
            else:
                self.grant_note = ("window", max(0, request.grant_files - 1), int(LEGACY_GRANT_WINDOW),
                                   LEGACY_GRANT_BYTES)
        else:
            self.grant_note = None
        self.expired = threading.Event()
        self._lock = threading.Lock()
        self._answered = False

    @property
    def offers_always(self) -> bool:
        """Pencerede "bundan sonra sormadan kabul et" seçeneği sunulur mu? Yalnızca sertifikasını kanıtlayan bağlantıya
        (kanıtsız bağlantının kimliği yayından kopyalanabilir)."""
        return self.cert_sha256 is not None and self.state != UNVERIFIED

    @property
    def note(self) -> Optional[str]:
        """Uyarı olmayan bilgi notu: eski sürümden güvenilen cihaz ilk kez kanıt getiriyor / hiç kanıt getiremiyor."""
        if self.state == LEGACY:
            return "first_proof" if self.cert_sha256 else "no_proof"
        return None

    @property
    def warning(self) -> bool:
        """Kimlik uyarısı gösterilmeli mi (sertifika değişti / doğrulanamadı / adres değişti / IP'de başka cihaz)?"""
        return self.state in (CERT_CHANGED, UNVERIFIED, MISMATCH, MOVED)

    def answer(self, approved: bool, always: bool = False) -> None:
        with self._lock:
            if self._answered:
                return
            self._answered = True
        self.always = bool(always) and bool(approved) and self.offers_always
        self.approved = bool(approved)
        self.event.set()

    def expire(self) -> None:
        """Süre doldu ya da gönderici vazgeçti: yanıt "hayır" sayılır, açık pencere kapanır."""
        with self._lock:
            if self._answered:
                return
            self._answered = True
        self.approved = False
        self.expired.set()
        self.event.set()


class _OfferGrant:
    """Kabul edilen teklifin bütçesi: öğe başına (tek dosya: tam boyut, bir kez; klasör: dosya sayısı + bayt) ve
    aktarım kimliği başına bağlanan hedef yol + boyut."""

    __slots__ = ("identity", "files", "folders", "seen", "finished", "last_used")

    def __init__(self, identity: tuple, request: Request):
        self.identity = identity
        self.files: Dict[str, List[int]] = {}       # ad -> teklif edilen boyutlar (her biri bir kez kullanılır)
        self.folders: Dict[str, List[int]] = {}     # ad -> [kalan dosya, kalan bayt]
        for item in request.items:
            key = _key(item["name"])
            if item["folder"]:
                files_left, bytes_left = self.folders.get(key, [0, 0])
                self.folders[key] = [files_left + int(item["files"]), bytes_left + int(item["size"])]
            else:
                self.files.setdefault(key, []).append(int(item["size"]))
        self.seen: Dict[str, Tuple[str, int]] = {}   # aktarım kimliği -> (hedef anahtarı, boyut)
        self.finished: set = set()
        self.last_used = time.monotonic()


class _WindowGrant:
    """Teklifsiz onayın izni: sabit süre (uzamaz), dosya sayısı sınırı ve (klasörde) tek üst klasör."""

    __slots__ = ("identity", "top", "files_left", "bytes_left", "expires", "seen", "finished")

    def __init__(self, identity: tuple, top: Optional[str], files: int, window: float,
                 bytes_left: Optional[int] = None):
        self.identity = identity
        self.top = top
        self.files_left = files
        self.bytes_left = bytes_left  # None: sınırsız (klasör: dosya sayısı sınırı yeter)
        self.expires = time.monotonic() + window
        self.seen: Dict[str, Tuple[str, int]] = {}
        self.finished: set = set()


class Decision:
    __slots__ = ("allowed", "reason")

    def __init__(self, allowed: bool, reason: Optional[str] = None):
        self.allowed = allowed
        self.reason = reason

    def __bool__(self) -> bool:
        return self.allowed


class Admission:
    """Sunucunun kabul kapısı. `ask` (arayüz) yoksa sorulması gereken her istek reddedilir."""

    def __init__(self, ask: Optional[Callable[[IncomingRequest], None]] = None):
        self.ask = ask
        self.ask_timeout = ASK_TIMEOUT
        self.logger = get_logger()
        self._lock = threading.Lock()
        self._offers: Dict[str, _OfferGrant] = {}
        self._windows: Dict[tuple, _WindowGrant] = {}  # (kimlik, toplu) -> teklifsiz izin
        self._declined: Dict[tuple, float] = {}        # (kimlik, toplu) -> geçerlilik sonu (monotonic)
        self._cooldown: Dict[str, float] = {}          # IP -> bu ana kadar o adresten soru açılmaz
        self._ask_locks: Dict[str, threading.Lock] = {}  # IP -> aynı adresten tek soru
        self._waiting: Dict[str, int] = {}             # IP -> sırada bekleyen istek sayısı
        self._waiting_strangers = 0                      # VERIFIED olmayanların bekleyen istekleri (toplam)
        self._abandons: Dict[str, List[float]] = {}    # IP -> soru açtırıp vazgeçme anları
        self._open_questions = 0                       # tanımadığınız cihazların açık soruları
        self._open_known = 0                           # her seferinde sorulan güvenilen cihazların açık soruları

    # -- kimlik ---------------------------------------------------------------------------------------------------
    @staticmethod
    def identify(peer: Peer) -> Tuple[str, Optional[dict]]:
        record = crypto.find_trusted(peer.fingerprint)
        if record is None:
            previous = crypto.find_trusted_by_ip(peer.ip)
            if previous and str(previous.get("fingerprint", "")).lower() != peer.fingerprint:
                return MISMATCH, None
            return UNKNOWN, None
        pinned = str(record.get("cert_sha256") or "").lower()
        if pinned:
            if peer.cert:
                return (VERIFIED if pinned == peer.cert else CERT_CHANGED), record
            return UNVERIFIED, record
        # Sabit sertifikası olmayan (eski) kayıt: kimlik yayından kopyalanabilir, adres de ele geçirilebilir; yalnızca
        # adrese güvenilmez. Kayıtlı adresten: bir kez sorulur (kanıt varsa sabitlenir). Başka adres: uyarıyla sorulur.
        if str(record.get("ip") or "") != peer.ip:
            return MOVED, record
        return LEGACY, record

    # -- izinler --------------------------------------------------------------------------------------------------
    def _prune(self, now: float) -> None:
        for key in [k for k, g in self._offers.items() if now - g.last_used > OFFER_GRANT_IDLE]:
            del self._offers[key]
        for key in [k for k, g in self._windows.items() if now >= g.expires]:
            del self._windows[key]
        for key in [k for k, until in self._declined.items() if now >= until]:
            del self._declined[key]
        for key in [k for k, until in self._cooldown.items() if now >= until]:
            del self._cooldown[key]
        if len(self._offers) > MAX_GRANTS:
            for key, _grant in sorted(self._offers.items(), key=lambda kv: kv[1].last_used)[:len(self._offers) - MAX_GRANTS]:
                del self._offers[key]
        if len(self._windows) > MAX_GRANTS:
            for key, _grant in sorted(self._windows.items(), key=lambda kv: kv[1].expires)[:len(self._windows) - MAX_GRANTS]:
                del self._windows[key]

    def _grant(self, peer: Peer, request: Request) -> None:
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            if request.kind == KIND_OFFER and request.offer_id:
                self._offers[request.offer_id] = _OfferGrant(peer.identity, request)
            elif request.kind == KIND_FILE:
                if request.batch.startswith("folder:"):
                    grant = _WindowGrant(peer.identity, _key(request.top_name or ""),
                                         max(1, request.grant_files), FOLDER_GRANT_WINDOW)
                    key = (peer.identity, request.batch)
                else:
                    grant = _WindowGrant(peer.identity, None, max(1, request.grant_files), LEGACY_GRANT_WINDOW,
                                         bytes_left=LEGACY_GRANT_BYTES)
                    key = (peer.identity, "legacy")
                grant.files_left -= 1  # onaylanan dosyanın kendisi
                grant.seen[request.transfer_id] = (request.target_key, int(request.filesize))
                self._windows[key] = grant

    def _use_grant(self, peer: Peer, request: Request) -> Optional[Decision]:
        """Dosya isteği bir izinle kapsanıyor mu? Kapsanıyorsa kabul; teklif izni var ama dosya kapsam dışıysa ret;
        izin yoksa None (normal karar)."""
        if request.kind != KIND_FILE:
            return None
        now = time.monotonic()
        with self._lock:
            self._prune(now)
            grant = self._offers.get(request.offer_id) if request.offer_id else None
            if grant is not None and grant.identity == peer.identity:
                decision = self._use_offer(grant, request)
                if decision.allowed:
                    grant.last_used = now
                return decision
            if grant is not None:
                return Decision(False, OUTSIDE_OFFER_TEXT)  # başka kimliğin teklif kimliği
            key = (peer.identity, request.batch if request.batch.startswith("folder:") else "legacy")
            window = self._windows.get(key)
            if window is not None and window.identity == peer.identity:
                return self._use_window(window, request)
        return None

    @staticmethod
    def _use_offer(grant: _OfferGrant, request: Request) -> Decision:
        outside = Decision(False, OUTSIDE_OFFER_TEXT)
        tid = request.transfer_id
        target, size = request.target_key, int(request.filesize)
        if tid in grant.finished:
            return outside  # biten aktarım kimliğiyle yeniden gönderim
        previous = grant.seen.get(tid)
        if previous is not None:  # aynı dosyanın yeniden denemesi / devamı: aynı yol ve boyut olmalı
            return Decision(True) if previous == (target, size) else outside
        top = _key(request.top_name or "")
        if request.in_folder:
            budget = grant.folders.get(top)
            if budget is None or budget[0] < 1 or size > budget[1]:
                return outside
            budget[0] -= 1
            budget[1] -= size
        else:
            sizes = grant.files.get(top)
            if not request.name_consistent or not sizes or size not in sizes:
                return outside
            sizes.remove(size)  # tek dosya öğesi bir kez kullanılır
        if len(grant.seen) >= 1_000_000:
            return outside
        grant.seen[tid] = (target, size)
        return Decision(True)

    @staticmethod
    def _use_window(window: _WindowGrant, request: Request) -> Optional[Decision]:
        if request.transfer_id in window.finished:
            return None  # biten aktarım kimliği izinle yeniden kullanılamaz (yeniden sorulur)
        previous = window.seen.get(request.transfer_id)
        current = (request.target_key, int(request.filesize))
        if previous is not None:
            return Decision(True) if previous == current else None
        if window.files_left < 1:
            return None
        if window.top is None:
            if request.in_folder:
                return None  # tek dosya onayının penceresi yalnızca tek dosyaları kapsar (klasör yolu değil)
            if is_executable(request.target or request.filename or ""):
                return None  # çalıştırılabilir dosya pencereyle sessizce geçmez: kendi sorusu açılır
            if window.bytes_left is not None and int(request.filesize) > window.bytes_left:
                return None
        elif not request.in_folder or _key(request.top_name or "") != window.top:
            return None
        window.files_left -= 1
        if window.bytes_left is not None:
            window.bytes_left -= int(request.filesize)
        window.seen[request.transfer_id] = current
        return Decision(True)

    def finish(self, identity: Optional[tuple], offer_id: Optional[str], transfer_id: Optional[str]) -> None:
        """`identity`nin izinle gelen aktarımı başarıyla bitti: o aktarım kimliği aynı izinle bir daha kullanılamaz.
        Başka kimliğin aynı aktarım kimliği etkilenmez."""
        if not transfer_id or identity is None:
            return
        with self._lock:
            grant = self._offers.get(offer_id) if offer_id else None
            if grant is not None:
                if grant.identity == identity:
                    grant.finished.add(transfer_id)
                return
            for window in self._windows.values():
                if window.identity == identity and transfer_id in window.seen:
                    window.finished.add(transfer_id)

    def _declined_for(self, peer: Peer, request: Request) -> bool:
        now = time.monotonic()
        with self._lock:
            until = self._declined.get((peer.identity, request.batch))
            if until is not None and now < until:
                return True
            cooldown = self._cooldown.get(peer.ip)
            return cooldown is not None and now < cooldown

    def _remember_decline(self, peer: Peer, request: Request) -> None:
        now = time.monotonic()
        with self._lock:
            self._declined[(peer.identity, request.batch)] = now + DECLINE_MEMORY
            self._cooldown[peer.ip] = now + IP_COOLDOWN

    def _note_abandon(self, peer: Peer) -> None:
        """Gönderici soru açtırıp vazgeçti: ret sayılmaz; ama kısa sürede `ABANDON_LIMIT` kez olursa adres bir süre soru
        açamaz (açıp kapatarak pencere yağmuru)."""
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._abandons.get(peer.ip, []) if now - t < ABANDON_WINDOW] + [now]
            if len(recent) >= ABANDON_LIMIT:
                self._cooldown[peer.ip] = max(self._cooldown.get(peer.ip, 0.0), now + ABANDON_COOLDOWN)
                self._abandons.pop(peer.ip, None)
                self.logger.warning(f"{peer.ip}: soruyu {ABANDON_LIMIT} kez açtırıp vazgeçti; "
                                    f"{int(ABANDON_COOLDOWN)} sn soru açılmayacak")
            else:
                self._abandons[peer.ip] = recent
            if len(self._abandons) > 4 * MAX_GRANTS:
                self._abandons = {ip: ts for ip, ts in self._abandons.items() if now - ts[-1] < ABANDON_WINDOW}

    def _ask_lock(self, peer: Peer) -> threading.Lock:
        with self._lock:
            lock = self._ask_locks.get(peer.ip)
            if lock is None:
                if len(self._ask_locks) > 4 * MAX_GRANTS:
                    self._ask_locks = {k: v for k, v in self._ask_locks.items() if v.locked()}
                lock = self._ask_locks[peer.ip] = threading.Lock()
            return lock

    def forget(self, fingerprint: str) -> None:
        """Cihaz güvenilenlerden çıkarıldı / kabul ayarı kapatıldı: o kimliğin izinleri düşer."""
        fp = (fingerprint or "").lower()
        with self._lock:
            for key in [k for k, g in self._offers.items() if g.identity[0] == fp]:
                del self._offers[key]
            for key in [k for k, g in self._windows.items() if g.identity[0] == fp]:
                del self._windows[key]

    # -- karar ----------------------------------------------------------------------------------------------------
    def _touch(self, peer: Peer, state: str, record: Optional[dict]) -> None:
        """Sorulmadan kabul edilen (sabit sertifikasını kanıtlayan) cihazın kaydı: adres ve son görülme (her dosyada
        yazılmaz). Ad hiç değişmez; başka durumda kayda dokunulmaz."""
        if state != VERIFIED or peer.cert is None:
            return
        crypto.trust_device(peer.fingerprint, "", peer.ip, min_touch_seconds=TOUCH_SECONDS)

    def _automatic(self, peer: Peer, request: Request, state: str, record: Optional[dict]) -> Optional[Decision]:
        """Sormadan verilebilen karar (ya da None: kullanıcıya sorulmalı)."""
        covered = self._use_grant(peer, request)
        if covered is not None:
            if covered.allowed:
                self._touch(peer, state, record)
            return covered
        if state == VERIFIED and crypto.auto_accepts(record):
            self._touch(peer, state, record)
            if request.kind == KIND_OFFER:
                self._grant(peer, request)  # teklifin dosyaları teklifle sınırlı kalsın
            return Decision(True)
        if self._declined_for(peer, request):
            return Decision(False, DECLINED_TEXT)
        return None

    def decide(self, peer: Peer, request: Request, alive: Optional[Callable[[], bool]] = None,
               timeout: Optional[float] = None, on_wait: Optional[Callable[[], bool]] = None) -> Decision:
        """İsteği kabul ya da reddeder. Gerekirse kullanıcıya sorar ve yanıtı bekler (en çok `timeout` sn; verilmezse
        `ask_timeout`). `alive()` False dönerse (gönderici vazgeçti) bekleme biter ve açık soru kapanır.
        `on_wait()`: istek kullanıcının kararını (ya da aynı adresin açık sorusunu) beklemeye başlamadan hemen önce
        çağrılır (sunucu bağlantının el sıkışma yuvasını bırakır); False dönerse istek reddedilir."""
        timeout = self.ask_timeout if timeout is None else timeout
        if crypto.is_accept_from_anyone():
            state, record = self.identify(peer)
            if record is None:  # yeni cihaz: ad, adres ve kanıtlanan sertifika; "sormadan kabul" VERİLMEZ (ayar
                # kapanınca bu cihaz sorulur: herkesten kabul geçici bir tercihtir, cihaz başına güven değil)
                crypto.trust_device(peer.fingerprint, peer.announced, peer.ip, cert_sha256=peer.cert,
                                    auto_accept=False, min_touch_seconds=TOUCH_SECONDS)
            else:  # var olan kayıt: adı/adresi kanıtsız değişmez, başka adresten gelen kanıt sabitlenmez
                self._touch(peer, state, record)
            if request.kind == KIND_OFFER:
                self._grant(peer, request)
            return Decision(True)

        state, record = self.identify(peer)
        decision = self._automatic(peer, request, state, record)
        if decision is not None:
            return decision

        stranger = state != VERIFIED
        with self._lock:
            waiting = self._waiting.get(peer.ip, 0)
            if waiting >= MAX_WAITING_PER_IP or (stranger and self._waiting_strangers >= MAX_WAITING_STRANGERS):
                self.logger.warning(f"{peer.ip}: sırada çok istek var; sorulmadan reddedildi")
                return Decision(False, DECLINED_TEXT)
            self._waiting[peer.ip] = waiting + 1
            if stranger:
                self._waiting_strangers += 1
        try:
            if on_wait is not None and on_wait() is False:
                return Decision(False, DECLINED_TEXT)
            with self._ask_lock(peer):
                return self._ask(peer, request, alive, timeout)
        finally:
            with self._lock:
                left = self._waiting.get(peer.ip, 1) - 1
                if left > 0:
                    self._waiting[peer.ip] = left
                else:
                    self._waiting.pop(peer.ip, None)
                if stranger:
                    self._waiting_strangers = max(0, self._waiting_strangers - 1)

    def _ask(self, peer: Peer, request: Request, alive: Optional[Callable[[], bool]], timeout: float) -> Decision:
        # Sıradaki soru beklenirken (aynı adresin paralel bağlantıları) durum değişmiş olabilir: yeniden bak
        state, record = self.identify(peer)
        decision = self._automatic(peer, request, state, record)
        if decision is not None:
            return decision
        if alive is not None and not alive():
            return Decision(False, DECLINED_TEXT)  # gönderici beklerken vazgeçti: sorulmaz, hatırlanmaz
        if self.ask is None:
            self.logger.info(f"{peer.name} ({peer.ip}): soracak arayüz yok, istek reddedildi ({state})")
            return Decision(False, DECLINED_TEXT)
        # Tanımadığınız cihazların soruları, her seferinde sorulan güvenilen cihazların sorularını engelleyemez
        known = state == VERIFIED
        with self._lock:
            if known:
                busy = self._open_known >= MAX_OPEN_KNOWN_QUESTIONS
                if not busy:
                    self._open_known += 1
            else:
                busy = self._open_questions >= MAX_OPEN_QUESTIONS
                if not busy:
                    self._open_questions += 1
        if busy:
            self.logger.warning(f"{peer.ip}: açık soru sınırı dolu; sorulmadan reddedildi")
            return Decision(False, DECLINED_TEXT)
        try:
            return self._ask_open(peer, request, state, record, alive, timeout)
        finally:
            with self._lock:
                if known:
                    self._open_known = max(0, self._open_known - 1)
                else:
                    self._open_questions = max(0, self._open_questions - 1)

    def _ask_open(self, peer: Peer, request: Request, state: str, record: Optional[dict],
                  alive: Optional[Callable[[], bool]], timeout: float) -> Decision:
        question = IncomingRequest(peer, state, request, record)
        self.logger.info(f"{peer.name} ({peer.ip}): kullanıcıya soruluyor ({request.kind}, {state})")
        try:
            self.ask(question)
        except Exception as error:  # noqa: BLE001 - sorulamadıysa "hayır"
            self.logger.error(f"Gelen istek sorulamadı: {error}")
            question.expire()
        deadline = time.monotonic() + timeout
        while not question.event.wait(0.25):
            if alive is not None and not alive():
                self.logger.info(f"{peer.name} ({peer.ip}): gönderici yanıt beklenirken vazgeçti")
                question.expire()
                self._note_abandon(peer)
                return Decision(False, DECLINED_TEXT)  # ret sayılmaz: hatırlanmaz
            if time.monotonic() >= deadline:
                self.logger.info(f"{peer.name} ({peer.ip}): soru yanıtlanmadı (zaman aşımı)")
                question.expire()
                self._remember_decline(peer, request)  # aynı gönderimin paralel dosyaları yeniden sormasın
                return Decision(False, TIMEOUT_TEXT)
        if not question.approved:
            if not question.expired.is_set():
                self._remember_decline(peer, request)
            self.logger.info(f"{peer.name} ({peer.ip}): kullanıcı reddetti ({request.kind})")
            return Decision(False, DECLINED_TEXT)
        self._apply_approval(peer, state, question)
        self._grant(peer, request)
        self.logger.info(f"{peer.name} ({peer.ip}): kullanıcı kabul etti ({request.kind}, sormadan: {question.always})")
        return Decision(True)

    def _apply_approval(self, peer: Peer, state: str, question: IncomingRequest) -> None:
        """Onaydan sonra güvenilen listeye yansıyanlar. Yalnızca kanıtla ve kullanıcının seçtiği kadar güven:

        * yeni cihaz (``unknown`` / ``mismatch``): kaydedilir; kanıtladıysa sertifikası sabitlenir; "sormadan kabul"
          kutunun hâli (kanıtsızda hep kapalı)
        * ``verified``: adres güncellenir, "sormadan kabul" kutunun hâli
        * ``legacy`` + kanıt: kayıtlı adresinden ilk kanıt; sertifika sabitlenir, "sormadan kabul" kutunun hâli
        * kimlik DEĞİŞİMİ (``moved`` / ``cert_changed``): yalnızca kutu işaretliyse yeni sertifika sabitlenir, ad ve
          adres güncellenir; tek seferlik onay kayda dokunmaz
        * kanıtsız bilinen cihaz (``legacy`` / ``moved`` kanıtsız, ``unverified``): hiçbir şey değişmez
        """
        always = question.always
        if peer.cert is None:
            if state in (UNKNOWN, MISMATCH):
                crypto.trust_device(peer.fingerprint, peer.announced, peer.ip, auto_accept=False)
            return
        if state in (UNKNOWN, MISMATCH):
            crypto.trust_device(peer.fingerprint, peer.announced, peer.ip, cert_sha256=peer.cert, auto_accept=always)
        elif state == VERIFIED:
            crypto.trust_device(peer.fingerprint, "", peer.ip, auto_accept=always)
        elif state == LEGACY:
            crypto.trust_device(peer.fingerprint, "", peer.ip, cert_sha256=peer.cert, auto_accept=always)
        elif state in (MOVED, CERT_CHANGED) and always:
            if state == CERT_CHANGED:
                crypto.repin_device(peer.fingerprint, peer.cert)
            crypto.trust_device(peer.fingerprint, peer.announced, peer.ip, cert_sha256=peer.cert, auto_accept=True)
