"""TransferTCP komut satırı (betikler ve yapay zekâ ajanları için): ``TransferTCP.exe --cli <komut> [...]``.

Komutlar: ``devices`` (güvenilen ve ağda bulunan cihazlar, çevrimiçi durumu), ``send`` (dosya/klasör gönderir),
``send-text`` (metin gönderir), ``status`` (bu PC'nin durumu), ``help`` ve ``version``. Çıktı biçimi, çıkış kodları ve
stdout'un konsolsuz exe'de nasıl yazıldığı ``utils/cli_io.py``'de.

``main.py`` bu modülü PyQt içe aktarımlarından, Katılımsız kurulumdan, güncelleme denemesinden, tek kopya kilidinden ve
QApplication'dan ÖNCE çağırır: pencere, tepsi simgesi, bildirim, güncelleme denetimi ya da Açılışta Başlat kaydı yoktur
ve pencereli program açıkken de çalışır. Qt pencere modülleri (QtWidgets/QtGui) hiç yüklenmez.

Güvenlik: yalnızca ÖNCEDEN güvenilen cihazlara gönderilir (bir cihaz, pencerede iki yönden birinde bir kez aktarım
yapılıp kabul edilince güvenilir olur). Pencerenin "ilk görüşte güven" davranışı burada yoktur ve güvenilenler listesine
kayıt eklenmez. Gönderim yalnızca TLS ile yapılır; alıcının el sıkışmada bildirdiği kimlik beklenen güvenilen kimlik
olmalı ve TLS sertifikası o kimliğe sabitlenmiş sertifikayla aynı olmalıdır (``TCPClient._open_session``,
``expected_fingerprints``). Kimlik (donanım özeti) keşifte herkese duyurulduğu için tek başına kanıt değildir: kayıtta
henüz sabit sertifika yoksa varsayılan olarak hiçbir şey gönderilmez (``identity_not_pinned``; bağlanmadan önce).
Sertifika, pencereden o cihaza bir kez şifreli gönderimle sabitlenir; komut satırı yalnızca açıkça ``--pin`` verilirse
sunulan sertifikayı sabitler (ilk görüşte güven) ve sonuçta ``identity_pinned_now: true`` bildirir. Komut satırı
hiçbir zaman sormaz: farklı sertifika her zaman ``identity_mismatch``. Eşleştirme, kabul ve alma komut satırından
yapılmaz; alma pencerede kalır.
Gönderim mantığı kopyalanmaz: ``TCPClient`` + ``TransferManager`` (pencerenin kullandığı), keşif için
``NetworkDiscovery.scan`` kullanılır.
"""

from __future__ import annotations

import ipaddress
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from typing import Any, Callable, Optional

from . import __version__
from .utils.cli_io import Command, CliError, CliUsageError, Option, run

APP_ID = "TransferTCP"
PROGRAM = "TransferTCP.exe"
PROGRESS_INTERVAL = 0.5  # aynı dosyanın ilerleme satırları en sık bu aralıkla (sn)
DEFAULT_WAIT = 3.0  # devices: yanıtlar için beklenen süre (sn)
LOCATE_WAIT = 3.0  # send / send-text: hedef cihazın ağda aranma süresi (sn)
CANCEL_DRAIN = 5.0  # iptalde alıcıya iptal iletisinin ulaşması için en çok beklenen süre (sn)
ABORT_GRACE = 1.5  # iptalden bu kadar sonra hâlâ bekleyen gönderimin soketi kapatılır (takılan bağlantı) (sn)

# Komut çalışırken True; yalnızca pencerede anlamlı olan arka plan kayıtları buna bakıp devre dışı kalır.
RUNNING = False

DESCRIPTION = (
    "TransferTCP sends files, folders and text to other computers on the same network. This command line sends to "
    "devices this PC already trusts and lists devices, without opening a window. Pairing, accepting and receiving "
    "stay in the window."
)
NOTES = [
    "Only devices this PC already trusts can be targets. A device becomes trusted after one transfer in the window, "
    "in either direction, once it is accepted. The command line never pairs, accepts or receives, and never adds "
    "devices to the trusted list.",
    "--to takes a device name (as shown by 'devices'; a name you gave it in the window works too), its id from "
    "'devices', or its IP address. IP:PORT connects directly without searching the network (for other networks or "
    "VPNs). A name you gave in the window belongs to an address (as in the window): it is used only if the trusted "
    "device it was given to answers at that address.",
    "The command line sends only over an encrypted (TLS) connection; if the receiver has encryption turned off, "
    "nothing is sent (error.code encryption_required). Before anything is sent, the receiver must present the "
    "identity of the trusted device and the TLS certificate pinned for it; otherwise nothing is sent (error.code "
    "identity_mismatch). The command line never asks and never replaces a pinned certificate.",
    "A device's certificate is pinned when this PC sends to it once from the window over an encrypted connection "
    "('devices' shows identity_pinned). If no certificate is pinned for the target yet, nothing is sent (error.code "
    "identity_not_pinned): send to it once from the window, or pass --pin to trust the certificate it presents now "
    "(trust on first use; the result then says identity_pinned_now: true). Without --pin the command line never pins. "
    "With an IP:PORT that no trusted device was last seen at, any trusted device with a pinned certificate is "
    "accepted; one without needs --pin and must be the only such device.",
    "TransferTCP must be running on the receiving device. Before any file is sent, the receiver is told the list of "
    "top-level files and folders with their sizes. If it asks its user (a device it does not trust yet, or one with "
    "'Accept Without Asking' turned off), the command waits up to 2 minutes (progress stage waiting_for_receiver); "
    "if the user declines or does not answer, nothing is sent and the result reports error.code "
    "declined_by_receiver or no_answer_from_receiver (exit code 1). All files and folders of one send are one "
    "question. A dropped connection is retried for about a minute, as in the window; --timeout caps the whole send.",
    "Relative paths are resolved against the current folder. A folder is sent with its own name as the top folder, "
    "the same as in the window.",
    "To stop a running send, end the process you started (or press Ctrl+C in a terminal): unfinished files are "
    "cancelled and the result reports error.code cancelled (exit code 1). If the receiving device cancels, the "
    "result reports error.code cancelled_by_receiver (exit code 1).",
    "From cmd.exe use 'start /wait' (or pipe the output) so the shell waits for the result and the exit code.",
    "send-text --stdin reads UTF-8. In Windows PowerShell 5.1 run "
    "'$OutputEncoding = [Text.UTF8Encoding]::new($false)' first, or non-ASCII letters arrive as '?'.",
]


# --------------------------------------------------------------------------------------------- değer çevirileri
def _seconds(low: float, high: float) -> Callable[[str], float]:
    def convert(text: str) -> float:
        try:
            value = float(str(text).strip())
        except ValueError:
            raise ValueError(f"expected a number of seconds from {low:g} to {high:g}, got {text!r}") from None
        if not low <= value <= high:
            raise ValueError(f"expected a number of seconds from {low:g} to {high:g}, got {value:g}")
        return value

    return convert


_ADDRESS_RE = re.compile(r"^(\d{1,3}(?:\.\d{1,3}){3})(?::(\d{1,5}))?$")
_HEX = set("0123456789abcdef")


def _clean_hex(text: str) -> str:
    return str(text or "").replace(":", "").replace(" ", "").replace("-", "").strip().lower()


# --------------------------------------------------------------------------------------------- ortak
def _prepare_core():
    """Çekirdek modüllerinin günlüğü pencereyle aynı ayarı kullansın (varsayılan WARNING); ayarları döndürür."""
    from .utils.logger import get_logger

    logger = get_logger()
    try:
        logger.set_level("WARNING")  # ayarlar okunurken INFO satırları kullanıcının günlüğüne düşmesin
    except Exception:  # noqa: BLE001
        pass
    from .utils.config import get_config

    config = get_config()
    try:
        logger.set_level(config.get("advanced", "log_level", "WARNING"))
        logger.set_enabled(config.get("advanced", "enable_logging", True))
    except Exception:  # noqa: BLE001
        pass
    return config


def _custom_names() -> dict[str, str]:
    """Pencerede cihazlara verilen adlar (IP -> ad)."""
    try:
        from .models.database import get_database

        rows = get_database().get_devices()
    except Exception:  # noqa: BLE001 - adlar yalnızca bir kolaylık
        return {}
    names: dict[str, str] = {}
    for row in rows:
        ip, name = str(row.get("ip") or ""), str(row.get("custom_name") or "").strip()
        if ip and name and ip not in names:
            names[ip] = name
    return names


def _trusted_devices() -> list[dict]:
    """Güvenilen cihazlar (güven deposu). Eski sürümlerin kimliksiz ("legacy:") kayıtları doğrulanamaz, alınmaz.

    Liste var ama okunamıyorsa (kilitli, izin yok) boş sayılmaz: ``trust_store_unreadable`` hatası."""
    from .core import crypto

    try:
        entries = crypto.list_trusted_devices(strict=True)
    except crypto.TrustStoreUnavailable:
        raise CliError("trust_store_unreadable", "The list of trusted devices could not be read (it may be locked by "
                       "another program). Try again; nothing was sent.") from None
    names = _custom_names()
    records = []
    for entry in entries:
        fingerprint = str(entry.get("fingerprint") or "").lower()
        if not fingerprint or set(fingerprint) - _HEX:
            continue
        ip = str(entry.get("ip") or "")
        records.append({
            "fingerprint": fingerprint,
            "device_name": str(entry.get("device_name") or "") or "Unknown",
            "custom_name": names.get(ip),
            "ip": ip,
            "trusted_at": entry.get("trusted_at"),
            "last_seen": entry.get("last_seen"),
            "pinned": bool(entry.get("cert_sha256")),
            "auto_accept": crypto.auto_accepts(entry),
        })
    return records


def _display(record: dict) -> str:
    return record.get("custom_name") or record.get("device_name") or "Unknown"


def _summary(record: Optional[dict], ip: Optional[str] = None, port: Optional[int] = None) -> dict:
    info: dict[str, Any] = {"name": _display(record), "id": record["fingerprint"][:12]} if record else \
        {"name": None, "id": None}
    if ip is not None:
        info["ip"] = ip
    if port is not None:
        info["port"] = port
    return info


def _new_discovery():
    from .core.discovery import NetworkDiscovery

    return NetworkDiscovery()


def _new_client(manager):
    from .core.client import TCPClient

    return TCPClient(manager)


def _scan(timeout: float, unicast: list, found=None, broadcast: bool = True) -> list:
    """Tek seferlik keşif. Pencereli program bu PC'de açık değilse taramanın sonunda veda gönderilir: DISCOVER bu PC'yi
    "çevrimiçi" duyurur, oysa pencere kapalıyken bu PC alamaz."""
    return _new_discovery().scan(timeout=timeout, unicast=unicast, found=found, broadcast=broadcast,
                                 farewell=not _window_app_running())


class _Target:
    """``--to``nun çözümü. ``records``: hedef olabilecek güvenilen kayıtlar. ``by_address``: hedef bir adrese bağlı
    (IP verildi ya da pencerede o adrese verilmiş bir ad kullanıldı); değilse güvenilen kimlikle aranır."""

    def __init__(self, records: list[dict], ip: Optional[str] = None, port: Optional[int] = None,
                 by_address: bool = False, alias: Optional[str] = None):
        self.records, self.ip, self.port, self.by_address, self.alias = records, ip, port, by_address, alias


class _Plan:
    """Bağlanılacak adres ve kabul edilecek kimlikler (hepsi güvenilen). ``record``: biliniyorsa hedef kayıt.
    ``expected``: kullanıcı belirli güvenilen cihaz(lar)ı hedefledi mi (değilse yeni bir IP:PORT, sertifikası
    sabitlenmiş herhangi bir güvenilen cihaz kabul edilir). ``unpinned``: hedef olabilirdi ama sertifikası sabit
    olmadığı (ve --pin verilmediği / belirsiz olduğu) için kabul edilmeyen kimlikler. ``allow_pin``: --pin."""

    def __init__(self, ip: str, port: Optional[int], allowed: frozenset, record: Optional[dict], expected: bool,
                 trusted: list[dict], unpinned: frozenset = frozenset(), allow_pin: bool = False):
        self.ip, self.port, self.allowed, self.record, self.expected = ip, port, allowed, record, expected
        self.by_fingerprint = {item["fingerprint"]: item for item in trusted}
        self.unpinned, self.allow_pin = unpinned, allow_pin

    def device(self, fingerprint: Optional[str] = None) -> dict:
        record = self.by_fingerprint.get(fingerprint or "") or self.record
        return _summary(record, self.ip, self.port)


def _resolve_target(text: Optional[str], trusted: list[dict]) -> _Target:
    """``--to`` -> hedef. Sıra: ad (pencerede verilen ad dahil) -> kimlik öneki (en az 6 onaltılık karakter) -> IP.

    Pencerede verilen ad, pencerede olduğu gibi bir adrese aittir (güvenilen kayda IP'siyle eşlenir): o adres hedef
    olur. Verilen IP'de güvenilen kayıt yoksa kayıt listesi boş döner (o adreste güvenilen bir cihaz aranır)."""
    if not text or not text.strip():
        raise CliUsageError("missing_option", "This command needs --to <device> (a name, an id or an IP address).")
    raw = text.strip()
    address = _ADDRESS_RE.match(raw)
    if address:
        ip = address.group(1)
        try:
            ipaddress.IPv4Address(ip)
        except ValueError:
            raise CliUsageError("invalid_value", f"--to: {ip!r} is not a valid IPv4 address") from None
        port = None
        if address.group(2):
            port = int(address.group(2))
            if not 1 <= port <= 65535:
                raise CliUsageError("invalid_value", f"--to: port {port} is outside 1-65535")
        return _Target([record for record in trusted if record["ip"] == ip], ip, port, by_address=True)
    key = raw.casefold()
    by_name = [record for record in trusted if record["device_name"].casefold() == key]
    by_alias = [record for record in trusted if (record["custom_name"] or "").casefold() == key]
    if not by_name and not by_alias:
        hex_key = _clean_hex(raw)
        if len(hex_key) >= 6 and not set(hex_key) - _HEX:
            by_name = [record for record in trusted if record["fingerprint"].startswith(hex_key)]
    if not by_name and not by_alias:
        raise CliUsageError(
            "device_not_found",
            f"No trusted device matches {raw!r}. The command line only sends to devices this PC already trusts; "
            "run 'devices' to list them, and pair a new device once in the TransferTCP window.",
            {"trusted": [_summary(record, record["ip"] or None) for record in trusted]},
        )
    alias_ips = {record["ip"] for record in by_alias}
    named = {record["fingerprint"] for record in by_name}
    if len(by_name) > 1 or len(alias_ips) > 1 or (by_name and by_alias and
                                                   {r["fingerprint"] for r in by_alias} != named):
        candidates = by_name + [record for record in by_alias if record["fingerprint"] not in named]
        raise CliUsageError(
            "ambiguous_device",
            f"{raw!r} matches {len(candidates)} trusted devices; use the id from 'devices' instead.",
            {"candidates": [_summary(record, record["ip"] or None) for record in candidates]},
        )
    if by_name:
        return _Target(by_name)
    return _Target(by_alias, by_alias[0]["ip"], None, by_address=True, alias=raw)


def _authenticated(records: list[dict], allow_pin: bool) -> tuple[frozenset, list[dict]]:
    """Hedef olabilecek kayıtlardan bağlantıda kabul edilecek kimlikler ve dışarıda kalan sabitlenmemiş kayıtlar.

    Sertifikası sabitlenmiş kayıt her zaman kabul edilir (bağlantıda sertifikasıyla doğrulanır). Sabitlenmemiş kayıt
    doğrulanamaz (kimlik keşifte herkese duyurulur): yalnızca ``--pin`` ile ve TEK aday olduğunda kabul edilir; birden
    çok sabitlenmemiş aday varsa ``--pin`` hangisinin sertifikasının sabitleneceğini bilemez."""
    allowed = {record["fingerprint"] for record in records if record["pinned"]}
    unpinned = [record for record in records if not record["pinned"]]
    if allow_pin and len(unpinned) == 1:
        allowed.add(unpinned[0]["fingerprint"])
        unpinned = []
    return frozenset(allowed), unpinned


def _not_pinned_error(records: list[dict], allow_pin: bool, ip: Optional[str] = None) -> CliError:
    """``identity_not_pinned``: hedefin sertifikası sabit değil, kimliği doğrulanamaz; hiçbir şey gönderilmedi.

    Tek kayıtla ``allow_pin`` doğruysa --pin verildi ama sabitlenmemiş aday birden çoktu (belirsiz)."""
    if len(records) <= 1:
        record = records[0] if records else None
        name = f"the trusted {_display(record)!r}" if record else "this trusted device"
        advice = ("--pin was not used because more than one trusted device without a pinned certificate could answer "
                  "there: pass this device's name or id with --pin, or send to it once from the TransferTCP window."
                  if allow_pin else
                  "Send to it once from the TransferTCP window (that pins its certificate), or pass --pin to trust "
                  "the certificate it presents now (trust on first use).")
        return CliError(
            "identity_not_pinned",
            f"No TLS certificate is pinned for {name} yet, so its identity cannot be verified and nothing was sent. "
            + advice,
            {"device": _summary(record, ip if ip is not None else ((record or {}).get("ip") or None))},
        )
    where = f" at {ip}" if ip else ""
    hint = ("--pin cannot tell which one to trust: pass the device's name or id with --pin, or send to it once from "
            "the TransferTCP window." if allow_pin else
            "Send to the device once from the TransferTCP window (that pins its certificate), or pass its name or id "
            "with --pin.")
    return CliError(
        "identity_not_pinned",
        f"{len(records)} trusted devices could answer{where} and none of them has a pinned TLS certificate yet, so "
        "nothing was sent. " + hint,
        {"candidates": [_summary(record, record["ip"] or None) for record in records]},
    )


def _locate(ctx, text: Optional[str], allow_pin: bool = False) -> _Plan:
    """Hedefi çözer ve (gerekirse) ağda bulur. Taramada bildirilen kimlik yalnızca yol gösterir: kimlik bağlantıda
    TLS sertifikasıyla doğrulanır (``_open_session``). Sertifikası sabit olmayan hedef (``--pin`` yoksa) ağa hiç
    çıkmadan ``identity_not_pinned`` ile reddedilir."""
    trusted = _trusted_devices()
    target = _resolve_target(text, trusted)
    if not target.by_address:
        record = target.records[0]
        if not _authenticated([record], allow_pin)[0]:
            raise _not_pinned_error([record], allow_pin)
        wanted = record["fingerprint"]
        ctx.progress(stage="locating", device=_display(record), seconds=LOCATE_WAIT)
        # Adresi değişmiş olabilir: bütün ağa ve son bilinen adrese sorulur
        devices = _scan(LOCATE_WAIT, [record["ip"]] if record["ip"] else [],
                        found=lambda device: device.fingerprint == wanted)
        seen = [device for device in devices if device.fingerprint == wanted]
        if not seen:
            raise CliError(
                "device_offline",
                f"{_display(record)!r} was not found on the network. Make sure TransferTCP is running on it and that "
                "both computers are on the same network; for another network or a VPN, pass --to IP:PORT.",
                {"device": _summary(record, record["ip"] or None)},
            )
        match = next((device for device in seen if device.ip == record["ip"]), seen[0])
        return _Plan(match.ip, match.port, frozenset({wanted}), record, True, trusted, allow_pin=allow_pin)

    ip = target.ip
    expected = bool(target.records)
    # Adreste güvenilen kayıt yoksa adaylar bütün güvenilenler: sabitlenmiş olanlardan hangisi olduğu bağlantıda
    # sertifikasıyla doğrulanır; sabitlenmemiş biri yalnızca --pin ile ve tek aday ise.
    allowed, unpinned_records = _authenticated(target.records or trusted, allow_pin)
    unpinned = frozenset(record["fingerprint"] for record in unpinned_records)
    if not allowed and unpinned_records:
        raise _not_pinned_error(unpinned_records, allow_pin, ip)
    single = target.records[0] if len(target.records) == 1 else None
    if target.port is not None:
        # IP:PORT: arama yok (başka ağ/VPN)
        return _Plan(ip, target.port, allowed, single, expected, trusted, unpinned, allow_pin)
    if single is not None:
        ctx.progress(stage="locating", device=_display(single), address=ip, seconds=LOCATE_WAIT)
    else:
        ctx.progress(stage="locating", address=ip, seconds=LOCATE_WAIT)
    devices = [device for device in _scan(LOCATE_WAIT, [ip],
                                          found=lambda device: device.ip == ip and device.fingerprint in allowed,
                                          broadcast=False) if device.ip == ip]
    matches = [device for device in devices if device.fingerprint in allowed]
    if len({device.fingerprint for device in matches}) > 1:
        raise CliUsageError(
            "ambiguous_device",
            f"More than one trusted device answers at {ip}; use the id from 'devices' instead.",
            {"candidates": [_summary(next(r for r in trusted if r["fingerprint"] == fp), ip)
                            for fp in sorted({device.fingerprint for device in matches})]},
        )
    if matches:
        match = matches[0]
        record = next(item for item in trusted if item["fingerprint"] == match.fingerprint)
        return _Plan(ip, match.port, frozenset({match.fingerprint}), record, expected, trusted, allow_pin=allow_pin)
    not_pinned = [device for device in devices if device.fingerprint in unpinned]
    if not_pinned:
        record = next(item for item in trusted if item["fingerprint"] == not_pinned[0].fingerprint)
        raise _not_pinned_error([record], allow_pin, ip)
    answered = [device for device in devices if device.fingerprint]
    if expected and answered:
        message = _identity_message(single, ip, alias=target.alias)
        raise CliError("identity_mismatch", message, {"device": _summary(single, ip)})
    if expected:
        who = repr(_display(single)) if single is not None else "The trusted device"
        raise CliError(
            "device_offline",
            f"{who} did not answer at {ip}. Make sure TransferTCP is running on it and that both computers are on the "
            "same network; for another network or a VPN, pass --to IP:PORT.",
            {"device": _summary(single, ip)},
        )
    raise CliUsageError(
        "device_not_found",
        f"No trusted device was found at {ip}. The command line only sends to devices this PC already trusts; "
        "run 'devices' to list them.",
        {"trusted": [_summary(item, item["ip"] or None) for item in trusted]},
    )


def _identity_message(record: Optional[dict], ip: str, reason: str = "claim", alias: Optional[str] = None) -> str:
    advice = (" If that device was reinstalled, clear the trusted devices in the window's Settings and pair it "
              "again.")
    if reason == "certificate":
        name = f"the trusted {_display(record)!r}" if record else "a trusted device"
        return (f"The device at {ip} claims to be {name}, but its certificate differs from the one pinned for it, so "
                "nothing was sent." + advice)
    if alias:
        return (f"The name {alias!r} was given in the window to the device at {ip}, and the device there now is not "
                "the trusted one it was given to, so nothing was sent.")
    if record is None:
        return f"The device at {ip} is not the trusted device expected there, so nothing was sent." + advice
    return f"The device at {ip} is not the trusted {_display(record)!r}: its identity is different, so nothing was " \
           "sent." + advice


def _failure_code(failure) -> str:
    """Gönderim hatası (``SendFailure`` ya da istisna) -> hata kodu."""
    from .core import admission
    from .core.client import (
        CompletionNotConfirmed, EncryptionRequired, OfferDeclined, PeerIdentityMismatch, ReceiverReportedError,
        SendFailure,
    )
    from .core.crypto import TrustStoreUnavailable
    from .utils import oserr

    if failure is None:
        return "transfer_failed"
    if isinstance(failure, BaseException):
        failure = SendFailure.from_error(failure)
    if failure.is_a(OfferDeclined) or (failure.is_a(ReceiverReportedError)
                                       and failure.text in (admission.DECLINED_TEXT, admission.TIMEOUT_TEXT,
                                                            admission.OUTSIDE_OFFER_TEXT)):
        return "no_answer_from_receiver" if failure.text == admission.TIMEOUT_TEXT else "declined_by_receiver"
    if failure.is_a(PeerIdentityMismatch):
        return "identity_not_pinned" if failure.reason == "not_pinned" else "identity_mismatch"
    if failure.is_a(EncryptionRequired):
        return "encryption_required"
    if failure.is_a(TrustStoreUnavailable):
        return "trust_store_unreadable"
    if failure.is_a(ReceiverReportedError):
        return "receiver_error"
    if failure.is_a(CompletionNotConfirmed):
        return "not_confirmed"
    if "Transfer reddedildi" in failure.text or "Transfer rejected" in failure.text:
        return "rejected"
    if failure.os_category in (oserr.REFUSED, oserr.UNREACHABLE):
        return "unreachable"
    return "transfer_failed"


_ENCRYPTION_MESSAGE = ("The receiving device does not accept an encrypted connection (encryption is turned off in its "
                       "TransferTCP settings). The command line sends only over an encrypted connection, so nothing "
                       "was sent.")
_TRUST_STORE_MESSAGE = "The list of trusted devices could not be read; nothing was sent. Try again."


def _failure_message(code: str, failure, plan: _Plan, fallback: Optional[str]) -> tuple[str, str]:
    """(kod, İngilizce ileti). Kimlik hatasında kod, hedefin belli bir güvenilen cihaz olup olmamasına göre
    ``identity_mismatch`` ya da ``not_trusted`` olur; alıcı sertifikası sabit olmayan (kabul edilmeyen) bir güvenilen
    kimlik bildirdiyse ``identity_not_pinned``."""
    reason = getattr(failure, "reason", None)
    claim = _peer_claim(failure)
    if code == "identity_not_pinned" or (code == "identity_mismatch" and reason == "claim" and claim
                                         and claim in plan.unpinned):
        record = plan.by_fingerprint.get(claim or "") or plan.record
        return "identity_not_pinned", _not_pinned_error([record] if record else [], plan.allow_pin, plan.ip).message
    if code == "identity_mismatch":
        if reason == "certificate":
            claimed = plan.by_fingerprint.get(_peer_claim(failure) or "")
            return code, _identity_message(claimed or plan.record, plan.ip, "certificate")
        if not plan.expected:
            return "not_trusted", (f"The device at {plan.ip}:{plan.port} is not a device this PC trusts, so nothing "
                                   "was sent. Pair it once in the TransferTCP window.")
        return code, _identity_message(plan.record, plan.ip)
    if code == "encryption_required":
        return code, _ENCRYPTION_MESSAGE
    if code == "trust_store_unreadable":
        return code, _TRUST_STORE_MESSAGE
    return code, _english(fallback)


def _peer_claim(failure) -> Optional[str]:
    return getattr(failure, "peer_fingerprint", None)


def _english(text: Optional[str]) -> str:
    from .utils.error_text import localize_error

    return localize_error(text or "", "en") or "failed"


# --------------------------------------------------------------------------------------------- status
def _local_addresses() -> list[str]:
    from .utils import netif

    try:
        interfaces = netif.list_ipv4_interfaces()
    except Exception:  # noqa: BLE001
        return []
    return sorted({iface.ip for iface in interfaces if netif.usable_for_broadcast(iface)})


def _window_app_running() -> bool:
    """Pencereli TransferTCP bu PC'de açık mı (yani alabilir mi)? Tek kopya kilit dosyasındaki süreç numarası yaşayan,
    kilit dosyasından önce başlamış bir TransferTCP (ya da kaynaktan çalışan Python) süreci mi? Yalnızca okunur."""
    path = os.path.join(tempfile.gettempdir(), "TransferTCP.single.lock")
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            first = handle.readline().strip()
        written = os.path.getmtime(path)
    except OSError:
        return False
    if not first.isdigit() or int(first) == os.getpid():
        return False
    pid = int(first)
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except PermissionError:
            return True
        except OSError:
            return False
        return True
    from .utils.cli_io import _Win32  # aynı süreç/kimlik yardımcıları (uygulama içi)

    try:
        api = _Win32()
        handle = api.open_process(pid)
        if handle is None:
            return False
        try:
            alive = api.k32.WaitForSingleObject(handle, 0) == 0x102  # WAIT_TIMEOUT: süreç sürüyor
            image = os.path.basename(api.image_path(handle) or "").casefold()
        finally:
            api.k32.CloseHandle(handle)
        started = api.creation_time(pid)
    except Exception:  # noqa: BLE001
        return False
    if not alive or not ("transfertcp" in image or image.startswith("python")):
        return False
    if started is not None:
        started_unix = started / 10_000_000 - 11_644_473_600  # FILETIME (1601) -> Unix zamanı
        if started_unix > written + 5:
            return False  # numara kilit dosyasından sonra başlayan başka bir sürece verilmiş
    return True


def _status(ctx) -> dict:
    from .core import crypto
    from .utils.helpers import get_hostname
    from .utils.paths import get_default_download_dir
    from .utils.ports import DEFAULT_TRANSFER_PORT

    config = _prepare_core()
    hostname = get_hostname()
    try:
        trusted_count: Optional[int] = len(_trusted_devices())
    except CliError:
        trusted_count = None  # liste okunamadı (kilitli): durum yine raporlanır
    return {
        "app": APP_ID,
        "version": __version__,
        "device_name": config.get("general", "device_name", hostname) or hostname,
        "hostname": hostname,
        "fingerprint": crypto.format_fingerprint(crypto.get_local_fingerprint()),
        "ip_addresses": _local_addresses(),
        "app_running": _window_app_running(),
        "transfer_port": config.get("transfer", "port", DEFAULT_TRANSFER_PORT),
        "download_folder": os.path.normpath(config.get("transfer", "download_folder", "") or get_default_download_dir()),
        "encryption": crypto.is_encryption_enabled(),
        "accept_from_anyone": crypto.is_accept_from_anyone(),
        "trusted_devices": trusted_count,
    }


# --------------------------------------------------------------------------------------------- devices
def _devices(ctx) -> dict:
    from .core import crypto

    _prepare_core()
    wait = ctx.opts["wait"]
    trusted = _trusted_devices()
    found = []
    if wait > 0:
        ctx.progress(stage="searching", seconds=wait)
        found = _scan(wait, [record["ip"] for record in trusted if record["ip"]])
    by_fingerprint: dict[str, list] = {}
    for device in found:
        if device.fingerprint:
            by_fingerprint.setdefault(device.fingerprint, []).append(device)
    rows, used = [], set()
    for record in trusted:
        # Aynı güvenilen cihaz iki adreste görünebilir (ör. kablolu + Wi-Fi): hepsi güvenilen satır olarak listelenir
        seen = sorted(by_fingerprint.get(record["fingerprint"], []), key=lambda d: d.ip != record["ip"])
        for device in seen or [None]:
            if device is not None:
                used.add(id(device))
            rows.append({
                "name": _display(record),
                "device_name": device.name if device is not None else record["device_name"],
                "id": record["fingerprint"][:12],
                "fingerprint": crypto.format_fingerprint(record["fingerprint"]),
                "trusted": True,
                "can_send": True,
                "identity_pinned": record["pinned"],
                "auto_accept": record["auto_accept"],
                "online": (device is not None) if wait > 0 else None,
                "ip": device.ip if device is not None else (record["ip"] or None),
                "port": device.port if device is not None else None,
                "hostname": device.hostname if device is not None else None,
                "trusted_at": record["trusted_at"],
                "last_seen": record["last_seen"],
            })
    for device in found:
        if id(device) in used:
            continue
        rows.append({
            "name": device.display_name,
            "device_name": device.name,
            "id": device.fingerprint[:12] if device.fingerprint else None,
            "fingerprint": crypto.format_fingerprint(device.fingerprint) if device.fingerprint else None,
            "trusted": False,
            "can_send": False,
            "identity_pinned": False,
            "auto_accept": False,
            "online": True,
            "ip": device.ip,
            "port": device.port,
            "hostname": device.hostname,
            "trusted_at": None,
            "last_seen": None,
        })
    rows.sort(key=lambda row: (not row["trusted"], row["online"] is False, row["name"].casefold()))
    return {"devices": rows, "searched_seconds": wait}


# --------------------------------------------------------------------------------------------- send
def _collect_items(paths: list[str]) -> list[dict]:
    """Gönderilecek dosyalar: dosya olduğu gibi, klasör pencerede olduğu gibi kendi adıyla (``Tatil/a.jpg``)."""
    from .utils.helpers import folder_relative_paths

    items: list[dict] = []
    seen: set = set()
    for path in paths:
        if os.path.isdir(path):
            name = os.path.basename(path)
            if not name:
                raise CliUsageError("invalid_value", f"A whole drive cannot be sent; pass a folder instead: {path}")
            try:
                with os.scandir(path):
                    pass  # okunamayan klasör "boş" sanılmasın (os.walk okuma hatalarını sessizce atlar)
            except OSError as exc:
                raise CliError("path_unreadable", f"The folder cannot be read: {path} ({exc.strerror or exc})",
                               {"path": path}) from None
            relative = folder_relative_paths(path)
            folder_id = f"{name}_{uuid.uuid4().hex[:8]}"
            for full, rel in relative.items():
                key = (os.path.normcase(full), rel)
                if key not in seen:
                    seen.add(key)
                    items.append({"path": full, "relative_path": rel, "folder": path, "folder_name": name,
                                  "folder_id": folder_id, "folder_total": len(relative)})
        else:
            key = (os.path.normcase(path), None)
            if key not in seen:
                seen.add(key)
                items.append({"path": path, "relative_path": None})
    return items


class _SendTracker:
    """TransferManager geri çağırmalarını ilerleme satırlarına ve dosya sonuçlarına çevirir. Geri çağırmalar gönderim
    iş parçacıklarında çalışır; buradaki bir hata gönderimi bozmasın diye her işleyici kendi hatasını yutar.

    Satırlar kilit altında yazılır ve ``close()`` sonrasında hiçbir satır yazılmaz, sonuç değişmez: sonuç satırından
    sonra geç kalmış bir ilerleme satırı gelmez."""

    def __init__(self, ctx, items: list[dict], plan: "_Plan"):
        self.ctx = ctx
        self.items = items
        self.plan = plan
        self.total = len(items)
        self.by_id: dict[str, dict] = {}
        self.records: dict[int, dict] = {}
        self.last_emit: dict[str, float] = {}
        self.total_bytes = sum(int(item.get("size") or 0) for item in items) or 1
        self.done = threading.Event()
        self.closed = False
        self.handler_errors: list[str] = []
        self._lock = threading.Lock()

    def register(self, transfer, item: dict) -> None:
        item["transfer"] = transfer
        self.by_id[transfer.transfer_id] = item

    WAIT_NOTICE_AFTER = 1.0  # alıcı bu kadar sn içinde yanıt vermediyse kullanıcısına soruyordur

    def poll(self) -> None:
        """Bekleme döngüsünden: alıcı kullanıcısına soruyorsa bir kez `waiting_for_receiver` ilerleme satırı."""
        if getattr(self, "_wait_noticed", False):
            return
        started = getattr(self, "_poll_started", None)
        if started is None:
            self._poll_started = started = time.monotonic()
        if time.monotonic() - started < self.WAIT_NOTICE_AFTER:
            return
        if any(getattr(t, "awaiting_acceptance", False) for t in self.transfers()):
            self._wait_noticed = True
            with self._lock:
                if not self.closed:
                    self.ctx.progress(stage="waiting_for_receiver", device=self.plan.device(),
                                      files=len(self.transfers()))

    def transfers(self) -> list:
        return [item["transfer"] for item in self.items if item.get("transfer") is not None]

    def close(self) -> None:
        with self._lock:
            self.closed = True

    def _overall(self) -> float:
        sent = 0
        for item in self.items:
            transfer = item.get("transfer")
            if transfer is not None:
                sent += transfer.filesize if transfer.is_complete else min(transfer.bytes_transferred, transfer.filesize)
        return round(min(100.0, sent * 100.0 / self.total_bytes), 1)

    def _base(self, item: dict) -> dict:
        return {"index": item["index"], "total": self.total, "file": item["path"],
                "relative_path": item.get("relative_path")}

    def on_progress(self, transfer) -> None:
        try:
            item = self.by_id.get(transfer.transfer_id)
            if item is None:
                return
            now = time.monotonic()
            with self._lock:
                if self.closed:
                    return
                last = self.last_emit.get(transfer.transfer_id)
                if last is not None and now - last < PROGRESS_INTERVAL:
                    return
                self.last_emit[transfer.transfer_id] = now
                self.ctx.progress(
                    stage="file_progress", **self._base(item), bytes=int(transfer.bytes_transferred),
                    size=int(transfer.filesize), percent=round(float(transfer.progress), 1),
                    speed_bps=int(transfer.speed or 0), eta_seconds=transfer.estimated_time_remaining,
                    overall_percent=self._overall(),
                )
        except Exception as exc:  # noqa: BLE001
            self.handler_errors.append(f"{type(exc).__name__}: {exc}")

    def on_complete(self, transfer) -> None:
        try:
            item = self.by_id.get(transfer.transfer_id)
            if item is None:
                return
            with self._lock:
                if self.closed or item["index"] in self.records:
                    return  # sonuç yazıldı / iptal + geç gelen tamamlanma: ilk sonuç geçerli
                record = self._record(item, transfer)
                self.records[item["index"]] = record
                finished = len(self.records) >= self.total
                fields = {key: value for key, value in record.items() if key not in ("path", "relative_path")}
                self.ctx.progress(stage="file_done", **self._base(item), **fields, overall_percent=self._overall())
            if finished:
                self.done.set()
        except Exception as exc:  # noqa: BLE001
            self.handler_errors.append(f"{type(exc).__name__}: {exc}")

    def add_failed(self, item: dict, code: str, message: str) -> None:
        with self._lock:
            self.records[item["index"]] = {
                "path": item["path"], "relative_path": item.get("relative_path"), "bytes": int(item.get("size") or 0),
                "status": "failed", "error_code": code, "error": message,
            }
            if len(self.records) >= self.total:
                self.done.set()

    def _record(self, item: dict, transfer) -> dict:
        from .models.transfer import TransferStatus

        record: dict[str, Any] = {"path": item["path"], "relative_path": item.get("relative_path"),
                                  "bytes": int(transfer.filesize)}
        try:
            seconds = round(float(transfer.elapsed_time), 2) if transfer.start_time is not None else None
        except (TypeError, ValueError):
            seconds = None
        if transfer.status == TransferStatus.COMPLETED:
            record.update(status="ok", seconds=seconds)
        elif getattr(transfer, "cancelled_by", None) == "receiver":
            record.update(status="cancelled", error_code="cancelled_by_receiver",
                          error="The transfer was cancelled on the receiving device.",
                          bytes_sent=int(transfer.bytes_transferred))
        elif transfer.status == TransferStatus.CANCELLED:
            record.update(status="cancelled", bytes_sent=int(transfer.bytes_transferred))
        else:
            failure = getattr(transfer, "failure", None)
            code, message = _failure_message(_failure_code(failure), failure, self.plan, transfer.error_message)
            record.update(status="failed", error_code=code, error=message, bytes_sent=int(transfer.bytes_transferred))
        return record


def _wait_for_transfers(ctx, manager, client, tracker: _SendTracker, timeout: Optional[float]) -> tuple[bool, bool]:
    """Tüm dosyalar bitene kadar bekler -> (kesildi mi, süre doldu mu).

    Kesmede ya da süre dolunca bitmemiş aktarımlar iptal edilir. Alıcının yanıtını bekleyen gönderim (parça onayı
    vermeyen, takılan alıcı; kullanıcısının onayını bekleyen el sıkışma) bunu 0,25 sn içinde fark eder, alıcıya iptal
    iletir (alıcı yarım dosyayı siler) ve biter. ``ABORT_GRACE`` sn sonra hâlâ süren gönderimin soketi ayrıca kapatılır
    (``TCPClient.abort``); en çok ``CANCEL_DRAIN`` sn beklenir. İkinci bir Ctrl+C bu beklemeyi yarıda bırakmaz. Sonra satırlar ve kesmeler kapatılır (``tracker.close``,
    ``ctx.finishing``): sonuç satırı her durumda yazılır ve ondan sonra ilerleme satırı gelmez."""
    deadline = time.monotonic() + timeout if timeout else None
    interrupted = timed_out = cancel_sent = False
    drain_until = abort_at = 0.0
    while True:
        try:
            if (interrupted or timed_out) and not cancel_sent:
                for transfer in tracker.transfers():
                    if transfer.is_active:
                        manager.cancel_transfer(transfer.transfer_id)
                cancel_sent = True
                drain_until = time.monotonic() + CANCEL_DRAIN
                abort_at = time.monotonic() + ABORT_GRACE
            if cancel_sent:
                if client.active_send_count() == 0 or time.monotonic() > drain_until:
                    break
                if time.monotonic() >= abort_at:
                    for transfer in tracker.transfers():
                        if client.is_sending(transfer.transfer_id):
                            client.abort(transfer)
                    abort_at = time.monotonic() + 0.5
            elif tracker.done.is_set():
                settle = time.monotonic() + 2.0  # son iş parçacığı kaydını silerken
                while client.active_send_count() and time.monotonic() < settle:
                    time.sleep(0.05)
                break
            elif deadline is not None and time.monotonic() >= deadline:
                timed_out = True
                continue
            tracker.poll()
            tracker.done.wait(0.25)
        except KeyboardInterrupt:
            interrupted = True
    tracker.close()
    ctx.finishing()
    return interrupted, timed_out


def _verified(transfers: list) -> tuple[Optional[str], bool]:
    """Gönderimlerde doğrulanan alıcı kimliği ve sertifikasının bu komutta ilk kez sabitlenip sabitlenmediği."""
    fingerprint = None
    pinned_now = False
    for transfer in transfers:
        session = getattr(transfer, "session", None) or {}
        fingerprint = fingerprint or session.get("fingerprint")
        pinned_now = pinned_now or bool(getattr(transfer, "identity_pinned_now", False))
    return fingerprint, pinned_now


def _send(ctx) -> dict:
    from .core.transfer import TransferManager
    from .models.transfer import TransferDirection

    paths = [os.path.abspath(os.path.expanduser(p)) for p in ctx.args]
    missing = [p for p in paths if not os.path.exists(p)]
    if missing:
        raise CliUsageError("path_not_found", f"Path not found: {missing[0]}", {"missing": missing})
    items = _collect_items(paths)
    _prepare_core()
    plan = _locate(ctx, ctx.opts["to"], bool(ctx.opts.get("pin")))
    if not items:
        raise CliError("no_files", "There is nothing to send: the given folders are empty.", {"device": plan.device()})
    for index, item in enumerate(items, 1):
        item["index"] = index
        try:
            item["size"] = os.path.getsize(item["path"])
        except OSError:
            item["size"] = 0
    ctx.progress(stage="start", device=plan.device(), files=len(items), total_bytes=sum(i["size"] for i in items))

    manager = TransferManager()
    client = _new_client(manager)
    tracker = _SendTracker(ctx, items, plan)
    manager.on_progress = tracker.on_progress
    manager.on_complete = tracker.on_complete
    started = time.time()
    label = _display(plan.record) if plan.record else plan.ip
    for item in items:
        transfer = manager.create_transfer(
            item["path"], plan.ip, label, TransferDirection.SEND, relative_path=item.get("relative_path"),
            device_port=plan.port,
        )
        if transfer is None:  # arada silinmiş
            tracker.add_failed(item, "file_not_found", "File not found. It may have been deleted or moved.")
            continue
        transfer.expected_fingerprints = plan.allowed
        transfer.allow_pin = plan.allow_pin
        if item.get("folder"):
            transfer.folder_name = item["folder_name"]
            transfer.folder_total = item["folder_total"]
            transfer.folder_path = item["folder"]
            transfer.folder_id = item["folder_id"]
        tracker.register(transfer, item)
        manager.queue_transfer(transfer)
    # Hepsi tek gönderim: alıcı dosya listesini bir kez görür (soracaksa tek soru); kabul edilince dosyalar gider
    client.send_batch(tracker.transfers())
    interrupted, timed_out = _wait_for_transfers(ctx, manager, client, tracker, ctx.opts["timeout"])
    elapsed = time.time() - started

    files = []
    for item in items:
        files.append(tracker.records.get(item["index"]) or {
            "path": item["path"], "relative_path": item.get("relative_path"), "bytes": int(item.get("size") or 0),
            "status": "cancelled",
        })
    totals = {
        "files": len(files),
        "ok": sum(1 for f in files if f["status"] == "ok"),
        "failed": sum(1 for f in files if f["status"] == "failed"),
        "cancelled": sum(1 for f in files if f["status"] == "cancelled"),
        "bytes": sum(f["bytes"] for f in files if f["status"] == "ok"),
        "seconds": round(elapsed, 2),
    }
    fingerprint, pinned_now = _verified(tracker.transfers())
    result: dict[str, Any] = {"device": plan.device(fingerprint), "files": files, "totals": totals,
                              "identity_pinned_now": pinned_now}
    if tracker.handler_errors:
        result["internal_warnings"] = tracker.handler_errors[:5]
    if interrupted:
        raise CliError("cancelled", "The send was cancelled before it finished.", result)
    if timed_out:
        raise CliError("timeout", f"The send did not finish within {ctx.opts['timeout']:g} s; unfinished files were "
                       "cancelled.", result)
    codes = [f.get("error_code") for f in files if f["status"] == "failed"]
    for code in ("identity_mismatch", "identity_not_pinned", "not_trusted", "encryption_required",
                 "trust_store_unreadable", "declined_by_receiver", "no_answer_from_receiver"):
        if code in codes:
            first = next(f for f in files if f.get("error_code") == code)
            raise CliError(code, first["error"], result)
    if totals["failed"]:
        raise CliError("files_failed", f"{totals['failed']} of {len(files)} file(s) failed; see files[].error.", result)
    by_receiver = sum(1 for f in files if f.get("error_code") == "cancelled_by_receiver")
    if by_receiver:
        raise CliError("cancelled_by_receiver", f"The receiving device cancelled {by_receiver} of {len(files)} "
                       "file(s); see files[].status.", result)
    return result


# --------------------------------------------------------------------------------------------- send-text
def _read_stdin_bytes(limit: int) -> bytes:
    """stdin'in tamamı (en çok ``limit`` bayt + 1). Konsolsuz exe'de ``sys.stdin`` olmayabilir: devralınan tanıtıcı
    doğrudan okunur."""
    stream = getattr(sys.stdin, "buffer", None)
    if stream is not None:
        try:
            return stream.read(limit + 1) or b""
        except (OSError, ValueError):
            pass
    if os.name != "nt":
        return b""
    import ctypes
    import msvcrt

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetStdHandle.argtypes, k32.GetStdHandle.restype = [ctypes.c_uint32], ctypes.c_void_p
    handle = k32.GetStdHandle(0xFFFFFFF6)  # STD_INPUT_HANDLE
    if not handle or handle == ctypes.c_void_p(-1).value:
        return b""
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | getattr(os, "O_BINARY", 0))
        with os.fdopen(fd, "rb", closefd=False) as reader:
            return reader.read(limit + 1) or b""
    except OSError:
        return b""


def _decode_stdin(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        import locale

        return data.decode(locale.getpreferredencoding(False) or "utf-8", errors="replace")


def _strip_one_line_break(text: str) -> str:
    """Borudan gelen metnin sonundaki TEK satır sonu (``echo``/``type`` ekler); metnin kendi boş satırları kalır."""
    if text.endswith("\r\n"):
        return text[:-2]
    if text.endswith("\n"):
        return text[:-1]
    return text


_STDIN_READS: list = []  # her stdin okumasının "bitti" olayı; biri bitmeden komut biterse main süreci sert kapatır


def _stop_reader(box: dict, done: threading.Event, wait: float = 2.0) -> None:
    """İptal: stdin'i okuyan iş parçacığının bekleyen okumasını iptal eder ve bitmesini bekler. Okuma, yorumlayıcı
    kapanırken (stdin nesnesi yok edilirken) dönerse süreç erişim ihlaliyle düşer; bu yüzden çıkıştan önce bitmeli
    (bitmezse main ``os._exit`` ile çıkar)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenThread.argtypes, k32.OpenThread.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], \
            wintypes.HANDLE
        k32.CancelSynchronousIo.argtypes, k32.CancelSynchronousIo.restype = [wintypes.HANDLE], wintypes.BOOL
        k32.CloseHandle.argtypes, k32.CloseHandle.restype = [wintypes.HANDLE], wintypes.BOOL
        deadline = time.monotonic() + wait
        while not done.is_set() and time.monotonic() < deadline:
            # iş parçacığı henüz okumaya girmemiş olabilir: kimliği yoksa ya da iptal boşa düştüyse yeniden denenir
            handle = k32.OpenThread(0x0001, False, box["tid"]) if box.get("tid") else None  # THREAD_TERMINATE hakkı
            if handle:
                k32.CancelSynchronousIo(handle)
                k32.CloseHandle(handle)
            done.wait(0.05)
    except Exception:  # noqa: BLE001 - son çare main'deki os._exit
        pass


def _unfinished_stdin_read() -> bool:
    return any(not done.is_set() for done in _STDIN_READS)


def _read_text_stdin(ctx, limit: int) -> bytes:
    """stdin'i ayrı iş parçacığında okur: beklerken (ör. açık kalan boru) Ctrl+C ya da exe'nin sonlandırılması komutu
    hemen ``cancelled`` ile bitirir ve hiçbir şey gönderilmez; bekleyen okuma iptal edilir. (Ana iş parçacığı borudan
    okurken kesmeyi göremez: komut, stdin kapanana dek asılı kalırdı.)"""
    ctx.progress(stage="reading_stdin")
    box: dict[str, Any] = {}
    done = threading.Event()

    def work() -> None:
        box["tid"] = threading.get_native_id()
        try:
            box["data"] = _read_stdin_bytes(limit)
        except BaseException as exc:  # noqa: BLE001 - ana iş parçacığında raporlanır
            box["error"] = exc
        finally:
            done.set()

    _STDIN_READS.append(done)  # başlatmadan önce: kesme tam başlatırken gelse de okuma unutulmaz
    try:
        threading.Thread(target=work, name="cli-stdin", daemon=True).start()
        while not done.wait(0.1):
            pass
    except BaseException:
        _stop_reader(box, done)
        raise
    if "error" in box:
        raise CliError("stdin_failed", f"stdin could not be read: {box['error']}")
    return box["data"]


def _send_text(ctx) -> dict:
    from .core.client import ReceiverReportedError, TCPClient, TextNotConfirmed, TextNotSupported, TextSendError
    from .core.protocol import Protocol
    from .core.transfer import TransferManager

    if ctx.opts["stdin"]:
        if ctx.args:
            raise CliUsageError("invalid_value", "Give the text as an argument or use --stdin, not both.")
        text = _strip_one_line_break(_decode_stdin(_read_text_stdin(ctx, Protocol.TEXT_MAX_CHARS * 4 + 4)))
    elif ctx.args:
        text = ctx.args[0]
    else:
        raise CliUsageError("missing_argument", "'send-text' needs the text, or --stdin to read it from stdin.")
    if not text.strip():
        raise CliUsageError("empty_text", "The text is empty.")
    if len(text) > Protocol.TEXT_MAX_CHARS:
        raise CliUsageError("text_too_long", f"The text is longer than {Protocol.TEXT_MAX_CHARS} characters.")
    _prepare_core()
    plan = _locate(ctx, ctx.opts["to"], bool(ctx.opts.get("pin")))
    ctx.progress(stage="sending", device=plan.device(), characters=len(text))

    # Gönderim ayrı iş parçacığında: soket beklerken (ör. alıcı onay verirken) de Ctrl+C hemen işlensin
    outcome: dict[str, Any] = {}
    stop = threading.Event()
    session: dict = {"should_stop": stop.is_set}
    finished = threading.Event()
    label = _display(plan.record) if plan.record else plan.ip

    def work() -> None:
        try:
            client = _new_client(TransferManager())
            outcome["message_id"] = client.send_text(plan.ip, plan.port, label, text,
                                                     expected_fingerprints=plan.allowed, session=session,
                                                     allow_pin=plan.allow_pin)
        except BaseException as exc:  # noqa: BLE001 - sonuç ana iş parçacığında raporlanır
            outcome["error"] = exc
        finally:
            finished.set()

    worker = threading.Thread(target=work, name="cli-send-text", daemon=True)
    worker.start()
    interrupted = False
    while True:
        try:
            if interrupted or finished.wait(0.25):
                break
        except KeyboardInterrupt:
            interrupted = True
    if interrupted:
        stop.set()  # alıcının yanıtını bekleyen gönderim hemen biter
        TCPClient.abort(session)
        worker.join(2.0)
    ctx.finishing()
    device = plan.device(session.get("fingerprint"))
    pinned_now = bool(session.get("pinned_now"))
    if interrupted:
        raise CliError("cancelled", "Sending was interrupted; the text may or may not have arrived.",
                       {"device": device, "identity_pinned_now": pinned_now})
    error = outcome.get("error")
    if error is None:
        return {"device": device, "characters": len(text), "message_id": outcome.get("message_id"),
                "identity_pinned_now": pinned_now}
    cause = error.__cause__ if isinstance(error, TextSendError) else error
    code = _failure_code(cause)
    if code in ("identity_mismatch", "identity_not_pinned", "encryption_required", "trust_store_unreadable"):
        code, message = _failure_message(code, cause, plan, None)
        raise CliError(code, message, {"device": device, "identity_pinned_now": pinned_now})
    if isinstance(cause, TextNotSupported):
        code = "text_not_supported"
    elif isinstance(cause, TextNotConfirmed):
        code = "not_confirmed"
    elif isinstance(cause, ReceiverReportedError):
        code = "receiver_error"
    elif code not in ("unreachable", "rejected"):
        code = "send_failed"
    message = _english(str(error)) if isinstance(error, TextSendError) else f"{type(error).__name__}: {error}"
    raise CliError(code, message, {"device": device, "identity_pinned_now": pinned_now})


# --------------------------------------------------------------------------------------------- komut tablosu
def build_commands() -> list[Command]:
    p = PROGRAM
    to_help = ("Target device: its name, its id from 'devices', or its IP address (IP:PORT skips the network "
               "search). Only trusted devices; the receiver's identity is verified by its pinned TLS certificate.")
    pin_help = ("Trust on first use: if no TLS certificate is pinned for the target yet, pin the one it presents now "
                "and send (the result says identity_pinned_now: true). Without --pin such a device is refused with "
                "identity_not_pinned. Use it only when you are sure the right device is answering; sending to it "
                "once from the window pins the certificate safely. A pinned certificate is never replaced.")
    return [
        Command(
            name="devices",
            summary="List trusted devices and the devices found on the network now, with their online status.",
            handler=_devices,
            options=[
                Option("--wait", f"How long to search the network for answers, in seconds (0-30). 0 lists the trusted "
                       f"devices without searching (online is then null). Default: {DEFAULT_WAIT:g}.",
                       "SECONDS", default=DEFAULT_WAIT, convert=_seconds(0, 30)),
            ],
            examples=[f"{p} --cli devices", f"{p} --cli devices --wait 6", f"{p} --cli devices --wait 0"],
            result=(
                "devices[] {name, device_name, id, fingerprint, trusted, can_send, identity_pinned, auto_accept, "
                "online (null without a search), ip, port, hostname, trusted_at, last_seen}, searched_seconds. "
                "auto_accept: files from that device are received here without asking (its setting in this PC's "
                "window; it does not change what the device does with files from this PC). can_send is true "
                "only for trusted devices; use name or id with --to. A trusted device seen at two addresses is listed "
                "once per address. identity_pinned: a TLS certificate is pinned for it; send and send-text refuse a "
                "device without one (identity_not_pinned) unless --pin is given. One send to it from the window "
                "pins it."
            ),
        ),
        Command(
            name="send",
            summary="Send files and folders to a trusted device.",
            handler=_send,
            arguments="<file-or-folder>...",
            arguments_help="Files are sent as they are; a folder is sent with its own name as the top folder.",
            min_args=1,
            max_args=None,
            options=[
                Option("--to", to_help, "DEVICE"),
                Option("--timeout", "Give up after this many seconds and cancel what is unfinished (0 = no limit). "
                       "Default: no limit.", "SECONDS", convert=_seconds(0, 7 * 24 * 3600)),
                Option("--pin", pin_help),
            ],
            examples=[
                f"{p} --cli send \"D:\\Reports\\q3.pdf\" --to Laptop",
                f"{p} --cli send \"D:\\Photos\\Holiday\" notes.txt --to 3f9a1c0b7d2e --timeout 600",
                f"{p} --cli send video.mp4 --to 192.168.1.20:38520 --result result.json",
                f"{p} --cli send notes.txt --to Laptop --pin",
            ],
            result=(
                "Progress lines (event=progress) by stage: locating, start, waiting_for_receiver (the receiver is "
                "asking its user; up to 2 minutes), file_progress (bytes, size, percent, "
                "speed_bps, eta_seconds), file_done; each file line also carries overall_percent. Result: device "
                "{name, id, ip, port} (the verified receiver), files[] (path, relative_path, bytes, status "
                "ok|failed|cancelled, seconds; failed: error_code, error), totals {files, ok, failed, cancelled, "
                "bytes, seconds}, identity_pinned_now (true when the receiver's certificate was pinned by this send, "
                "only with --pin). If no certificate is pinned for the target and --pin is not given, nothing is sent: "
                "ok=false with error.code identity_not_pinned. If a file did not arrive: ok=false with error.code "
                "files_failed, or the reason when it is one of identity_mismatch, identity_not_pinned, not_trusted, "
                "encryption_required, declined_by_receiver, no_answer_from_receiver, cancelled_by_receiver, timeout, "
                "cancelled; the same fields come with it."
            ),
        ),
        Command(
            name="send-text",
            summary="Send a short text or link to a trusted device (it appears in TransferTCP there).",
            handler=_send_text,
            arguments="[text]",
            arguments_help="The text (up to 100000 characters). Use --stdin to read it from stdin instead.",
            min_args=0,
            max_args=1,
            options=[
                Option("--to", to_help, "DEVICE"),
                Option("--stdin", "Read the text from stdin (UTF-8; one trailing line break is removed)."),
                Option("--pin", pin_help),
            ],
            examples=[
                f"{p} --cli send-text \"https://example.com/report\" --to Laptop",
                f"type notes.txt | {p} --cli send-text --stdin --to Laptop",
            ],
            result=("device {name, id, ip, port}, characters, message_id (after the receiver confirmed it), "
                    "identity_pinned_now. Errors as for send (identity_mismatch, identity_not_pinned, not_trusted, "
                    "encryption_required, ...)."),
        ),
        Command(
            name="status",
            summary="Show this PC's TransferTCP status: name, identity, addresses, whether the app is running.",
            handler=_status,
            examples=[f"{p} --cli status"],
            result=(
                "app, version, device_name, hostname, fingerprint (as shown in the window), ip_addresses, app_running "
                "(the TransferTCP window app is running here, so this PC can receive), transfer_port, "
                "download_folder, encryption, accept_from_anyone, trusted_devices (count)."
            ),
        ),
    ]


def _log_internal_error(exc: BaseException) -> None:
    from .utils.logger import get_logger

    get_logger().logger.error("Komut satırı beklenmeyen hata", exc_info=exc)


def main(argv: list[str], writer=None) -> int:
    """``--cli`` sonrasındaki argümanlar -> çıkış kodu (0 başarı, 1 iş hatası, 2 kullanım hatası)."""
    global RUNNING
    RUNNING = True
    try:
        code = run(
            argv, app=APP_ID, version=__version__, program=PROGRAM, description=DESCRIPTION,
            commands=build_commands(), writer=writer, notes=NOTES, on_internal_error=_log_internal_error,
        )
    finally:
        RUNNING = False
    if writer is None and _unfinished_stdin_read():
        # Sonuç yazıldı ama bir stdin okuması hâlâ takılı: yorumlayıcının kapanışı onu uyandırıp süreci düşürebilir.
        os._exit(code)
    return code
