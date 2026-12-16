"""Aktarım sürerken güncelleme.

Aktarım sürerken pencerede birincil düğme "Aktarım Bitince Güncelle" (indirir, aktarımlar bitince kurar), ikincil "Şimdi
Güncelle" (önce sorar; evetse kurulum ONAYLANAN aktarımları keser, sonradan başlayan aktarım kesilmez). Aktarım yokken
pencere eskisi gibidir. Aktarım sürerken hiçbir yol kurmaz; aktarımlar bitince yalnızca başka pencere açık değilse yeniden
başlar, değilse tıklanabilir "Güncelleme İndirildi" balonu çıkar. Bekleyen kurulum ana pencerede bir baloncukla görünür.

Uygulama yöntemleri GERÇEK, bağımlılıkları sahtedir (`support.make_update_app`); pencere testleri gerçek Qt (offscreen).
"""

import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (AppData'yı geçici dizine yönlendirir)
from support import FakeUpdateDialog, make_update_app  # noqa: E402

import src.app as app_module  # noqa: E402
from src.utils import self_update  # noqa: E402

APP = app_module.Application


def _transfer(tid):
    return types.SimpleNamespace(transfer_id=tid)


def _app(dialog=None, active=("a", "b"), **kw):
    """Sahte uygulama; `app.active` listesi süren aktarımlardır (testte değiştirilebilir)."""
    app = make_update_app(dialog=dialog, **kw)
    app.active = [_transfer(tid) for tid in active]
    app.transfer_manager.get_active_transfers = lambda: list(app.active)
    app.window.set_update_waiting = mock.Mock()
    return app


def _ready_package(test):
    path = os.path.join(support.fresh_dir("ready"), "TransferTCP_Update.pkg")
    support.write_file(path, b"x")
    return path


def _env():
    """Kaynaktan çalışma ve yazma denetimini geçer; zamanlayıcıları toplar (çalıştırmayı test yapar)."""
    timers = []
    patches = [
        mock.patch.object(app_module, "unsupported_reason", return_value=None),
        mock.patch.object(self_update, "check_writable", return_value=None),
        mock.patch.object(app_module.QTimer, "singleShot", lambda ms, fn: timers.append(fn)),
        mock.patch.object(app_module, "get_active_language", return_value="tr"),
        mock.patch.object(app_module, "_report_update_event", create=True),  # dışa aktarılan kopyada yok
    ]
    return patches, timers


class _Env:
    def setUp(self):  # noqa: N802
        super().setUp()
        patches, self.timers = _env()
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.download = mock.patch.object(app_module, "DownloadThread").start()
        self.install = mock.patch.object(app_module, "InstallThread").start()
        self.download.return_value.isRunning.return_value = False  # iş parçacıkları hemen biter
        self.install.return_value.isRunning.return_value = False
        self.addCleanup(mock.patch.stopall)

    def run_timers(self):
        while self.timers:
            self.timers.pop(0)()


# --------------------------------------------------------------------------------------------------- pencere
class BusyDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = support.qt_app()

    def _dialog(self, lang="tr"):
        from src.gui.update_dialog import UpdateDialog

        dialog = UpdateDialog("1.2.3", "notlar", False, None, lang, 1000)
        self.addCleanup(dialog.deleteLater)
        self.signals = {"now": 0, "deferred": 0}
        dialog.install_now_requested.connect(lambda: self.signals.__setitem__("now", self.signals["now"] + 1))
        dialog.update_deferred.connect(lambda: self.signals.__setitem__("deferred", self.signals["deferred"] + 1))
        dialog.show()
        self.qt.processEvents()
        return dialog

    @staticmethod
    def _visible(dialog):
        names = ("cancel_btn", "later_btn", "now_btn", "update_btn", "busy_label", "status_label", "progress_bar")
        return {n for n in names if getattr(dialog, n).isVisible()}

    def test_idle_dialog_is_exactly_as_before(self):
        dialog = self._dialog()
        self.assertEqual(self._visible(dialog), {"later_btn", "update_btn"})
        self.assertEqual((dialog.later_btn.text(), dialog.update_btn.text()), ("Daha Sonra", "Şimdi Güncelle"))

    def test_busy_dialog_updates_live_and_back(self):
        dialog = self._dialog()
        dialog.set_busy(2)
        self.qt.processEvents()
        self.assertEqual(self._visible(dialog), {"later_btn", "now_btn", "update_btn", "busy_label"})
        self.assertEqual(dialog.update_btn.text(), "Aktarım Bitince Güncelle")
        self.assertEqual(dialog.now_btn.text(), "Şimdi Güncelle")
        self.assertEqual(dialog.busy_label.text(), "2 aktarım sürüyor: güncelleme aktarımlar bitince kurulur.")
        self.assertTrue(dialog.update_btn.isDefault(), "Enter = güvenli seçenek")
        self.assertLess(dialog.now_btn.geometry().right(), dialog.update_btn.geometry().left(), "birincil en sağda")
        dialog.set_busy(1)
        self.assertIn("1 aktarım", dialog.busy_label.text())
        dialog.set_busy(0)
        self.qt.processEvents()
        self.assertEqual(self._visible(dialog), {"later_btn", "update_btn"})
        self.assertEqual(dialog.update_btn.text(), "Şimdi Güncelle")

    def test_waiting_state_close_is_not_a_decline(self):
        dialog = self._dialog()
        dialog.set_busy(1)
        dialog.show_waiting_state()
        self.assertEqual(self._visible(dialog), {"later_btn", "now_btn", "status_label"})
        self.assertEqual(dialog.later_btn.text(), "Kapat")
        self.assertEqual(dialog.now_btn.text(), "Şimdi Kur")
        self.assertEqual(dialog.status_label.text(), "Güncelleme hazır: aktarımlar bitince kurulacak.")
        dialog.later_btn.click()
        self.assertEqual(self.signals["deferred"], 0, "Kapat: kurulum yine aktarımlar bitince")
        self.assertFalse(dialog.isVisible())

    def test_stopping_hides_the_secondary_button(self):
        dialog = self._dialog()
        dialog.set_busy(1)
        dialog.show_downloading_state()
        self.assertIn("now_btn", self._visible(dialog))
        dialog.set_busy(1, stopping=True)
        self.assertNotIn("now_btn", self._visible(dialog))
        self.assertIn("kesilecek", dialog.busy_label.text())

    def test_update_now_only_asks(self):
        dialog = self._dialog()
        dialog.set_busy(1)
        dialog.now_btn.click()
        self.assertEqual(self.signals["now"], 1)
        self.assertEqual(dialog.state, dialog.IDLE)
        self.assertTrue(dialog.isVisible())

    def test_english_texts(self):
        dialog = self._dialog("en")
        dialog.set_busy(3)
        self.assertEqual((dialog.update_btn.text(), dialog.now_btn.text()), ("Update After Transfers", "Update Now"))
        self.assertEqual(dialog.busy_label.text(), "3 transfer(s) in progress: the update installs when they finish.")


# --------------------------------------------------------------------------------------------------- akış
class AfterTransfersTest(_Env, unittest.TestCase):
    def test_update_after_transfers_downloads_now_and_installs_when_they_end(self):
        dialog = FakeUpdateDialog()
        app = _app(dialog)
        APP._on_dialog_update_accepted(app)  # "Aktarım Bitince Güncelle"
        self.download.return_value.start.assert_called_once()
        self.assertEqual(app._update_phase, "downloading")
        self.assertTrue(app._install_when_ready)
        APP._on_download_complete(app, _ready_package(self))
        self.run_timers()  # _start_installation: aktarım sürüyor -> bekler
        self.install.assert_not_called()
        self.assertEqual(dialog.calls[-1], "waiting")
        app.window.set_update_waiting.assert_called_with("Güncelleme hazır · aktarımlar bitince kurulacak")
        app.active.clear()  # aktarımlar bitti
        self.assertTrue(APP._resume_requested_install(app))
        self.run_timers()
        self.install.return_value.start.assert_called_once()
        self.assertEqual(app._update_phase, "installing")

    def test_chip_texts_follow_the_state_and_hide_without_transfers(self):
        app = _app()
        app._install_when_ready = True
        app._update_phase = "downloading"
        APP._refresh_update_busy(app)
        app.window.set_update_waiting.assert_called_with("Güncelleme indiriliyor · aktarımlar bitince kurulacak")
        app._install_now = True
        APP._refresh_update_busy(app)
        app.window.set_update_waiting.assert_called_with("Güncelleme indirilince hemen kurulacak")
        app.active.clear()
        APP._refresh_update_busy(app)
        app.window.set_update_waiting.assert_called_with("")

    def test_deferred_install_waits_while_another_window_is_open_and_offers_a_balloon(self):
        app = _app(active=())
        app._install_when_ready = True
        app._ready_update = {"version": "1.2.3", "path": _ready_package(self)}
        with mock.patch.object(app_module.QApplication, "activeModalWidget", return_value=object()):
            self.assertTrue(APP._resume_requested_install(app))
        self.run_timers()
        self.install.assert_not_called()
        self.download.assert_not_called()
        app.tray_icon.show_message.assert_called_once()
        self.assertEqual(app.tray_icon.show_message.call_args.args[0], "Güncelleme İndirildi")
        app.show_pending_update = mock.Mock()
        APP._on_tray_message_clicked(app)
        self.run_timers()
        app.show_pending_update.assert_called_once()

    def test_a_closed_window_download_finishing_with_a_settings_window_open_waits(self):
        app = _app(active=())
        app._install_when_ready = True
        app._update_phase = "downloading"
        with mock.patch.object(app_module.QApplication, "activeModalWidget", return_value=object()):
            APP._start_installation(app)
        self.install.assert_not_called()
        self.assertEqual(app._update_phase, "idle")
        app.tray_icon.show_message.assert_called_once()

    def test_postpone_from_the_chip(self):
        app = _app()
        app._install_when_ready = True
        app._update_phase = "downloading"
        app._downloading_version = "1.2.3"
        APP._postpone_waiting_install(app)  # indirme sürüyordu: İptal ile aynı
        app.update_installer.cancel_download.assert_called_once()
        self.assertFalse(app._install_when_ready)
        app2 = _app()
        app2._install_when_ready = True
        app2._ready_update = {"version": "1.2.3", "path": "p"}
        APP._postpone_waiting_install(app2)  # paket hazırdı: Daha Sonra ile aynı
        self.assertFalse(app2._install_when_ready)
        self.assertEqual(app2.config.get("advanced", "declined_update_version"), "1.2.3")
        app2.active.clear()
        self.assertFalse(APP._resume_requested_install(app2))

    def test_chip_menu_entries(self):
        support.qt_app()
        app = _app()
        app.window = None
        # (gerçek uygulama QObject'tir; sahte nesnenin yöntemleri Qt'ye bağlanamaz)
        app._request_install_now, app._postpone_waiting_install, app.show_pending_update = mock.Mock(), mock.Mock(), mock.Mock()
        menu = APP._build_update_wait_menu(app)
        self.addCleanup(menu.deleteLater)
        self.assertEqual([a.text() for a in menu.actions() if not a.isSeparator()],
                         ["Şimdi Kur", "Kurulumu Ertele", "Ayrıntılar"])


class UpdateNowTest(_Env, unittest.TestCase):
    def test_declined_keeps_the_transfers_and_changes_nothing(self):
        dialog = FakeUpdateDialog()
        app = _app(dialog)
        ask = app._confirm_interrupt_transfers = mock.Mock(return_value=False)
        APP._request_install_now(app)
        ask.assert_called_once_with(dialog, 2)
        self.download.assert_not_called()
        self.install.assert_not_called()
        self.assertFalse(app._install_now)
        self.assertEqual(dialog.calls, [])

    def test_accepted_with_a_ready_package_installs_and_interrupts_the_confirmed_transfers(self):
        dialog = FakeUpdateDialog()
        app = _app(dialog)
        app._install_when_ready = True
        app._ready_update = {"version": "1.2.3", "path": _ready_package(self)}
        app._confirm_interrupt_transfers = mock.Mock(return_value=True)
        APP._request_install_now(app)
        self.assertEqual(app._install_now_ids, frozenset({"a", "b"}))
        self.download.assert_not_called()  # hazır paket yeniden indirilmez
        self.run_timers()
        self.install.return_value.start.assert_called_once()
        self.assertEqual(app._update_phase, "installing")

    def test_accepted_while_downloading_installs_when_the_download_ends(self):
        app = _app(FakeUpdateDialog())
        app._confirm_interrupt_transfers = mock.Mock(return_value=True)
        APP._request_install_now(app)
        self.download.return_value.start.assert_called_once()
        APP._on_download_complete(app, "C:/x/u.pkg")
        self.run_timers()
        self.install.return_value.start.assert_called_once()

    def test_a_transfer_started_after_the_confirmation_is_never_cut(self):
        dialog = FakeUpdateDialog()
        app = _app(dialog)
        app._confirm_interrupt_transfers = mock.Mock(return_value=True)
        APP._request_install_now(app)
        app.active.append(_transfer("c"))  # yeni gelen aktarım (onaylanmadı)
        APP._on_download_complete(app, "C:/x/u.pkg")
        self.run_timers()
        self.install.assert_not_called()
        self.assertFalse(app._install_now, "onay yeni aktarımı kapsamaz: aktarımlar bitince kurulur")
        self.assertTrue(app._install_when_ready)
        self.assertEqual(dialog.calls[-1], "waiting")

    def test_not_asked_when_the_app_cannot_install(self):
        dialog = FakeUpdateDialog()
        app = _app(dialog)
        app._confirm_interrupt_transfers = mock.Mock()
        with mock.patch.object(self_update, "check_writable", side_effect=self_update.PackageError("izin yok")):
            APP._request_install_now(app)
        app._confirm_interrupt_transfers.assert_not_called()
        self.assertEqual(dialog.calls[-1][0], "error")

    def test_no_transfers_left_means_no_question(self):
        app = _app(FakeUpdateDialog(), active=())
        app._confirm_interrupt_transfers = mock.Mock()
        APP._request_install_now(app)
        app._confirm_interrupt_transfers.assert_not_called()
        self.download.return_value.start.assert_called_once()


class NoInstallWhileBusyTest(_Env, unittest.TestCase):
    def test_every_install_path_waits_for_the_transfers(self):
        app = _app(FakeUpdateDialog())
        app._ready_update = {"version": "1.2.3", "path": _ready_package(self)}
        app.config.set("advanced", "auto_update_install", True)
        app.config.set("advanced", "auto_update_check", True)
        app._schedule_auto_update = lambda: None
        paths = {
            "start_installation": lambda: (setattr(app, "_update_phase", "downloading"), APP._start_installation(app)),
            "auto_install": lambda: APP._try_auto_update(app),
            "silent": lambda: (setattr(app, "update_dialog", None), APP._start_silent_update(app)),
            "mandatory_offer": lambda: APP._on_update_available(app, "1.2.4", "https://macik.com.tr/x", "", True, 10, "a" * 64),
            "accept": lambda: APP._on_dialog_update_accepted(app),
            "resume": lambda: APP._resume_requested_install(app),
            "declined_now": lambda: (setattr(app, "_confirm_interrupt_transfers", mock.Mock(return_value=False)),
                                     APP._request_install_now(app)),
        }
        for name, run in paths.items():
            with self.subTest(path=name):
                run()
                self.run_timers()
                self.install.assert_not_called()
                self.assertNotEqual(app._update_phase, "installing", name)
                app._update_phase = "idle"

    def test_the_balloon_click_only_opens_the_window(self):
        app = _app()
        app._notification_click = ("update", __import__("time").time())
        app.show_pending_update = mock.Mock()
        APP._on_tray_message_clicked(app)
        self.run_timers()
        app.show_pending_update.assert_called_once()
        self.install.assert_not_called()

    def test_quitting_with_a_waiting_install_does_not_install(self):
        app = _app()
        app._install_when_ready = True
        app._ready_update = {"version": "1.2.3", "path": "p"}
        app.download_thread = mock.Mock(isRunning=lambda: False)
        app_module._stop_update_threads(app)
        self.install.assert_not_called()


class BusyTimerTest(unittest.TestCase):
    def test_timer_runs_only_while_needed(self):
        from PyQt6.QtCore import QObject

        support.qt_app()

        class Holder(QObject):
            _busy_timer = None
            ticks = 0

            def _refresh_update_busy(self):
                self.ticks += 1

        app = Holder()
        APP._keep_busy_timer(app, True)
        self.assertTrue(app._busy_timer.isActive())
        self.assertEqual(app._busy_timer.interval(), 1000)
        app._busy_timer.timeout.emit()
        self.assertEqual(app.ticks, 1)
        APP._keep_busy_timer(app, False)
        self.assertFalse(app._busy_timer.isActive())
        app._busy_timer.deleteLater()


class ConfirmBoxTest(unittest.TestCase):
    """Gerçek onay kutusu (test kancasıyla, pencere açılmadan): metin doğru, varsayılan güvenli seçenek."""

    @classmethod
    def setUpClass(cls):
        cls.qt = support.qt_app()

    def tearDown(self):
        from src.gui.message_box import MessageBox
        MessageBox.set_test_hook(None)

    def test_text_and_safe_default(self):
        from src.gui.message_box import MessageBox

        seen = {}

        def hook(box):
            seen.update(title=box.windowTitle(), text=box.text(), default=box.defaultButton().text(),
                        buttons=[b.text() for b in box.buttons()])
            return None  # Esc

        MessageBox.set_test_hook(hook)
        app = _app()
        with mock.patch.object(app_module, "get_active_language", return_value="tr"):
            self.assertFalse(APP._confirm_interrupt_transfers(app, None, 2))
        self.assertEqual(seen["title"], "Aktarımlar Kesilsin mi?")
        self.assertIn("süren 2 aktarım yarıda kesilecek", seen["text"])
        self.assertIn("Yarım kalan dosyalar silinmez", seen["text"])
        self.assertEqual(seen["default"], "Vazgeç")
        self.assertEqual(set(seen["buttons"]), {"Kes ve Güncelle", "Vazgeç"})


class MainWindowChipTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = support.qt_app()

    def test_chip_and_title_tip(self):
        from src.gui.main_window import MainWindow

        w = MainWindow()
        self.addCleanup(w.deleteLater)
        w.set_update_available("1.2.3")
        self.assertTrue(w.update_wait_chip.isHidden())
        clicks = []
        w.update_wait_clicked.connect(lambda: clicks.append(1))
        w.set_update_waiting("Güncelleme hazır · aktarımlar bitince kurulacak")
        self.assertFalse(w.update_wait_chip.isHidden())
        self.assertEqual(w.update_wait_chip.text(), "↑  Güncelleme hazır · aktarımlar bitince kurulacak")
        self.assertIn("aktarımlar bitince kurulacak", w.title_bar.update_btn.toolTip())
        w.update_wait_chip.click()
        self.assertEqual(clicks, [1])
        w.set_update_waiting("")
        self.assertTrue(w.update_wait_chip.isHidden())
        self.assertNotIn("bitince", w.title_bar.update_btn.toolTip())


if __name__ == "__main__":
    unittest.main()
