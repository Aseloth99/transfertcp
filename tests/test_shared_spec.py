"""Dört uygulamanın ortak ölçüleri (6 Aralık 2026 tutarlılık planı): pencere içi bildirim (toast), yazı ipuçlama,
günlük satırı biçimi, ortak bileşenlere bağlanan renk kancaları ve bildirim başlıkları."""

import logging
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (ilk import: sandbox)

from PyQt6.QtCore import QEvent  # noqa: E402
from PyQt6.QtGui import QFont  # noqa: E402
from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class _QtCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.addCleanup(lambda: QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete))


class ToastSpecTest(_QtCase):
    """Toast tek spec (MediaCompressor): ters renkli kapsül, 10 px köşe, 14/8/8/8 iç boşluk, 10 px aralık,
    10 pt gövde, 700 kalınlıkta eylem düğmesi (4/10 iç boşluk), vurgu kapsül zemininde okunur."""

    def test_colours_are_inverse_of_the_theme(self):
        from src.gui.palette import ACCENTS, _contrast, _mix
        from src.gui.widgets.inline_toast import _colors

        for dark, bg, text in ((True, "#ececec", "#1a1a1a"), (False, "#2b2b2b", "#f2f2f2")):
            for key, spec in ACCENTS.items():
                colors = _colors(dark, spec)
                self.assertEqual((colors["bg"], colors["text"]), (bg, text), (dark, key))
                self.assertEqual(colors["border"], _mix(bg, text, 0.14))
                self.assertEqual(colors["hover"], _mix(bg, text, 0.10))
                self.assertGreaterEqual(_contrast(colors["action"], bg), 4.5, (dark, key))
                for tone in ("ok", "err", "warn"):
                    self.assertGreaterEqual(_contrast(colors[tone], bg), 3.0, (dark, key, tone))

    def test_metrics(self):
        from src.gui.widgets.inline_toast import InlineToast

        host = QWidget()
        self.addCleanup(host.deleteLater)
        host.resize(600, 400)
        toast = InlineToast(host)
        margins = toast.layout().contentsMargins()
        self.assertEqual((margins.left(), margins.top(), margins.right(), margins.bottom()), (14, 8, 8, 8))
        self.assertEqual(toast.layout().spacing(), 10)
        sheet = " ".join(toast.styleSheet().split())
        self.assertIn("border-radius: 10px;", sheet)
        self.assertRegex(sheet, r"QLabel#inlineToastText \{[^}]*font-size: 10pt;")
        self.assertRegex(sheet, r"QPushButton#inlineToastAction \{[^}]*font-weight: 700;[^}]*padding: 4px 10px;")
        toast.show_message("Kopyalandı", 1500, "ok", "Geri Al", lambda: None)
        self.assertEqual((toast.text(), toast.action_text(), toast.tone()), ("Kopyalandı", "Geri Al", "ok"))


class FontHintingTest(_QtCase):
    def test_app_font_is_10pt_with_vertical_hinting_and_antialiasing(self):
        from src.gui.main_window import MainWindow

        window = MainWindow()
        self.addCleanup(window.deleteLater)
        for theme in ("dark", "light"):
            window.apply_theme(theme)
            font = QApplication.instance().font()
            self.assertEqual(font.pointSizeF(), 10.0, theme)
            self.assertEqual(font.hintingPreference(), QFont.HintingPreference.PreferVerticalHinting, theme)
            self.assertEqual(font.styleStrategy(), QFont.StyleStrategy.PreferAntialias, theme)


class SharedHooksTest(_QtCase):
    def test_install_connects_the_accent_text_and_the_combo_arrow(self):
        from src.gui import message_box, palette
        from src.gui.widgets import update_check_ui

        saved_cfg, saved_accent = dict(message_box._CFG), update_check_ui._ACCENT_TEXT

        def restore():
            message_box._CFG.update(saved_cfg)
            update_check_ui._ACCENT_TEXT = saved_accent

        self.addCleanup(restore)
        palette.install_message_box()
        self.assertIs(update_check_ui._ACCENT_TEXT, palette.update_accent_text)
        self.assertIs(message_box._CFG["combo_arrow"], palette.combo_arrow_qss)

    def test_accent_text_is_readable_on_the_settings_card_for_every_accent(self):
        from src.gui import palette

        self.addCleanup(palette.set_accent_override, None)
        for key in palette.ACCENTS:
            palette.set_accent_override(key)
            for dark in (True, False):
                color = palette.update_accent_text(dark)
                self.assertRegex(color, r"^#[0-9a-fA-F]{6}$")
                ground = palette.CARD_BG["dark" if dark else "light"]
                self.assertGreaterEqual(palette._contrast(color, ground), 4.5, (key, dark))

    def test_combo_arrow_rule_uses_the_shared_chevron(self):
        from src.gui import palette

        rule = " ".join(palette.combo_arrow_qss("QComboBox#mb_input", "#9e9e9e").split())
        self.assertIn("QComboBox#mb_input::drop-down {", rule)
        self.assertIn("width: 28px;", rule)
        self.assertRegex(rule, r'QComboBox#mb_input::down-arrow \{ image: url\("[^"]+\.png"\); width: 12px; height: 12px; \}')


class LogFormatTest(unittest.TestCase):
    def test_log_lines_have_time_level_message_and_do_not_propagate(self):
        from src.utils.logger import Logger

        with tempfile.TemporaryDirectory() as folder:
            logger = Logger(name="TransferTCP_fmt_test", log_dir=folder)
            try:
                self.assertFalse(logger.logger.propagate)
                handlers = [h for h in logger.logger.handlers if isinstance(h, logging.FileHandler)]
                self.assertEqual(len(handlers), 1)
                self.assertEqual(handlers[0].formatter._fmt, "%(asctime)s - %(levelname)s - %(message)s")
                self.assertEqual(handlers[0].formatter.datefmt, "%Y-%m-%d %H:%M:%S")
                self.assertEqual((handlers[0].maxBytes, handlers[0].backupCount), (10 * 1024 * 1024, 5))
                self.assertTrue(os.path.samefile(os.path.dirname(handlers[0].baseFilename), folder))
                logger.warning("deneme satırı")
                handlers[0].flush()
                with open(handlers[0].baseFilename, encoding="utf-8") as fh:
                    line = fh.read().strip()
                self.assertRegex(line, r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d - WARNING - deneme satırı$")
            finally:
                for handler in list(logger.logger.handlers):
                    handler.close()
                    logger.logger.removeHandler(handler)

    def test_default_log_folder_is_the_apps_own(self):
        from src.utils.paths import APP_ID, get_user_log_dir

        self.assertEqual(APP_ID, "TransferTCP")
        self.assertIn("TransferTCP", get_user_log_dir(APP_ID))


class NotificationTitleTest(unittest.TestCase):
    def test_no_notification_uses_the_bare_app_name_as_its_title(self):
        """Bildirim başlığı olay adıdır ("Metin Alındı", "Güncelleme Kuruldu"…), uygulama adı değil."""
        with open(os.path.join(ROOT, "src", "app.py"), encoding="utf-8") as fh:
            source = fh.read()
        self.assertEqual(re.findall(r'SystemToast\.show\(\s*"', source), [])
        self.assertEqual(re.findall(r'show_message\(\s*"', source), [])
        for key in ("notify_update_installed", "notify_update_failed", "notify_text_received", "notify_folder_failed",
                    "trust_toast_title", "transfer_complete_title", "folder_transfer_complete_title"):
            self.assertIn(f't("{key}", lang)', source, key)


if __name__ == "__main__":
    unittest.main()
