"""Güncelleme deneyimi: pop-up yok; Ayarlar'da ve tepsinin en üstünde "Güncelle · vX"; kullanılmıyorken otomatik kurulum."""

import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401
from support import FakeConfig, make_update_app  # noqa: E402

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

import src.app as app_module  # noqa: E402
from src.gui.main_window import CustomTitleBar  # noqa: E402

APP = app_module.Application


class IdleRuleTest(unittest.TestCase):
    def test_truth_table(self):
        idle = APP.update_is_idle
        self.assertFalse(idle(1, False, False), "aktarım sürerken kurulmaz")
        self.assertFalse(idle(0, True, False), "pencere ekrandayken kurulmaz")
        self.assertFalse(idle(0, False, True), "açık bir diyalog varken kurulmaz")
        self.assertTrue(idle(0, False, False), "pencere gizli/simge durumundayken ve aktarım yokken uygun")


def make_app(**extra):
    """Gerçek güncelleme yöntemleri + kaydedici sahte çağrılar (`calls`)."""
    app = make_update_app(pending=False)
    app.calls = calls = []
    app.window.set_update_available = lambda v: calls.append(("pill", v))
    app.tray_icon = types.SimpleNamespace(
        set_update_available=lambda v, version="": calls.append(("tray", v, version)),
        show_message=lambda *a: calls.append(("balloon", a[1])) or True,
    )
    app._schedule_auto_update = lambda: calls.append(("schedule",))
    app._start_silent_update = lambda: calls.append(("silent",))
    app._notify_silent_failure = lambda m: calls.append(("failure", m))
    for k, v in extra.items():
        setattr(app, k, v)
    return app


def supported():
    return mock.patch.object(app_module, "unsupported_reason", return_value=None)


class OnUpdateAvailableTest(unittest.TestCase):
    def test_optional_update_shows_button_and_never_a_dialog(self):
        app = make_app()
        with mock.patch("src.gui.update_dialog.UpdateDialog", side_effect=AssertionError("pop-up açılmamalı")):
            APP._on_update_available(app, "1.2.3", "https://x", "notlar", False, 100, "ab")
        self.assertIn(("pill", "1.2.3"), app.calls)
        self.assertIn(("tray", True, "1.2.3"), app.calls, "tepsi satırı sürüm numarasını da alır")
        self.assertIn(("schedule",), app.calls)
        self.assertNotIn(("silent",), app.calls)
        self.assertEqual(app._pending_update["version"], "1.2.3")

    def test_mandatory_update_installs_in_background_when_no_transfer(self):
        app = make_app()
        APP._on_update_available(app, "2.0.0", "https://x", "", True, 100, "a" * 64)
        self.assertIn(("silent",), app.calls)

    def test_mandatory_update_without_a_sha256_is_never_installed_silently(self):
        """A1: sunucu SHA-256 vermediyse zorunlu güncelleme de kimse görmeden kurulmaz; düğmede/tepside bekler."""
        for checksum in ("", None, "ab", "zz" * 32):
            app = make_app()
            APP._on_update_available(app, "2.0.0", "https://x", "", True, 100, checksum)
            self.assertNotIn(("silent",), app.calls, checksum)
            self.assertIn(("pill", "2.0.0"), app.calls)
            self.assertIn(("tray", True, "2.0.0"), app.calls)
            self.assertIn(("schedule",), app.calls, "olağan (isteğe bağlı) yol: düğmeyle elle kurulabilir")
            self.assertEqual(app._pending_update["version"], "2.0.0")

    def test_the_silent_start_itself_refuses_a_package_without_a_sha256(self):
        """Son savunma hattı: hangi yoldan gelirse gelsin sessiz kurulum sağlama toplamı olmadan başlamaz."""
        for checksum, expect in (("", False), (None, False), ("ab", False), ("a" * 64, True)):
            app = make_update_app(mandatory=True, checksum=checksum)
            started = []
            app._start_update_download = lambda *a: started.append(a)
            with supported():
                APP._start_silent_update(app)
            self.assertEqual(bool(started), expect, checksum)
            self.assertEqual(app._silent_update, expect)

    def test_a_pending_mandatory_update_without_a_sha256_does_not_start_after_transfers(self):
        import inspect
        source = inspect.getsource(APP._handle_transfer_complete_gui)
        self.assertIn("update_info.get('is_mandatory', False) and update_has_checksum(update_info.get('checksum'))", source)

    def test_update_has_checksum(self):
        self.assertTrue(app_module.update_has_checksum("a" * 64))
        self.assertTrue(app_module.update_has_checksum("A" * 64))
        for bad in ("", None, "abc", "zz" * 32, 5):
            self.assertFalse(app_module.update_has_checksum(bad), bad)

    def test_mandatory_update_waits_for_running_transfers(self):
        app = make_app(transfer_manager=types.SimpleNamespace(get_active_transfers=lambda: [object()]))
        APP._on_update_available(app, "2.0.0", "https://x", "", True, 100, "a" * 64)
        self.assertNotIn(("silent",), app.calls)
        self.assertIn(("pill", "2.0.0"), app.calls)
        self.assertIsNotNone(app._pending_update)

    def test_a_newer_version_discards_the_stale_ready_package(self):
        app = make_app(_ready_update={"version": "1.2.3", "path": "p"})
        APP._on_update_available(app, "1.3.0", "https://x", "", False, 100, "ab")
        self.assertIsNone(app._ready_update, "eski sürümün indirilmiş paketi yeni sürüm diye kurulmasın")
        app.update_installer.cleanup.assert_called_once()

    def test_the_update_signal_carries_sizes_above_two_gigabytes(self):
        from src.utils.updater import UpdateChecker

        support.qt_app()
        seen = []
        checker = UpdateChecker()
        checker.update_available.connect(lambda *a: seen.append(a))
        checker.update_available.emit("1.2.3", "u", "", False, 5_000_000_000, "")
        self.assertEqual(seen[0][4], 5_000_000_000)


class AutoUpdateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app_ = QApplication.instance() or QApplication([])

    def _fake(self, *, enabled, idle, pending=True):
        app = make_app()
        app._pending_update = {"version": "1.2.3", "download_url": "u", "file_size": 1, "checksum": "a" * 64} if pending else None
        app._auto_update_enabled = lambda: enabled
        app._is_idle_for_update = lambda: idle
        return app

    def test_installs_only_when_enabled_idle_and_pending(self):
        for enabled, idle, pending, expect in (
            (True, True, True, True),
            (False, True, True, False),
            (True, False, True, False),
            (True, True, False, False),
        ):
            app = self._fake(enabled=enabled, idle=idle, pending=pending)
            with supported():
                APP._try_auto_update(app)
            self.assertEqual(("silent",) in app.calls, expect, (enabled, idle, pending))

    def test_update_without_a_checksum_is_never_installed_automatically(self):
        for checksum in ("", None, "abc", "zz" * 32):
            app = self._fake(enabled=True, idle=True)
            app._pending_update["checksum"] = checksum
            with supported():
                APP._try_auto_update(app)
            self.assertNotIn(("silent",), app.calls, checksum)

    def test_does_not_start_a_second_download(self):
        app = self._fake(enabled=True, idle=True)
        app.download_thread = types.SimpleNamespace(isRunning=lambda: True)
        with supported():
            APP._try_auto_update(app)
        self.assertNotIn(("silent",), app.calls)

    def test_a_declined_version_is_not_installed_automatically(self):
        """"Daha sonra" dedikten sonra otomatik kurulum o sürümü kurmaz; tepsi/düğme kalır."""
        app = self._fake(enabled=True, idle=True)
        app.config = FakeConfig(declined_update_version="1.2.3")
        with supported():
            APP._try_auto_update(app)
        self.assertNotIn(("silent",), app.calls)
        self.assertIsNotNone(app._pending_update)

    def test_a_newer_version_than_the_declined_one_is_installed_again(self):
        app = self._fake(enabled=True, idle=True)
        app.config = FakeConfig(declined_update_version="1.2.2")
        with supported():
            APP._try_auto_update(app)
        self.assertIn(("silent",), app.calls)

    def test_a_mandatory_update_ignores_the_declined_version(self):
        app = self._fake(enabled=True, idle=True)
        app._pending_update["is_mandatory"] = True
        app.config = FakeConfig(declined_update_version="1.2.3")
        with supported():
            APP._try_auto_update(app)
        self.assertIn(("silent",), app.calls)

    def test_running_from_source_never_installs_automatically(self):
        app = self._fake(enabled=True, idle=True)
        with mock.patch.object(app_module, "unsupported_reason", return_value="source"):
            APP._try_auto_update(app)
        self.assertNotIn(("silent",), app.calls)

    def test_scheduler_does_nothing_when_auto_install_is_off(self):
        app = make_app()
        app._auto_update_enabled = lambda: False
        APP._schedule_auto_update(app)
        self.assertIsNone(app._auto_update_timer)

    def test_enabled_needs_both_settings(self):
        for check, install, expect in ((True, True, True), (True, False, False), (False, True, False)):
            values = {"auto_update_check": check, "auto_update_install": install}
            app = types.SimpleNamespace(config=types.SimpleNamespace(get=lambda sec, key, default=None, v=values: v.get(key, default)))
            self.assertEqual(APP._auto_update_enabled(app), expect)

    def test_default_is_on(self):
        from src.utils.config import get_config

        self.assertIs(get_config().get("advanced", "auto_update_install", None), True)


class SilentFailureTest(unittest.TestCase):
    def test_background_download_failure_has_no_modal(self):
        app = make_app(_silent_update=True)
        with mock.patch.object(QMessageBox, "critical", side_effect=AssertionError("modal açılmamalı")):
            APP._on_download_failed(app, "ağ koptu")
        self.assertIn(("failure", "ağ koptu"), app.calls)
        self.assertFalse(app._silent_update)

    def test_background_install_failure_has_no_modal(self):
        app = make_app(_silent_update=True)
        with mock.patch.object(QMessageBox, "critical", side_effect=AssertionError("modal açılmamalı")):
            APP._on_install_failed(app, "izin yok")
        self.assertIn(("failure", "izin yok"), app.calls)

    def test_silent_download_is_postponed_without_modal_when_a_transfer_starts(self):
        app = make_app(_silent_update=True,
                       transfer_manager=types.SimpleNamespace(get_active_transfers=lambda: [object()]))
        with supported(), mock.patch.object(QMessageBox, "warning", side_effect=AssertionError("modal açılmamalı")):
            APP._start_update_download(app, "1.2.3", "https://x", 10, "")
        self.assertFalse(app._silent_update)

    def test_check_message_never_opens_a_box(self):
        app = make_app()
        with mock.patch.object(QMessageBox, "information", side_effect=AssertionError("pop-up")), \
             mock.patch.object(QMessageBox, "warning", side_effect=AssertionError("pop-up")):
            APP._on_update_check_message(app, "info", "başlık", "metin")
            APP._on_update_check_message(app, "warning", "başlık", "metin")


class SilentFailureBalloonTest(unittest.TestCase):
    """Sessiz hata bildirimi GERÇEK TrayIcon API'siyle (`show_message`) çalışmalı: eskiden var olmayan `showMessage`
    çağrılıyor, hata `except` ile yutuluyor ve bildirim hiç görünmüyordu; sahte `showMessage` testi gerçeği gizliyordu."""

    @classmethod
    def setUpClass(cls):
        cls.app_ = support.qt_app()

    def test_the_balloon_is_really_shown_through_the_tray_icon(self):
        from PyQt6.QtWidgets import QSystemTrayIcon
        from src.gui.tray_icon import TrayIcon
        from src.utils.locales import t

        tray = TrayIcon(lang="tr")
        self.assertFalse(hasattr(tray, "showMessage"), "TrayIcon'un showMessage'ı yok: show_message var")
        app = make_update_app(pending=False)
        app.tray_icon = tray
        with mock.patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True), \
             mock.patch.object(QSystemTrayIcon, "showMessage") as show, \
             mock.patch.object(app_module, "get_active_language", return_value="tr"):
            APP._notify_silent_failure(app, "ağ koptu")
        show.assert_called_once()
        title, message, icon = show.call_args.args[:3]
        self.assertEqual((title, message), ("Güncelleme Kurulamadı", t("update_auto_failed", "tr")),
                         "bildirim başlığı = olay adı")
        self.assertEqual(icon, QSystemTrayIcon.MessageIcon.Warning)
        self.assertTrue(any("ağ koptu" in e for e in app.logger.errors))

    def test_without_a_tray_the_fallback_toast_is_used(self):
        from src.gui.tray_icon import TrayIcon

        tray = TrayIcon(lang="tr")
        app = make_update_app(pending=False)
        app.tray_icon = tray
        with mock.patch.object(TrayIcon, "is_system_tray_available", staticmethod(lambda: False)), \
             mock.patch.object(app_module.SystemToast, "show") as toast, \
             mock.patch.object(app_module, "get_active_language", return_value="en"):
            APP._notify_silent_failure(app, "x")
        toast.assert_called_once()
        self.assertIn("update could not be completed", toast.call_args.args[1].lower())


class TrayUpdateRowTest(unittest.TestCase):
    """Tepsi menüsü: "Güncelle · v{sürüm}" EN ÜSTTE, kalın, yalnızca güncelleme bekliyorsa görünür; menü yeniden
    kurulsa da durum korunur (tepsi kapat-aç sonrası satır gizli kalıyordu)."""

    @classmethod
    def setUpClass(cls):
        cls.app_ = support.qt_app()

    def tray(self, lang="tr"):
        from src.gui.tray_icon import TrayIcon

        tray = TrayIcon(lang=lang)
        self.addCleanup(tray.menu.deleteLater)
        return tray

    def test_row_is_first_without_separators_and_hidden_until_an_update_is_pending(self):
        tray = self.tray()
        actions = tray.menu.actions()
        self.assertIs(actions[0], tray.update_action, "güncelleme satırı menünün EN ÜSTÜNDE")
        self.assertEqual([a for a in actions if a.isSeparator()], [], "tepsi menüsünde ayırıcı yok")
        self.assertFalse(hasattr(tray, "update_separator"))
        self.assertFalse(tray.update_action.isVisible())
        tray.set_update_available(True, "1.2.3")
        self.assertTrue(tray.update_action.isVisible())
        self.assertEqual([a for a in tray.menu.actions() if a.isSeparator()], [])
        tray.set_update_available(False)
        self.assertFalse(tray.update_action.isVisible())

    def test_text_is_bold_and_follows_the_language(self):
        tray = self.tray("tr")
        tray.set_update_available(True, "1.2.3")
        self.assertEqual(tray.update_action.text(), "Güncelle · v1.2.3")
        self.assertTrue(tray.update_action.font().bold())
        self.assertFalse(tray.update_action.icon().isNull(), "güncelleme ikonu")
        tray.retranslate("en")
        self.assertEqual(tray.update_action.text(), "Update · v1.2.3")
        tray.retranslate("tr")
        self.assertEqual(tray.update_action.text(), "Güncelle · v1.2.3")

    def test_the_old_bottom_row_is_gone(self):
        from src.utils.locales import LOCALES

        tray = self.tray()
        tray.set_update_available(True, "1.2.3")
        texts = [a.text() for a in tray.menu.actions()]
        self.assertFalse(any("Güncelleme mevcut" in x for x in texts))
        self.assertNotIn("update_available", LOCALES["tr"])
        self.assertIs(tray.menu.actions()[-1], tray.quit_action)

    def test_state_survives_a_menu_rebuild(self):
        tray = self.tray()
        tray.set_update_available(True, "1.2.3")
        tray._create_menu()  # menü sonradan (yeniden) kuruldu
        self.addCleanup(tray.menu.deleteLater)
        self.assertIs(tray.menu.actions()[0], tray.update_action)
        self.assertTrue(tray.update_action.isVisible())
        self.assertEqual(tray.update_action.text(), "Güncelle · v1.2.3")
        self.assertTrue(tray.menu.actions()[1].isVisible())

    def test_a_rebuild_keeps_the_externally_bound_state_sync(self):
        tray = self.tray()
        tray.sync_state = lambda: None
        marker = tray.sync_state
        tray._create_menu()
        self.addCleanup(tray.menu.deleteLater)
        self.assertIs(tray.sync_state, marker)

    def test_click_asks_for_the_update_window_and_never_installs(self):
        tray = self.tray()
        got = []
        tray.update_requested.connect(lambda: got.append("window"))
        tray.set_update_available(True, "1.2.3")
        tray.update_action.trigger()
        self.assertEqual(got, ["window"])

    def test_tooltip_follows_the_pending_update_and_language(self):
        tray = self.tray("tr")
        tray.set_update_available(True, "1.2.3")
        self.assertIn("1.2.3", tray.tray.toolTip())
        tray.retranslate("en")
        self.assertIn("Update available", tray.tray.toolTip())
        tray.set_update_available(False)
        self.assertEqual(tray.tray.toolTip(), "TransferTCP")

    def test_application_wires_the_tray_row_to_the_update_window(self):
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src", "app.py"), encoding="utf-8") as handle:
            source = handle.read()
        self.assertIn("self.tray_icon.update_requested.connect(self.show_pending_update)", source)


class _DialogStub(support.FakeUpdateDialog):
    """UpdateDialog yerine geçer: kurucu argümanlarını saklar, exec() hemen döner."""

    last = None

    def __init__(self, **kwargs):
        super().__init__()
        _DialogStub.last = self
        self.kwargs = kwargs
        self.connected = {}
        for name in ("update_accepted", "update_deferred", "update_cancelled", "update_backgrounded",
                     "install_now_requested"):
            setattr(self, name, types.SimpleNamespace(connect=lambda f, n=name: self.connected.setdefault(n, []).append(f)))

    def exec(self):
        self.calls.append("exec")
        return 0


class OpenDialogTest(unittest.TestCase):
    """Tepsiden açılan pencere ana pencere gizliyken de öne gelir; açıkken ikinci pencere açılmaz."""

    @classmethod
    def setUpClass(cls):
        cls.app_ = support.qt_app()

    def open(self, app):
        timers = []
        with mock.patch("src.gui.update_dialog.UpdateDialog", _DialogStub), \
             mock.patch.object(app_module.QTimer, "singleShot", lambda ms, fn: timers.append(fn)), \
             mock.patch.object(app_module, "get_active_language", return_value="tr"):
            APP._open_update_dialog(app)
        return timers

    def test_dialog_is_shown_with_size_and_brought_to_front_when_the_main_window_is_hidden(self):
        app = make_update_app(visible=False)
        timers = self.open(app)
        kwargs = _DialogStub.last.kwargs
        self.assertIsNone(kwargs["parent"], "ana pencere gizliyken diyalog ona bağlanmaz (kendi görev çubuğu düğmesi)")
        self.assertEqual(kwargs["file_size"], 1000)
        self.assertEqual(kwargs["version"], "1.2.3")
        self.assertIn("exec", _DialogStub.last.calls)
        self.assertIsNone(app.update_dialog, "kapanınca referans temizlenir")
        self.assertEqual(len(timers), 1, "öne getirme zamanlayıcısı kuruldu")
        timers[0]()
        self.assertIn("raise", _DialogStub.last.calls)
        self.assertIn("activate", _DialogStub.last.calls)

    def test_visible_main_window_becomes_the_parent(self):
        app = make_update_app(visible=True)
        self.open(app)
        self.assertIs(_DialogStub.last.kwargs["parent"], app.window)

    def test_second_request_raises_the_open_dialog_instead_of_opening_another(self):
        dialog = support.FakeUpdateDialog()
        app = make_update_app(dialog=dialog)
        with mock.patch("src.gui.update_dialog.UpdateDialog", side_effect=AssertionError("ikinci pencere açılmamalı")):
            APP._open_update_dialog(app)
        self.assertEqual(dialog.calls, ["raise", "activate"])

    def test_dialog_opened_during_a_background_download_shows_the_downloading_state(self):
        app = make_update_app()
        app._update_phase = "downloading"
        app._silent_update = True
        self.open(app)
        self.assertIn("downloading", _DialogStub.last.calls)
        self.assertFalse(app._silent_update, "katılan pencere: sonuç artık pencerede (ertelenme notu, satır içi hata)")

    def test_closing_and_cancelling_are_wired_to_different_handlers(self):
        app = make_update_app()
        self.open(app)
        wired = {name: [getattr(f, "__func__", f) for f in slots] for name, slots in _DialogStub.last.connected.items()}
        self.assertEqual(wired["update_backgrounded"], [APP._background_update_download])
        self.assertEqual(wired["update_cancelled"], [APP._cancel_update_download])


class TitleBarHasNoPillTest(unittest.TestCase):
    """Başlıkta yazılı "Güncelle · vX" hapı yok; yalnızca pencere düğmeleri boyutunda, yazısız küçük ↑ simgesi
    (bekleyen sürüm varken). Ayrıntılı düğme Ayarlar'da durur (FlexiKey gibi)."""

    @classmethod
    def setUpClass(cls):
        cls.app_ = QApplication.instance() or QApplication([])

    def test_title_bar_has_no_update_pill(self):
        from PyQt6.QtWidgets import QPushButton, QWidget

        parent = QWidget()
        parent.showMinimized = lambda: None
        bar = CustomTitleBar(parent)
        self.assertFalse(hasattr(bar, "set_update_available"))
        texts = [b.text() for b in bar.findChildren(QPushButton)]
        self.assertEqual(texts, ["", "", "", ""], "dört düğme de vektör işaretli; hiçbir düğmede yazı yok")
        self.assertTrue(bar.update_btn.isHidden(), "bekleyen sürüm yokken ↑ görünmez")
        bar.set_update_version("9.9.9")
        self.assertFalse(bar.update_btn.isHidden())
        self.assertEqual(bar.update_btn.text(), "")
        bar.update_btn.ensurePolished()
        bar.minimize_btn.ensurePolished()  # QSS en küçük/en büyük boyutu cilada uygulanır
        self.assertEqual(bar.update_btn.size(), bar.minimize_btn.size())
        self.assertFalse([b.text() for b in bar.findChildren(QPushButton) if "9.9.9" in b.text()])


class LocaleTest(unittest.TestCase):
    def test_shared_update_wording(self):
        """Dört uygulamada tek metin (D1/D2): durum satırı, pencere başlığı, düğmeler."""
        from src.utils.locales import t

        self.assertEqual(t("update_status_failed", "tr"), "Güncelleme kontrol edilemedi")
        self.assertEqual(t("update_status_failed", "en"), "Could not check for updates")
        self.assertEqual(t("update_status_current", "tr").format(version="1.2.3"), "Güncel · v1.2.3")
        self.assertEqual(t("update_status_current", "en").format(version="1.2.3"), "Up to date · v1.2.3")
        self.assertEqual(t("check_now", "en"), "Check for Updates")
        self.assertEqual(t("update_version_heading", "tr").format(version="1.2.3"), "TransferTCP Sürüm 1.2.3 Mevcut")
        self.assertEqual(t("update_version_heading", "en").format(version="1.2.3"), "TransferTCP Version 1.2.3 Available")
        self.assertEqual((t("update_now", "tr"), t("update_now", "en")), ("Şimdi Güncelle", "Update Now"))
        self.assertEqual((t("update_later", "tr"), t("update_notes", "tr")), ("Daha Sonra", "Sürüm Notları"))
        self.assertEqual(t("update_notes", "en"), "Release Notes")
        for key in ("update_retry", "retry"):
            self.assertEqual((t(key, "tr"), t(key, "en")), ("Tekrar Dene", "Try Again"), key)

    def test_shared_names_and_event_titles(self):
        """Tek ad (D7) + bildirim başlığı = olay adı (Title Case) + hata metinlerinde ünlem/yönetici önerisi yok (D8)."""
        from src.utils import locales
        from src.utils.locales import t

        self.assertEqual((t("start_minimized", "tr"), t("start_minimized", "en")),
                         ("Tepside Simge Durumunda Başlat", "Start Minimized to Tray"))
        self.assertEqual((t("show_notifications", "tr"), t("show_notifications", "en")),
                         ("Masaüstü Bildirimlerini Göster", "Show Desktop Notifications"))
        self.assertEqual((t("reset_defaults", "tr"), t("reset_defaults", "en")),
                         ("Varsayılanlara Sıfırla", "Reset to Defaults"))
        self.assertEqual(t("accent_orange", "en"), "Amber")
        titles = {"notify_update_installed": ("Güncelleme Kuruldu", "Update Installed"),
                  "notify_update_failed": ("Güncelleme Kurulamadı", "Update Failed"),
                  "notify_text_received": ("Metin Alındı", "Text Received"),
                  "notify_folder_failed": ("Klasör Transferi Başarısız", "Folder Transfer Failed"),
                  "trust_toast_title": ("Gelen Transfer İsteği", "Incoming Transfer Request"),
                  "transfer_complete_title": ("Transfer Tamamlandı", t("transfer_complete_title", "en")),
                  "folder_transfer_complete_title": ("Klasör Transferi Tamamlandı",
                                                     t("folder_transfer_complete_title", "en"))}
        for key, (tr, en) in titles.items():
            self.assertEqual((t(key, "tr"), t(key, "en")), (tr, en), key)
            for text in (tr, en):
                for word in text.split():
                    self.assertTrue(word[0].isupper(), (key, text))
        tables = locales.LOCALES
        checked = 0
        for lang in ("tr", "en"):
            for key, value in tables[lang].items():
                checked += 1
                self.assertNotIn("yönetici olarak", value.lower(), (lang, key))
                self.assertNotIn("as administrator", value.lower(), (lang, key))
                if any(mark in key for mark in ("fail", "error", "err_", "could_not", "unable")):
                    self.assertNotIn("!", value, (lang, key))
        self.assertGreater(checked, 400)
        for key in ("menu_send_file", "menu_send_folder", "menu_send_text", "context_send_file", "browse"):
            for lang in ("tr", "en"):
                self.assertTrue(t(key, lang).endswith("…"), (lang, key))

    def test_new_strings_exist_in_both_languages(self):
        from src.utils.locales import t

        for lang in ("tr", "en"):
            for key in ("update_pill", "update_pill_tip", "update_status_current",
                        "update_status_failed", "auto_update_install", "update_auto_failed", "check_now",
                        "tray_update_now", "update_size_line", "update_failed_inline", "update_retry",
                        "update_installed_toast", "update_no_write", "update_blocked_inline", "update_busy_inline",
                        "update_unsupported_source", "update_unsupported_os"):
                self.assertNotEqual(t(key, lang), key, (lang, key))
        self.assertEqual(t("check_now", "tr"), "Kontrol Et")
        self.assertEqual(t("tray_update_now", "tr").format(version="1.2.3"), "Güncelle · v1.2.3")
        self.assertEqual(t("tray_update_now", "en").format(version="1.2.3"), "Update · v1.2.3")
        self.assertEqual(t("update_size_line", "tr").format(size="40.0 MB"), "İndirme boyutu: 40.0 MB")
        self.assertEqual(t("update_size_line", "en").format(size="40.0 MB"), "Download size: 40.0 MB")
        self.assertEqual(t("update_failed_inline", "tr").format(error="x"), "Güncelleme tamamlanamadı: x")
        self.assertEqual(t("update_failed_inline", "en").format(error="x"), "The update could not be completed: x")
        self.assertEqual(t("update_retry", "tr"), "Tekrar Dene")
        self.assertEqual(t("update_installed_toast", "tr").format(app="TransferTCP", version="1.2.3"),
                         "TransferTCP v1.2.3 sürümüne güncellendi.")
        self.assertEqual(t("update_installed_toast", "en").format(app="TransferTCP", version="1.2.3"),
                         "TransferTCP was updated to v1.2.3.")

    def test_removed_popup_texts_are_gone(self):
        from src.utils.locales import LOCALES

        for key in ("update_cancel_title", "update_cancel_confirm", "update_blocked_title", "update_blocked_message",
                    "download_error_title", "download_error_message", "install_error_title", "install_error_message"):
            for lang in ("tr", "en"):
                self.assertNotIn(key, LOCALES[lang], f"{lang}: {key} (QMessageBox metni) kalkmalıydı")


class ManualCheckFailureTest(unittest.TestCase):
    """Elle denetim başarısızsa (çevrimdışı, bozuk yanıt) "Güncel" değil "Denetlenemedi" gösterilmeli."""

    @classmethod
    def setUpClass(cls):
        cls.app_ = QApplication.instance() or QApplication([])

    @staticmethod
    def _reply(body: bytes):
        response = mock.MagicMock()
        response.__enter__.return_value = response
        response.read.return_value = body
        return mock.Mock(return_value=response)

    def _settings_result(self, urlopen):
        """Gerçek denetim + ayarlar penceresinin sonuç mantığı: ((finish durumu, metin), [(düzey, ileti)])."""
        from src.gui.settings import SettingsDialog
        from src.utils.updater import UpdateChecker

        checker = UpdateChecker()
        dialog = types.SimpleNamespace(_check_failed=False, _checking_updates=True, lang="tr",
                                       update_check=mock.Mock(), _pending_update_version=lambda: "")
        messages = []

        def on_message(level, title, text):
            messages.append((level, text))
            SettingsDialog._on_check_message(dialog, level, title, text)

        checker.check_message.connect(on_message)
        with mock.patch("src.utils.updater.urllib.request.urlopen", urlopen), \
             mock.patch("src.utils.updater.get_active_language", return_value="tr"):
            checker._check_for_updates_sync(True)
        SettingsDialog._on_manual_update_done(dialog)
        return dialog.update_check.finish.call_args.args, messages

    def test_offline_and_broken_replies_report_could_not_check(self):
        import urllib.error
        from src.utils.locales import t

        for urlopen in (mock.Mock(side_effect=urllib.error.URLError("getaddrinfo failed")),
                        mock.Mock(side_effect=TimeoutError("timed out")),
                        self._reply(b"<html>not json"),
                        self._reply(b'{"updateAvailable": true}')):
            with self.subTest(urlopen=urlopen):
                result, messages = self._settings_result(urlopen)
                self.assertEqual(result, ("fail", t("update_status_failed", "tr")), "başarısız denetim 'Güncel' gösterdi")
                self.assertEqual(messages, [("warning", t("update_check_failed_msg", "tr"))])

    def test_up_to_date_reply_still_reports_current(self):
        (state, _text), messages = self._settings_result(self._reply(b'{"updateAvailable": false}'))
        self.assertEqual(state, "ok")
        self.assertEqual([level for level, _ in messages], ["info"])


if __name__ == "__main__":
    unittest.main()
