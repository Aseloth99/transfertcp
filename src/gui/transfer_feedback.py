"""Aktarım bitince geri bildirim: kısa sistem sesi (`play_sounds`) ve gelen dosyayı açma (`auto_open_file`).

Ses: yalnızca bekleyen aktarım kalmayınca BİR kez çalar (dosya/parça başına değil); bir hata olduysa hata sesi.
Bildirim (tepsi balonu) gösterildiyse çalmaz: Windows 10/11 balonu toast olarak gösterir ve kendi bildirim sesini
zaten çalar; ikisi üst üste çalmasın. Böylece ses en çok pencere öndeyken (balon gösterilmez) ya da bildirimler
kapalıyken duyulur. Windows'ta `winsound.MessageBeep` (sistem sesleri, eşzamansız: arayüzü bekletmez).

Açma: aynı cihazdan gelenler kısa bir süre (GRACE_MS) toplanır; sıra boşalınca tek dosya kendi programıyla açılır,
birden çok dosya ya da klasör için klasör BİR kez açılır. Çalıştırılabilir/betik dosyaları ASLA açılmaz, klasöründe
seçili gösterilir. Gerçek ses/açma çağrıları modül düzeyindeki `_play_system_sound`, `_start_file`, `_reveal` içinde:
testler bunları değiştirir.
"""

from __future__ import annotations

import os
import sys
from typing import Dict, Iterable, List, Optional, Tuple

from PyQt6.QtCore import QObject, QTimer

from ..models.transfer import TransferDirection, TransferStatus
from ..utils.logger import get_logger
from ..utils.paths import get_download_folder

# Otomatik açılmayan uzantılar (programlar, betikler, kısayollar, yükleyiciler, makrolu belgeler, disk kalıpları).
# Windows'un kendi listeleri (PATHEXT, AssocIsDangerous) de ayrıca sorulur.
BLOCKED_EXTENSIONS = frozenset({
    ".exe", ".com", ".scr", ".pif", ".cpl", ".dll", ".sys", ".ocx", ".drv",
    ".bat", ".cmd", ".ps1", ".ps1xml", ".ps2", ".ps2xml", ".psc1", ".psc2", ".psd1", ".psm1", ".pssc", ".cdxml",
    ".vb", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh", ".ws", ".wsc", ".sct", ".hta", ".mht", ".mhtml",
    ".msi", ".msp", ".mst", ".msc", ".msh", ".msh1", ".msh2", ".mshxml", ".msh1xml", ".msh2xml",
    ".lnk", ".url", ".scf", ".inf", ".reg", ".application", ".appref-ms", ".gadget", ".chm", ".hlp",
    ".appx", ".appxbundle", ".msix", ".msixbundle", ".xbap", ".vsix", ".vsto", ".diagcab", ".settingcontent-ms",
    ".library-ms", ".search-ms", ".searchconnector-ms", ".theme", ".themepack", ".desktopthemepack",
    ".jar", ".jnlp", ".py", ".pyw", ".pyc", ".pyo", ".pyz", ".pyzw",
    ".sh", ".bash", ".zsh", ".csh", ".ksh", ".command", ".app", ".pkg", ".deb", ".rpm", ".run", ".appimage",
    ".docm", ".dotm", ".xlsm", ".xltm", ".xlam", ".xll", ".pptm", ".potm", ".ppam", ".ppsm", ".sldm",
    ".iso", ".img", ".vhd", ".vhdx",
})

GRACE_MS = 1500  # son dosyadan sonra bu kadar yeni dosya gelmezse toplu iş bitti sayılır


def _extension(path: str) -> str:
    # Windows ad sonundaki nokta/boşlukları yok sayar ("a.exe." == "a.exe")
    name = os.path.basename(str(path)).rstrip(" .")
    return os.path.splitext(name)[1].lower()


def _pathext() -> set:
    raw = os.environ.get("PATHEXT", "") if sys.platform == "win32" else ""
    return {part.strip().lower() for part in raw.split(";") if part.strip().startswith(".")}


def _windows_says_dangerous(ext: str) -> bool:
    """Windows'un 'tehlikeli dosya türü' listesi (shlwapi.AssocIsDangerous); Windows dışında/hata olursa False."""
    if sys.platform != "win32" or not ext:
        return False
    try:
        import ctypes
        func = ctypes.windll.shlwapi.AssocIsDangerous
        func.argtypes = [ctypes.c_wchar_p]
        func.restype = ctypes.c_int
        return bool(func(ext))
    except Exception:
        return False


def is_unsafe_to_open(path: str) -> bool:
    """Otomatik açılması güvenli olmayan dosya mı (çalıştırılabilir, betik, kısayol...)? Uzantısız dosya da açılmaz
    (Windows'ta 'Birlikte aç' sorusu çıkar, hiçbir yararı yok)."""
    ext = _extension(path)
    if not ext:
        return True
    return ext in BLOCKED_EXTENSIONS or ext in _pathext() or _windows_says_dangerous(ext)


# --------------------------------------------------------------------------------------------- gerçek yan etkiler

def _play_system_sound(success: bool) -> None:
    if sys.platform == "win32":
        import winsound
        # Asterisk (bilgi) = bitti, Hand (Kritik Durma) = hata: Windows ses düzeninde ayrı sesler
        winsound.MessageBeep(winsound.MB_ICONASTERISK if success else winsound.MB_ICONHAND)
    else:
        from PyQt6.QtWidgets import QApplication
        QApplication.beep()


def _start_file(path: str) -> None:
    """Dosyayı/klasörü varsayılan programıyla açar."""
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606 — yalnızca is_unsafe_to_open'dan geçen dosya ya da klasör
    else:
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))


def _reveal(path: str) -> None:
    """Dosyayı klasöründe seçili gösterir (açmaz)."""
    from .history_dialog import reveal_path
    reveal_path(path)


def play_sound(success: bool) -> None:
    try:
        _play_system_sound(success)
    except Exception as error:
        get_logger().debug(f"Aktarım sesi çalınamadı: {error}")


# --------------------------------------------------------------------------------------------- açma planı

def _received_root(filepath: str, relative_path: Optional[str], download_dir: Optional[str]) -> str:
    """Klasör aktarımındaki dosyanın kök klasörü (indirme klasörünün ilk alt klasörü); bulunamazsa dosyanın klasörü."""
    parent = os.path.dirname(filepath)
    if not relative_path or not download_dir:
        return parent
    try:
        rel = os.path.relpath(os.path.abspath(filepath), os.path.abspath(download_dir))
    except ValueError:  # farklı sürücüler
        return parent
    parts = [part for part in rel.replace("\\", "/").split("/") if part]
    if len(parts) < 2 or parts[0] == "..":
        return parent
    return os.path.join(os.path.abspath(download_dir), parts[0])


def plan_auto_open(items: Iterable[Tuple[str, Optional[str]]], download_dir: Optional[str] = None
                   ) -> Optional[Tuple[str, str]]:
    """Biten gelen dosyalar için ne yapılacağı: ("open", dosya) | ("reveal", dosya) | ("folder", klasör) | None.

    `items`: (son dosya yolu, göndericinin göreli yolu ya da None). Diskte olmayanlar atlanır.
    Tek dosya (klasör aktarımı değil) → kendi programıyla açılır; çalıştırılabilirse yalnızca klasöründe gösterilir.
    Birden çok dosya ya da klasör aktarımı → ortak klasör bir kez açılır (dosyaların hiçbiri açılmaz)."""
    present = [(path, rel) for path, rel in items if path and os.path.isfile(path)]
    if not present:
        return None
    if len(present) == 1 and not present[0][1]:
        path = present[0][0]
        return ("reveal", path) if is_unsafe_to_open(path) else ("open", path)
    targets = []
    for path, rel in present:
        target = _received_root(path, rel, download_dir)
        if target not in targets:
            targets.append(target)
    if len(targets) == 1:
        return "folder", targets[0]
    try:
        common = os.path.commonpath([os.path.abspath(target) for target in targets])
    except ValueError:  # farklı sürücüler
        common = ""
    return "folder", (common if common and os.path.isdir(common) else targets[0])


# --------------------------------------------------------------------------------------------- denetleyici

class TransferFeedback(QObject):
    """Uygulamanın aktarım-bitti olaylarını alır; ayarlara göre ses çalar ve gelen dosyaları açar (GUI iş parçacığı)."""

    def __init__(self, config, transfer_manager, parent: Optional[QObject] = None,
                 grace_ms: int = GRACE_MS):
        super().__init__(parent)
        self._config = config
        self._manager = transfer_manager
        self._grace_ms = grace_ms
        self._logger = get_logger()
        self._sound_pending: Optional[bool] = None   # None | True (bitti) | False (en az biri başarısız)
        self._open_pending: Dict[str, List[Tuple[str, Optional[str]]]] = {}
        self._timers: Dict[str, QTimer] = {}

    # -- ses
    def transfer_finished(self, transfer, toast_shown: bool, all_done: bool) -> None:
        """Her aktarımın SON durumu için bir kez çağrılır. `toast_shown`: bu olay için bildirim gösterildi mi;
        `all_done`: süren aktarım kaldı mı."""
        status = getattr(transfer, "status", None)
        if status == TransferStatus.COMPLETED:
            if self._sound_pending is None:
                self._sound_pending = True
        elif status == TransferStatus.FAILED:
            self._sound_pending = False  # iptal (kullanıcının kendi işi) ses çaldırmaz
        if transfer is not None and getattr(transfer, "direction", None) == TransferDirection.RECEIVE:
            self._note_received(transfer)
        if not all_done:
            return
        pending, self._sound_pending = self._sound_pending, None
        # Windows balonu (toast) kendi bildirim sesini çalar: o durumda ikinci bir ses çalınmaz
        if pending is None or toast_shown or not self._enabled("general", "play_sounds", True):
            return
        play_sound(pending)

    # -- açma
    def _note_received(self, transfer) -> None:
        ip = str(getattr(transfer, "device_ip", "") or "")
        if getattr(transfer, "status", None) == TransferStatus.COMPLETED and \
                self._enabled("transfer", "auto_open_file", False):
            self._open_pending.setdefault(ip, []).append(
                (getattr(transfer, "filepath", "") or "", getattr(transfer, "relative_path", None)))
        if ip in self._open_pending:
            self._arm(ip)  # aynı cihazdan bir aktarım daha bitti (başarısız da olsa): toplu işin sonunu bekle

    def _arm(self, ip: str) -> None:
        timer = self._timers.get(ip)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda ip=ip: self.flush(ip))
            self._timers[ip] = timer
        timer.start(self._grace_ms)

    def _receiving_from(self, ip: str) -> bool:
        """Bu cihazdan hâlâ alınan (duraklatılmamış) dosya var mı?"""
        try:
            active = self._manager.get_active_transfers()
        except Exception:
            return False
        return any(
            getattr(item, "direction", None) == TransferDirection.RECEIVE
            and str(getattr(item, "device_ip", "") or "") == ip
            and getattr(item, "status", None) != TransferStatus.PAUSED
            for item in active
        )

    def flush(self, ip: str) -> None:
        """Toplu iş bittiyse (bu cihazdan süren alım yoksa) bekleyenleri açar; sürüyorsa sonraki bitiş yeniden kurar."""
        if self._receiving_from(ip):
            return
        items = self._open_pending.pop(ip, [])
        timer = self._timers.pop(ip, None)
        if timer is not None:
            timer.deleteLater()
        if not items or not self._enabled("transfer", "auto_open_file", False):
            return  # beklerken ayar kapatıldı
        try:
            download_dir = get_download_folder(self._config.get("transfer", "download_folder", ""))
        except Exception:
            download_dir = None
        plan = plan_auto_open(items, download_dir)
        if plan is None:
            return
        action, path = plan
        try:
            if action == "reveal":
                self._logger.info(f"Gelen dosya çalıştırılabilir, açılmadı; klasöründe gösteriliyor: {path}")
                _reveal(path)
            else:
                _start_file(path)
        except Exception as error:
            self._logger.warning(f"Gelen dosya açılamadı ({path}): {error}")

    def _enabled(self, section: str, key: str, default: bool) -> bool:
        try:
            return bool(self._config.get(section, key, default))
        except Exception:
            return default
