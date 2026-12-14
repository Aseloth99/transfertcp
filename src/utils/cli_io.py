"""Komut satırı (``--cli``) ortak altyapısı: JSON Lines çıktı, argüman ayrıştırma, çıkış kodları, yardım.

Betikler ve yapay zekâ ajanları programı pencere açmadan çalıştırır: ``<Uygulama>.exe --cli <komut> [seçenekler]``.
stdout'taki her satır tek bir JSON nesnesidir: ilerleme satırları ``{"event": "progress", ...}``, en sonda TEK sonuç
satırı ``{"ok": true, ...}`` ya da ``{"ok": false, "error": {"code": "...", "message": "..."}}``. Anahtarlar İngilizce.
Çıkış kodu: 0 başarı, 1 iş hatası, 2 kullanım hatası (yanlış komut, seçenek ya da değer). ``--result <dosya.json>``
sonucu dosyaya da yazar (komutun kendi ``--out`` seçeneği yoksa ``--out`` da aynı işi görür). ``help`` tüm komutları,
seçenekleri ve örnekleri JSON verir; ``version`` sürümü.

Pencere alt sistemli (konsolsuz) exe'de stdout:

* çağıran boru ya da dosya verdiyse (ajanlar böyle çağırır) doğrudan o tanıtıcıya yazılır;
* terminalden çağrıldıysa üst sürecin konsoluna bağlanılır (``AttachConsole``). PyInstaller tek dosya exe'sinde üst
  süreç başlatıcının kendisidir ve konsolu yoktur; bu yüzden yalnızca bir üste (başlatıcıyı açan kabuğa) çıkılır ve
  ikisinin gerçekten üst süreç olduğu başlama zamanlarıyla doğrulanır;
* hiçbiri yoksa çıktı atılır; çıkış kodu ve ``--result`` dosyası yine çalışır.

stdout satırları ASCII'dir (ASCII dışı karakterler ``\\uXXXX`` kaçışıyla; Windows PowerShell 5.1 UTF-8 boruyu bozuyordu);
``--result`` dosyası UTF-8'dir.

Durdurma: terminalde Ctrl+C (ya da Ctrl+Break; çıktı dosyaya yönlendirilmişken de: konsola yalnızca olaylar için
bağlanılır); betikten çağıran, başlattığı exe sürecini sonlandırır. Tek dosya exe'de bu süreç asıl programı açan
başlatıcıdır; asıl program onun bitişini Ctrl+C gibi işler (bkz. ``_LauncherWatch``). Her iki durumda iş temiz durur ve
sonuç satırı ``cancelled`` hatasıyla yazılır. Sonuç hazırlanmaya başlayınca kesmeler yok sayılır (bkz. ``_Interrupts``).

Python'un ``sys.stdout``'u kullanılmaz: PyInstaller pencere kipinde None olabilir, boruda Türkçe Windows'un kod
sayfasıyla (cp1254) yazar ve satır sonlarını CRLF'ye çevirir. Kütüphanelerin kaçak ``print`` çıktısı JSON akışını
bozmasın diye komut çalışırken ``sys.stdout`` stderr'e (yoksa boşluğa) yönlendirilir.

Bu dosya Qt'ye bağlı değildir; komut satırı olan Python uygulamalarında birebir aynıdır.
"""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

EXIT_OK = 0
EXIT_JOB_ERROR = 1
EXIT_USAGE_ERROR = 2

EXIT_CODES = {
    str(EXIT_OK): "success",
    str(EXIT_JOB_ERROR): "the job failed (see error.code)",
    str(EXIT_USAGE_ERROR): "wrong command, option or value (see error.code)",
}


# --------------------------------------------------------------------------------------------- hatalar
class CliError(Exception):
    """İş hatası: sonuç ``{"ok": false, "error": {...}, **data}``, çıkış kodu 1."""

    exit_code = EXIT_JOB_ERROR

    def __init__(self, code: str, message: str, data: Optional[dict] = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = dict(data or {})


class CliUsageError(CliError):
    """Kullanım hatası (bilinmeyen komut/seçenek, eksik ya da geçersiz değer): çıkış kodu 2."""

    exit_code = EXIT_USAGE_ERROR


# --------------------------------------------------------------------------------------------- komut tanımı
@dataclass
class Option:
    """``metavar`` None ise bayraktır (değer almaz, verilirse True). ``convert`` metni değere çevirir ve geçersiz
    değerde ValueError(açıklama) fırlatır; ``choices`` verilirse değer küçük harfe çevrilip listede aranır."""

    name: str
    help: str
    metavar: Optional[str] = None
    choices: tuple = ()
    default: Any = None
    convert: Optional[Callable[[str], Any]] = None

    @property
    def key(self) -> str:
        return self.name.lstrip("-").replace("-", "_")

    @property
    def is_flag(self) -> bool:
        return self.metavar is None

    def parse_value(self, text: str) -> Any:
        value = text
        if self.choices:
            value = text.strip().lower()
            if value not in self.choices:
                raise CliUsageError(
                    "invalid_value", f"{self.name} must be one of: {', '.join(self.choices)} (got {text!r})",
                )
        if self.convert:
            try:
                return self.convert(value)
            except ValueError as exc:
                raise CliUsageError("invalid_value", f"Invalid value for {self.name}: {exc}") from None
        return value

    def describe(self) -> dict:
        info: dict[str, Any] = {"name": self.name}
        if self.metavar:
            info["value"] = self.metavar
        if self.choices:
            info["choices"] = list(self.choices)
        if self.default is not None and not self.is_flag:
            info["default"] = self.default
        info["help"] = self.help
        return info


@dataclass
class Command:
    """``handler(ctx)`` sonuç alanlarını (dict) döndürür ya da CliError fırlatır."""

    name: str
    summary: str
    handler: Callable[["Context"], dict]
    arguments: str = ""  # sözdizimi, ör. "<path>..." (boşsa konumsal argüman yok)
    arguments_help: str = ""
    min_args: int = 0
    max_args: Optional[int] = 0  # None = sınırsız
    options: list = field(default_factory=list)
    examples: list = field(default_factory=list)
    result: str = ""  # sonuç satırındaki alanların kısa açıklaması

    def describe(self) -> dict:
        info: dict[str, Any] = {"name": self.name, "summary": self.summary}
        if self.arguments:
            info["arguments"] = self.arguments
            if self.arguments_help:
                info["arguments_help"] = self.arguments_help
        info["options"] = [opt.describe() for opt in self.options]
        if self.result:
            info["result"] = self.result
        info["examples"] = list(self.examples)
        return info


class Context:
    """Komuta verilen her şey: konumsal argümanlar, seçenek değerleri ve ilerleme satırı yazıcısı."""

    def __init__(self, command: Command, args: list[str], opts: dict, writer: "JsonLinesWriter",
                 on_finishing: Optional[Callable[[], None]] = None):
        self.command = command
        self.args = args
        self.opts = opts
        self._writer = writer
        self._on_finishing = on_finishing

    def progress(self, **fields: Any) -> None:
        """``{"event": "progress", ...}`` satırı yazar (iş parçacıkları arasında güvenli)."""
        self._writer.emit({"event": "progress", **fields})

    def finishing(self) -> None:
        """İşin kesilebilir kısmı bitti (ör. iş parçacığı durdu): bundan sonra Ctrl+C ya da başlatıcının kapanması
        sonucu hazırlayan kodu yarıda bırakmaz, sonuç satırı eksiksiz yazılır."""
        if self._on_finishing is not None:
            self._on_finishing()


# --------------------------------------------------------------------------------------------- argümanlar
GLOBAL_OPTIONS = [
    {"name": "--result", "value": "FILE",
     "help": "Also write the final result object to this JSON file (UTF-8). Its folder must exist."},
    {"name": "--out", "value": "FILE",
     "help": "Same as --result, for commands that have no --out option of their own."},
    {"name": "--help", "help": "Describe this command (same as: help <command>)."},
]


@dataclass
class Parsed:
    args: list
    opts: dict
    result_path: Optional[str] = None
    want_help: bool = False


def parse_args(command: Command, tokens: list[str]) -> Parsed:
    """``--ad değer``, ``--ad=değer`` ve bayraklar; seçenekler konumsal argümanların önünde ya da arkasında olabilir;
    ``--`` sonrası her şey konumsal argümandır. Aynı seçenek iki kez verilirse sonuncusu geçerlidir."""
    known = {opt.name: opt for opt in command.options}
    opts = {opt.key: (False if opt.is_flag else opt.default) for opt in command.options}
    parsed = Parsed(args=[], opts=opts)
    i = 0
    only_args = False
    while i < len(tokens):
        token = tokens[i]
        i += 1
        if only_args or token == "-" or not token.startswith("-"):
            parsed.args.append(token)
            continue
        if token == "--":
            only_args = True
            continue
        name, has_inline, inline = token.partition("=")
        if name in ("--help", "-h"):
            parsed.want_help = True
            continue
        is_result = name == "--result" or (name == "--out" and "--out" not in known)
        opt = known.get(name)
        if opt is None and not is_result:
            raise CliUsageError(
                "unknown_option",
                f"Unknown option {name} for '{command.name}'. Run '--cli help {command.name}' to list its options.",
            )
        if opt is not None and opt.is_flag:
            if has_inline:
                raise CliUsageError("invalid_value", f"{name} is a flag and takes no value")
            opts[opt.key] = True
            continue
        if has_inline:
            value = inline
        else:
            if i >= len(tokens) or (tokens[i].startswith("--") and tokens[i] != "--"):
                metavar = "FILE" if is_result else opt.metavar
                raise CliUsageError("missing_value", f"{name} needs a value ({metavar})")
            value = tokens[i]
            i += 1
        if not value.strip():  # --out "" ya da --out= : varsayılana sessizce dönmek yerine kullanım hatası
            raise CliUsageError("missing_value", f"{name} needs a value ({'FILE' if is_result else opt.metavar})")
        if is_result:
            parsed.result_path = value
        else:
            opts[opt.key] = opt.parse_value(value)
    if parsed.want_help:
        return parsed
    count = len(parsed.args)
    if count < command.min_args:
        what = command.arguments or "an argument"
        raise CliUsageError("missing_argument", f"'{command.name}' needs {what}")
    if command.max_args is not None and count > command.max_args:
        # Yalnızca sayı: fazla argüman yanlış yere yazılmış bir parola olabilir, çıktıya yansıtılmaz
        if command.max_args == 0:
            message = f"'{command.name}' takes no arguments (got {count})"
        else:
            message = f"'{command.name}' takes at most {command.max_args} argument(s) (got {count})"
        raise CliUsageError("too_many_arguments", message)
    return parsed


# --------------------------------------------------------------------------------------------- çıktı
def _json_safe(obj: Any) -> Any:
    """NaN/sonsuz sayılar JSON değildir (birçok ayrıştırıcı reddeder): ``null`` olur."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {key: _json_safe(value) for key, value in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(value) for value in obj]
    return obj


def _dumps(obj: Any, indent: Optional[int] = None, ascii_only: bool = True) -> str:
    """stdout için ASCII (ASCII dışı karakterler ``\\uXXXX``): Windows PowerShell 5.1 boruyu sistem kod sayfasıyla
    okuyup UTF-8 baytlarını bozuyordu; eşlenmemiş vekil karakterli dosya adları da böylece geçerli JSON olur."""
    separators = None if indent else (",", ":")
    return json.dumps(_json_safe(obj), ensure_ascii=ascii_only, separators=separators, indent=indent, default=str,
                      allow_nan=False)


class _NullSink:
    def write(self, text: str) -> None:
        pass


class _FdSink:
    """POSIX: dosya tanıtıcısı 1'e UTF-8 bayt yazar."""

    def __init__(self, fd: int = 1):
        self.fd = fd
        self.dead = False

    def write(self, text: str) -> None:
        if self.dead:
            return
        data = text.encode("utf-8")
        try:
            while data:
                written = os.write(self.fd, data)
                data = data[written:]
        except OSError:
            self.dead = True  # okuyan taraf kapandı (ör. "| head -1"): iş yine sonuna kadar sürer


_CTRL_ROUTINES: list = []  # SetConsoleCtrlHandler'a verilen geri çağırmalar (süreç boyunca canlı kalır)


class _Win32:
    """Gereken kernel32 işlevleri (yalnızca Windows'ta yüklenir)."""

    STD_OUTPUT_HANDLE = 0xFFFFFFF5  # (DWORD)-11
    ATTACH_PARENT_PROCESS = 0xFFFFFFFF  # (DWORD)-1
    FILE_TYPE_DISK, FILE_TYPE_CHAR, FILE_TYPE_PIPE = 1, 2, 3
    GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
    FILE_SHARE_READ, FILE_SHARE_WRITE = 1, 2
    OPEN_EXISTING = 3
    TH32CS_SNAPPROCESS = 2

    def __init__(self):
        import ctypes
        from ctypes import wintypes

        self.ctypes = ctypes
        self.wintypes = wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.k32 = k32
        self.INVALID = ctypes.c_void_p(-1).value
        H, D, B = wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL
        k32.GetStdHandle.argtypes, k32.GetStdHandle.restype = [D], H
        k32.GetFileType.argtypes, k32.GetFileType.restype = [H], D
        k32.GetConsoleMode.argtypes, k32.GetConsoleMode.restype = [H, ctypes.POINTER(D)], B
        k32.WriteFile.argtypes = [H, ctypes.c_void_p, D, ctypes.POINTER(D), ctypes.c_void_p]
        k32.WriteFile.restype = B
        k32.WriteConsoleW.argtypes = [H, ctypes.c_wchar_p, D, ctypes.POINTER(D), ctypes.c_void_p]
        k32.WriteConsoleW.restype = B
        k32.AttachConsole.argtypes, k32.AttachConsole.restype = [D], B
        k32.CreateFileW.argtypes = [wintypes.LPCWSTR, D, D, ctypes.c_void_p, D, D, H]
        k32.CreateFileW.restype = H
        k32.CreateToolhelp32Snapshot.argtypes, k32.CreateToolhelp32Snapshot.restype = [D, D], H
        k32.CloseHandle.argtypes, k32.CloseHandle.restype = [H], B

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", D), ("cntUsage", D), ("th32ProcessID", D), ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", D), ("cntThreads", D), ("th32ParentProcessID", D), ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", D), ("szExeFile", ctypes.c_wchar * 260),
            ]

        self.PROCESSENTRY32W = PROCESSENTRY32W
        k32.Process32FirstW.argtypes = [H, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32FirstW.restype = B
        k32.Process32NextW.argtypes = [H, ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.restype = B
        k32.OpenProcess.argtypes, k32.OpenProcess.restype = [D, B, D], H
        k32.QueryFullProcessImageNameW.argtypes = [H, D, wintypes.LPWSTR, ctypes.POINTER(D)]
        k32.QueryFullProcessImageNameW.restype = B
        k32.WaitForSingleObject.argtypes, k32.WaitForSingleObject.restype = [H, D], D
        FT = ctypes.POINTER(wintypes.FILETIME)
        k32.GetProcessTimes.argtypes, k32.GetProcessTimes.restype = [H, FT, FT, FT, FT], B
        k32.GetConsoleCP.argtypes, k32.GetConsoleCP.restype = [], wintypes.UINT
        self.HANDLER_ROUTINE = ctypes.WINFUNCTYPE(B, D)
        k32.SetConsoleCtrlHandler.argtypes, k32.SetConsoleCtrlHandler.restype = [self.HANDLER_ROUTINE, B], B

    def valid(self, handle) -> bool:
        return bool(handle) and handle != self.INVALID

    def is_console(self, handle) -> bool:
        mode = self.wintypes.DWORD()
        return bool(self.k32.GetConsoleMode(handle, self.ctypes.byref(mode)))

    def parent_map(self) -> dict[int, int]:
        """pid -> üst süreç pid'i (anlık görüntü)."""
        snap = self.k32.CreateToolhelp32Snapshot(self.TH32CS_SNAPPROCESS, 0)
        parents: dict[int, int] = {}
        if not self.valid(snap):
            return parents
        try:
            entry = self.PROCESSENTRY32W()
            entry.dwSize = self.ctypes.sizeof(entry)
            ok = self.k32.Process32FirstW(snap, self.ctypes.byref(entry))
            while ok:
                parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
                ok = self.k32.Process32NextW(snap, self.ctypes.byref(entry))
        finally:
            self.k32.CloseHandle(snap)
        return parents

    def open_process(self, pid: int):
        """Beklenebilir süreç tanıtıcısı (SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION) ya da None."""
        handle = self.k32.OpenProcess(0x00100000 | 0x1000, False, pid)
        return handle if self.valid(handle) else None

    def image_path(self, handle) -> Optional[str]:
        size = self.wintypes.DWORD(32768)
        buf = self.ctypes.create_unicode_buffer(size.value)
        if not self.k32.QueryFullProcessImageNameW(handle, 0, buf, self.ctypes.byref(size)):
            return None
        return buf.value

    def has_console(self) -> bool:
        """Bu süreç bir konsola bağlı mı (konsol programı ya da önceden bağlanılmış)?"""
        return bool(self.k32.GetConsoleCP())

    def creation_time(self, pid: int) -> Optional[int]:
        """Sürecin başlama zamanı (FILETIME, 100 ns) ya da açılamıyorsa None."""
        handle = self.k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not self.valid(handle):
            return None
        try:
            times = [self.wintypes.FILETIME() for _ in range(4)]
            if not self.k32.GetProcessTimes(handle, *(self.ctypes.byref(t) for t in times)):
                return None
            return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        finally:
            self.k32.CloseHandle(handle)

    def started_before(self, older: int, newer: int) -> bool:
        """``older`` süreci ``newer``'dan önce mi başladı? Toolhelp'in üst süreç numarası, üst süreç bittiyse başka
        bir sürece yeniden verilmiş olabilir; gerçek üst süreç çocuğundan her zaman önce başlamıştır."""
        first, second = self.creation_time(older), self.creation_time(newer)
        return first is not None and second is not None and first <= second

    def is_own_launcher(self, pid: int) -> bool:
        """``pid`` bu programın tek dosya exe başlatıcısı mı (aynı exe, bizden önce başlamış)?"""
        if not getattr(sys, "frozen", False):
            return False
        handle = self.open_process(pid)
        if handle is None:
            return False
        try:
            image = self.image_path(handle)
        finally:
            self.k32.CloseHandle(handle)
        try:
            same = bool(image) and os.path.samefile(image, sys.executable)
        except OSError:
            same = False
        return same and self.started_before(pid, os.getpid())

    def attach_console(self) -> bool:
        """Üst sürecin konsoluna bağlan. Tek dosya exe'de üst süreç konsolsuz başlatıcıdır: yalnızca onun üst sürecine
        (kabuğa) çıkılır; ikisinin de gerçekten üst süreç olduğu başlama zamanlarıyla doğrulanır (ilgisiz bir sürecin
        konsoluna bağlanılmaz)."""
        if self.k32.AttachConsole(self.ATTACH_PARENT_PROCESS):
            return True
        if self.ctypes.get_last_error() == 5:  # ERROR_ACCESS_DENIED: zaten bir konsola bağlı
            return True
        try:
            parents = self.parent_map()
            launcher = parents.get(os.getpid())
            shell = parents.get(launcher) if launcher else None
            if not shell or not self.is_own_launcher(launcher) or not self.started_before(shell, launcher):
                return False
        except Exception:  # noqa: BLE001
            return False
        return bool(self.k32.AttachConsole(shell))

    def handle_ctrl_c(self) -> None:
        """Sonradan bağlanılan konsolda Ctrl+C / Ctrl+Break -> ana iş parçacığında KeyboardInterrupt (yalnızca bir komut
        çalışırken; sonuç hazırlanırken yok sayılır). Konsolsuz başlayan (pencere alt sistemli) süreçte Python'un kendi
        işleyicisi konsol olaylarını almaz. Süreçte bir kez kurulur."""
        if _CTRL_ROUTINES:
            return

        def routine(ctrl_type: int) -> bool:
            if ctrl_type in (0, 1):  # CTRL_C_EVENT, CTRL_BREAK_EVENT
                if _Interrupts.accepting:
                    import _thread

                    _thread.interrupt_main()
                return True
            return False  # kapatma/oturum kapanışı: varsayılan davranış

        callback = self.HANDLER_ROUTINE(routine)
        _CTRL_ROUTINES.append(callback)  # kayıtlı kaldığı sürece çöpe gitmemeli
        # NULL + False: devralınmış "Ctrl+C'yi yok say" bayrağını kaldırır
        self.k32.SetConsoleCtrlHandler(self.HANDLER_ROUTINE(), False)
        self.k32.SetConsoleCtrlHandler(callback, True)

    def open_console_output(self):
        handle = self.k32.CreateFileW(
            "CONOUT$", self.GENERIC_READ | self.GENERIC_WRITE, self.FILE_SHARE_READ | self.FILE_SHARE_WRITE,
            None, self.OPEN_EXISTING, 0, None,
        )
        return handle if self.valid(handle) else None


class _WinHandleSink:
    """Windows: boru/dosyaya UTF-8 bayt (WriteFile), konsola Unicode (WriteConsoleW). Tanıtıcı yoksa ya da bize
    ait olmayan bir konsolsa üst sürecin konsoluna bağlanır."""

    _CHUNK = 4096

    def __init__(self, api: Optional[_Win32] = None):
        self.api = api or _Win32()
        self.mode = "none"
        self.handle = None
        self.prefix = ""
        self._char_device = False
        handle = self.api.k32.GetStdHandle(self.api.STD_OUTPUT_HANDLE)
        if self.api.valid(handle):
            kind = self.api.k32.GetFileType(handle)
            if kind in (self.api.FILE_TYPE_DISK, self.api.FILE_TYPE_PIPE):
                self.mode, self.handle = "bytes", handle
            elif kind == self.api.FILE_TYPE_CHAR:
                if self.api.is_console(handle):
                    self.mode, self.handle = "console", handle
                else:  # NUL aygıtı ya da bize ait olmayan bir konsol: ilk yazma başarısızsa konsola bağlanılır
                    self.mode, self.handle, self._char_device = "bytes", handle, True
        if self.mode == "none":
            self._attach()
        elif self.mode == "bytes":
            self._listen_for_ctrl_c()

    def _listen_for_ctrl_c(self) -> None:
        """Çıktı boruya/dosyaya gidiyor (ör. terminalde ``> sonuc.jsonl``): yazmak için değil, yalnızca Ctrl+C
        olaylarını almak için üst sürecin (terminalin) konsoluna bağlan; çıktı yine boruya/dosyaya yazılır. Konsolu
        olmayan bir çağıran (ajan) için hiçbir şey değişmez."""
        try:
            if not self.api.has_console() and self.api.attach_console():
                self.api.handle_ctrl_c()
        except Exception:  # noqa: BLE001 - yalnızca bir kolaylık
            pass

    def _attach(self) -> None:
        self.mode, self.handle = "none", None
        if self.api.attach_console():
            handle = self.api.open_console_output()
            if handle is not None:
                self.mode, self.handle = "console", handle
                self.prefix = "\r\n"  # kabuk istemini çoktan yazdı: JSON yeni satırda başlasın
                try:
                    self.api.handle_ctrl_c()  # terminalde Ctrl+C işi temiz durdursun
                except Exception:  # noqa: BLE001
                    pass

    def write(self, text: str) -> None:
        if self.mode == "bytes":
            if self._write_bytes(text.encode("utf-8")):
                return
            if self._char_device:
                self._char_device = False
                self._attach()
            else:
                self.mode = "none"  # okuyan taraf kapandı: iş yine sonuna kadar sürer
                return
        if self.mode == "console":
            text, self.prefix = self.prefix + text, ""
            if not self._write_console(text):
                self.mode = "none"

    def _write_bytes(self, data: bytes) -> bool:
        api = self.api
        written = api.wintypes.DWORD()
        while data:
            chunk = data[:65536]
            if not api.k32.WriteFile(self.handle, chunk, len(chunk), api.ctypes.byref(written), None):
                return False
            data = data[written.value:]
        return True

    def _write_console(self, text: str) -> bool:
        api = self.api
        written = api.wintypes.DWORD()
        for start in range(0, len(text), self._CHUNK):
            chunk = text[start:start + self._CHUNK]
            units = len(chunk.encode("utf-16-le")) // 2
            if not api.k32.WriteConsoleW(self.handle, chunk, units, api.ctypes.byref(written), None):
                return False
        return True


def open_stdout_sink():
    """Bu süreçte stdout'a giden en iyi yol (bkz. modül açıklaması)."""
    if os.name == "nt":
        try:
            return _WinHandleSink()
        except Exception:  # noqa: BLE001 - ctypes yüklenemedi vb.: çıktısız devam
            return _NullSink()
    return _FdSink(1)


def _encode_line(obj: dict) -> Optional[str]:
    """Bir satırın JSON metni. Kodlanamazsa (ör. döngüsel başvuru) ilerleme satırı atlanır, sonuç satırı yerine
    ``internal_error`` yazılır: tek sonuç satırı sözü her durumda tutulur."""
    try:
        return _dumps(obj)
    except (TypeError, ValueError, RecursionError) as exc:
        if "ok" not in obj:
            return None
        return _dumps({"ok": False, "command": obj.get("command"), "error": {
            "code": "internal_error", "message": f"The result could not be encoded as JSON: {exc}"}})


class JsonLinesWriter:
    """Her ``emit`` tek satır JSON yazar ve hemen gönderir (tampon yok). İş parçacıkları arasında güvenlidir."""

    def __init__(self, sink=None):
        self._sink = sink
        self._lock = threading.Lock()

    def prepare(self) -> None:
        """Çıktı yolunu komut başlamadan aç: terminalden çağrıldıysa konsola bağlanılır ve Ctrl+C ilk andan çalışır."""
        with self._lock:
            if self._sink is None:
                self._sink = open_stdout_sink()

    def emit(self, obj: dict) -> None:
        line = _encode_line(obj)
        if line is None:
            return
        self.prepare()
        with self._lock:
            try:
                self._sink.write(line + "\n")
            except Exception:  # noqa: BLE001 - çıktı yazılamadı: iş sürer, sonuç dosyası/çıkış kodu yine çalışır
                pass


class ListWriter:
    """Testler için: satırları JSON nesnesi olarak biriktirir."""

    def __init__(self):
        self.lines: list[dict] = []
        self.raw: list[str] = []  # stdout'a yazılacak metnin kendisi
        self._lock = threading.Lock()

    def emit(self, obj: dict) -> None:
        line = _encode_line(obj)
        if line is None:
            return
        with self._lock:
            self.raw.append(line)
            self.lines.append(json.loads(line))


# --------------------------------------------------------------------------------------------- sonuç dosyası
def check_result_path(path: str) -> str:
    """``--result`` yolunu mutlak yapar; klasörü yoksa ya da yol bir klasörse kullanım hatası."""
    full = os.path.abspath(os.path.expanduser(path))
    if os.path.isdir(full):
        raise CliUsageError("invalid_value", f"--result must be a file path, not a folder: {full}")
    folder = os.path.dirname(full)
    if not os.path.isdir(folder):
        raise CliUsageError("invalid_value", f"The folder for --result does not exist: {folder}")
    return full


def write_result_file(path: str, obj: dict) -> None:
    """Sonucu geçici dosyaya yazıp yerine taşır (yarım dosya kalmaz). Dosya UTF-8'dir; UTF-8'e çevrilemeyen eşlenmemiş
    vekil karakterler (bozuk dosya adları) ``\\udcXX`` kaçışı olarak yazılır, JSON geçerli kalır."""
    folder = os.path.dirname(path)
    text = _dumps(obj, indent=2, ascii_only=False) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".cli-", suffix=".json.tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="backslashreplace", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------------------------- yardım
def _builtin_commands(program: str, first: str) -> list[Command]:
    """``help`` ve ``version``: her uygulamada aynı; işleyicileri ``run`` içinde bağlanır."""
    return [
        Command(
            name="help", summary="Describe every command, option and example as JSON (or only the given command).",
            handler=lambda ctx: {}, arguments="[command]", min_args=0, max_args=1,
            examples=[f"{program} --cli help", f"{program} --cli help {first}"],
            result="Fields: app, version, syntax, description, output, exit_codes, global_options, commands, notes.",
        ),
        Command(
            name="version", summary="Print the program name and version.", handler=lambda ctx: {},
            examples=[f"{program} --cli version"], result="Fields: app, version.",
        ),
    ]


def help_object(app: str, version: str, program: str, description: str, commands: list[Command],
                only: Optional[Command] = None, notes: Optional[list[str]] = None) -> dict:
    first = commands[0].name if commands else "help"
    builtin = _builtin_commands(program, first)
    listed = [only.describe()] if only else [cmd.describe() for cmd in list(commands) + builtin]
    info: dict[str, Any] = {
        "app": app,
        "version": version,
        "syntax": f"{program} --cli <command> [arguments] [options]",
        "description": description,
        "output": (
            "JSON Lines on stdout (ASCII: other characters are written as \\uXXXX escapes, which every JSON parser "
            "decodes): zero or more progress lines {\"event\":\"progress\",...} and exactly one "
            "final result line, {\"ok\":true,...} or {\"ok\":false,\"error\":{\"code\":\"...\",\"message\":\"...\"}}. "
            "Keys are English. No window, tray icon or notification is shown, and it works while the app is open."
        ),
        "exit_codes": dict(EXIT_CODES),
        "global_options": [dict(opt) for opt in GLOBAL_OPTIONS],
        "commands": listed,
    }
    if notes:
        info["notes"] = list(notes)
    return info


# --------------------------------------------------------------------------------------------- çalıştırma
class _LauncherWatch:
    """PyInstaller tek dosya exe'si iki süreçtir: çağıranın başlattığı başlatıcı ve onun açtığı asıl program (bu süreç).
    Çağıran başlatıcıyı sonlandırırsa (ör. zaman aşımında) asıl program kendiliğinden durmaz; iş temiz dursun (yarım
    çıktı silinsin, sonuç satırı yazılsın) diye başlatıcının bitişi Ctrl+C gibi işlenir. Pencere alt sistemli exe
    konsola bağlı olmadığından Ctrl+C/Ctrl+Break ona ulaşmaz; çağıranın durdurma yolu budur."""

    def __init__(self):
        self.armed = False
        self.fired = False

    def start(self) -> None:
        if os.name != "nt" or not getattr(sys, "frozen", False):
            return
        try:
            api = _Win32()
            parent = api.parent_map().get(os.getpid())
            handle = api.open_process(parent) if parent else None
            if handle is None:
                return
            image = api.image_path(handle)
            if not image or not os.path.samefile(image, sys.executable) or not api.started_before(parent, os.getpid()):
                api.k32.CloseHandle(handle)  # üst süreç başlatıcı değil (tek dosya olmayan paket ya da başka süreç)
                return
        except Exception:  # noqa: BLE001 - izleme yalnızca bir güvence
            return
        self.armed = True
        threading.Thread(target=self._wait, args=(api, handle), name="cli-launcher-watch", daemon=True).start()

    def _wait(self, api: "_Win32", handle) -> None:
        try:
            if api.k32.WaitForSingleObject(handle, 0xFFFFFFFF) == 0 and self.armed:
                import _thread

                self.fired = True
                _thread.interrupt_main()  # ana iş parçacığında KeyboardInterrupt -> "cancelled"
        except Exception:  # noqa: BLE001
            pass

    def stop(self) -> None:
        self.armed = False


def _remove_extraction_dir_after_exit() -> None:
    """Başlatıcı sonlandırılınca PyInstaller'ın geçici açma klasörünü (``_MEIxxxx``, ~100 MB) silecek kimse kalmaz;
    bu süreç kapandıktan sonra gizli bir cmd onu siler (40 sn'ye dek her saniye dener)."""
    folder = getattr(sys, "_MEIPASS", None)
    if os.name != "nt" or not folder:
        return
    folder = os.path.abspath(folder)
    if not os.path.basename(folder).startswith("_MEI") or '"' in folder or "%" in folder or not os.path.isdir(folder):
        return
    import subprocess

    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    cmd = os.path.join(system_root, "System32", "cmd.exe")
    line = (f'"{cmd}" /d /s /c "for /l %i in (1,1,40) do @(ping -n 2 127.0.0.1 >nul & '
            f'(if exist "{folder}" rd /s /q "{folder}" 2>nul) & if not exist "{folder}" exit)"')
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    _CLEANUP_HELPERS.append(subprocess.Popen(
        line, cwd=system_root, creationflags=flags, close_fds=True, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ))


_CLEANUP_HELPERS: list = []  # silme yardımcısı bu süreçten uzun yaşar; nesnesi erken toplanıp uyarı basmasın


class _Interrupts:
    """Bir komut çalışırken Ctrl+C, Ctrl+Break, SIGTERM ve başlatıcının sonlandırılması ana iş parçacığında
    KeyboardInterrupt olur: iş temiz durur (yarım çıktı silinir) ve sonuç satırı yazılır. Sonuç hazırlanmaya
    başlayınca (``block``) hepsi yok sayılır: geç ya da ikinci bir kesme sonuç satırını kaybettiremez. ``restore``
    önceki işleyicileri geri koyar."""

    accepting = False  # konsol olay işleyicisi (``_Win32.handle_ctrl_c``) buna bakar; süreç geneli

    def __init__(self, launcher: "_LauncherWatch"):
        self.launcher = launcher
        self._previous: list = []
        self._main = threading.current_thread() is threading.main_thread()

    def start(self) -> None:
        _Interrupts.accepting = True
        if not self._main:
            return
        import signal

        for sig_name in ("SIGINT", "SIGBREAK", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is None:
                continue
            try:
                self._previous.append((sig, signal.signal(sig, signal.default_int_handler)))
            except (ValueError, OSError):
                pass

    def block(self) -> None:
        _Interrupts.accepting = False
        self.launcher.stop()
        if not self._main:
            return
        import signal

        for sig, _handler in self._previous:
            try:
                signal.signal(sig, signal.SIG_IGN)  # askıdaki kesme de düşer ("ignored due to race condition")
            except (ValueError, OSError):
                pass

    def block_safely(self) -> None:
        """``block``; tam o anda gelen bir kesme bile işi yarıda bırakmaz."""
        for _ in range(100):
            try:
                self.block()
                return
            except KeyboardInterrupt:
                continue

    def restore(self) -> None:
        _Interrupts.accepting = False
        self.launcher.stop()
        if not self._main:
            return
        import signal

        for sig, handler in reversed(self._previous):
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError, TypeError):
                pass
        self._previous = []


def run(argv: list[str], *, app: str, version: str, program: str, description: str, commands: list[Command],
        writer=None, notes: Optional[list[str]] = None, on_internal_error: Optional[Callable] = None) -> int:
    """``--cli`` sonrasındaki argümanları çalıştırır, tek sonuç satırını yazar ve çıkış kodunu döndürür."""
    writer = writer if writer is not None else JsonLinesWriter()
    first = commands[0].name if commands else "help"
    builtin = {cmd.name: cmd for cmd in _builtin_commands(program, first)}
    table = {cmd.name: cmd for cmd in commands}
    saved_stdout = sys.stdout
    devnull = None
    if sys.stderr is not None:
        sys.stdout = sys.stderr
    else:
        devnull = sys.stdout = open(os.devnull, "w", encoding="utf-8")
    state: dict[str, Any] = {"name": None, "result_path": None}
    launcher = _LauncherWatch()
    interrupts = _Interrupts(launcher)

    def failure(code: str, message: str, data: Optional[dict] = None) -> dict:
        obj: dict[str, Any] = {"ok": False}
        if state["name"]:
            obj["command"] = state["name"]
        obj["error"] = {"code": code, "message": message}
        obj.update(data or {})
        return obj

    def dispatch() -> dict:
        prepare = getattr(writer, "prepare", None)
        if prepare is not None:
            prepare()  # terminalden çağrıldıysa konsola şimdi bağlan: Ctrl+C komutun ilk anından çalışır
        if not argv:
            raise CliUsageError("missing_command", f"No command given. Run '{program} --cli help' for the list.")
        name = {"--help": "help", "-h": "help", "--version": "version"}.get(argv[0], argv[0])
        command = table.get(name) or builtin.get(name)
        known = ", ".join(list(table) + list(builtin))
        if command is None:
            raise CliUsageError("unknown_command", f"Unknown command {name!r}. Commands: {known}")
        state["name"] = name
        parsed = parse_args(command, list(argv[1:]))
        if parsed.result_path is not None:
            state["result_path"] = check_result_path(parsed.result_path)
        if name == "help" or parsed.want_help:
            target = command if name != "help" else None
            if name == "help" and parsed.args:
                target = table.get(parsed.args[0]) or builtin.get(parsed.args[0])
                if target is None:
                    raise CliUsageError("unknown_command", f"Unknown command {parsed.args[0]!r}. Commands: {known}")
            fields = help_object(app, version, program, description, commands, only=target, notes=notes)
        elif name == "version":
            fields = {"app": app, "version": version}
        else:
            ctx = Context(command, parsed.args, parsed.opts, writer, on_finishing=interrupts.block_safely)
            fields = command.handler(ctx)
        return {"ok": True, "command": name, **(fields or {})}

    try:
        interrupts.start()
        launcher.start()
        try:
            try:
                obj, code = dispatch(), EXIT_OK
            except CliError as exc:
                obj, code = failure(exc.code, exc.message, exc.data), exc.exit_code
            except KeyboardInterrupt:
                obj, code = failure("cancelled", "The command was interrupted."), EXIT_JOB_ERROR
            except Exception as exc:  # noqa: BLE001 - beklenmeyen hata da tek sonuç satırı olarak döner
                if on_internal_error is not None:
                    try:
                        on_internal_error(exc)
                    except Exception:  # noqa: BLE001
                        pass
                obj, code = failure("internal_error", f"{type(exc).__name__}: {exc}"), EXIT_JOB_ERROR
        except KeyboardInterrupt:  # ilk hata sonuca çevrilirken ikinci bir kesme geldi
            obj, code = failure("cancelled", "The command was interrupted."), EXIT_JOB_ERROR
        interrupts.block_safely()  # sonuç hazır: bundan sonra hiçbir kesme sonuç satırını kaybettiremez
        result_path = state["result_path"]
        if result_path:
            try:
                write_result_file(result_path, obj)
            except (OSError, ValueError) as exc:
                message = f"Could not write the result file {result_path}: {exc}"
                if obj.get("ok"):
                    obj = {**obj, "ok": False, "error": {"code": "result_write_failed", "message": message}}
                    code = EXIT_JOB_ERROR
                else:
                    obj["result_file_error"] = message
        writer.emit(obj)
        if launcher.fired:
            try:
                _remove_extraction_dir_after_exit()
            except Exception:  # noqa: BLE001 - temizlik yalnızca bir güvence
                pass
        return code
    finally:
        interrupts.restore()
        sys.stdout = saved_stdout
        if devnull is not None:
            devnull.close()
