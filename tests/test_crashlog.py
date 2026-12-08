"""crash.log boyut sınırı: açılışta 1 MB'tan büyükse crash.log.1 olur (eskisinin yerine), yeni dosya başlar; açılış asla bozulmaz."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401

from src.utils import crashlog  # noqa: E402


class RotateCrashLogTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "crash.log"
        self.old = Path(self._tmp.name) / "crash.log.1"

    def test_the_cap_is_one_megabyte(self):
        self.assertEqual(crashlog.MAX_CRASH_LOG_BYTES, 1024 * 1024)

    def test_a_small_log_is_left_alone(self):
        self.path.write_bytes(b"x" * 100)
        self.assertFalse(crashlog.rotate_crash_log(self.path))
        self.assertEqual(self.path.read_bytes(), b"x" * 100)
        self.assertFalse(self.old.exists())

    def test_exactly_the_cap_is_left_alone(self):
        self.path.write_bytes(b"x" * 50)
        self.assertFalse(crashlog.rotate_crash_log(self.path, max_bytes=50))
        self.assertTrue(self.path.exists())

    def test_a_big_log_becomes_dot_one_and_replaces_the_previous_one(self):
        self.old.write_bytes(b"very old")
        self.path.write_bytes(b"y" * (crashlog.MAX_CRASH_LOG_BYTES + 1))
        self.assertTrue(crashlog.rotate_crash_log(self.path))
        self.assertFalse(self.path.exists(), "yeni dosya sıfırdan başlar")
        self.assertEqual(self.old.stat().st_size, crashlog.MAX_CRASH_LOG_BYTES + 1)
        self.assertEqual(sorted(os.listdir(self._tmp.name)), ["crash.log.1"], "yalnızca tek yedek tutulur")

    def test_a_missing_log_is_not_an_error(self):
        self.assertFalse(crashlog.rotate_crash_log(self.path))

    def test_a_failing_rename_never_raises(self):
        self.path.write_bytes(b"y" * 200)
        with mock.patch.object(crashlog.os, "replace", side_effect=PermissionError("kilitli")):
            self.assertFalse(crashlog.rotate_crash_log(self.path, max_bytes=100))
        self.assertEqual(self.path.stat().st_size, 200, "dosya olduğu gibi kalır")

    def test_a_failing_stat_never_raises(self):
        self.assertFalse(crashlog.rotate_crash_log(object()))


class InstallRotatesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "crash.log"
        self._hook = sys.excepthook
        self.addCleanup(self._restore)

    def _restore(self):
        import faulthandler

        handle, crashlog._log_handle = crashlog._log_handle, self._saved_handle
        sys.excepthook = self._hook
        if handle is not None and handle is not self._saved_handle:
            try:
                faulthandler.disable()
            except Exception:
                pass
            handle.close()

    def install(self):
        self._saved_handle = crashlog._log_handle
        crashlog._log_handle = None
        with mock.patch.object(crashlog, "crash_log_path", return_value=self.path):
            return crashlog.install_crash_log()

    def test_startup_rotates_an_oversized_log_and_starts_a_fresh_one(self):
        self.path.write_bytes(b"z" * (crashlog.MAX_CRASH_LOG_BYTES + 10))
        self.assertEqual(self.install(), self.path)
        self.assertEqual(self.path.stat().st_size, 0)
        self.assertEqual(Path(str(self.path) + ".1").stat().st_size, crashlog.MAX_CRASH_LOG_BYTES + 10)

    def test_startup_survives_a_rotation_error(self):
        self.path.write_bytes(b"z" * 10)
        with mock.patch.object(crashlog, "rotate_crash_log", side_effect=None, return_value=False):
            self.assertEqual(self.install(), self.path)
        self.assertEqual(self.path.stat().st_size, 10, "küçük günlüğe eklenir, silinmez")


if __name__ == "__main__":
    unittest.main()
