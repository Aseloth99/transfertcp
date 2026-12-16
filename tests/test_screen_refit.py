"""Ekran düzeni değişince ana pencere yeniden oturur (Lumina `test_screen_refit` ile aynı senaryolar).

Kullanıcı bildirimi: Windows'ta "Bu ekranları genişlet" seçildi, 15 saniyelik soru zaman aşımına uğrayınca düzen geri
döndü; pencere kırpık ve kaymış kaldı (araç çubuğunun sağı kesik, eski bölgede duvar kâğıdı). Ekran açmaz (offscreen).
"""

import contextlib
import copy
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import support  # noqa: E402,F401  (ilk import: sandbox)

from PyQt6.QtCore import QCoreApplication, QEvent, QRect, Qt  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402


def _make_window(case):
    from src.utils.config import get_config

    config = get_config()
    snapshot = copy.deepcopy(config.config)
    patchers = [mock.patch(f"src.utils.startup.{name}", return_value=value)
                for name, value in (("is_in_startup", False), ("add_to_startup", True), ("remove_from_startup", True))]
    for patcher in patchers:
        patcher.start()

    def restore():
        for patcher in patchers:
            patcher.stop()
        config.config = snapshot
        config.save()

    unittest.addModuleCleanup(restore)
    from src.gui.main_window import MainWindow

    return MainWindow()


@contextlib.contextmanager
def _mask_spy(win):
    with mock.patch.object(win.title_bar, "refresh_window_state", wraps=win.title_bar.refresh_window_state) as spy:
        yield spy


def _assert_mask_rebuilt(case, win, spy):
    spy.assert_called()  # başlık düğmeleri ve boyut tutamacı yeni boyuta göre yerleşir
    grip = getattr(win, "size_grip", None) or getattr(win, "_size_grip", None)
    if grip is not None and grip.isVisible():
        box = QRect(grip.mapTo(win, grip.rect().topLeft()), grip.size())
        case.assertTrue(win.rect().contains(box), box)


class _FakeScreen:
    def __init__(self, geo: QRect, avail: QRect | None = None) -> None:
        self._geo = QRect(geo)
        self._avail = QRect(avail if avail is not None else geo)

    def geometry(self) -> QRect:
        return QRect(self._geo)

    def availableGeometry(self) -> QRect:  # noqa: N802
        return QRect(self._avail)


def _pump() -> None:
    for _ in range(5):
        QCoreApplication.processEvents()


# 1920x1080 ekran; %150 ölçekte 1280x720 mantıksal (görev çubuğuyla 680): offscreen platformun 800x600'lük ekranı yerine
FHD = _FakeScreen(QRect(0, 0, 1920, 1080), QRect(0, 0, 1920, 1040))
FHD_150 = _FakeScreen(QRect(0, 0, 1280, 720), QRect(0, 0, 1280, 680))


class HelperTests(unittest.TestCase):
    def test_roughly_fits(self) -> None:
        from src.gui.screen_refit import roughly_fits

        target = QRect(0, 0, 1920, 1080)
        self.assertTrue(roughly_fits(QRect(0, 0, 1920, 1080), target, 2))
        self.assertTrue(roughly_fits(QRect(-8, -8, 1936, 1096), target, 24), "büyütülmüş çerçeve taşması normal")
        self.assertFalse(roughly_fits(QRect(0, 0, 1280, 720), target, 2))

    def test_clamp_rect(self) -> None:
        from src.gui.screen_refit import clamp_rect

        avail = QRect(0, 0, 1280, 680)
        self.assertEqual(clamp_rect(QRect(100, 100, 600, 400), avail), QRect(100, 100, 600, 400))
        self.assertEqual(clamp_rect(QRect(3000, 2000, 600, 400), avail), QRect(680, 280, 600, 400))
        self.assertEqual(clamp_rect(QRect(-500, -50, 2000, 1500), avail), avail)
        self.assertEqual(clamp_rect(QRect(0, 0, 400, 300), QRect(-1920, 0, 1920, 1040)), QRect(-400, 0, 400, 300))


class ScreenRefitTests(unittest.TestCase):
    """Ekran düzeni değişince (ekran kayboldu / ölçek değişti / çalışma alanı değişti) ana pencere yeniden oturur.

    Kullanıcının bildirdiği hata: "Bu ekranları genişlet" -> 15 sn sonra geri dönüş; pencere kırpık ve kaymış kaldı.
    Ekran açmaz (offscreen); offscreen'in tek 800x600 ekranı yerine ekranlar sahte nesnelerle taklit edilir."""

    START = QRect(40, 40, 900, 640)

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.win = _make_window(cls)
        cls.win.setGeometry(cls.START)
        cls.win.show()
        _pump()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.win.screen_refitter.timer.stop()
        cls.win.hide()
        cls.win.deleteLater()
        _pump()

    def setUp(self) -> None:
        self.refitter = self.win.screen_refitter
        self.addCleanup(self._reset)
        # tüm ekranlar = sahte FHD ekran (kaybolan ikinci ekran artık listede yok)
        patcher = mock.patch("src.gui.screen_refit.QGuiApplication.screens", return_value=[FHD])
        patcher.start()
        self.addCleanup(patcher.stop)

    def _reset(self) -> None:
        w = self.win
        r = w.screen_refitter
        r.timer.stop()
        if not w.isVisible():
            w.show()
        if w.windowState() & (Qt.WindowState.WindowMaximized | Qt.WindowState.WindowFullScreen | Qt.WindowState.WindowMinimized):
            w.showNormal()
        _pump()
        r.timer.stop()
        r.deferred = False
        r.restore_check = False
        r._state_cycle_ok = False
        w.setGeometry(self.START)
        _pump()

    def _wait(self) -> None:
        QTest.qWait(self.refitter.timer.interval() + 250)

    def test_screen_signals_are_watched_and_debounced(self) -> None:
        """Ekran düzeni değişimi art arda birçok olay yayar: hepsi tek bir yeniden oturtmaya dönüşmeli."""
        screen = self.win.screen() or QApplication.primaryScreen()
        with mock.patch.object(self.refitter, "_after_refit") as after:
            screen.geometryChanged.emit(screen.geometry())
            screen.availableGeometryChanged.emit(screen.availableGeometry())
            screen.logicalDotsPerInchChanged.emit(144.0)
            self.app.primaryScreenChanged.emit(screen)
            self.app.screenRemoved.emit(screen)
            self.win.windowHandle().screenChanged.emit(screen)
            self.assertTrue(self.refitter.timer.isActive())
            after.assert_not_called()
            self._wait()
            self.assertEqual(after.call_count, 1)

    def test_window_left_on_a_vanished_screen_comes_back(self) -> None:
        """Genişletilen ikinci ekran (x >= 1920) geri alınınca pencere orada kalmıyor, görünür ekrana geliyor."""
        w = self.win
        w.setGeometry(2100, 120, 900, 640)
        _pump()
        with mock.patch.object(self.refitter, "fit_screen", return_value=FHD):
            self.app.screenRemoved.emit(w.screen() or QApplication.primaryScreen())
            self._wait()
        self.assertTrue(FHD.availableGeometry().contains(w.geometry()), w.geometry())
        self.assertEqual((w.width(), w.height()), (900, 640), "boyut korunur, yalnızca konum düzelir")

    def test_dpi_change_fits_an_oversized_window_and_rebuilds_the_mask(self) -> None:
        """Ölçek %100 -> %150: pencere çalışma alanından büyük ve kısmen dışarıda kalmıştı; sığdırılır ve yuvarlak köşe
        maskesi yeni ölçekte yeniden kurulur (eski maske pencereyi kırpık gösteriyordu)."""
        w = self.win
        w.setGeometry(-100, -60, 1500, 900)
        _pump()
        screen = w.screen() or QApplication.primaryScreen()
        with mock.patch.object(self.refitter, "fit_screen", return_value=FHD_150), \
                mock.patch("src.gui.screen_refit.QGuiApplication.screens", return_value=[FHD_150]), \
                _mask_spy(w) as spy:
            screen.logicalDotsPerInchChanged.emit(144.0)
            self._wait()
        self.assertTrue(FHD_150.availableGeometry().contains(w.geometry()), w.geometry())
        _assert_mask_rebuilt(self, w, spy)

    def test_device_pixel_ratio_event_schedules_a_refit(self) -> None:
        kind = getattr(QEvent.Type, "DevicePixelRatioChange", None)
        if kind is None:
            self.skipTest("Qt < 6.6")
        QApplication.sendEvent(self.win, QEvent(kind))
        self.assertTrue(self.refitter.timer.isActive())

    def test_maximized_window_is_rebuilt_once_on_the_new_work_area(self) -> None:
        w = self.win
        w.showMaximized()
        _pump()
        self.assertTrue(w.isMaximized())
        with mock.patch.object(w, "showMaximized", wraps=w.showMaximized) as show_max:
            self.refitter._state_cycle_ok = True
            with mock.patch.object(self.refitter, "fit_screen", return_value=_FakeScreen(w.geometry())):
                self.refitter.refit()  # zaten çalışma alanına oturuyor: dokunma
            self.assertEqual(show_max.call_count, 0)
            moved = _FakeScreen(QRect(0, 0, 3000, 2000), QRect(1000, 600, 1500, 1000))
            self.refitter._state_cycle_ok = True
            with mock.patch.object(self.refitter, "fit_screen", return_value=moved):
                self.refitter.refit()
                _pump()
                self.refitter.refit()  # yeni ekran olayı yok: yeniden kurma döngüsü olmamalı
                _pump()
            self.assertEqual(show_max.call_count, 1)
        self.assertTrue(w.isMaximized())
        self.assertTrue(self.refitter.restore_check, "normale dönünce konum yeni ekrana göre denetlenir")

    def test_restoring_after_a_change_while_maximized_checks_the_position(self) -> None:
        w = self.win
        w.showMaximized()
        _pump()
        self.refitter.refit()
        self.assertTrue(self.refitter.restore_check)
        self.refitter.timer.stop()
        with mock.patch.object(self.refitter, "keep_on_screen") as keep:
            w.showNormal()
            self._wait()
            keep.assert_called()
        self.assertFalse(self.refitter.restore_check)

    def test_visible_normal_window_is_not_moved(self) -> None:
        w = self.win
        before = QRect(w.geometry())
        self.refitter.refit()
        _pump()
        self.assertEqual(w.geometry(), before)

    def test_hidden_window_defers_the_refit_until_shown(self) -> None:
        """Tepsideyken ekran değişirse pencere gösterilince yeni ekrana oturur."""
        w = self.win
        w.hide()
        _pump()
        with mock.patch.object(self.refitter, "_after_refit") as after:
            self.refitter.refit()
            after.assert_not_called()
            self.assertTrue(self.refitter.deferred)
            w.show()
            self._wait()
            after.assert_called_once()
        self.assertFalse(self.refitter.deferred)

    def test_refit_repaints_the_whole_window(self) -> None:
        with mock.patch.object(self.refitter, "force_full_repaint") as repaint:
            self.refitter.refit()
        repaint.assert_called_once()


class TextViewRefitTests(unittest.TestCase):
    """Gelen metin penceresi (modsuz, açık kalabilir) de ekran değişince görünür alana döner."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.win = _make_window(cls)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.win.deleteLater()
        _pump()

    def test_modeless_text_view_comes_back_from_a_vanished_screen(self) -> None:
        from datetime import datetime

        from src.models.text_message import TextMessage
        from src.models.transfer import TransferDirection

        message = TextMessage("m1", "merhaba", "Pixel 8", "192.168.1.37", TransferDirection.RECEIVE,
                              datetime(2026, 12, 6, 21, 5))
        with mock.patch("src.gui.main_window.QApplication.alert"):
            view = self.win.open_text_view(message, modal=False)
        self.addCleanup(view.close)
        _pump()
        refitter = view.screen_refitter
        view.move(2400, 200)
        _pump()
        with mock.patch.object(refitter, "fit_screen", return_value=FHD), \
                mock.patch("src.gui.screen_refit.QGuiApplication.screens", return_value=[FHD]):
            self.app.screenRemoved.emit(view.screen() or QApplication.primaryScreen())
            QTest.qWait(refitter.timer.interval() + 250)
        self.assertTrue(FHD.availableGeometry().contains(view.geometry()), view.geometry())


if __name__ == "__main__":
    unittest.main()
