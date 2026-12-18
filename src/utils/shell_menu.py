"""Dosya Gezgini tümleşimi (Windows): sağ tıkta "TransferTCP ile Gönder" ve "Gönder" menüsünde "TransferTCP".

* Sağ tık öğesi: ``HKCU\\Software\\Classes\\*\\shell\\TransferTCP.Send`` (dosyalar) ve
  ``...\\Directory\\shell\\TransferTCP.Send`` (klasörler). Yalnızca geçerli kullanıcı; yönetici izni gerekmez.
  ``MultiSelectModel=Single``: öğe tek dosya/klasör seçiliyken görünür (Gezgin her seçili öğe için programı ayrı
  başlatırdı; tek dosyalık exe her seferinde açılırdı).
* "Gönder" menüsü: kullanıcının SendTo klasöründe ``TransferTCP.lnk`` kısayolu. Gezgin seçili BÜTÜN öğeleri tek
  komutta verir (birden çok dosya/klasör için).

İkisi de ``TransferTCP.exe --send <yol>...`` çalıştırır; uygulama açıksa yollar çalışan kopyaya iletilir (bkz.
main.py) ve cihaz seçme penceresi açılır. Ayar kapatılınca anahtarlar ve kısayol silinir. Program taşınırsa (taşınabilir
exe) ya da arayüz dili değişirse açılışta/ayar kaydında komut ve yazı yenilenir (`refresh`).

Testlerde kayıt defteri (``winreg`` benzeri modül), SendTo klasörü ve kısayol yazıcısı enjekte edilir; gerçek kayıt
defterine ve Gezgin'e dokunulmaz.
"""

from __future__ import annotations

import os
import sys
from os.path import abspath, isfile, join
from typing import Callable, List, Optional, Tuple

from .logger import get_logger

SEND_FLAG = "--send"
VERB = "TransferTCP.Send"
CLASSES = r"Software\Classes"
TARGETS = ("*", "Directory")          # dosyalar ve klasörler
SHORTCUT_NAME = "TransferTCP.lnk"
_FOLDER_SENDTO = "8983036C-27C0-404B-8F08-102D10DCFD74"
SENDTO_OVERRIDE: Optional[str] = None  # testler: gerçek "Gönder" klasörü yerine geçici klasör


def supported(platform: Optional[str] = None) -> bool:
    return (platform or sys.platform) == "win32"


def send_paths(argv: List[str], base: Optional[str] = None) -> Optional[List[str]]:
    """``--send`` ile verilen yollar (bayrak yoksa None). Bayraktan sonraki ``--`` ile başlamayan her şey bir yoldur.

    `base` verilirse göreli yollar ona göre mutlak yola çevrilir (başlatıldığı klasör: çalışan kopyanın klasörü
    farklıdır, göreli yol orada başka bir dosyayı gösterirdi)."""
    if SEND_FLAG not in argv:
        return None
    index = argv.index(SEND_FLAG)
    paths = [arg for arg in argv[index + 1:] if arg and not arg.startswith("--")]
    if base:
        paths = [os.path.abspath(os.path.join(base, path)) for path in paths]
    return paths


def _pythonw() -> str:
    exe = sys.executable
    if exe.lower().endswith("python.exe"):
        candidate = exe[:-10] + "pythonw.exe"
        if isfile(candidate):
            return candidate
    return exe


def launch_target(frozen: Optional[bool] = None, executable: Optional[str] = None,
                  entry: Optional[str] = None) -> Tuple[str, List[str]]:
    """(çalıştırılacak program, önündeki argümanlar): paketli exe'de kendisi; kaynaktan çalışmada pythonw + main.py."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if is_frozen:
        return abspath(executable or sys.executable), []
    if entry is None:
        from .paths import get_application_path
        entry = abspath(join(get_application_path(), "main.py"))
    return (executable or _pythonw()), [entry]


def _quote(arg: str) -> str:
    return f'"{arg}"'


def verb_command(target: str, base_args: List[str]) -> str:
    """Sağ tık komutu: ``"TransferTCP.exe" --send "%1"``."""
    return " ".join([_quote(target)] + [_quote(a) for a in base_args] + [SEND_FLAG, '"%1"'])


class ShellMenu:
    """Sağ tık öğesi + "Gönder" kısayolu. Bütün yöntemler hatada False döner (asla yükseltmez)."""

    def __init__(self, winreg_module=None, sendto_dir: Optional[str] = None,
                 shortcut_writer: Optional[Callable[[str, str, str, str], None]] = None,
                 target: Optional[Tuple[str, List[str]]] = None, root: str = CLASSES):
        self._winreg = winreg_module
        self._sendto_dir = sendto_dir
        self._shortcut_writer = shortcut_writer
        self._target = target
        self._root = root
        self.logger = get_logger()

    # -- bağımlılıklar --------------------------------------------------------------------------------------------
    def _reg(self):
        if self._winreg is None:
            import winreg  # yalnızca Windows'ta ve yalnızca kullanılırken
            self._winreg = winreg
        return self._winreg

    def sendto_dir(self) -> str:
        if self._sendto_dir is None:
            if SENDTO_OVERRIDE:
                self._sendto_dir = SENDTO_OVERRIDE
            else:
                from .tektik import known_folder
                self._sendto_dir = str(known_folder(_FOLDER_SENDTO))
        return self._sendto_dir

    def shortcut_path(self) -> str:
        return join(self.sendto_dir(), SHORTCUT_NAME)

    def target(self) -> Tuple[str, List[str]]:
        return self._target or launch_target()

    def _key(self, cls: str, sub: str = "") -> str:
        path = f"{self._root}\\{cls}\\shell\\{VERB}"
        return f"{path}\\{sub}" if sub else path

    # -- okuma ----------------------------------------------------------------------------------------------------
    def _read(self, path: str, name: str = "") -> Optional[str]:
        reg = self._reg()
        try:
            key = reg.OpenKey(reg.HKEY_CURRENT_USER, path, 0, reg.KEY_READ)
        except OSError:
            return None
        try:
            value, _kind = reg.QueryValueEx(key, name)
            return str(value)
        except OSError:
            return None
        finally:
            reg.CloseKey(key)

    def is_enabled(self) -> bool:
        try:
            return self._read(self._key(TARGETS[0], "command")) is not None
        except Exception:  # noqa: BLE001
            return False

    def is_current(self, label: str) -> bool:
        """Kayıtlı komut ve yazı bu programı ve bu dili gösteriyor mu (ve kısayol yerinde mi)?"""
        target, base = self.target()
        command = verb_command(target, base)
        try:
            for cls in TARGETS:
                if self._read(self._key(cls, "command")) != command:
                    return False
                if self._read(self._key(cls), "MUIVerb") != label:
                    return False
            return os.path.isfile(self.shortcut_path())
        except Exception:  # noqa: BLE001
            return False

    # -- yazma ----------------------------------------------------------------------------------------------------
    def _write(self, path: str, values: dict) -> None:
        reg = self._reg()
        key = reg.CreateKeyEx(reg.HKEY_CURRENT_USER, path, 0, reg.KEY_SET_VALUE)
        try:
            for name, value in values.items():
                reg.SetValueEx(key, name, 0, reg.REG_SZ, value)
        finally:
            reg.CloseKey(key)

    def enable(self, label: str) -> bool:
        """Sağ tık öğesini (`label` yazısıyla) ve "Gönder" kısayolunu yazar."""
        target, base = self.target()
        try:
            for cls in TARGETS:
                self._write(self._key(cls), {"MUIVerb": label, "Icon": f"{target},0", "MultiSelectModel": "Single"})
                self._write(self._key(cls, "command"), {"": verb_command(target, base)})
        except Exception as error:  # noqa: BLE001
            self.logger.warning(f"Sağ tık menüsü eklenemedi: {error}")
            self._delete_keys()
            return False
        try:
            writer = self._shortcut_writer or write_shortcut
            os.makedirs(self.sendto_dir(), exist_ok=True)
            writer(self.shortcut_path(), target, " ".join([_quote(a) for a in base] + [SEND_FLAG]), "TransferTCP")
        except Exception as error:  # noqa: BLE001 - sağ tık öğesi yine çalışır
            self.logger.warning(f"\"Gönder\" menüsü kısayolu yazılamadı: {error}")
        return True

    def _delete_keys(self) -> bool:
        reg = self._reg()
        ok = True
        for cls in TARGETS:
            for path in (self._key(cls, "command"), self._key(cls)):
                try:
                    reg.DeleteKey(reg.HKEY_CURRENT_USER, path)
                except FileNotFoundError:
                    pass
                except OSError as error:
                    ok = False
                    self.logger.warning(f"Sağ tık menüsü kaydı silinemedi ({path}): {error}")
        return ok

    def disable(self) -> bool:
        """Sağ tık öğesini ve kısayolu siler (yoksa da başarılı)."""
        try:
            ok = self._delete_keys()
        except Exception as error:  # noqa: BLE001
            self.logger.warning(f"Sağ tık menüsü kaldırılamadı: {error}")
            ok = False
        try:
            path = self.shortcut_path()
            if os.path.isfile(path):
                os.remove(path)
        except OSError as error:
            self.logger.warning(f"\"Gönder\" menüsü kısayolu silinemedi: {error}")
            ok = False
        return ok

    def refresh(self, label: str) -> bool:
        """Açıksa ve program taşındıysa / dil değiştiyse / kısayol silindiyse yeniden yazar. Yazıldıysa True."""
        if not self.is_enabled() or self.is_current(label):
            return False
        return self.enable(label)


def write_shortcut(lnk: str, target: str, arguments: str, description: str) -> None:
    """``lnk`` kısayolu: hedef, argümanlar, çalışma klasörü ve simge (IShellLinkW, ctypes)."""
    import ctypes
    from pathlib import Path

    from .tektik import _CLSID_SHELL_LINK, _IID_PERSIST_FILE, _IID_SHELL_LINK_W, _GUID, _Com, _release, _vcall

    W, I, V = ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p
    with _Com():
        link, persist = V(), V()
        try:
            ctypes.oledll.ole32.CoCreateInstance(ctypes.byref(_GUID.of(_CLSID_SHELL_LINK)), None, 1,
                                                 ctypes.byref(_GUID.of(_IID_SHELL_LINK_W)), ctypes.byref(link))
            _vcall(link, 20, ctypes.HRESULT, (W,), str(target))  # SetPath
            _vcall(link, 11, ctypes.HRESULT, (W,), arguments)  # SetArguments
            _vcall(link, 9, ctypes.HRESULT, (W,), str(Path(target).parent))  # SetWorkingDirectory
            _vcall(link, 7, ctypes.HRESULT, (W,), description)  # SetDescription
            _vcall(link, 17, ctypes.HRESULT, (W, I), str(target), 0)  # SetIconLocation
            _vcall(link, 0, ctypes.HRESULT, (V, V), ctypes.byref(_GUID.of(_IID_PERSIST_FILE)), ctypes.byref(persist))
            _vcall(persist, 6, ctypes.HRESULT, (W, I), str(lnk), 1)  # Save
        finally:
            for obj in (persist, link):
                _release(obj)


def shortcut_arguments(lnk: str) -> str:
    """Kısayolun argümanları (IShellLinkW::GetArguments; okunamazsa "")."""
    import ctypes

    from .tektik import _CLSID_SHELL_LINK, _IID_PERSIST_FILE, _IID_SHELL_LINK_W, _GUID, _Com, _release, _vcall

    W, I, V = ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p
    with _Com():
        link, persist = V(), V()
        try:
            ctypes.oledll.ole32.CoCreateInstance(ctypes.byref(_GUID.of(_CLSID_SHELL_LINK)), None, 1,
                                                 ctypes.byref(_GUID.of(_IID_SHELL_LINK_W)), ctypes.byref(link))
            _vcall(link, 0, ctypes.HRESULT, (V, V), ctypes.byref(_GUID.of(_IID_PERSIST_FILE)), ctypes.byref(persist))
            _vcall(persist, 5, ctypes.HRESULT, (W, ctypes.c_ulong), str(lnk), 0)  # Load
            buf = ctypes.create_unicode_buffer(1024)
            _vcall(link, 10, ctypes.HRESULT, (W, I), buf, 1024)  # GetArguments
            return buf.value
        except OSError:
            return ""
        finally:
            for obj in (persist, link):
                _release(obj)
