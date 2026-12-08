"""TransferTCP crash logger — yakalanmamış hataları ve native çökmeleri kaydeder."""

from __future__ import annotations

import faulthandler
import os
import sys
import traceback
from pathlib import Path

_log_handle = None

MAX_CRASH_LOG_BYTES = 1024 * 1024  # açılışta bundan büyükse crash.log -> crash.log.1 (eskisinin yerine), yeni dosya başlar


def crash_log_path() -> Path:
    import tempfile

    from .paths import get_user_log_dir

    try:
        folder = Path(get_user_log_dir())
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        folder = Path(os.environ.get("TEMP") or tempfile.gettempdir()) / "TransferTCP" / "logs"
        folder.mkdir(parents=True, exist_ok=True)
    return folder / "crash.log"


def rotate_crash_log(path, max_bytes: int = MAX_CRASH_LOG_BYTES) -> bool:
    """Boyut sınırı (beş uygulamada aynı kural): `path` `max_bytes`'tan büyükse `<path>.1` olarak yeniden adlandırılır
    (önceki `.1`'in yerine geçer) ve True döner; böylece günlük sonsuza dek büyümez, son çökme kayıtları da kaybolmaz.
    Hiçbir hata (dosya yok, kilitli, izin yok) açılışı engellemez: False döner, dosya olduğu gibi kalır."""
    try:
        path = Path(path)
        if path.stat().st_size <= max_bytes:
            return False
        os.replace(path, path.with_name(path.name + ".1"))
        return True
    except Exception:
        return False


def install_crash_log() -> Path:
    global _log_handle
    path = crash_log_path()
    if _log_handle is not None:
        return path
    rotate_crash_log(path)
    try:
        _log_handle = path.open("a", encoding="utf-8", errors="replace")
        faulthandler.enable(_log_handle, all_threads=True)
    except Exception:
        pass

    def _hook(exc_type, exc, tb) -> None:
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        try:
            if _log_handle is not None:
                _log_handle.write(text + "\n")
                _log_handle.flush()
        except Exception:
            pass
        sys.__excepthook__(exc_type, exc, tb)

    sys.excepthook = _hook
    return path
