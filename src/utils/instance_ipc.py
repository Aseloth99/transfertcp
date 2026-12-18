"""Tek kopya iletileri: ikinci başlatma çalışan kopyaya ne istediğini söyler (Qt'siz, test edilebilir).

* ``raise``                       pencereyi öne getir (eski sürümlerin tek iletisi; hâlâ geçerli)
* ``send\\n{"paths": [...]}``      Gezgin'den "TransferTCP ile Gönder": yollar için cihaz seçme penceresi aç

İleti bağlantı kapanınca biter (yerel soket; aynı kullanıcının süreçleri). Bozuk / aşırı büyük ileti "raise" sayılır:
en kötü durumda pencere öne gelir. Yollar burada yalnızca biçimce denetlenir; var olup olmadıkları açılırken bakılır.
"""

from __future__ import annotations

import json
import os
import sys
from typing import List, Optional, Tuple

RAISE = b"raise"
SEND_PREFIX = b"send\n"
MAX_MESSAGE = 4 * 1024 * 1024   # Gezgin'den yüzlerce dosya seçilse de sığar
MAX_PATHS = 10_000
MAX_PATH_CHARS = 32_767         # Windows uzun yol sınırı


BASE_NAME = "TransferTCP.SingleInstanceServer"


def _win_api():
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetNamedPipeServerProcessId.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)]
    advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                             ctypes.POINTER(wintypes.DWORD)]
    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    return ctypes, wintypes, advapi32, kernel32


def _process_sid(process_handle) -> str:
    """Sürecin sahibi olan kullanıcının SID'i (metin). Okunamazsa boş."""
    ctypes, wintypes, advapi32, kernel32 = _win_api()
    token = wintypes.HANDLE()
    if not advapi32.OpenProcessToken(process_handle, 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
        return ""
    sid = ""
    try:
        size = wintypes.DWORD()
        advapi32.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))  # TokenUser
        if size.value:
            buffer = ctypes.create_string_buffer(size.value)
            if advapi32.GetTokenInformation(token, 1, buffer, size, ctypes.byref(size)):
                sid_pointer = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
                text = ctypes.c_void_p()
                if advapi32.ConvertSidToStringSidW(sid_pointer, ctypes.byref(text)):
                    try:
                        sid = ctypes.wstring_at(text.value)
                    finally:
                        kernel32.LocalFree(text)
    finally:
        kernel32.CloseHandle(token)
    return sid


def current_user_sid() -> str:
    _ctypes, _wintypes, _advapi32, kernel32 = _win_api()
    return _process_sid(kernel32.GetCurrentProcess())


def pid_user_sid(pid: int) -> str:
    """`pid` sürecinin sahibinin SID'i; açılamazsa boş."""
    _ctypes, _wintypes, _advapi32, kernel32 = _win_api()
    handle = kernel32.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ""
    try:
        return _process_sid(handle)
    finally:
        kernel32.CloseHandle(handle)


def pipe_server_is_ours(pipe_handle: int) -> bool:
    """Bağlanılan yerel soketi (Windows'ta adlandırılmış kanal) dinleyen süreç bu kullanıcının mı? Değilse (başka bir
    kullanıcı adı önceden alıp bekliyorsa) ileti — Gezgin'den gelen yollar — ona gönderilmez. Windows dışında hep
    True (yerel soket dosyası kullanıcının kendi klasöründe). Anlaşılamazsa False."""
    if sys.platform != "win32":
        return True
    try:
        ctypes, wintypes, _advapi32, kernel32 = _win_api()
        pid = wintypes.ULONG()
        if not kernel32.GetNamedPipeServerProcessId(wintypes.HANDLE(int(pipe_handle)), ctypes.byref(pid)):
            return False
        owner = pid_user_sid(pid.value)
        return bool(owner) and owner == current_user_sid()
    except Exception:  # noqa: BLE001 - doğrulanamayan kanala yol gönderilmez
        return False


def _windows_scope() -> str:
    """Windows: kullanıcının SID'i + oturum numarası (aynı bilgisayardaki başka kullanıcı / oturum aynı adı kullanmaz).
    Okunamazsa boş."""
    ctypes, wintypes, _advapi32, kernel32 = _win_api()
    sid = current_user_sid()
    session = wintypes.DWORD()
    if sid and kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session)):
        return f"{sid}.{session.value}"
    return sid


def socket_name() -> str:
    """Tek kopya yerel soketinin adı: kullanıcıya (Windows'ta SID + oturum, diğerlerinde uid) özgü. Kimlik okunamazsa
    eski ortak ad (yine çalışır)."""
    try:
        if sys.platform == "win32":
            scope = _windows_scope()
        else:
            scope = str(os.getuid()) if hasattr(os, "getuid") else ""
    except Exception:  # noqa: BLE001 - ad seçimi açılışı engellemez
        scope = ""
    return f"{BASE_NAME}.{scope}" if scope else BASE_NAME


def encode_send(paths: List[str]) -> bytes:
    body = json.dumps({"paths": [str(p) for p in paths[:MAX_PATHS]]}, ensure_ascii=False).encode("utf-8")
    return SEND_PREFIX + body


def parse(data: bytes) -> Tuple[str, Optional[List[str]]]:
    """("send", yollar) ya da ("raise", None)."""
    if not data or len(data) > MAX_MESSAGE or not data.startswith(SEND_PREFIX):
        return "raise", None
    try:
        payload = json.loads(data[len(SEND_PREFIX):].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "raise", None
    raw = payload.get("paths") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        return "raise", None
    paths = [p for p in raw[:MAX_PATHS] if isinstance(p, str) and p and len(p) <= MAX_PATH_CHARS and "\0" not in p]
    return ("send", paths) if paths else ("raise", None)
