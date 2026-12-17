"""İşe yaramayan/tutarsız ayarlar: play_sounds (ses), auto_open_file (gelen dosyayı aç), max_concurrent_transfers
(tek varsayılan), speed_limit (alımda da), chunk_size (yalnızca şifresiz gönderim) ve Ayarlar açıklamaları.

Gerçek ses çalınmaz, gerçek dosya/klasör açılmaz: support.py yan etkileri kapatır; burada ayrıca mock.patch ile
yakalanır.
"""

import os
import sys
import time
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402  (ilk import: sandbox)
from support import Loopback, make_bytes, write_file  # noqa: E402

from PyQt6.QtCore import QCoreApplication  # noqa: E402

import src.gui.transfer_feedback as feedback_module  # noqa: E402
from src.gui.transfer_feedback import TransferFeedback, is_unsafe_to_open, plan_auto_open  # noqa: E402
from src.models.transfer import Transfer, TransferDirection, TransferStatus  # noqa: E402


class _Config:
    def __init__(self, **values):
        self.values = {"play_sounds": True, "auto_open_file": False, "download_folder": ""}
        self.values.update(values)

    def get(self, section, key, default=None):
        return self.values.get(key, default)


class _Manager:
    def __init__(self):
        self.active = []

    def get_active_transfers(self):
        return list(self.active)


def _transfer(folder, name, *, direction=TransferDirection.RECEIVE, ip="10.0.0.5", relative_path=None,
              status="completed", create=True):
    path = os.path.join(folder, *(relative_path.split("/") if relative_path else [name]))
    if create:
        write_file(path, b"x")
    tr = Transfer(f"id-{name}-{relative_path}", path, name, 1, ip, "peer", direction, relative_path=relative_path)
    if status == "completed":
        tr.start()
        tr.complete()
    elif status == "failed":
        tr.start()
        tr.fail("Ağ bağlantısı koptu.")
    elif status == "cancelled":
        tr.cancel()
    elif status == "active":
        tr.start()
    return tr


class _FeedbackCase(unittest.TestCase):
    def setUp(self) -> None:
        support.qt_app()
        self.folder = support.fresh_dir("feedback")
        self.config = _Config(download_folder=self.folder)
        self.manager = _Manager()
        self.fb = TransferFeedback(self.config, self.manager, grace_ms=10)
        self.addCleanup(self.fb.deleteLater)
        self.sound = mock.patch.object(feedback_module, "_play_system_sound").start()
        self.start = mock.patch.object(feedback_module, "_start_file").start()
        self.reveal = mock.patch.object(feedback_module, "_reveal").start()
        self.addCleanup(mock.patch.stopall)


class SoundTest(_FeedbackCase):
    def test_success_sound_once_when_everything_is_done(self) -> None:
        self.fb.transfer_finished(_transfer(self.folder, "a.txt"), toast_shown=False, all_done=True)
        self.sound.assert_called_once_with(True)

    def test_setting_off_plays_nothing(self) -> None:
        self.config.values["play_sounds"] = False
        self.fb.transfer_finished(_transfer(self.folder, "a.txt"), toast_shown=False, all_done=True)
        self.fb.transfer_finished(_transfer(self.folder, "b.txt", status="failed"), toast_shown=False, all_done=True)
        self.sound.assert_not_called()

    def test_failure_sound(self) -> None:
        self.fb.transfer_finished(_transfer(self.folder, "a.txt", status="failed"), toast_shown=False, all_done=True)
        self.sound.assert_called_once_with(False)

    def test_a_failure_in_a_batch_wins_and_only_one_sound_plays(self) -> None:
        self.fb.transfer_finished(_transfer(self.folder, "a.txt"), toast_shown=False, all_done=False)
        self.fb.transfer_finished(_transfer(self.folder, "b.txt", status="failed"), toast_shown=False, all_done=False)
        self.fb.transfer_finished(_transfer(self.folder, "c.txt"), toast_shown=False, all_done=False)
        self.sound.assert_not_called()  # dosya başına ses yok
        self.fb.transfer_finished(_transfer(self.folder, "d.txt"), toast_shown=False, all_done=True)
        self.sound.assert_called_once_with(False)
        self.fb.transfer_finished(_transfer(self.folder, "e.txt"), toast_shown=False, all_done=True)
        self.assertEqual(self.sound.call_args_list, [mock.call(False), mock.call(True)])  # yeni iş: sıfırdan

    def test_no_second_sound_when_the_notification_already_played_one(self) -> None:
        self.fb.transfer_finished(_transfer(self.folder, "a.txt"), toast_shown=True, all_done=True)
        self.sound.assert_not_called()

    def test_user_cancel_is_silent(self) -> None:
        self.fb.transfer_finished(_transfer(self.folder, "a.txt", status="cancelled"), toast_shown=False,
                                  all_done=True)
        self.sound.assert_not_called()

    def test_sound_errors_never_escape(self) -> None:
        self.sound.side_effect = RuntimeError("ses aygıtı yok")
        self.fb.transfer_finished(_transfer(self.folder, "a.txt"), toast_shown=False, all_done=True)

    def test_windows_uses_the_system_sounds(self) -> None:
        if sys.platform != "win32":
            self.skipTest("yalnızca Windows")
        real = support.REAL_FEEDBACK["sound"]  # gerçek işlev; winsound.MessageBeep yakalanır (ses çıkmaz)
        with mock.patch("winsound.MessageBeep") as beep:
            import winsound
            real(True)
            real(False)
        self.assertEqual(beep.call_args_list, [mock.call(winsound.MB_ICONASTERISK), mock.call(winsound.MB_ICONHAND)])


class AppSoundWiringTest(unittest.TestCase):
    """Application._handle_transfer_complete_gui → TransferFeedback: bildirim gösterildi mi doğru iletilir."""

    def _run(self, *, foreground: bool, toast_result: bool, notifications: bool = True):
        from src.app import Application

        support.qt_app()
        folder = support.fresh_dir("appsound")
        done = _transfer(folder, "one.txt", direction=TransferDirection.SEND)
        values = {"notifications_enabled": notifications}
        fb = mock.Mock()
        window = mock.Mock()
        window.isVisible.return_value = True
        window.isActiveWindow.return_value = foreground
        fake = types.SimpleNamespace(
            _handled_completion_ids=set(), _pending_update=None, logger=mock.Mock(),
            config=mock.Mock(get=lambda section, key, default=None: values.get(key, default)), window=window,
            database=mock.Mock(), tray_icon=mock.Mock(), _feedback=fb,
            transfer_manager=mock.Mock(get_active_transfers=mock.Mock(return_value=[]),
                                       get_statistics=mock.Mock(return_value={"total_sent": 0, "total_received": 0})),
            _find_folder_transfer_info=mock.Mock(return_value=(False, None, None)),
            _refresh_update_busy=mock.Mock(),
        )
        with mock.patch("src.app.get_active_language", return_value="tr"), \
                mock.patch("src.app.SystemToast") as toast:
            toast.show.return_value = toast_result
            Application._handle_transfer_complete_gui(fake, done)
        fake.logger.exception.assert_not_called()
        fb.transfer_finished.assert_called_once()
        args = fb.transfer_finished.call_args.args
        self.assertIs(args[0], done)
        self.assertTrue(args[2], "süren aktarım yok: iş bitti")
        return args[1]

    def test_foreground_window_has_no_toast_so_the_sound_may_play(self) -> None:
        self.assertFalse(self._run(foreground=True, toast_result=True))

    def test_background_toast_suppresses_the_extra_sound(self) -> None:
        self.assertTrue(self._run(foreground=False, toast_result=True))

    def test_notifications_off_lets_the_sound_play(self) -> None:
        self.assertFalse(self._run(foreground=False, toast_result=True, notifications=False))

    def test_toast_that_could_not_be_shown_counts_as_no_toast(self) -> None:
        self.assertFalse(self._run(foreground=False, toast_result=False))

    def test_real_app_creates_the_feedback_controller(self) -> None:
        import inspect
        from src.app import Application
        self.assertIn("self._feedback = TransferFeedback(self.config, self.transfer_manager, parent=self)",
                      inspect.getsource(Application.__init__))


class UnsafeExtensionTest(unittest.TestCase):
    def test_programs_and_scripts_never_open(self) -> None:
        for name in ("setup.exe", "run.bat", "run.cmd", "x.ps1", "x.vbs", "x.js", "x.msi", "x.lnk", "x.scr", "x.com",
                     "x.jar", "x.hta", "x.wsf", "x.reg", "x.cpl", "x.msc", "x.pif", "x.appref-ms", "x.url",
                     "x.py", "x.xlsm", "x.iso", "RAPOR.PDF.EXE", "trailing.exe.", "trailing.bat ", "noextension"):
            self.assertTrue(is_unsafe_to_open(name), name)

    def test_documents_and_media_open(self) -> None:
        with mock.patch.object(feedback_module, "_windows_says_dangerous", return_value=False):
            for name in ("rapor.pdf", "foto.JPG", "video.mp4", "not.txt", "tablo.xlsx", "belge.docx", "arşiv.zip"):
                self.assertFalse(is_unsafe_to_open(name), name)

    def test_windows_pathext_is_honoured(self) -> None:
        if sys.platform != "win32":
            self.skipTest("PATHEXT yalnızca Windows'ta")
        with mock.patch.dict(os.environ, {"PATHEXT": ".COM;.EXE;.ZZTEST"}), \
                mock.patch.object(feedback_module, "_windows_says_dangerous", return_value=False):
            self.assertTrue(is_unsafe_to_open("garip.zztest"))

    def test_windows_own_dangerous_list_is_asked(self) -> None:
        with mock.patch.object(feedback_module, "_windows_says_dangerous", return_value=True) as asked:
            self.assertTrue(is_unsafe_to_open("bilinmeyen.qqq"))
        asked.assert_called_with(".qqq")
        if sys.platform == "win32":
            self.assertTrue(feedback_module._windows_says_dangerous(".exe"))
            self.assertFalse(feedback_module._windows_says_dangerous(".txt"))


class PlanTest(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = support.fresh_dir("plan")

    def _file(self, *parts):
        return write_file(os.path.join(self.folder, *parts), b"x")

    def test_single_file_opens(self) -> None:
        path = self._file("rapor.pdf")
        self.assertEqual(plan_auto_open([(path, None)], self.folder), ("open", path))

    def test_single_executable_is_only_revealed(self) -> None:
        path = self._file("setup.exe")
        self.assertEqual(plan_auto_open([(path, None)], self.folder), ("reveal", path))

    def test_several_files_open_their_folder_once(self) -> None:
        items = [(self._file(name), None) for name in ("a.pdf", "b.jpg", "c.exe")]
        self.assertEqual(plan_auto_open(items, self.folder), ("folder", self.folder))

    def test_folder_transfer_opens_the_received_folder(self) -> None:
        items = [(self._file("Tatil", "a.jpg"), "Tatil/a.jpg"), (self._file("Tatil", "alt", "b.jpg"), "Tatil/alt/b.jpg")]
        self.assertEqual(plan_auto_open(items, self.folder), ("folder", os.path.join(self.folder, "Tatil")))
        single = [(self._file("Tek", "derin", "x.exe"), "Tek/derin/x.exe")]
        self.assertEqual(plan_auto_open(single, self.folder), ("folder", os.path.join(self.folder, "Tek")))

    def test_mixed_batch_opens_the_common_folder(self) -> None:
        items = [(self._file("Tatil", "a.jpg"), "Tatil/a.jpg"), (self._file("loose.txt"), None)]
        self.assertEqual(plan_auto_open(items, self.folder), ("folder", self.folder))

    def test_missing_files_are_ignored(self) -> None:
        self.assertIsNone(plan_auto_open([(os.path.join(self.folder, "yok.pdf"), None)], self.folder))


class AutoOpenTest(_FeedbackCase):
    def setUp(self) -> None:
        super().setUp()
        self.config.values["auto_open_file"] = True
        self.config.values["play_sounds"] = False

    def _wait_timers(self, seconds: float = 0.3) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.01)

    def test_single_received_file_opens_with_its_app(self) -> None:
        tr = _transfer(self.folder, "rapor.pdf")
        self.fb.transfer_finished(tr, toast_shown=False, all_done=True)
        self.start.assert_not_called()  # kısa bekleme: toplu iş mi?
        self._wait_timers()
        self.start.assert_called_once_with(tr.filepath)
        self.reveal.assert_not_called()

    def test_setting_off_opens_nothing(self) -> None:
        self.config.values["auto_open_file"] = False
        self.fb.transfer_finished(_transfer(self.folder, "rapor.pdf"), toast_shown=False, all_done=True)
        self._wait_timers()
        self.start.assert_not_called()
        self.reveal.assert_not_called()

    def test_sent_and_failed_files_do_not_open(self) -> None:
        self.fb.transfer_finished(_transfer(self.folder, "giden.pdf", direction=TransferDirection.SEND),
                                  toast_shown=False, all_done=True)
        self.fb.transfer_finished(_transfer(self.folder, "bozuk.pdf", status="failed"), toast_shown=False,
                                  all_done=True)
        self._wait_timers()
        self.start.assert_not_called()

    def test_executable_is_revealed_never_started(self) -> None:
        tr = _transfer(self.folder, "setup.exe")
        self.fb.transfer_finished(tr, toast_shown=False, all_done=True)
        self._wait_timers()
        self.start.assert_not_called()
        self.reveal.assert_called_once_with(tr.filepath)

    def test_batch_opens_the_folder_once_after_the_last_file(self) -> None:
        busy = _transfer(self.folder, "c.pdf", status="active", create=False)
        self.manager.active = [busy]
        first, second = _transfer(self.folder, "a.pdf"), _transfer(self.folder, "b.exe")
        self.fb.transfer_finished(first, toast_shown=False, all_done=False)
        self.fb.transfer_finished(second, toast_shown=False, all_done=False)
        self._wait_timers()
        self.start.assert_not_called()  # aynı cihazdan hâlâ dosya geliyor
        third = _transfer(self.folder, "c.pdf")
        self.manager.active = []
        self.fb.transfer_finished(third, toast_shown=False, all_done=True)
        self._wait_timers()
        self.start.assert_called_once_with(self.folder)
        self.reveal.assert_not_called()

    def test_received_folder_opens_once(self) -> None:
        items = [_transfer(self.folder, n, relative_path=f"Tatil/{n}") for n in ("a.jpg", "b.jpg", "run.bat")]
        for item in items:
            self.fb.transfer_finished(item, toast_shown=False, all_done=item is items[-1])
        self._wait_timers()
        self.start.assert_called_once_with(os.path.join(self.folder, "Tatil"))

    def test_other_device_does_not_hold_back_the_open(self) -> None:
        self.manager.active = [_transfer(self.folder, "x.pdf", ip="10.0.0.9", status="active", create=False)]
        tr = _transfer(self.folder, "rapor.pdf")
        self.fb.transfer_finished(tr, toast_shown=False, all_done=False)
        self._wait_timers()
        self.start.assert_called_once_with(tr.filepath)

    def test_open_errors_never_escape(self) -> None:
        self.start.side_effect = OSError("ilişkili program yok")
        tr = _transfer(self.folder, "rapor.pdf")
        self.fb.transfer_finished(tr, toast_shown=False, all_done=True)
        self.fb.flush(tr.device_ip)

    def test_tests_never_open_or_play_for_real(self) -> None:
        mock.patch.stopall()  # support.py koruması kalır
        self.assertTrue(getattr(feedback_module, "_tcp_test_guard", False))
        before = len(support.FEEDBACK_SIDE_EFFECTS)
        feedback_module._start_file("C:/yok.txt")
        feedback_module._play_system_sound(True)
        self.assertEqual(support.FEEDBACK_SIDE_EFFECTS[before:], [("start", "C:/yok.txt"), ("sound", True)])


class ConcurrencyDefaultTest(unittest.TestCase):
    def test_one_default_everywhere(self) -> None:
        import inspect
        import src.app as app_module
        import src.gui.settings as settings_module
        from src.core.client import TCPClient
        from src.core.transfer import TransferManager
        from src.utils.config import DEFAULT_MAX_CONCURRENT_TRANSFERS, configured_max_concurrent, get_config

        self.assertEqual(DEFAULT_MAX_CONCURRENT_TRANSFERS, 2)
        self.assertEqual(get_config().default("transfer", "max_concurrent_transfers"), DEFAULT_MAX_CONCURRENT_TRANSFERS)
        self.assertEqual(TransferManager().max_concurrent, DEFAULT_MAX_CONCURRENT_TRANSFERS)
        self.assertEqual(configured_max_concurrent(support.FakeConfig()), DEFAULT_MAX_CONCURRENT_TRANSFERS)
        self.assertEqual(configured_max_concurrent(support.FakeConfig(max_concurrent_transfers="x")),
                         DEFAULT_MAX_CONCURRENT_TRANSFERS)
        self.assertEqual(configured_max_concurrent(support.FakeConfig(max_concurrent_transfers=0)), 1)
        self.assertEqual(configured_max_concurrent(support.FakeConfig(max_concurrent_transfers=5)), 5)
        # Hiçbir yerde ayrı bir yedek sayı kalmadı
        for module in (app_module, settings_module, inspect.getmodule(TCPClient)):
            source = inspect.getsource(module)
            self.assertNotRegex(source, r"max_concurrent_transfers['\"],\s*\d", module.__name__)

    def test_client_uses_the_configured_value(self) -> None:
        from src.core.client import TCPClient
        from src.core.transfer import TransferManager
        from src.utils.config import DEFAULT_MAX_CONCURRENT_TRANSFERS, get_config

        config = get_config()
        section = config.config.setdefault("transfer", {})
        old = section.pop("max_concurrent_transfers", None)
        self.addCleanup(lambda: section.update(max_concurrent_transfers=old) if old is not None
                        else section.pop("max_concurrent_transfers", None))
        self.assertEqual(TCPClient(TransferManager())._max_concurrent, DEFAULT_MAX_CONCURRENT_TRANSFERS)
        section["max_concurrent_transfers"] = 4
        self.assertEqual(TCPClient(TransferManager())._max_concurrent, 4)


class SettingsDialogTest(unittest.TestCase):
    """Ayarlar: varsayılan eşzamanlılık ve satır açıklamaları (tr + en)."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = support.qt_app()

    def setUp(self) -> None:
        import copy
        from PyQt6.QtCore import QEvent
        from PyQt6.QtWidgets import QApplication
        from src.utils.config import get_config

        self.addCleanup(lambda: QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete))
        self.config = get_config()
        snapshot = copy.deepcopy(self.config.config)

        def restore():
            self.config.config = snapshot
            self.config.save()

        self.addCleanup(restore)
        for name, value in (("is_in_startup", False), ("add_to_startup", True), ("remove_from_startup", True)):
            patcher = mock.patch(f"src.utils.startup.{name}", return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _dialog(self, lang: str):
        from src.gui.main_window import MainWindow
        from src.gui.settings import SettingsDialog

        self.config.set("ui", "language", lang)
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        dialog = SettingsDialog(window)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def _desc_of(self, dialog, widget) -> str:
        from PyQt6.QtWidgets import QWidget
        from src.gui.settings_rows import CheckRow, SettingGroup

        for group in dialog.findChildren(SettingGroup):
            for row in group.rows:
                if isinstance(row, CheckRow) and row.checkbox is widget:
                    return row.lbl_desc.text()
                if not isinstance(row, CheckRow) and widget in row.findChildren(QWidget):
                    return row.lbl_desc.text()
        self.fail(f"satır bulunamadı: {widget!r}")

    def test_max_concurrent_default_in_form_and_reset(self) -> None:
        from src.utils.config import DEFAULT_MAX_CONCURRENT_TRANSFERS

        self.config.config["transfer"].pop("max_concurrent_transfers", None)
        dialog = self._dialog("tr")
        self.assertEqual(dialog.max_concurrent_spin.value(), DEFAULT_MAX_CONCURRENT_TRANSFERS)
        dialog.max_concurrent_spin.setValue(7)
        with mock.patch("src.gui.trust_dialog.ask_confirm", return_value=True):
            dialog._reset_settings()
        self.assertEqual(dialog.max_concurrent_spin.value(), DEFAULT_MAX_CONCURRENT_TRANSFERS)

    def test_rows_say_exactly_what_they_apply_to(self) -> None:
        from src.utils.locales import t

        expected = {
            "tr": {"chunk_size_desc": "şifresiz gönderim", "speed_limit_desc": "Gönderim ve alım",
                   "play_sounds_desc": "başarısız", "auto_open_desc": "programlar açılmaz"},
            "en": {"chunk_size_desc": "unencrypted", "speed_limit_desc": "sending and receiving",
                   "play_sounds_desc": "fails", "auto_open_desc": "never programs"},
        }
        for lang, keys in expected.items():
            for key, fragment in keys.items():
                self.assertIn(fragment, t(key, lang), (lang, key))
            dialog = self._dialog(lang)
            self.assertEqual(self._desc_of(dialog, dialog.chunk_size_combo), t("chunk_size_desc", lang))
            self.assertEqual(self._desc_of(dialog, dialog.speed_limit_spin), t("speed_limit_desc", lang))
            self.assertEqual(self._desc_of(dialog, dialog.sounds_check), t("play_sounds_desc", lang))
            self.assertEqual(self._desc_of(dialog, dialog.auto_open_check), t("auto_open_desc", lang))
            self.assertEqual(t("group_sending", lang), {"tr": "Hız ve Sıra", "en": "Speed and Queue"}[lang])

    def test_descriptions_stay_one_short_sentence(self) -> None:
        from src.utils.locales import t

        for lang in ("tr", "en"):
            for key in ("chunk_size_desc", "speed_limit_desc", "play_sounds_desc", "auto_open_desc"):
                text = t(key, lang)
                self.assertLessEqual(len(text), 90, (lang, key, len(text)))
                self.assertNotIn("\n", text)


class _NoSendLimit:
    """Göndericinin config'i: hız sınırı YOK (yalnızca alıcının sınırı sınansın), gerisi gerçek config."""

    def __init__(self, inner):
        self._inner = inner

    def get(self, section, key, default=None):
        if (section, key) == ("transfer", "speed_limit"):
            return 0
        return self._inner.get(section, key, default)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class ReceiveThrottleTest(unittest.TestCase):
    CHUNK = 16384
    LIMIT = 16384 * 8  # 128 KB/s

    def test_rate_limit_delay(self) -> None:
        from src.core.netio import MAX_THROTTLE_WAIT, rate_limit_delay

        self.assertEqual(rate_limit_delay(1000, 0.5, 0), 0.0)
        self.assertEqual(rate_limit_delay(1000, 0.5, None), 0.0)
        self.assertEqual(rate_limit_delay(1000, 0.5, "x"), 0.0)
        self.assertEqual(rate_limit_delay(0, 0.0, 100), 0.0)
        self.assertAlmostEqual(rate_limit_delay(1000, 2.0, 100), 8.0)
        self.assertEqual(rate_limit_delay(100, 2.0, 100), 0.0)  # sınırın altında
        self.assertEqual(rate_limit_delay(10 ** 12, 0.0, 1), MAX_THROTTLE_WAIT)

    def _receive(self, size: int, limit: int) -> float:
        lb = Loopback(chunk_size=self.CHUNK)
        lb.client.config = _NoSendLimit(lb.config)
        lb.config.config["transfer"]["speed_limit"] = limit
        self.addCleanup(lb.config.config["transfer"].__setitem__, "speed_limit", 0)
        with lb.start():
            src = write_file(os.path.join(lb.source_dir, "limit.bin"), make_bytes(size, seed=11))
            started = time.monotonic()
            transfer = lb.send(src)
            self.assertTrue(lb.wait_send(transfer, 60), "gönderici sonuçlanmadı")
            self.assertTrue(lb.wait_recv(transfer.transfer_id, 60), "alıcı sonuçlanmadı")
            duration = time.monotonic() - started
            self.assertEqual(transfer.status, TransferStatus.COMPLETED)
            self.assertEqual(lb.recv_transfer(transfer.transfer_id).status, TransferStatus.COMPLETED)
            lb.settle()
        return duration

    def test_speed_limit_slows_receiving_too(self) -> None:
        size = 16 * self.CHUNK  # 256 KB / 128 KB/s ≈ 2 sn
        limited = self._receive(size, self.LIMIT)
        self.assertGreater(limited, 0.6 * size / self.LIMIT, "alımda hız sınırı uygulanmadı")
        self.assertLess(limited, 3 * size / self.LIMIT + 2.0)

    def test_no_limit_no_wait(self) -> None:
        self.assertLess(self._receive(16 * self.CHUNK, 0), 1.0)

    def test_cancel_or_pause_ends_the_wait_at_once(self) -> None:
        from src.core.server import TCPServer
        from src.core.transfer import TransferManager
        from src.utils.config import get_config

        section = get_config().config.setdefault("transfer", {})
        old = section.get("speed_limit", 0)
        self.addCleanup(section.__setitem__, "speed_limit", old)
        section["speed_limit"] = 1  # 1 B/s: normalde en uzun bekleme
        server = TCPServer(TransferManager())
        for status in ("cancelled", "paused"):
            tr = _transfer(support.fresh_dir("thr"), "a.bin", status="active", create=False)
            tr.cancel() if status == "cancelled" else tr.pause()
            started = time.monotonic()
            server._throttle_receive(tr, 10 ** 6, 0.0)
            self.assertLess(time.monotonic() - started, 0.5, status)


class ChunkSizeTest(unittest.TestCase):
    def test_chunk_size_is_read_per_transfer_and_validated(self) -> None:
        from src.core.client import TCPClient
        from src.core.server import TCPServer
        from src.core.transfer import TransferManager
        from src.utils.config import DEFAULT_CHUNK_SIZE, get_config

        section = get_config().config.setdefault("transfer", {})
        old = section.get("chunk_size")
        self.addCleanup(lambda: section.update(chunk_size=old) if old is not None else section.pop("chunk_size", None))
        client, server = TCPClient(TransferManager()), TCPServer(TransferManager())
        section["chunk_size"] = 2 * 1024 * 1024
        self.assertEqual((client.chunk_size, server.chunk_size), (2 * 1024 * 1024, 2 * 1024 * 1024))
        for bad in (0, -5, "1 MB", True, 64 * 1024 * 1024):
            section["chunk_size"] = bad
            self.assertEqual(client.chunk_size, DEFAULT_CHUNK_SIZE, bad)
        section.pop("chunk_size")
        self.assertEqual(server.chunk_size, DEFAULT_CHUNK_SIZE)


if __name__ == "__main__":
    unittest.main()
