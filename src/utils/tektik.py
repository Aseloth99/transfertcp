"""Katılımsız kurulum ve kaldırma (Windows; yönetici izni istemez, ortak modül: dört uygulamada aynı dosya).

İndirilen dosyanın adında "Katılımsız" geçiyorsa (ör. MediaCompressor-Katılımsız.exe; tarayıcının eklediği " (1)",
ASCII "Katilimsiz", sunucunun/GitHub'ın Türkçe harfleri _ ya da . yaptığı "Kat_l_ms_z" ve ilk ad "TekTik" de olur)
program hiçbir şey sormadan geçerli kullanıcıya kurulur ve kurulu kopya açılır:
  - %LOCALAPPDATA%\\Programs\\<Ad>\\<Ad>.exe
  - Başlat menüsü ve masaüstü kısayolu (uygulamanın görev çubuğu kimliğiyle: sabitlenen simge pencereyle birleşir)
  - Ayarlar > Uygulamalar listesinde kayıt (HKCU; "Kaldır" düğmesi "<Ad>.exe --kaldir" çalıştırır)
Aynı exe başka bir adla taşınabilir (portable) sürüm olarak çalışır: iki dağıtım aynı dosyadır.
Kurulu kopya kendini güncelleyince listedeki sürüm bir sonraki açılışta düzeltilir. Kaldırırken ayarlar silinmez.

Sınama: TEKTIK_TEST_KOK=<klasör> verilirse kurulum yeri, kısayollar ve kayıt (kayit.json) o klasörün altına yazılır,
kurulu kopya açılmaz, sorular "evet" sayılır ve iletiler kayıt dosyasına düşer: sistemde hiçbir şey değişmez.
"""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional, Sequence

KALDIR = "--kaldir"
SESSIZ = "--sessiz"
PUBLISHER = "macik.com.tr"
ABOUT_URL = "https://macik.com.tr"
TEST_ENV = "TEKTIK_TEST_KOK"
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

TEXTS = {
    "tr": {
        "busy_install": "{app} şu an açık.\nKurulumu bitirmek için kapatın, sonra Yeniden dene'ye basın.",
        "busy_remove": "{app} şu an açık.\nKaldırmak için kapatın, sonra Yeniden dene'ye basın.",
        "retry": "Yeniden dene",
        "cancel": "Vazgeç",
        "confirm_remove": "{app} bu bilgisayardan kaldırılsın mı?\nAyarlarınız silinmez.",
        "remove": "Kaldır",
        "removed": "{app} kaldırıldı.",
        "failed": "{app} kurulamadı; kurulmadan açılıyor.\n\n{error}",
    },
    "en": {
        "busy_install": "{app} is running.\nClose it to finish the installation, then press Try again.",
        "busy_remove": "{app} is running.\nClose it to remove it, then press Try again.",
        "retry": "Try again",
        "cancel": "Cancel",
        "confirm_remove": "Remove {app} from this computer?\nYour settings are kept.",
        "remove": "Remove",
        "removed": "{app} was removed.",
        "failed": "{app} could not be installed; it opens without installing.\n\n{error}",
    },
}


def is_tektik_name(path) -> bool:
    """Dosya adında "katılımsız" (ya da ilk ad "tektik") geçiyor mu: büyük/küçük harf, boşluk, tire, Türkçe ı/İ fark
    etmez; Türkçe harfleri tek bir işarete çevrilmiş ad da ("Kat_l_ms_z", "Kat.l.ms.z") sayılır."""
    import re

    stem = unicodedata.normalize("NFKD", Path(str(path)).stem.casefold().replace("ı", "i"))
    letters = "".join(ch for ch in stem if "a" <= ch <= "z")
    marked = "".join(ch if "a" <= ch <= "z" else "?" for ch in stem)
    return ("katilimsiz" in letters or "tektik" in letters
            or re.search(r"kat.l.ms.z", marked) is not None)


def version_tuple(text) -> tuple[int, ...]:
    parts = []
    for piece in str(text or "").split("."):
        digits = "".join(ch for ch in piece if ch in "0123456789")
        parts.append(int(digits) if digits else 0)
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _same(a: Path, b: Path) -> bool:
    try:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))
    except (OSError, ValueError):
        return False


def _inside(path: str, folder: Path) -> bool:
    """`path` (tırnaklı, argümanlı bir komut satırı da olabilir) `folder`ın içini mi gösteriyor."""
    text = str(path).strip()
    if text.startswith('"'):
        text = text[1:].split('"', 1)[0]
    else:
        import re

        found = re.search(r"\.exe", text, re.IGNORECASE)  # offsets of the original text (no case folding)
        text = text[: found.end()] if found else text
    root = os.path.normcase(os.path.abspath(folder)).rstrip("\\/") + os.sep
    try:
        return os.path.normcase(os.path.abspath(text)).startswith(root)
    except (OSError, ValueError):
        return False


@dataclass
class Setup:
    app: str  # klasör, exe, kısayol ve kayıt adı ("MediaCompressor")
    version: str
    exe: Path  # çalışan program dosyası (Lumina'da başlatıcı)
    app_id: str  # görev çubuğu kimliği (SetCurrentProcessExplicitAppUserModelID ile aynı)
    install_dir: Path
    start_menu: Path
    desktop: Path
    extra_dirs: tuple[Path, ...] = ()  # kaldırırken silinen önbellekler (ayar değil)
    lang: str = "tr"

    @property
    def installed_exe(self) -> Path:
        return self.install_dir / f"{self.app}.exe"

    @property
    def shortcuts(self) -> tuple[Path, Path]:
        return self.start_menu / f"{self.app}.lnk", self.desktop / f"{self.app}.lnk"

    def text(self, key: str, **kw) -> str:
        return TEXTS.get(self.lang, TEXTS["en"])[key].format(app=self.app, **kw)


@dataclass
class Ui:
    ask: Callable[[str, str, str], bool]  # (ileti, evet düğmesi, hayır düğmesi) -> evet mi
    tell: Callable[[str], None]


# ------------------------------------------------------------------ sistem katmanı (gerçek / sınama)


class WinSystem:
    """Kayıt defteri, süreçler, açma ve gecikmeli silme: gerçek Windows."""

    def read_uninstall(self, name: str) -> Optional[dict]:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{UNINSTALL_KEY}\\{name}") as key:
                values, i = {}, 0
                while True:
                    try:
                        n, v, _t = winreg.EnumValue(key, i)
                    except OSError:
                        return values
                    values[n] = v
                    i += 1
        except OSError:
            return None

    def write_uninstall(self, name: str, values: dict) -> None:
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, f"{UNINSTALL_KEY}\\{name}", 0, winreg.KEY_SET_VALUE) as key:
            for n, v in values.items():
                if isinstance(v, int):
                    winreg.SetValueEx(key, n, 0, winreg.REG_DWORD, v)
                else:
                    winreg.SetValueEx(key, n, 0, winreg.REG_SZ, str(v))

    def delete_uninstall(self, name: str) -> None:
        import winreg

        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, f"{UNINSTALL_KEY}\\{name}")
        except OSError:
            pass

    def run_values(self) -> dict:
        import winreg

        out = {}
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
                i = 0
                while True:
                    try:
                        n, v, _t = winreg.EnumValue(key, i)
                    except OSError:
                        return out
                    out[n] = v
                    i += 1
        except OSError:
            return out

    def delete_run(self, name: str) -> None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, name)
        except OSError:
            pass

    def running(self, folders: Sequence[Path]) -> list[int]:
        return processes_in(folders)

    def launch(self, exe: Path, args: Sequence[str]) -> None:
        env = os.environ.copy()
        for key in list(env):  # yeni exe kendi geçici klasörünü açsın; başlatıcı yolu da kendi yazsın
            if key.startswith(("_MEI", "_PYI")) or key in ("PYTHONHOME", "PYTHONPATH", "LUMINA_LAUNCHER"):
                del env[key]
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        try:  # kullanıcı çift tıkladı: açılan pencere öne gelebilsin
            ctypes.windll.user32.AllowSetForegroundWindow(-1)  # ASFW_ANY
        except (AttributeError, OSError):
            pass
        subprocess.Popen([str(exe), *args], cwd=str(exe.parent), env=env, creationflags=flags, close_fds=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def delete_later(self, folders: Sequence[Path]) -> None:
        delete_after_exit(folders)


class TestSystem(WinSystem):
    """TEKTIK_TEST_KOK: kayıt defteri yerine kayit.json; program açılmaz (açılacak komut kaydedilir)."""

    def __init__(self, root: Path) -> None:
        self.file = root / "kayit.json"

    def _load(self) -> dict:
        try:
            return json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"uninstall": {}, "run": {}, "log": []}

    def _save(self, data: dict) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    def log(self, *entry) -> None:
        data = self._load()
        data.setdefault("log", []).append(list(entry))
        self._save(data)

    def read_uninstall(self, name):
        return self._load()["uninstall"].get(name)

    def write_uninstall(self, name, values):
        data = self._load()
        data["uninstall"].setdefault(name, {}).update(values)
        self._save(data)

    def delete_uninstall(self, name):
        data = self._load()
        data["uninstall"].pop(name, None)
        self._save(data)

    def run_values(self):
        return dict(self._load().get("run", {}))

    def delete_run(self, name):
        data = self._load()
        data.get("run", {}).pop(name, None)
        self._save(data)

    def launch(self, exe, args):
        self.log("launch", str(exe), list(args))


# ------------------------------------------------------------------ Windows yardımcıları (ctypes)


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort), ("Data3", ctypes.c_ushort),
                ("Data4", ctypes.c_ubyte * 8)]

    @classmethod
    def of(cls, text: str) -> "_GUID":
        import uuid

        u = uuid.UUID(text)
        return cls(u.time_low, u.time_mid, u.time_hi_version, (ctypes.c_ubyte * 8)(*u.bytes[8:]))


class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", _GUID), ("pid", ctypes.c_ulong)]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort),
                ("pwszVal", ctypes.c_wchar_p), ("pad", ctypes.c_void_p)]


_CLSID_SHELL_LINK = "00021401-0000-0000-C000-000000000046"
_IID_SHELL_LINK_W = "000214F9-0000-0000-C000-000000000046"
_IID_PERSIST_FILE = "0000010b-0000-0000-C000-000000000046"
_IID_PROPERTY_STORE = "886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"
_PKEY_APP_ID = ("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3", 5)
_FOLDER_DESKTOP = "B4BFCC3A-DB2C-424C-B029-7FE99A87C641"
_FOLDER_PROGRAMS = "A77F5D77-2E2B-44C3-A6A2-ABA601054A51"


def _vcall(obj, index: int, restype, argtypes, *args):
    vtbl = ctypes.cast(ctypes.cast(obj, ctypes.POINTER(ctypes.c_void_p))[0], ctypes.POINTER(ctypes.c_void_p))
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vtbl[index])(obj, *args)


def _release(obj) -> None:
    if obj:
        _vcall(obj, 2, ctypes.c_ulong, ())


class _Com:
    """CoInitializeEx / CoUninitialize çifti (Qt'nin açtığı daire de olur)."""

    def __enter__(self):
        self.hr = ctypes.windll.ole32.CoInitializeEx(None, 0x2)
        return self

    def __exit__(self, *exc):
        if self.hr in (0, 1):  # S_OK / S_FALSE: sayaç bizde de arttı
            ctypes.windll.ole32.CoUninitialize()


def known_folder(guid: str) -> Path:
    shell32 = ctypes.windll.shell32
    shell32.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(_GUID), ctypes.c_ulong, ctypes.c_void_p,
                                             ctypes.POINTER(ctypes.c_wchar_p)]
    shell32.SHGetKnownFolderPath.restype = ctypes.HRESULT
    out = ctypes.c_wchar_p()
    shell32.SHGetKnownFolderPath(ctypes.byref(_GUID.of(guid)), 0x4000, None, ctypes.byref(out))  # KF_FLAG_DONT_VERIFY
    try:
        return Path(out.value)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(out)


def make_shortcut(lnk: Path, target: Path, app_id: str, description: str = "") -> None:
    """`lnk` kısayolu: hedef, çalışma klasörü, simge ve görev çubuğu kimliği (AppUserModelID)."""
    W, I, V = ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p
    with _Com():
        link, store, persist = V(), V(), V()
        try:
            ctypes.oledll.ole32.CoCreateInstance(ctypes.byref(_GUID.of(_CLSID_SHELL_LINK)), None, 1,
                                                 ctypes.byref(_GUID.of(_IID_SHELL_LINK_W)), ctypes.byref(link))
            _vcall(link, 20, ctypes.HRESULT, (W,), str(target))  # SetPath
            _vcall(link, 9, ctypes.HRESULT, (W,), str(target.parent))  # SetWorkingDirectory
            if description:
                _vcall(link, 7, ctypes.HRESULT, (W,), description)  # SetDescription
            _vcall(link, 17, ctypes.HRESULT, (W, I), str(target), 0)  # SetIconLocation
            if app_id:
                _vcall(link, 0, ctypes.HRESULT, (V, V), ctypes.byref(_GUID.of(_IID_PROPERTY_STORE)), ctypes.byref(store))
                key = _PROPERTYKEY(_GUID.of(_PKEY_APP_ID[0]), _PKEY_APP_ID[1])
                _vcall(store, 6, ctypes.HRESULT, (V, V), ctypes.byref(key),
                       ctypes.byref(_PROPVARIANT(31, 0, 0, 0, app_id)))  # SetValue(VT_LPWSTR)
                _vcall(store, 7, ctypes.HRESULT, ())  # Commit
            _vcall(link, 0, ctypes.HRESULT, (V, V), ctypes.byref(_GUID.of(_IID_PERSIST_FILE)), ctypes.byref(persist))
            lnk.parent.mkdir(parents=True, exist_ok=True)
            _vcall(persist, 6, ctypes.HRESULT, (W, I), str(lnk), 1)  # Save
        finally:
            for obj in (persist, store, link):
                _release(obj)


def shortcut_target(lnk: Path) -> str:
    """Kısayolun hedef yolu (okunamazsa "")."""
    W, I, V = ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p
    with _Com():
        link, persist = V(), V()
        try:
            ctypes.oledll.ole32.CoCreateInstance(ctypes.byref(_GUID.of(_CLSID_SHELL_LINK)), None, 1,
                                                 ctypes.byref(_GUID.of(_IID_SHELL_LINK_W)), ctypes.byref(link))
            _vcall(link, 0, ctypes.HRESULT, (V, V), ctypes.byref(_GUID.of(_IID_PERSIST_FILE)), ctypes.byref(persist))
            _vcall(persist, 5, ctypes.HRESULT, (W, ctypes.c_ulong), str(lnk), 0)  # Load
            buf = ctypes.create_unicode_buffer(1024)
            _vcall(link, 3, ctypes.HRESULT, (W, I, V, ctypes.c_ulong), buf, 1024, None, 0x4)  # GetPath(SLGP_RAWPATH)
            return buf.value
        except OSError:
            return ""
        finally:
            for obj in (persist, link):
                _release(obj)


def processes_in(folders: Sequence[Path]) -> list[int]:
    """Program dosyası bu klasörlerden birinde olan süreçler (bu süreç ve onu başlatan hariç)."""
    from ctypes import wintypes

    roots = [os.path.normcase(os.path.abspath(f)).rstrip("\\/") + os.sep for f in folders]
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    pids = (wintypes.DWORD * 4096)()
    used = wintypes.DWORD()
    if not k32.K32EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(used)):
        return []
    mine = {os.getpid(), os.getppid()}
    found = []
    for pid in pids[: used.value // ctypes.sizeof(wintypes.DWORD)]:
        if not pid or pid in mine:
            continue
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(1024)
            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                image = os.path.normcase(buf.value)
                if any(image.startswith(r) for r in roots):
                    found.append(int(pid))
        finally:
            k32.CloseHandle(handle)
    return found


def delete_after_exit(folders: Sequence[Path]) -> None:
    """Klasörleri bu süreç kapandıktan sonra siler (görünmez cmd; 40 sn'ye dek her saniye dener)."""
    names = [str(f).replace('"', "") for f in folders]
    names = [n for n in names if "%" not in n]  # cmd would expand %...% inside the path: such a folder is left
    if not names:
        return
    steps = " & ".join(f'(if exist "{n}" rd /s /q "{n}" 2>nul)' for n in names)
    gone = " ".join(f'if not exist "{n}"' for n in names)
    cmd = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe")
    line = f'"{cmd}" /d /s /c "for /l %i in (1,1,40) do @(ping -n 2 127.0.0.1 >nul & {steps} & {gone} exit)"'
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    _HELPERS.append(subprocess.Popen(line, cwd=os.environ.get("SystemRoot", r"C:\Windows"), creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))


_HELPERS: list = []  # silme yardımcıları bu süreçten uzun yaşar; nesneleri erken toplanıp uyarı basmasın


# ------------------------------------------------------------------ akış


def install(s: Setup, system: WinSystem, ui: Ui, args: Sequence[str] = ()) -> bool:
    """Katılımsız: kur (ya da onar / güncelle) ve kurulu kopyayı aç. False = kurulamadı, program kurulmadan açılsın."""
    target = s.installed_exe
    entry = system.read_uninstall(s.app) or {}
    newer_there = target.is_file() and version_tuple(entry.get("DisplayVersion")) > version_tuple(s.version)
    try:
        if not newer_there and not same_file(s.exe, target):
            while system.running([s.install_dir]):
                if not ui.ask(s.text("busy_install"), s.text("retry"), s.text("cancel")):
                    return True  # vazgeçti: hiçbir şey açılmaz
            s.install_dir.mkdir(parents=True, exist_ok=True)
            part = target.with_name(target.name + ".yeni")
            shutil.copyfile(s.exe, part)
            os.replace(part, target)
            write_entry(s, system, fresh=True)
    except OSError as e:
        ui.tell(s.text("failed", error=str(e)))
        return False
    for lnk in s.shortcuts:  # kısayol yapılamasa da program kurulu ve listede: kurulum bozulmaz
        if not lnk.parent.is_dir():  # e.g. a desktop redirected to OneDrive that is gone
            continue
        try:
            make_shortcut(lnk, target, s.app_id, s.app)
        except OSError:
            pass
    system.launch(target, list(args))
    return True


def write_entry(s: Setup, system: WinSystem, fresh: bool = False) -> None:
    target = s.installed_exe
    try:
        size_kb = max(1, target.stat().st_size // 1024)
    except OSError:
        size_kb = 1
    values = {"DisplayVersion": s.version, "EstimatedSize": size_kb}
    if fresh:
        values.update({
            "DisplayName": s.app,
            "Publisher": PUBLISHER,
            "URLInfoAbout": ABOUT_URL,
            "DisplayIcon": f"{target},0",
            "InstallLocation": str(s.install_dir),
            "UninstallString": f'"{target}" {KALDIR}',
            "QuietUninstallString": f'"{target}" {KALDIR} {SESSIZ}',
            "InstallDate": time.strftime("%Y%m%d"),
            "NoModify": 1,
            "NoRepair": 1,
        })
    system.write_uninstall(s.app, values)


def refresh(s: Setup, system: WinSystem) -> None:
    """Kurulu kopya kendini güncellediyse listedeki sürümü düzelt (kayıt yoksa dokunma)."""
    if not _same(s.exe, s.installed_exe):
        return
    entry = system.read_uninstall(s.app)
    if entry is not None and entry.get("DisplayVersion") != s.version:
        write_entry(s, system)


def uninstall(s: Setup, system: WinSystem, ui: Ui, quiet: bool = False,
              cleanup: Optional[Callable[[], None]] = None) -> int:
    """Kurulu kopyayı kaldırır (ayarlar kalır). Dönüş: çıkış kodu (0 = kaldırıldı ya da vazgeçildi)."""
    if not quiet and not ui.ask(s.text("confirm_remove"), s.text("remove"), s.text("cancel")):
        return 0
    while system.running([s.install_dir, *s.extra_dirs]):
        if quiet:
            return 1
        if not ui.ask(s.text("busy_remove"), s.text("retry"), s.text("cancel")):
            return 0
    for name, data in system.run_values().items():
        if _inside(str(data), s.install_dir):
            system.delete_run(name)
    for lnk in s.shortcuts:
        if lnk.is_file() and _inside(shortcut_target(lnk), s.install_dir):
            try:
                lnk.unlink()
            except OSError:
                pass
    system.delete_uninstall(s.app)
    if cleanup is not None:  # the app's own registrations (e.g. Lumina's "Open with")
        try:
            cleanup()
        except Exception:  # noqa: BLE001 - kaldırma yine de tamamlanır
            pass
    if not quiet:  # before the delayed delete: the open box keeps this exe locked
        ui.tell(s.text("removed"))
    system.delete_later([s.install_dir, *s.extra_dirs])
    return 0


# ------------------------------------------------------------------ giriş noktası


def _ui_lang() -> str:
    try:
        return "tr" if (ctypes.windll.kernel32.GetUserDefaultUILanguage() & 0x3FF) == 0x1F else "en"
    except (AttributeError, OSError):
        return "en"


def qt_ui(message_box_cls, title: str, icon_path: str = "") -> Ui:
    """Uygulamanın kendi ileti kutusuyla sorular (QApplication yoksa uygulamanınki gibi kurulur)."""

    held: list = []  # the QApplication made here must live as long as this Ui (PyQt deletes an unreferenced one)

    def app():
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QIcon
        from PyQt6.QtWidgets import QApplication

        inst = QApplication.instance()
        if inst is None:
            QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
            inst = QApplication(sys.argv[:1])
            if icon_path and os.path.exists(icon_path):
                inst.setWindowIcon(QIcon(icon_path))
            held.append(inst)
        return inst

    def ask(text: str, yes: str, no: str) -> bool:
        app()
        box = message_box_cls(None)
        box.setWindowTitle(title)
        box.setText(text)
        yes_btn = box.addButton(yes, message_box_cls.ButtonRole.AcceptRole)
        no_btn = box.addButton(no, message_box_cls.ButtonRole.RejectRole)
        box.setDefaultButton(yes_btn)
        box.setEscapeButton(no_btn)
        box.exec()
        return box.clickedButton() is yes_btn

    def tell(text: str) -> None:
        app()
        message_box_cls.information(None, title, text)

    return Ui(ask, tell)


def setup_for(app: str, version: str, app_id: str, exe: Path, extra_dirs: Iterable[Path] = (),
              shortcuts: bool = True) -> tuple[Setup, WinSystem]:
    """`shortcuts=False`: Başlat menüsü / masaüstü yolları sorulmaz (her açılıştaki sürüm denetimi için gerekmez)."""
    test_root = os.environ.get(TEST_ENV, "").strip()
    if test_root:
        root = Path(test_root)
        install_dir = root / "Programs" / app
        start_menu, desktop = root / "Baslat", root / "Masaustu"
        for d in (start_menu, desktop):
            d.mkdir(parents=True, exist_ok=True)
        extra = tuple(root / "ek" / Path(d).name for d in extra_dirs)
        system: WinSystem = TestSystem(root)
    else:
        local = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        install_dir = local / "Programs" / app
        if shortcuts:
            start_menu, desktop = known_folder(_FOLDER_PROGRAMS), known_folder(_FOLDER_DESKTOP)
        else:
            start_menu = desktop = Path()
        extra = tuple(Path(d) for d in extra_dirs)
        system = WinSystem()
    return Setup(app, version, Path(exe), app_id, install_dir, start_menu, desktop, extra, _ui_lang()), system


def same_file(a: Path, b: Path) -> bool:
    """Same size and bytes (the installed copy is already this very exe)."""
    import filecmp

    try:
        return b.is_file() and a.stat().st_size == b.stat().st_size and filecmp.cmp(a, b, shallow=False)
    except OSError:
        return False


def handle(argv: Sequence[str], app: str, version: str, app_id: str, ui_factory: Callable[[], Ui], *,
           exe: Optional[Path] = None, extra_dirs: Iterable[Path] = (),
           cleanup: Optional[Callable[[], None]] = None) -> Optional[int]:
    """Uygulamanın en başında çağrılır. None = normal açılışa devam; sayı = bu süreç işini bitirdi, o kodla çıksın."""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    removing = KALDIR in argv[1:]
    exe_path = Path(exe or sys.executable)
    try:
        acting = removing or is_tektik_name(exe_path)
        s, system = setup_for(app, version, app_id, exe_path, extra_dirs, shortcuts=acting)
        args = list(argv[1:])
        if isinstance(system, TestSystem):
            test = system
            ui = Ui(lambda text, yes, no: (test.log("ask", text), True)[1], lambda text: test.log("tell", text))
            if cleanup is not None:  # the app's real registrations are not touched under a test root: only logged
                cleanup = lambda: test.log("cleanup", app)  # noqa: E731
        else:
            ui = None
        if removing:
            return uninstall(s, system, ui or ui_factory(), quiet=SESSIZ in args, cleanup=cleanup)
        if is_tektik_name(s.exe) and not _same(s.exe, s.installed_exe):
            return 0 if install(s, system, ui or ui_factory(), args) else None
        refresh(s, system)
    except Exception:  # noqa: BLE001 - kurulum yardımcısı programın açılmasını asla engellemez
        return 1 if removing else None
    return None
