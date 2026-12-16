"""Ayarlar penceresi, Lumina 1.3 düzeni: her sayfaya kenar çubuğundan ulaşılır, eski ayarların hepsi yerinde ve
kaydediliyor, her ayar satırının kısa açıklaması var, sarılan açıklamalar kırpılmıyor (pencere en uzun sayfaya göre)."""

import copy
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (ilk import: sandbox)

from PyQt6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication, QLabel  # noqa: E402


def _settle():
    for _ in range(4):
        QCoreApplication.processEvents()


class SettingsLayoutTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from src.gui import palette
        from src.utils.config import get_config

        self.addCleanup(lambda: QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete))
        self.addCleanup(palette.set_accent_override, None)
        self.config = get_config()
        snapshot = copy.deepcopy(self.config.config)

        def restore():
            self.config.config = snapshot
            self.config.save()

        self.addCleanup(restore)
        self.config.set("ui", "language", "tr")
        self.config.set("ui", "theme", "dark")
        for name, value in (("is_in_startup", False), ("add_to_startup", True), ("remove_from_startup", True)):
            patcher = mock.patch(f"src.utils.startup.{name}", return_value=value)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

        from src.gui.main_window import MainWindow

        self.window = MainWindow()
        self.addCleanup(self.window.deleteLater)

    def _dialog(self, lang="tr", theme="dark"):
        from src.gui.settings import SettingsDialog

        self.config.set("ui", "language", lang)
        self.config.set("ui", "theme", theme)
        self.window.apply_theme(theme, "cyan")
        dialog = SettingsDialog(self.window)
        self.addCleanup(dialog.deleteLater)
        self.addCleanup(dialog.hide)
        return dialog

    def test_every_page_is_reachable_from_the_sidebar(self):
        dialog = self._dialog()
        dialog.show()
        _settle()
        self.assertEqual(len(dialog.nav_buttons), dialog.stack.count())
        for index in reversed(range(dialog.stack.count())):  # sondan başa: ilk sayfa zaten açık
            dialog.nav_buttons[index].click()
            _settle()
            self.assertEqual(dialog.stack.currentIndex(), index)
            self.assertTrue(dialog.stack.widget(index).isVisible(), index)
            self.assertEqual([b.isChecked() for b in dialog.nav_buttons],
                             [i == index for i in range(dialog.stack.count())])
        self.assertEqual(dialog.stack.currentIndex(), 0)

    def test_every_setting_is_on_its_page(self):
        d = self._dialog()
        pages = {
            d.PAGE_GENERAL: (d.language_combo, d.auto_start_check, d.start_minimized_check, d.notifications_check,
                             d.sounds_check),
            d.PAGE_APPEARANCE: (d.theme_combo, d.accent_name_label, *d._accent_btns.values()),
            d.PAGE_TRANSFER: (d.download_folder_edit, d.browse_btn, d.auto_open_check, d.overwrite_check,
                              d.speed_limit_spin, d.max_concurrent_spin),
            d.PAGE_SECURITY: (d.encryption_check, d.accept_anyone_check, d.fingerprint_label, d.trusted_label,
                              d.clear_trusted_btn),
            d.PAGE_NETWORK: (d.device_name_edit, d.hostname_value, d.local_ip_value, d.port_spin, d.chunk_size_combo),
            d.PAGE_ADVANCED: (d.logging_check, d.log_level_combo, d.history_btn, d.clear_history_btn),
            d.PAGE_ABOUT: (d.auto_update_check, d.auto_update_install, d.check_update_btn, d.update_status,
                           d.update_open_btn, d.hero, d.link_site),
        }
        for index, widgets in pages.items():
            for widget in widgets:
                self.assertTrue(d.stack.widget(index).isAncestorOf(widget), (index, widget))
        self.assertEqual(len(d._accent_btns), 10)
        self.assertTrue(d.hostname_value.text())
        self.assertNotIn(":", d.fingerprint_label.text()[:4], "satırda yalnızca kimlik değeri")

    def test_every_setting_still_saves_to_its_old_key(self):
        d = self._dialog()
        d.device_name_edit.setText("Masaüstü")
        d.auto_start_check.setChecked(True)
        d.start_minimized_check.setChecked(False)
        d.notifications_check.setChecked(False)
        d.sounds_check.setChecked(False)
        d.download_folder_edit.setText(r"C:\Gelen")
        d.port_spin.setValue(40001)
        d.chunk_size_combo.setCurrentText("4 MB")
        d.speed_limit_spin.setValue(12)
        d.max_concurrent_spin.setValue(5)
        d.auto_open_check.setChecked(True)
        d.overwrite_check.setChecked(False)
        d.theme_combo.setCurrentIndex(2)
        d.language_combo.setCurrentIndex(d.language_combo.findData("en"))
        d._on_accent_chosen("rose")
        d.logging_check.setChecked(False)
        d.log_level_combo.setCurrentIndex(d.log_level_combo.findData("ERROR"))
        d.auto_update_install.setChecked(False)
        d.auto_update_check.setChecked(False)
        d.encryption_check.setChecked(False)
        d.accept_anyone_check.setChecked(True)
        with mock.patch("src.utils.logger.get_logger"):
            d.save_btn.click()
        self.add_to_startup.assert_called_once_with(minimized=False)
        get = self.config.get
        expected = {
            ("general", "device_name"): "Masaüstü", ("general", "auto_start"): True,
            ("general", "start_minimized"): False, ("general", "notifications_enabled"): False,
            ("general", "play_sounds"): False, ("transfer", "download_folder"): r"C:\Gelen",
            ("transfer", "port"): 40001, ("transfer", "chunk_size"): 4194304,
            ("transfer", "speed_limit"): 12 * 1048576, ("transfer", "max_concurrent_transfers"): 5,
            ("transfer", "auto_open_file"): True, ("transfer", "overwrite_existing"): False,
            ("ui", "theme"): "light", ("ui", "language"): "en", ("ui", "accent"): "rose",
            ("advanced", "enable_logging"): False, ("advanced", "log_level"): "ERROR",
            ("advanced", "auto_update_check"): False, ("advanced", "auto_update_install"): False,
            ("advanced", "encryption_enabled"): False, ("advanced", "accept_from_anyone"): True,
        }
        self.assertEqual({key: get(*key) for key in expected}, expected)

    def test_every_row_has_a_short_description_and_an_icon(self):
        from src.gui.settings_rows import CheckRow, SettingGroup, SettingRow

        for lang in ("tr", "en"):
            d = self._dialog(lang)
            rows = [row for group in d.findChildren(SettingGroup) if group is not d.features for row in group.rows]
            self.assertGreaterEqual(len(rows), 24)
            for row in rows:
                if isinstance(row, CheckRow):
                    if row.checkbox is d.auto_update_check:
                        continue  # iki güncelleme kutusunun ortak açıklaması "Otomatik Kur" satırında
                    self.assertTrue(row.lbl_desc and row.lbl_desc.text().strip(), (lang, row.checkbox.text()))
                elif isinstance(row, SettingRow):
                    self.assertTrue(row.lbl_desc and row.lbl_desc.text().strip(), (lang, row.lbl_title.text()))
                    pixmap = row.icon_label.pixmap()
                    self.assertFalse(pixmap is None or pixmap.isNull(), (lang, row.lbl_title.text()))

    def test_wrapped_descriptions_are_not_clipped_on_any_page(self):
        for lang in ("tr", "en"):
            for theme in ("dark", "light"):
                d = self._dialog(lang, theme)
                d.show()
                for index in range(d.stack.count()):
                    d._switch_tab(index)
                    _settle()
                    for label in d.stack.widget(index).findChildren(QLabel):
                        if label.isVisible() and label.wordWrap() and label.text():
                            self.assertGreaterEqual(label.height(), label.heightForWidth(label.width()),
                                                    (lang, theme, index, label.text()))
                d.hide()

    def test_window_fits_a_150_percent_full_hd_screen(self):
        """1920x1080 ekranda %150 ölçek = 1280x720 mantıksal piksel; görev çubuğu düşünce ~680 kalır."""
        for lang in ("tr", "en"):
            d = self._dialog(lang)
            d.prepare_content()
            self.assertLessEqual(d.height(), 680, lang)
            self.assertLessEqual(d.width(), 1200, lang)


if __name__ == "__main__":
    unittest.main()
