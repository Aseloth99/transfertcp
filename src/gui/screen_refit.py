"""Ekran yapılandırması değişince pencereyi yeni ekrana yeniden oturtur (Lumina `frameless.py` ile aynı kurallar;
MediaCompressor / TransferTCP / FlexiKey'de bayt bayt aynı dosya, yalnızca PyQt6'ya bağlı).

Eski hata: Windows'ta "Bu ekranları genişlet" seçilip 15 saniyelik "Değişiklikleri koru" sorusu zaman aşımına uğrayınca
ekran düzeni geri döndü; pencere yeni geometriye/ölçeğe oturmadı: kırpık ve kaymış çizildi, araç çubuğunun sağı kesildi,
eski bölgede masaüstü duvar kâğıdı göründü. Qt de Windows da pencereyi ekran değişince kendiliğinden yeni ekrana
yerleştirmez; yuvarlak köşe maskesi de eski ölçekte kalır.

Kullanım (pencereyi alt sınıflamadan; olay süzgeci ile bağlanır):

    self.screen_refitter = ScreenRefitter(self, after_refit=self._after_screen_refit)

Olaylar (ekran eklendi/çıkarıldı, birincil ekran değişti, ekranın geometrisi / çalışma alanı / ölçeği değişti, pencere
başka ekrana geçti, aygıt piksel oranı değişti) SCREEN_REFIT_MS sessizlikten sonra TEK bir yeniden oturtmaya dönüşür:
  - büyütülmüş / tam ekran pencere bulunduğu ekranda yeniden kurulur (ekran olayı başına en çok bir kez, döngü olmaz);
  - normal pencere ekranlarda tamamen görünüyorsa dokunulmaz, değilse bulunduğu ekranın çalışma alanına alınır
    (ekranı kaybolduysa geri getirilir, büyükse küçültülür);
  - ardından `after_refit` (maske, yerleşim, önbellekler) çağrılır ve pencerenin tamamı yeniden çizdirilir.
Pencere gizliyken (tepside) ya da simge durumundayken gelen değişiklik, pencere yeniden gösterilince uygulanır.
"""

from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, QRect, Qt, QTimer
from PyQt6.QtGui import QGuiApplication, QRegion
from PyQt6.QtWidgets import QWidget

# RDP / ekran düzeni değişimi art arda birkaç olay yayar: sonuncusundan bu kadar sonra bir kez çalışılır
SCREEN_REFIT_MS = 250
# Hedefle aradaki bu kadarlık fark (mantıksal px) "zaten oturuyor" sayılır (yuvarlama payı; sonsuz döngü olmasın)
FIT_TOLERANCE = 2
# Büyütülmüş çerçevesiz pencere Windows'ta çalışma alanından çerçeve kalınlığı kadar taşar; bu pay normaldir
MAX_TOLERANCE = 24
_DPR_CHANGE = getattr(QEvent.Type, "DevicePixelRatioChange", None)


def roughly_fits(geom: QRect, target: QRect, tol: int) -> bool:
    """`geom` dört kenarıyla da `target`'a en çok `tol` px uzak mı?"""
    return (
        abs(geom.left() - target.left()) <= tol
        and abs(geom.top() - target.top()) <= tol
        and abs(geom.right() - target.right()) <= tol
        and abs(geom.bottom() - target.bottom()) <= tol
    )


def clamp_rect(geom: QRect, avail: QRect) -> QRect:
    """`geom`'u `avail` içine al: sığmıyorsa küçült, taşıyorsa içeri kaydır."""
    w = min(geom.width(), avail.width())
    h = min(geom.height(), avail.height())
    x = min(max(geom.x(), avail.x()), avail.x() + avail.width() - w)
    y = min(max(geom.y(), avail.y()), avail.y() + avail.height() - h)
    return QRect(x, y, w, h)


class ScreenRefitter(QObject):
    """Üst düzey bir pencereyi ekran değişimlerinde yeniden oturtur (bkz. modül açıklaması)."""

    def __init__(self, window: QWidget, after_refit=None, interval: int = SCREEN_REFIT_MS) -> None:
        super().__init__(window)
        self._window = window
        self._after_refit = after_refit
        self._screens_hooked = False
        self._screen_handle = None
        self.deferred = False        # ekran değişti ama pencere gizli/simge durumundaydı
        self.restore_check = False   # büyütülmüş/tam ekranken ekran değişti: normale dönünce konumu denetle
        self._state_cycle_ok = False  # ekran olayı başına durum en çok bir kez yeniden kurulur (döngü olmasın)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(interval)
        self.timer.timeout.connect(self.refit)
        window.installEventFilter(self)
        if window.isVisible():
            self.watch_screens()

    # ------------------------------------------------------------------ olaylar
    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self._window:
            kind = event.type()
            if kind == QEvent.Type.Show:
                self.watch_screens()
                if self.deferred:
                    self.timer.start()
            elif kind == QEvent.Type.WindowStateChange:
                self._on_state_change()
            elif kind == QEvent.Type.Resize:
                self._on_resize()
            elif _DPR_CHANGE is not None and kind == _DPR_CHANGE:
                self.schedule_screen_refit()
        return False

    def _on_state_change(self) -> None:
        window = self._window
        if window.isMinimized():
            return
        normal = not (window.isFullScreen() or window.isMaximized())
        if self.deferred or (self.restore_check and normal):
            self.timer.start()

    def _on_resize(self) -> None:
        # Ölçek değişince (WM_DPICHANGED) Windows tam ekran pencereyi eski mantıksal boyutunda bırakır: ekran sinyali
        # gelmese de yakala.
        window = self._window
        if window.isFullScreen() and self._screens_hooked:
            screen = self.fit_screen()
            if screen is not None and not roughly_fits(window.geometry(), screen.geometry(), FIT_TOLERANCE):
                self.timer.start()

    def watch_screens(self) -> None:
        app = QGuiApplication.instance()
        if app is None:
            return
        if not self._screens_hooked:
            self._screens_hooked = True
            app.screenAdded.connect(self._on_screen_added)
            app.screenRemoved.connect(self.schedule_screen_refit)
            app.primaryScreenChanged.connect(self.schedule_screen_refit)
            for screen in app.screens():
                self._watch_screen(screen)
        handle = self._window.windowHandle()
        if handle is not None and handle is not self._screen_handle:
            self._screen_handle = handle
            handle.screenChanged.connect(self.schedule_screen_refit)

    def _watch_screen(self, screen) -> None:
        screen.geometryChanged.connect(self.schedule_screen_refit)
        screen.availableGeometryChanged.connect(self.schedule_screen_refit)
        screen.logicalDotsPerInchChanged.connect(self.schedule_screen_refit)

    def _on_screen_added(self, screen) -> None:
        self._watch_screen(screen)
        self.schedule_screen_refit()

    def schedule_screen_refit(self, *_args) -> None:
        """Ekran değişti: olaylar durulunca (SCREEN_REFIT_MS) pencereyi yeniden oturt (art arda gelenler tek sefer)."""
        self._state_cycle_ok = True
        self.timer.start()

    # ------------------------------------------------------------------ yeniden oturtma
    def fit_screen(self):
        window = self._window
        return (
            QGuiApplication.screenAt(window.geometry().center())
            or window.screen()
            or QGuiApplication.primaryScreen()
        )

    def refit(self) -> None:
        """Pencere durumunu (tam ekran / büyütülmüş / normal) bulunduğu ekranın GÜNCEL geometrisine yeniden uygula."""
        window = self._window
        if not window.isVisible() or window.isMinimized():
            self.deferred = True  # tepsiden/simge durumundan dönünce uygulanır
            return
        self.deferred = False
        screen = self.fit_screen()
        if screen is None:
            return
        if window.isFullScreen():
            self.restore_check = True  # işletim sisteminin sakladığı normal konum eski ekrana göre
            self._refit_fullscreen(screen.geometry())
        elif window.isMaximized():
            self.restore_check = True
            if not roughly_fits(window.geometry(), screen.availableGeometry(), MAX_TOLERANCE) and self._state_cycle_ok:
                self._state_cycle_ok = False
                window.showNormal()
                window.showMaximized()
        else:
            self.restore_check = False
            self.keep_on_screen(screen)
        self._state_cycle_ok = False
        layout = window.layout()
        if layout is not None:
            layout.invalidate()
            layout.activate()
        if self._after_refit is not None:
            self._after_refit()
        self.force_full_repaint()

    def _refit_fullscreen(self, target: QRect) -> None:
        window = self._window
        if roughly_fits(window.geometry(), target, FIT_TOLERANCE):
            return
        # QWidget.setGeometry tam ekran durumunu siler; yerel pencereye ver: durum korunur
        handle = window.windowHandle()
        if handle is not None:
            handle.setGeometry(target)
        if not roughly_fits(window.geometry(), target, FIT_TOLERANCE) and self._state_cycle_ok:
            self._state_cycle_ok = False  # platform geometri vermedi: tam ekranı bu ekranda bir kez yeniden kur
            window.setWindowState(window.windowState() & ~Qt.WindowState.WindowFullScreen)
            window.showFullScreen()

    def keep_on_screen(self, screen) -> None:
        """Normal pencere: ekranlarda tamamen görünüyorsa dokunma (birden çok ekrana yayılmış olabilir), değilse
        bulunduğu ekranın çalışma alanına al (ekranı kaybolduysa geri gelir, büyükse küçülür)."""
        window = self._window
        geom = window.geometry()
        visible = QRegion()
        for each in QGuiApplication.screens():
            visible = visible.united(QRegion(each.availableGeometry()))
        if QRegion(geom).subtracted(visible).isEmpty():
            return
        target = clamp_rect(geom, screen.availableGeometry())
        if target != geom:
            window.setGeometry(target)

    def force_full_repaint(self) -> None:
        """Pencerenin tamamını yeniden çizdir: eski ölçekten kalan kare / duvar kâğıdı bölgesi kalmasın."""
        window = self._window
        window.update()
        if QGuiApplication.platformName() != "windows":
            return
        handle = window.windowHandle()
        if handle is None:
            return
        try:
            import ctypes

            rdw_invalidate, rdw_allchildren, rdw_frame = 0x0001, 0x0080, 0x0400
            ctypes.windll.user32.RedrawWindow(
                ctypes.c_void_p(int(handle.winId())), None, None, rdw_invalidate | rdw_allchildren | rdw_frame
            )
        except Exception:
            pass
