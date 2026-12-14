"""Komut satırı, paketlenmiş gerçek exe ile uçtan uca (Windows).

Yalnızca TT_CLI_EXE ortam değişkeni derlenmiş TransferTCP.exe'yi gösterdiğinde çalışır; yoksa atlanır:

    set TT_CLI_EXE=<dist>\\TransferTCP.exe && python -m unittest tests.test_cli_exe

Denetlenenler: borulu stdout'ta ASCII JSON satırları ve çıkış kodları, --result dosyası, 127.0.0.1'deki gerçek bir
alıcıya dosya/klasör/metin gönderimi (metin borudan --stdin ile de), kimlik uyuşmazlığında ve kimliği kopyalayıp başka
sertifika sunan sahte alıcıda (kimlik taklidi) ya da şifrelemeyi reddeden alıcıda hiçbir şey gönderilmemesi,
tek kopya kilidi tutulurken de çalışması, Katılımsız adlı kopyanın --cli ile kurulum yapmaması, terminalden çağrıda üst
konsola yazması, terminalde Ctrl+C ile (çıktı dosyaya yönlendirilmişken de) ve çağıranın exe'yi sonlandırmasıyla temiz
iptal, çalışan süreçte Qt6Widgets/Qt6Gui DLL'lerinin hiç yüklenmemesi ve görünür pencere olmaması.

Ağ yalnızca 127.0.0.1: alıcılar bu test sürecinde çalışır (support.Loopback / yavaş sahte alıcı); exe'ye her zaman
IP:PORT verilir, yani ağda tarama (yayın) hiç yapılmaz. Kullanıcı dizinleri support sandbox'ındadır (exe ortamı
devralır). Terminal denemeleri gizli bir konsolda (CREATE_NO_WINDOW) çalışan yardımcı betikle yapılır; masaüstünde
hiçbir pencere açılmaz, kayıt defterine yazılmaz.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (ilk import: sandbox)
from support import FakeReceiver, Loopback, fresh_dir, make_bytes, make_identity, read_file, write_file  # noqa: E402

from src.core import crypto  # noqa: E402
from src.core.protocol import MessageType, Protocol  # noqa: E402

EXE = os.environ.get("TT_CLI_EXE", "")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
START_LIMIT = 30.0  # tek dosya exe'nin açılıp sonucu yazması için geniş üst sınır (sn)
PYDLL = f"python{sys.version_info[0]}{sys.version_info[1]}.dll"  # exe aynı Python sürümüyle derlenir

# Gizli konsolda çalışan yardımcı: exe'yi başlatır, süreç ağacını, yüklü modülleri ve pencereleri inceler.
_HARNESS = r'''
import ctypes, json, os, subprocess, sys, time
from ctypes import wintypes

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
u32 = ctypes.WinDLL("user32", use_last_error=True)
INVALID = ctypes.c_void_p(-1).value
PYDLL = os.environ["TT_HARNESS_PYDLL"]


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]


class MODULEENTRY32W(ctypes.Structure):
    _fields_ = [("dwSize", wintypes.DWORD), ("th32ModuleID", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("GlblcntUsage", wintypes.DWORD), ("ProccntUsage", wintypes.DWORD),
                ("modBaseAddr", ctypes.c_void_p), ("modBaseSize", wintypes.DWORD), ("hModule", wintypes.HMODULE),
                ("szModule", wintypes.WCHAR * 256), ("szExePath", wintypes.WCHAR * 260)]


k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
k32.Process32FirstW.argtypes = k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Module32FirstW.argtypes = k32.Module32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MODULEENTRY32W)]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.CreateFileW.restype = wintypes.HANDLE
k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                            wintypes.DWORD, wintypes.HANDLE]
k32.OpenProcess.restype = wintypes.HANDLE
k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
k32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]


def processes():
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)
    out = {}
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    ok = k32.Process32FirstW(snap, ctypes.byref(entry))
    while ok:
        out[entry.th32ProcessID] = (entry.th32ParentProcessID, entry.szExeFile)
        ok = k32.Process32NextW(snap, ctypes.byref(entry))
    k32.CloseHandle(snap)
    return out


def descendants(pid):
    table = processes()
    found, frontier = [], [pid]
    while frontier:
        parent = frontier.pop()
        for child, (ppid, name) in table.items():
            if ppid == parent and child not in found:
                found.append(child)
                frontier.append(child)
    return [(p, table[p][1]) for p in found]


def modules(pid):
    for _ in range(20):
        snap = k32.CreateToolhelp32Snapshot(0x8 | 0x10, pid)
        if snap and snap != INVALID:
            break
        time.sleep(0.05)
    else:
        return None
    names = []
    entry = MODULEENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    ok = k32.Module32FirstW(snap, ctypes.byref(entry))
    while ok:
        names.append(entry.szModule.lower())
        if entry.szModule.lower() == PYDLL:
            report["extraction_dir"] = os.path.dirname(entry.szExePath)
        ok = k32.Module32NextW(snap, ctypes.byref(entry))
    k32.CloseHandle(snap)
    return names


def visible_windows(pids):
    found = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, _):
        owner = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value in pids and u32.IsWindowVisible(hwnd):
            found.append(owner.value)
        return True

    u32.EnumWindows(proc(cb), 0)
    return found


class COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]


class INFO(ctypes.Structure):
    _fields_ = [("dwSize", COORD), ("dwCursorPosition", COORD), ("wAttributes", wintypes.WORD),
                ("srWindow", ctypes.c_short * 4), ("dwMaximumWindowSize", COORD)]


k32.SetConsoleScreenBufferSize.argtypes = [wintypes.HANDLE, COORD]


def widen_console():
    """Uzun JSON satırları konsolda bölünmesin: tampon 4000 sütun."""
    handle = k32.CreateFileW("CONOUT$", 0xC0000000, 3, None, 3, 0, None)
    k32.SetConsoleScreenBufferSize(handle, COORD(4000, 400))
    k32.CloseHandle(handle)


def console_text():
    handle = k32.CreateFileW("CONOUT$", 0xC0000000, 3, None, 3, 0, None)
    if not handle or handle == INVALID:
        return None
    info = INFO()
    k32.GetConsoleScreenBufferInfo(handle, ctypes.byref(info))
    width, height = info.dwSize.X, info.dwCursorPosition.Y + 1
    buf = ctypes.create_unicode_buffer(width * height)
    read = wintypes.DWORD()
    k32.ReadConsoleOutputCharacterW(handle, buf, width * height, COORD(0, 0), ctypes.byref(read))
    k32.CloseHandle(handle)
    text = buf.value[: read.value]
    return [text[i:i + width].rstrip() for i in range(0, len(text), width)]


def started(rows):
    return any('"stage":"file_progress"' in r and '"bytes":0,' not in r for r in rows)


mode, report_path, exe = sys.argv[1], sys.argv[2], sys.argv[3]
args = sys.argv[4:]
report = {}
widen_console()
if mode == "console":
    # Hiçbir şey yönlendirilmez: pencere alt sistemli exe'nin std tanıtıcısı yok -> üst konsola bağlanmalı.
    t0 = time.time()
    report["code"] = subprocess.run([exe] + args, timeout=180).returncode
    report["seconds"] = time.time() - t0
    report["console"] = console_text()
elif mode == "console_ctrl_c":
    # Terminalde çalışan gönderim + Ctrl+C: exe ilk satırda konsola bağlanır, Ctrl+C ona ulaşır.
    proc = subprocess.Popen([exe] + args)
    deadline = time.time() + 120
    while time.time() < deadline and proc.poll() is None:
        if started(console_text() or []):
            break
        time.sleep(0.2)
    k32.SetConsoleCtrlHandler(None, True)  # bu yardımcı Ctrl+C'yi yok saysın (exe zaten başlatıldı)
    sent = time.time()
    k32.GenerateConsoleCtrlEvent(0, 0)
    report["code"] = proc.wait(120)
    report["after_ctrl_c"] = time.time() - sent
    report["console"] = console_text()
elif mode == "redirect_ctrl_c":
    # Terminalde "> dosya" ile çalışan gönderim + Ctrl+C: çıktı dosyaya gider, exe konsola yalnızca olaylar için bağlanır.
    log_path = report_path + ".jsonl"
    with open(log_path, "wb") as fh:
        proc = subprocess.Popen([exe] + args, stdout=fh)
        deadline = time.time() + 120
        while time.time() < deadline and proc.poll() is None:
            with open(log_path, "rb") as reader:
                if started(reader.read().decode("utf-8", "replace").splitlines()):
                    break
            time.sleep(0.2)
        k32.SetConsoleCtrlHandler(None, True)
        sent = time.time()
        k32.GenerateConsoleCtrlEvent(0, 0)
        report["code"] = proc.wait(120)
        report["after_ctrl_c"] = time.time() - sent
    with open(log_path, "rb") as reader:
        report["raw_ascii"] = reader.read().isascii()
    with open(log_path, encoding="utf-8") as reader:
        report["lines"] = [json.loads(row) for row in reader.read().splitlines() if row.strip()]
elif mode == "inspect_and_kill":
    proc = subprocess.Popen([exe] + args, stdout=subprocess.PIPE, stdin=subprocess.DEVNULL,
                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    lines, sent = [], None
    for raw in proc.stdout:
        obj = json.loads(raw)
        lines.append(obj)
        if sent is None and obj.get("stage") == "file_progress" and obj.get("bytes", 0) > 0:
            tree = descendants(proc.pid)
            report["tree"] = tree
            own = os.path.basename(exe).lower()
            report["modules"] = {str(p): modules(p) for p, name in tree if name.lower() == own}
            report["visible_windows"] = visible_windows({proc.pid} | {p for p, _ in tree})
            sent = time.time()
            proc.kill()  # çağıranın zaman aşımı gibi: yalnızca başlattığı süreci (tek dosya başlatıcısı) sonlandırır
    proc.wait(120)
    report["after_kill"] = None if sent is None else time.time() - sent  # boru kapandı = asıl program da bitti
    report["lines"] = lines
    time.sleep(0.5)
    report["left_over"] = [p for p, _ in report.get("tree", []) if p in processes()]
    extraction = report.get("extraction_dir")
    deadline = time.time() + 20
    while extraction and os.path.isdir(extraction) and time.time() < deadline:
        time.sleep(0.25)
    report["extraction_left"] = bool(extraction and os.path.isdir(extraction))
elif mode == "stdin_console_ctrl_c":
    # Terminalde "metni bekleyen" send-text --stdin (borunun yazan ucu açık kalır) + Ctrl+C. stdout konsoldur (stdin
    # verilince Popen yardımcının stdout'unu -NUL- da geçirirdi).
    conout = open("CONOUT$", "w")
    proc = subprocess.Popen([exe] + args, stdin=subprocess.PIPE, stdout=conout, stderr=conout)
    deadline = time.time() + 120
    while time.time() < deadline and proc.poll() is None:
        if any('"stage":"reading_stdin"' in r for r in console_text() or []):
            break
        time.sleep(0.2)
    time.sleep(0.3)  # okuma gerçekten başlasın
    k32.SetConsoleCtrlHandler(None, True)
    sent = time.time()
    k32.GenerateConsoleCtrlEvent(0, 0)
    try:
        report["code"] = proc.wait(30)
    except subprocess.TimeoutExpired:
        report["code"] = "hung"
    report["after_ctrl_c"] = time.time() - sent
    report["console"] = console_text()
    proc.stdin.close()
    proc.wait(30)
elif mode == "stdin_kill":
    # Ajan metni boruyla verecekken (yazan ucu açık) zaman aşımında exe'yi sonlandırır: asıl program da hemen bitmeli.
    proc = subprocess.Popen([exe] + args, stdout=subprocess.PIPE, stdin=subprocess.PIPE,
                            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    lines, sent = [], None
    reader_done = []

    def pump():
        for raw in proc.stdout:
            lines.append(json.loads(raw))
        reader_done.append(time.time())

    import threading
    pumper = threading.Thread(target=pump, daemon=True)
    pumper.start()
    deadline = time.time() + 60
    while time.time() < deadline and not any(o.get("stage") == "reading_stdin" for o in lines):
        time.sleep(0.05)
    time.sleep(0.3)
    tree = descendants(proc.pid)
    report["tree"] = tree
    own = os.path.basename(exe).lower()
    report["modules"] = {str(p): modules(p) for p, name in tree if name.lower() == own}
    report["visible_windows"] = visible_windows({proc.pid} | {p for p, _ in tree})
    children = {p: k32.OpenProcess(0x1000 | 0x100000, False, p) for p, name in tree if name.lower() == own}
    sent = time.time()
    proc.kill()
    proc.wait(30)
    pumper.join(20)  # boru kapandı = asıl program da bitti (stdin hâlâ açıkken)
    report["child_codes"] = []
    for pid, handle in children.items():  # asıl programın çıkış kodu: 1 (cancelled), erişim ihlali değil
        code = wintypes.DWORD()
        k32.WaitForSingleObject(handle, 20000)
        k32.GetExitCodeProcess(handle, ctypes.byref(code))
        k32.CloseHandle(handle)
        report["child_codes"].append(code.value)
    report["after_kill"] = (reader_done[0] - sent) if reader_done else None
    report["lines"] = lines
    time.sleep(0.5)
    report["left_over"] = [p for p, _ in tree if p in processes()]
    proc.stdin.close()
    extraction = report.get("extraction_dir")
    deadline = time.time() + 20
    while extraction and os.path.isdir(extraction) and time.time() < deadline:
        time.sleep(0.25)
    report["extraction_left"] = bool(extraction and os.path.isdir(extraction))
with open(report_path, "w", encoding="utf-8") as fh:
    json.dump(report, fh)
'''


def _run_exe(*args: str, env=None, stdin_bytes: bytes | None = None, timeout=180, cwd=None):
    t0 = time.time()
    proc = subprocess.run([EXE, *args], capture_output=True, input=stdin_bytes,
                          stdin=None if stdin_bytes is not None else subprocess.DEVNULL, env=env, timeout=timeout,
                          creationflags=NO_WINDOW, cwd=cwd)
    elapsed = time.time() - t0
    lines = [json.loads(line) for line in proc.stdout.decode("ascii").splitlines()]
    return proc.returncode, lines, proc.stdout, elapsed


class _SlowReceiver(FakeReceiver):
    """127.0.0.1'de yavaş alıcı (TLS, bu PC'nin sandbox sertifikasıyla): her parçayı `delay` sn sonra onaylar (uzun
    süren gönderim); gelen iptali kaydeder."""

    def __init__(self, fingerprint: str, delay: float = 0.25):
        self.fingerprint, self.delay = fingerprint, delay
        self.chunks = 0
        self.ended_with: list = []
        super().__init__(self._handle)

    def _handle(self, conn) -> None:
        conn.accept_tls(self.fingerprint)
        _type, info = conn.recv()
        transfer_id = info.get("transfer_id", "")
        conn.send(Protocol.create_file_info_ack(transfer_id, True))
        while True:
            msg_type, data = conn.recv()
            if msg_type != MessageType.CHUNK_DATA or conn.recv_chunk_payload() is None:
                self.ended_with.append(msg_type.value if msg_type else None)
                return
            self.chunks += 1
            time.sleep(self.delay)
            conn.send(Protocol.create_chunk_ack(transfer_id, data.get("chunk_index", 0)))


@unittest.skipUnless(sys.platform == "win32" and EXE and os.path.isfile(EXE), "set TT_CLI_EXE to the built exe")
class PackagedCliTests(unittest.TestCase):
    def setUp(self) -> None:
        crypto.clear_trusted_devices()
        self.addCleanup(crypto.clear_trusted_devices)
        self.tmp = Path(fresh_dir("exe"))
        self.local_fp = crypto.get_local_fingerprint()

    @staticmethod
    def own_cert() -> str:
        """Bu PC'nin (sandbox) TLS sertifikasının özeti: bu test sürecindeki alıcılar bu sertifikayı sunar."""
        import ssl

        with open(crypto.ensure_identity()[0], "rb") as handle:
            return crypto._fingerprint_from_der(ssl.PEM_cert_to_DER_cert(handle.read().decode("ascii")))

    def trust(self, fingerprint: str | None = None, name: str = "Döngü", pinned: bool = True) -> None:
        """Güvenilen cihaz; `pinned`: sertifikası sabitlenmiş (pencereden bir kez gönderilmiş gibi). Bu PC'nin kimliği
        kendi sertifikasıyla, başka bir kimlik sahte bir sertifikayla sabitlenir."""
        cert = (self.own_cert() if fingerprint is None else "11" * 32) if pinned else None
        crypto.trust_device(fingerprint or self.local_fp, name, "127.0.0.1", cert_sha256=cert)

    def big_file(self, size: int = 400 * 1024 * 1024) -> str:
        path = self.tmp / "büyük.bin"
        with open(path, "wb") as handle:
            handle.truncate(size)  # seyrek dosya: içerik önemsiz, diskte yer tutmaz
        return str(path)

    def slow_receiver(self) -> _SlowReceiver:
        receiver = _SlowReceiver(self.local_fp)
        self.addCleanup(receiver.stop)
        return receiver

    def _harness(self, mode: str, *args: str) -> dict:
        script = self.tmp / "harness.py"
        script.write_text(_HARNESS, encoding="utf-8")
        report = self.tmp / f"harness_{mode}.json"
        env = dict(os.environ, TT_HARNESS_PYDLL=PYDLL)
        subprocess.run([sys.executable, "-I", "-B", str(script), mode, str(report), EXE, *args], timeout=300,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=NO_WINDOW, env=env)
        return json.loads(report.read_text(encoding="utf-8"))

    # ------------------------------------------------------------------ temel
    def test_version_piped_is_one_lf_json_line_and_quick(self) -> None:
        code, lines, raw, elapsed = _run_exe("--cli", "version")
        self.assertEqual(code, 0)
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0]["ok"], lines[0]["command"], lines[0]["app"]), (True, "version", "TransferTCP"))
        self.assertTrue(raw.endswith(b"}\n") and b"\r" not in raw)
        self.assertLess(elapsed, START_LIMIT)

    def test_help_and_exit_codes(self) -> None:
        code, lines, _, _ = _run_exe("--cli", "help")
        self.assertEqual(code, 0)
        self.assertEqual([c["name"] for c in lines[-1]["commands"]],
                         ["devices", "send", "send-text", "status", "help", "version"])
        code, lines, _, _ = _run_exe("--cli", "send", str(self.tmp / "yok.txt"), "--to", "x")
        self.assertEqual((code, lines[-1]["error"]["code"]), (2, "path_not_found"))
        code, lines, _, _ = _run_exe("--cli", "send", __file__, "--to", "Kimse")
        self.assertEqual((code, lines[-1]["error"]["code"]), (2, "device_not_found"))
        code, lines, _, _ = _run_exe("--cli", "devices", "--wait", "0")
        self.assertEqual((code, lines[-1]["devices"]), (0, []))

    def test_status_and_devices_while_the_single_instance_lock_is_held(self) -> None:
        from PyQt6.QtCore import QLockFile

        temp = self.tmp / "temp"
        temp.mkdir()
        lock = QLockFile(str(temp / "TransferTCP.single.lock"))
        self.assertTrue(lock.tryLock(100))
        self.addCleanup(lock.unlock)
        env = dict(os.environ, TEMP=str(temp), TMP=str(temp))
        self.trust(name="Çalışma Masası")
        code, lines, raw, _ = _run_exe("--cli", "status", env=env)
        self.assertEqual(code, 0, lines)
        self.assertTrue(lines[-1]["app_running"], "the lock holder (this test process) counts as the running app")
        self.assertEqual(lines[-1]["trusted_devices"], 1)
        self.assertEqual(lines[-1]["fingerprint"], crypto.format_fingerprint(self.local_fp))
        code, lines, raw, _ = _run_exe("--cli", "devices", "--wait", "0", env=env)
        self.assertEqual(code, 0)
        self.assertTrue(raw.isascii())
        self.assertEqual(lines[-1]["devices"][0]["name"], "Çalışma Masası")
        lock.unlock()
        code, lines, _, _ = _run_exe("--cli", "status", env=env)
        self.assertFalse(lines[-1]["app_running"])

    def test_katilimsiz_named_copy_does_not_install_in_cli_mode(self) -> None:
        copy = self.tmp / "TransferTCP-Katılımsız.exe"
        shutil.copy2(EXE, copy)
        root = self.tmp / "kok"
        root.mkdir()
        env = dict(os.environ, TEKTIK_TEST_KOK=str(root))
        t0 = time.time()
        proc = subprocess.run([str(copy), "--cli", "version"], capture_output=True, stdin=subprocess.DEVNULL,
                              env=env, timeout=180, creationflags=NO_WINDOW)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(json.loads(proc.stdout)["command"], "version")
        self.assertLess(time.time() - t0, START_LIMIT)
        self.assertEqual([str(p) for p in root.rglob("*")], [], "nothing installed, no shortcut, no ledger")

    # ------------------------------------------------------------------ gerçek gönderim (127.0.0.1)
    def assertNoSearch(self, lines: list[dict]) -> None:
        """IP:PORT ve güvenilen adres: ağda hiç arama yapılmadı (testler yalnızca 127.0.0.1 kullanır)."""
        self.assertEqual([line for line in lines if line.get("stage") == "locating"], [])

    @staticmethod
    def encrypted(loop: Loopback) -> Loopback:
        """Loopback şifrelemeyi kapatır; komut satırı yalnızca TLS ile gönderir (alıcı bu test sürecinde)."""
        loop.config.config["advanced"]["encryption_enabled"] = True
        return loop

    def test_send_files_and_a_folder_to_a_real_receiver(self) -> None:
        with self.encrypted(Loopback()) as loop:  # Loopback güven deposunu boşaltır: güven ondan SONRA eklenir
            self.trust(pinned=False)
            data = make_bytes(2_500_000, seed=7)
            single = write_file(os.path.join(loop.source_dir, "rapor şğ.bin"), data)
            folder = os.path.join(loop.source_dir, "Klasör çğ")
            write_file(os.path.join(folder, "a.txt"), b"a")
            write_file(os.path.join(folder, "alt", "b.txt"), b"bb")
            result = self.tmp / "sonuç.json"
            target = f"127.0.0.1:{loop.server.port}"
            code, lines, _, _ = _run_exe("--cli", "send", single, folder, "--to", target)
            self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_not_pinned"), "never pins by default")
            self.assertEqual(loop.list_downloads(), [])
            self.assertFalse(crypto.find_trusted(self.local_fp).get("cert_sha256"))
            code, lines, raw, _ = _run_exe("--cli", "send", single, folder, "--to", target, "--pin",
                                           "--result", str(result))
            self.assertEqual(code, 0, lines[-1])
            loop.settle()
            self.assertEqual(loop.list_downloads(), ["Klasör çğ/a.txt", "Klasör çğ/alt/b.txt", "rapor şğ.bin"])
            self.assertEqual(read_file(os.path.join(loop.download_dir, "rapor şğ.bin")), data)
        self.assertTrue(raw.isascii(), "stdout is ASCII (Windows PowerShell 5.1 reads it correctly)")
        self.assertIn("rapor şğ.bin", result.read_text(encoding="utf-8"), "the result file stays readable UTF-8")
        self.assertEqual(json.loads(result.read_text(encoding="utf-8")), lines[-1])
        self.assertEqual(lines[-1]["totals"]["ok"], 3)
        self.assertTrue(lines[-1]["identity_pinned_now"], "the receiver's certificate was pinned by this send (--pin)")
        self.assertEqual(crypto.find_trusted(self.local_fp).get("cert_sha256"), self.own_cert())
        self.assertNoSearch(lines)
        stages = {line.get("stage") for line in lines[:-1]}
        self.assertTrue({"start", "file_done"} <= stages, stages)

    def test_send_text_as_argument_and_from_a_pipe(self) -> None:
        received = []
        with self.encrypted(Loopback()) as loop:
            self.trust()
            loop.server.on_text_received = lambda message: received.append(message.text)
            target = f"127.0.0.1:{loop.server.port}"
            code, lines, _, _ = _run_exe("--cli", "send-text", "Merhaba şğ 👍", "--to", target)
            self.assertEqual(code, 0, lines[-1])
            self.assertNoSearch(lines)
            code, lines, _, _ = _run_exe("--cli", "send-text", "--stdin", "--to", target,
                                         stdin_bytes="borudan gelen çok satırlı\nmetin\n".encode("utf-8"))
            self.assertEqual(code, 0, lines[-1])
        self.assertEqual(received, ["Merhaba şğ 👍", "borudan gelen çok satırlı\nmetin"])

    def test_identity_mismatch_sends_nothing(self) -> None:
        with self.encrypted(Loopback()) as loop:
            self.trust("ab" * 32, "Laptop")
            path = write_file(os.path.join(loop.source_dir, "gizli.txt"), b"secret")
            code, lines, _, _ = _run_exe("--cli", "send", path, "--to", f"127.0.0.1:{loop.server.port}")
            loop.settle()
            self.assertEqual(loop.list_downloads(), [])
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_mismatch"))
        self.assertNoSearch(lines)

    def test_an_impostor_with_a_copied_identity_receives_nothing(self) -> None:
        """Kimlik taklidi: güvenilen cihazın (keşifte duyurulan) kimliğini iddia eden, kendi sertifikasını sunan alıcı;
        ardından şifrelemeyi reddeden alıcı. İkisine de hiçbir şey gitmez."""
        with self.encrypted(Loopback()) as loop:
            self.trust(pinned=False)
            path = write_file(os.path.join(loop.source_dir, "ilk.txt"), b"first")
            code, lines, _, _ = _run_exe("--cli", "send", path, "--to", f"127.0.0.1:{loop.server.port}", "--pin")
            self.assertEqual(code, 0, lines[-1])  # gerçek alıcı: sertifikası (--pin ile) sabitlenir
            loop.settle()
        pinned = crypto.find_trusted(self.local_fp)["cert_sha256"]
        identity = make_identity(str(self.tmp))
        log: list = []

        def impostor(conn):
            conn.recv()
            conn.send(Protocol.create_handshake_ack(self.local_fp, True, Protocol.PROTO_VERSION,
                                                    Protocol.LOCAL_FEATURES))
            try:
                conn.start_tls(identity)
            except OSError:
                log.append("closed")
                return
            log.append(conn.recv()[0])

        with FakeReceiver(impostor) as fake:
            secret = write_file(str(self.tmp / "gizli.txt"), b"secret")
            code, lines, _, _ = _run_exe("--cli", "send", secret, "--to", f"127.0.0.1:{fake.port}")
            self.assertTrue(support.wait_until(lambda: log, timeout=5))
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "identity_mismatch"))
        self.assertIn(log[0], ("closed", None), "no file information reached the impostor")
        self.assertEqual(crypto.find_trusted(self.local_fp)["cert_sha256"], pinned, "the pin is unchanged")

        def plain(conn):
            conn.recv()
            conn.send(Protocol.create_handshake_ack(self.local_fp, False, Protocol.PROTO_VERSION,
                                                    Protocol.LOCAL_FEATURES))
            log.append(conn.recv()[0])

        log.clear()
        with FakeReceiver(plain) as fake:
            code, lines, _, _ = _run_exe("--cli", "send-text", "gizli", "--to", f"127.0.0.1:{fake.port}")
            self.assertTrue(support.wait_until(lambda: log, timeout=5))
        self.assertEqual((code, lines[-1]["error"]["code"]), (1, "encryption_required"))
        self.assertEqual(log, [None])

    # ------------------------------------------------------------------ terminal ve iptal
    def test_terminal_call_writes_to_the_parent_console(self) -> None:
        report = self._harness("console", "--cli", "version")
        self.assertEqual(report["code"], 0)
        rows = [row for row in report["console"] or [] if row.strip()]
        self.assertTrue(rows, "nothing reached the console")
        self.assertEqual(json.loads(rows[-1])["command"], "version")

    def test_ctrl_c_in_a_terminal_cancels_cleanly(self) -> None:
        self.trust()
        receiver = self.slow_receiver()
        report = self._harness("console_ctrl_c", "--cli", "send", self.big_file(), "--to",
                               f"127.0.0.1:{receiver.port}")
        self.assertEqual(report["code"], 1, report["console"])
        rows = [row for row in report["console"] or [] if row.startswith("{")]
        last = json.loads(rows[-1])
        self.assertEqual(last["error"]["code"], "cancelled")
        self.assertEqual(last["files"][0]["status"], "cancelled")
        self.assertLess(report["after_ctrl_c"], 15)
        self.assertTrue(support.wait_until(lambda: receiver.ended_with, timeout=5))
        self.assertEqual(receiver.ended_with, ["cancel"], "the receiver is told about the cancel")

    def test_ctrl_c_cancels_even_when_the_output_is_redirected_to_a_file(self) -> None:
        self.trust()
        receiver = self.slow_receiver()
        report = self._harness("redirect_ctrl_c", "--cli", "send", self.big_file(), "--to",
                               f"127.0.0.1:{receiver.port}")
        self.assertEqual(report["code"], 1, report["lines"][-1:])
        self.assertTrue(report["raw_ascii"])
        self.assertEqual(report["lines"][-1]["error"]["code"], "cancelled")
        self.assertLess(report["after_ctrl_c"], 15)

    def test_running_send_loads_no_qt_gui_shows_no_window_and_stops_when_killed(self) -> None:
        self.trust()
        receiver = self.slow_receiver()
        report = self._harness("inspect_and_kill", "--cli", "send", self.big_file(), "--to",
                               f"127.0.0.1:{receiver.port}")
        self.assertTrue(report.get("modules"), report)
        for pid, mods in report["modules"].items():
            self.assertIsNotNone(mods, f"modules of {pid} could not be read")
            self.assertNotIn("qt6widgets.dll", mods)
            self.assertNotIn("qt6gui.dll", mods)
        self.assertTrue(any(PYDLL in (m or []) for m in report["modules"].values()), report["modules"])
        self.assertEqual(report["visible_windows"], [], "no visible window")
        last = report["lines"][-1]
        self.assertEqual(last["error"]["code"], "cancelled", "the result line still arrives")
        self.assertEqual(last["files"][0]["status"], "cancelled")
        self.assertLess(report["after_kill"], 15)
        self.assertEqual(report["left_over"], [], "the app is gone")
        self.assertTrue(report.get("extraction_dir"), "sanity: the onefile extraction folder was seen")
        self.assertFalse(report["extraction_left"], "the orphaned extraction folder is removed")
        self.assertTrue(support.wait_until(lambda: receiver.ended_with, timeout=5))
        self.assertEqual(receiver.ended_with, ["cancel"], "the receiver is told about the cancel")

    # ------------------------------------------------------------------ metni stdin'den beklerken iptal
    def stdin_target(self) -> str:
        """Gerçek alıcı: metin hiç gelmemeli (iptal okuma sırasında)."""
        loop = self.encrypted(Loopback()).__enter__()
        self.addCleanup(loop.__exit__, None, None, None)
        self.trust()
        self.received_texts: list = []
        loop.server.on_text_received = lambda message: self.received_texts.append(message.text)
        return f"127.0.0.1:{loop.server.port}"

    def test_ctrl_c_while_waiting_for_stdin_in_a_terminal(self) -> None:
        target = self.stdin_target()
        report = self._harness("stdin_console_ctrl_c", "--cli", "send-text", "--stdin", "--to", target)
        self.assertEqual(report["code"], 1, report["console"])  # asılı kalmaz, erişim ihlaliyle de düşmez
        rows = [row for row in report["console"] or [] if row.startswith("{")]
        self.assertEqual(json.loads(rows[0]), {"event": "progress", "stage": "reading_stdin"})
        self.assertEqual(json.loads(rows[-1])["error"]["code"], "cancelled")
        self.assertLess(report["after_ctrl_c"], 15)
        self.assertEqual(self.received_texts, [])

    def test_killed_while_waiting_for_stdin_ends_at_once_with_no_window(self) -> None:
        target = self.stdin_target()
        report = self._harness("stdin_kill", "--cli", "send-text", "--stdin", "--to", target)
        self.assertTrue(report.get("modules"), report)
        for pid, mods in report["modules"].items():
            self.assertIsNotNone(mods, f"modules of {pid} could not be read")
            self.assertNotIn("qt6widgets.dll", mods)
            self.assertNotIn("qt6gui.dll", mods)
        self.assertEqual(report["visible_windows"], [], "no visible window")
        self.assertEqual(report["lines"][0], {"event": "progress", "stage": "reading_stdin"})
        self.assertEqual(report["lines"][-1]["error"]["code"], "cancelled", "the result line still arrives")
        self.assertIsNotNone(report["after_kill"], "the program ended while stdin was still open")
        self.assertLess(report["after_kill"], 15)
        self.assertEqual(report["child_codes"], [1], "exit code 1, not an access violation")
        self.assertEqual(report["left_over"], [], "the app is gone")
        self.assertTrue(report.get("extraction_dir"), "sanity: the onefile extraction folder was seen")
        self.assertFalse(report["extraction_left"], "the orphaned extraction folder is removed")
        self.assertEqual(self.received_texts, [])


if __name__ == "__main__":
    unittest.main()
