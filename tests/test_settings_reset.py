"""Ayarlar > "Varsayılanlara Sıfırla": önce sorar, yalnızca FORMU doldurur; Kaydet'e kadar hiçbir şey yazılmaz.

Cihaz adı, ilk kurulum bayrağı ve "Açılışta Başlat" (Windows'un başlangıç kaydı) korunur; İptal her şeyi geri alır.
"""

import copy
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (ilk import: sandbox)

from PyQt6.QtCore import QEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

from src.utils.locales import t  # noqa: E402


class ResetToDefaultsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from src.utils.config import get_config

        self.addCleanup(lambda: QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete))
        self.config = get_config()
        snapshot = copy.deepcopy(self.config.config)

        def restore():
            self.config.config = snapshot
            self.config.save()

        self.addCleanup(restore)
        self.config.set("ui", "language", "tr")
        self.config.set("general", "device_name", "Benim Cihazim")
        self.config.set("general", "first_run", False)
        self.config.set("general", "start_minimized", False)
        self.config.set("general", "play_sounds", False)
        self.config.set("transfer", "max_concurrent_transfers", 7)
        self.config.set("transfer", "auto_open_file", True)
        self.config.set("ui", "accent", "green")
        self.config.set("advanced", "auto_update_install", False)
        for name, value in (("is_in_startup", True), ("add_to_startup", True), ("remove_from_startup", True)):
            patcher = mock.patch(f"src.utils.startup.{name}", return_value=value)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

        from src.gui.main_window import MainWindow
        from src.gui.settings import SettingsDialog

        self.window = MainWindow()
        self.addCleanup(self.window.deleteLater)
        self.dialog = SettingsDialog(self.window)
        self.addCleanup(self.dialog.deleteLater)
        self.before = copy.deepcopy(self.config.config)

    def _reset(self, answer: bool):
        with mock.patch("src.gui.trust_dialog.ask_confirm", return_value=answer) as ask:
            self.dialog.reset_btn.click()
        return ask

    def test_it_asks_first_with_the_custom_dialog_and_the_shared_wording(self):
        ask = self._reset(False)
        ask.assert_called_once()
        args = ask.call_args.args
        self.assertIs(args[0], self.dialog)
        self.assertEqual(args[1], "Varsayılanlara Sıfırla")
        self.assertEqual(args[2], t("reset_confirm_text", "tr"))
        self.assertEqual(self.dialog.reset_btn.text(), "Varsayılanlara Sıfırla")
        self.assertEqual(t("reset_defaults", "en"), "Reset to Defaults")

    def test_answering_no_leaves_the_form_alone(self):
        self._reset(False)
        self.assertEqual(self.dialog.max_concurrent_spin.value(), 7)
        self.assertFalse(self.dialog.start_minimized_check.isChecked())
        self.assertTrue(self.dialog.auto_start_check.isChecked())
        self.assertEqual(self.config.config, self.before)

    def test_answering_yes_fills_only_the_form(self):
        with mock.patch.object(self.config, "save") as save, mock.patch.object(self.config, "set") as setter:
            self._reset(True)
        save.assert_not_called()
        setter.assert_not_called()
        self.assertEqual(self.config.config, self.before, "Kaydet'e basılana kadar ayarlara dokunulmaz")
        self.add_to_startup.assert_not_called()
        self.remove_from_startup.assert_not_called()

        dialog = self.dialog
        self.assertEqual(dialog.max_concurrent_spin.value(), self.config.default("transfer", "max_concurrent_transfers"))
        self.assertEqual(dialog.start_minimized_check.isChecked(), self.config.default("general", "start_minimized"))
        self.assertEqual(dialog.sounds_check.isChecked(), self.config.default("general", "play_sounds"))
        self.assertEqual(dialog.auto_open_check.isChecked(), self.config.default("transfer", "auto_open_file"))
        self.assertEqual(dialog.auto_update_install.isChecked(), self.config.default("advanced", "auto_update_install"))
        self.assertEqual(dialog._accent_key, self.config.default("ui", "accent"))
        self.assertTrue(dialog.auto_start_check.isChecked(), "açılışta başlat olduğu gibi kalır")
        self.assertEqual(dialog.device_name_edit.text(), "Benim Cihazim", "cihaz adı korunur")

    def test_cancel_after_reset_changes_nothing(self):
        self._reset(True)
        self.dialog.reject()
        self.assertEqual(self.config.config, self.before)
        self.add_to_startup.assert_not_called()
        self.remove_from_startup.assert_not_called()

    def test_save_after_reset_writes_defaults_but_keeps_name_and_first_run(self):
        self._reset(True)
        self.dialog.save_btn.click()
        self.assertEqual(self.config.get("general", "device_name"), "Benim Cihazim")
        self.assertIs(self.config.get("general", "first_run"), False, "ilk kurulum yeniden açılmaz")
        self.assertEqual(self.config.get("transfer", "max_concurrent_transfers"),
                         self.config.default("transfer", "max_concurrent_transfers"))
        self.assertEqual(self.config.get("ui", "accent"), self.config.default("ui", "accent"))
        self.assertEqual(self.config.get("advanced", "auto_update_install"),
                         self.config.default("advanced", "auto_update_install"))

    def test_save_after_reset_keeps_start_at_login(self):
        # Önceden: sıfırla + Kaydet, Windows'un başlangıç kaydını da siliyordu (Açılışta Başlat kapanıyordu).
        self._reset(True)
        self.dialog.save_btn.click()
        self.remove_from_startup.assert_not_called()
        self.assertTrue(self.dialog.auto_start_check.isChecked())

    def test_save_after_reset_keeps_start_at_login_off_too(self):
        self.is_in_startup.return_value = False
        dialog = type(self.dialog)(self.window)
        self.addCleanup(dialog.deleteLater)
        with mock.patch("src.gui.trust_dialog.ask_confirm", return_value=True):
            dialog.reset_btn.click()
        self.assertFalse(dialog.auto_start_check.isChecked(), "kapalıysa kapalı kalır")
        dialog.save_btn.click()
        self.add_to_startup.assert_not_called()


class AccentDotTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_accent_dots_are_28_px(self):
        from src.gui.settings import AccentSwatch

        dot = AccentSwatch("blue", "#2196F3", "Mavi")
        self.addCleanup(dot.deleteLater)
        self.assertEqual((dot.width(), dot.height()), (28, 28))


if __name__ == "__main__":
    unittest.main()
