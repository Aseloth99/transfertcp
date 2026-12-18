"""Main application window"""

import threading
from PyQt6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
                            QPushButton, QFileDialog, QLabel,
                            QSplitter, QFrame, QMenu, QApplication,
                            QSizeGrip)
from PyQt6.QtCore import Qt, pyqtSignal, QEvent, QPoint, QRect
from PyQt6.QtGui import (QAction, QKeySequence, QDragEnterEvent, QDropEvent, QIcon,
                         QMouseEvent, QActionGroup, QCursor, QColor, QFont)
from os.path import exists, basename

from .device_list import DeviceListWidget
from .transfer_item import TransferListWidget
from .widgets.glyph_icons import glyph_color, glyph_icon
from .widgets.hover_fix import settle_after_menu
from .widgets.inline_toast import InlineToast
from .widgets.taskbar_progress import TaskbarProgress
from .widgets.plain_text import plain_label, plain_tip
from .widgets.tone import set_tone
from .widgets.title_glyphs import WINDOW_BUTTON_SIZE, TitleGlyphButton, update_ink
from .chrome_dialog import ChromeDialog
from .message_box import MessageBox
from .trust_dialog import plain_box
from .palette import (ACCENTS, DEFAULT_ACCENT, accent_color, accent_key, accent_label, accent_spec, is_dark,
                      nav_colors, set_accent_override)
from .settings import SettingsDialog
from .screen_refit import ScreenRefitter
from ..models.device import Device
from ..models.transfer import Transfer
from ..utils.helpers import format_bytes, get_asset_path
from ..utils.config import get_config
from ..utils.locales import get_active_language, t, language_choices, create_language_icon, install_qt_translations
from .icons import (
    theme_system_icon,
    theme_dark_icon,
    theme_light_icon,
    history_icon,
    globe_icon,
    folder_icon,
    settings_gear_icon,
    checkmark_png,
    chevron_png,
    menu_icon,
)


def _color_swatch_icon(hex_color: str) -> QIcon:
    from PyQt6.QtCore import QRectF
    from PyQt6.QtGui import QPixmap, QPainter, QColor, QPen
    pix = QPixmap(32, 32)  # 2x çözünürlük (yüksek DPI'da keskin); şekil diğer uygulamalarla aynı
    pix.fill(Qt.GlobalColor.transparent)
    pix.setDevicePixelRatio(2)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setBrush(QColor(hex_color))
    p.setPen(QPen(QColor(hex_color).darker(115), 1))
    p.drawRoundedRect(QRectF(1, 1, 14, 14), 4, 4)
    p.end()
    return QIcon(pix)


def clamp_to_screens(rect: QRect, screens: list, min_visible: int = 120) -> QRect:
    """Kayıtlı pencere dikdörtgenini görünür bir ekrana sığdırır (ekran çıkarıldıysa / çözünürlük küçüldüyse).

    `screens`: ekranların kullanılabilir alanları (QRect), ilki birincil ekran. Pencere en çok örtüştüğü ekrana
    taşınır; o ekranla örtüşmesi `min_visible` pikselden azsa birincil ekranın ortasına konur. Ekrandan büyükse küçülür."""
    if not screens:
        return QRect(rect)
    best, best_area = screens[0], -1
    for area in screens:
        inter = area.intersected(rect)
        size = 0 if inter.isEmpty() else inter.width() * inter.height()
        if size > best_area:
            best, best_area = area, size
    inter = best.intersected(rect)
    if inter.isEmpty() or inter.width() < min_visible or inter.height() < min_visible:
        best = screens[0]
        width, height = min(rect.width(), best.width()), min(rect.height(), best.height())
        return QRect(best.x() + (best.width() - width) // 2, best.y() + (best.height() - height) // 2, width, height)
    width, height = min(rect.width(), best.width()), min(rect.height(), best.height())
    x = min(max(rect.x(), best.x()), best.x() + best.width() - width)
    y = min(max(rect.y(), best.y()), best.y() + best.height() - height)  # başlık çubuğu ekranın üstünde kalmasın
    return QRect(x, y, width, height)


def refresh_shell_menu(lang: str) -> bool:
    """Sağ tık menüsü açıksa program yolunu ve yazıyı günceller (taşınabilir exe taşındıysa / dil değiştiyse).
    Kapalıysa ya da Windows değilse hiçbir şey yapmaz. Yeniden yazıldıysa True."""
    from ..utils import shell_menu
    if not shell_menu.supported():
        return False
    try:
        return shell_menu.ShellMenu().refresh(t("shell_menu_verb", lang))
    except Exception:  # noqa: BLE001 - kayıt defteri okunamazsa uygulama yine açılır
        return False


class _TextFanOut:
    """Bir metni birden çok cihaza sırayla gönderir (metin penceresinin arka plan işi). Başarısız olanlar sonraki
    denemede yeniden denenir; ulaşan cihaza ikinci kez gitmez. Her cihazın sonucu ayrı (geçmiş + durum satırı)."""

    def __init__(self, sender, targets: list, lang: str) -> None:
        self._sender = sender
        self._pending = list(targets)
        self._lang = lang
        self._results: list = []
        self._lock = threading.Lock()

    def send(self, text: str) -> str:
        from ..utils.error_text import localize_error

        results = []
        for device in list(self._pending):
            try:
                results.append((device, True, str(self._sender(device, text) or ""), ""))
            except Exception as error:  # noqa: BLE001 - cihaz başına sonuç
                results.append((device, False, "", str(error) or error.__class__.__name__))
        with self._lock:
            self._results = results
        self._pending = [d for d, ok, _mid, _err in results if not ok]
        if self._pending:
            raise RuntimeError("\n".join(f"{d.display_name}: {localize_error(err, self._lang)}"
                                          for d, ok, _mid, err in results if not ok))
        return ",".join(mid for _d, _ok, mid, _err in results)

    def take_results(self) -> list:
        with self._lock:
            results, self._results = self._results, []
        return results


class DropZone(QFrame):
    """Drag and drop zone for files"""
    
    files_dropped = pyqtSignal(list)  # list of file paths
    text_dropped = pyqtSignal(str)  # sürüklenen yazı ya da tarayıcıdan bağlantı: "Metin Gönder" dolu açılır

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(False)  # hedef cihaz hazır olunca açılır (set_target)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFrameShadow(QFrame.Shadow.Raised)
        self._setup_ui()
    
    def _setup_ui(self):
        """Setup UI"""
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.setSpacing(6)
        layout.setContentsMargins(12, 10, 12, 10)
        
        icon_label = QLabel()
        self.icon_label = icon_label
        icon_label.setFixedHeight(36)
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_label.setContentsMargins(0, 0, 0, 0)
        self.refresh_icon()
        
        self.text_label = QLabel(t("drag_drop_text", "tr").replace("\n", " "))
        self.text_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.text_label.setWordWrap(False)
        set_tone(self.text_label, "muted")
        self.text_label.setStyleSheet("font-size: 9pt; padding: 0px; margin: 0px;")
        self.text_label.setMinimumWidth(200)
        
        # Buttons container
        buttons_layout = QHBoxLayout()
        buttons_layout.setSpacing(8)
        buttons_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        
        self.select_btn = QPushButton(t("select_file", "tr"))
        self.select_btn.setMinimumWidth(100)
        self.select_btn.setMaximumWidth(120)
        self.select_btn.setProperty("class", "primary")
        
        self.select_folder_btn = QPushButton(t("select_folder", "tr"))
        self.select_folder_btn.setMinimumWidth(100)
        self.select_folder_btn.setMaximumWidth(120)
        self.select_folder_btn.setProperty("class", "primary")
        
        self.send_text_btn = QPushButton(t("send_text", "tr"))
        self.send_text_btn.setMinimumWidth(100)
        self.send_text_btn.setMaximumWidth(140)  # "Metin Gönder" diğer ikisinden uzun
        self.send_text_btn.setProperty("class", "primary")

        buttons_layout.addWidget(self.select_btn)
        buttons_layout.addWidget(self.select_folder_btn)
        buttons_layout.addWidget(self.send_text_btn)
        
        # Hedef cihaz satiri: dosyalarin kime gidecegi (ya da neden gonderilemeyecegi) birakma alaninda yazar
        self.target_label = plain_label(QLabel(""))  # cihaz adları karşıdan gelir: HTML yorumlanmaz
        self.target_label.setObjectName("dropTarget")
        self.target_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._targets: list = []
        self._target_lang = "tr"
        self.ready = False

        layout.addWidget(icon_label)
        layout.addWidget(self.text_label)
        layout.addLayout(buttons_layout)
        layout.addWidget(self.target_label)
        self.set_target(None)
        
        # Style will be applied from theme
        self._update_dropzone_style()
        
        self.setMinimumHeight(156)
        self.setMaximumHeight(184)

    def refresh_icon(self) -> None:
        """Yukleme simgesi tema rengine gore yeniden cizilir (emoji yerine vektor)."""
        app = QApplication.instance()
        dark = True if app is None or app.property("tt_dark") is None else bool(app.property("tt_dark"))
        self.icon_label.setPixmap(glyph_icon("upload", glyph_color(dark, "muted"), 34).pixmap(34, 34))

    def set_target(self, device, lang: str | None = None) -> None:
        """Tek hedef cihaz (ya da None): `set_targets` kısayolu."""
        self.set_targets([device] if device is not None else [], lang)

    def set_targets(self, devices, lang: str | None = None) -> None:
        """Seçili hedef cihaz(lar)ı gösterir; gönderilemeyecekse (cihaz yok / hepsi çevrimdışı) düğmeler pasif olur.
        Birden çok cihazda dosyalar çevrimiçi olanların hepsine gider; çevrimdışı olanlar atlanır (satırda yazar)."""
        if lang is not None:
            self._target_lang = lang
        lang = self._target_lang
        devices = [d for d in (devices or []) if d is not None]
        self._targets = devices
        online = [d for d in devices if d.is_online]
        if not devices:
            state, tone, text = "none", "warn", t("drop_target_none", lang)
        elif not online:
            state, tone = "offline", "err"
            text = (t("drop_target_offline", lang).format(name=devices[0].display_name) if len(devices) == 1
                    else t("drop_target_all_offline", lang).format(n=len(devices)))
        elif len(devices) == 1:
            device = devices[0]
            state, tone, text = "ready", "ok", t("drop_target_ready", lang).format(name=device.display_name, ip=device.ip)
        else:
            state, tone = "ready", "ok"
            names = ", ".join(d.display_name for d in online[:3]) + ("…" if len(online) > 3 else "")
            text = t("drop_target_many", lang).format(n=len(online), names=names)
            if len(online) < len(devices):
                text += " · " + t("drop_target_skipped", lang).format(n=len(devices) - len(online))
        self.target_label.setText(text)
        set_tone(self.target_label, tone)
        ready = state == "ready"
        self.ready = ready
        self.select_btn.setEnabled(ready)
        self.select_folder_btn.setEnabled(ready)
        self.send_text_btn.setEnabled(ready)
        # Gönderilemiyorsa diyalog açılmaz: düğmeler pasif, nedeni ipucunda ve hedef satırında yazar
        hint = "" if ready else plain_tip(text)
        for widget in (self.select_btn, self.select_folder_btn, self.send_text_btn, self):
            widget.setToolTip(hint)
        self.setAcceptDrops(ready)
        if self.property("target") != state:
            self.setProperty("target", state)
            self.style().unpolish(self)
            self.style().polish(self)

    def retranslate(self, lang: str = "tr"):
        self.text_label.setText(t("drop_zone_text", lang).replace("\n", " "))  # tek satir: dusey alan butonlara kalsin
        self.select_btn.setText(t("select_file", lang))
        self.select_folder_btn.setText(t("select_folder", lang))
        self.send_text_btn.setText(t("send_text", lang))
        self.set_targets(self._targets, lang)
    
    def dragEnterEvent(self, event: QDragEnterEvent):
        """Handle drag enter"""
        mime = event.mimeData()
        if mime.hasUrls() or mime.hasText():
            event.acceptProposedAction()
            self.setProperty("dragOver", True)
            self.style().unpolish(self)
            self.style().polish(self)
    
    def dragLeaveEvent(self, event):
        """Handle drag leave"""
        self.setProperty("dragOver", False)
        self.style().unpolish(self)
        self.style().polish(self)
    
    def _update_dropzone_style(self):
        """Update dropzone style based on current theme"""
        self.setProperty("dragOver", False)
        self.style().unpolish(self)
        self.style().polish(self)
    
    def dropEvent(self, event: QDropEvent):
        """Dosya/klasör bırakılırsa gönderilir; yalnızca yazı ya da bir web bağlantısı bırakılırsa (tarayıcıdan)
        "Metin Gönder" o metinle dolu açılır."""
        mime = event.mimeData()
        urls = mime.urls() if mime.hasUrls() else []
        files = [url.toLocalFile() for url in urls if url.isLocalFile() and url.toLocalFile()]
        if files:
            self.files_dropped.emit(files)
        else:
            text = mime.text().strip() if mime.hasText() else ""
            if not text and urls:
                text = "\n".join(url.toString() for url in urls)
            if text:
                self.text_dropped.emit(text)

        event.acceptProposedAction()
        self.dragLeaveEvent(event)


class CustomTitleBar(QWidget):
    """Custom title bar for frameless window"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.parent_window = parent
        self._old_pos = None
        self.setObjectName("CustomTitleBar")
        self._setup_ui()
    
    def _setup_ui(self):
        """Setup title bar UI"""
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 0, 6, 0)
        layout.setSpacing(6)  # simge ↔ başlık (MediaCompressor ile aynı)
        
        # Icon - proportional size with clean padding
        self.icon_label = QLabel()
        icon_path = get_asset_path("icons", "app_icon.png")
        if exists(icon_path):
            icon = QIcon(icon_path)
            pixmap = icon.pixmap(22, 22)
            self.icon_label.setPixmap(pixmap)
        else:
            self.icon_label.setPixmap(folder_icon(accent_color()).pixmap(20, 20))
        self.icon_label.setFixedSize(22, 22)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.icon_label.setContentsMargins(0, 0, 0, 0)
        self.icon_label.setStyleSheet("padding: 0px; margin: 0px; border: none;")
        
        # Title
        self.title_label = QLabel("TransferTCP")
        # pencere başlığı dört uygulamada 9.5 pt / 600 (ortak başlık çubuğu `mb_title_label` ile aynı)
        self.title_label.setStyleSheet("font-size: 9.5pt; font-weight: 600; padding: 0px; margin: 0px;")
        self.title_label.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        
        layout.addWidget(self.icon_label)
        layout.addWidget(self.title_label)

        layout.addStretch(1)
        
        # Menu buttons (will be populated by parent window) - centered
        self.menu_container = QWidget()
        self.menu_layout = QHBoxLayout(self.menu_container)
        self.menu_layout.setContentsMargins(0, 0, 0, 0)
        self.menu_layout.setSpacing(4)
        self.menu_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.menu_container)
        
        layout.addStretch(1)

        # Bekleyen güncelleme: küçültmenin hemen solunda küçük ↑ (vurgu renginde, yalnızca simge).
        # Ayarlar'daki düğme ve tepsi satırıyla aynı pencereyi açar; kendiliğinden kurulum başlatmaz.
        self._lang = "tr"
        self._update_version = ""
        self._update_note = ""  # kurulum aktarımları bekliyorsa ↑ ipucuna eklenir
        self.update_btn = TitleGlyphButton("update")
        self.update_btn.setFixedSize(*WINDOW_BUTTON_SIZE)
        self.update_btn.setProperty("class", "title-button")
        self.update_btn.clicked.connect(self._on_update_clicked)
        self.update_btn.setVisible(False)

        # Window controls
        self.minimize_btn = TitleGlyphButton("minimize")
        self.minimize_btn.setFixedSize(*WINDOW_BUTTON_SIZE)
        self.minimize_btn.setProperty("class", "title-button")
        self.minimize_btn.clicked.connect(self.parent_window.showMinimized)

        # Ekranı kapla / geri yükle: işaret pencere durumunu gösterir (vektör, `refresh_window_state`)
        self.maximize_btn = TitleGlyphButton("maximize")
        self.maximize_btn.setFixedSize(*WINDOW_BUTTON_SIZE)
        self.maximize_btn.setProperty("class", "title-button")
        self.maximize_btn.clicked.connect(self._toggle_maximize)

        self.close_btn = TitleGlyphButton("close")
        self.close_btn.setFixedSize(*WINDOW_BUTTON_SIZE)
        self.close_btn.setProperty("class", "title-button-close")
        self.close_btn.clicked.connect(self.parent_window.close)

        # Pencere düğmeleri kendi sırasında, aralarında 2 px (dört uygulamada aynı): 34×28, 16 px çizilen işaret
        self.window_buttons = QWidget()
        buttons_layout = QHBoxLayout(self.window_buttons)
        buttons_layout.setContentsMargins(0, 0, 0, 0)
        buttons_layout.setSpacing(2)
        for button in (self.update_btn, self.minimize_btn, self.maximize_btn, self.close_btn):
            buttons_layout.addWidget(button)
        layout.addWidget(self.window_buttons)

        # Set fixed height and ensure vertical centering below the accent strip
        self.setFixedHeight(38)
        layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.refresh_update_ink()
        self.retranslate("tr")

    def retranslate(self, lang: str = "tr"):
        self._lang = lang
        for button, key in ((self.minimize_btn, "window_minimize"), (self.close_btn, "window_close")):
            button.setToolTip(t(key, lang))
            button.setAccessibleName(t(key, lang))  # düğmede yazı yok: ekran okuyucu adı ipucundan gelir
        self.refresh_window_state()
        self._refresh_update_texts()

    def _is_maximized(self) -> bool:
        window = self.parent_window
        return bool(window is not None and hasattr(window, "isMaximized") and window.isMaximized())

    def refresh_window_state(self) -> None:
        """Ekranı kapla / geri yükle işareti ve ipucu: her pencere durumu değişiminde çağrılır (changeEvent)."""
        maximized = self._is_maximized()
        self.maximize_btn.set_kind("restore" if maximized else "maximize")
        tip = t("window_restore" if maximized else "window_maximize", self._lang)
        self.maximize_btn.setToolTip(tip)
        self.maximize_btn.setAccessibleName(tip)

    def set_update_version(self, version: str = "") -> None:
        """Bekleyen güncelleme sürümü (boş: yok → ↑ gizli)."""
        self._update_version = str(version or "")
        self._refresh_update_texts()
        self.update_btn.setVisible(bool(self._update_version))

    def set_update_note(self, note: str = "") -> None:
        """Kurulum aktarımların bitmesini bekliyorsa ("Güncelleme hazır · aktarımlar bitince kurulacak") ↑ ipucunda."""
        self._update_note = str(note or "")
        self._refresh_update_texts()

    def _refresh_update_texts(self) -> None:
        self.update_btn.setAccessibleName(t("title_update_name", self._lang))
        tip = t("update_pill_tip", self._lang).format(version=self._update_version) if self._update_version else ""
        if tip and self._update_note:
            tip = f"{self._update_note}\n{tip}"
        self.update_btn.setToolTip(tip)

    def refresh_update_ink(self) -> None:
        """↑ rengi: seçili vurgu (tema/vurgu değişince yeniden okunur)."""
        self.update_btn.set_ink(update_ink(is_dark(), accent_spec()))

    def _on_update_clicked(self) -> None:
        window = self.parent_window
        if window is not None and hasattr(window, "show_pending_update"):
            window.show_pending_update()

    def _toggle_maximize(self):
        if self.parent_window.isMaximized():
            self.parent_window.showNormal()
        else:
            self.parent_window.showMaximized()
    
    
    def mousePressEvent(self, event: QMouseEvent):
        """Handle mouse press for window dragging"""
        if event.button() == Qt.MouseButton.LeftButton:
            gp = event.globalPosition().toPoint()
            local = self.parent_window.mapFromGlobal(gp)
            if self.parent_window._hit_resize_edges(local):
                event.ignore()
                return
            self._old_pos = gp
    
    def mouseMoveEvent(self, event: QMouseEvent):
        """Handle mouse move for window dragging"""
        if self._old_pos is not None:
            delta = event.globalPosition().toPoint() - self._old_pos
            self.parent_window.move(self.parent_window.pos() + delta)
            self._old_pos = event.globalPosition().toPoint()
    
    def mouseReleaseEvent(self, event: QMouseEvent):
        """Handle mouse release"""
        self._old_pos = None
    
    def mouseDoubleClickEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            self._toggle_maximize()


class MainWindow(QMainWindow):
    """Main application window"""
    
    # Signals for core operations
    send_files_requested = pyqtSignal(list, Device, str)  # files, target_device, folder_path (empty string if not folder)
    # Kullanıcının tek gönderimi (bırakılan / seçilen dosya ve klasörler) seçili bütün çevrimiçi cihazlara:
    # [{"folder": klasör yolu ya da "", "files": [tam yol, ...]}, ...], [Device, ...]
    send_groups_requested = pyqtSignal(list, list)
    pause_transfer_requested = pyqtSignal(str)  # transfer_id
    resume_transfer_requested = pyqtSignal(str)
    cancel_transfer_requested = pyqtSignal(str)
    update_requested = pyqtSignal()  # Ayarlar'daki "Güncelle · vX" düğmesi
    update_wait_clicked = pyqtSignal()  # "Güncelleme hazır · aktarımlar bitince kurulacak" baloncuğu (menü: Şimdi Kur / Ertele)
    refresh_devices_requested = pyqtSignal()  # New signal
    manual_device_requested = pyqtSignal(str, str, int)  # ip, görünen ad, port — yayınsız ağlar için
    device_remove_requested = pyqtSignal(object)  # Device — listeden kaldırma
    device_restore_requested = pyqtSignal(object)  # Device — kaldırma "Geri Al" ile geri alındı

    TOAST_UNDO_MS = 6000  # "Geri Al" düğmeli bildirimin süresi
    
    def __init__(self):
        super().__init__()
        self.config = get_config()
        self.lang = get_active_language(self.config)
        self.current_theme = "dark"
        self.update_version = ""  # bekleyen güncelleme (boş: yok); Ayarlar'da düğme olarak görünür
        from ..utils.logger import get_logger
        self.logger = get_logger()
        
        self.setWindowTitle("TransferTCP")
        
        # Set window icon
        from PyQt6.QtGui import QIcon
        icon_path = get_asset_path("icons", "app_icon.png")
        if exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))
        
        # Make window frameless for custom title bar; edges stay resizable
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowMinMaxButtonsHint
            | Qt.WindowType.WindowSystemMenuHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMinimumSize(900, 600)
        self.resize(1000, 680)
        self._resize_edge = 0
        self._resize_start = None
        self._resize_geom = None
        self._override_shape = None
        
        # Hide default menubar (we'll use custom one in title bar)
        self.menuBar().setVisible(False)
        
        self._setup_title_bar()
        self._setup_ui()
        self._setup_title_bar_menus()
        self._setup_statusbar()
        self._retranslate_ui()
        self._load_theme()
        self._remember_geometry = False  # uygulama açar (enable_geometry_memory); testler/araçlar kayda dokunmaz
        try:  # follow Windows light/dark while the app is open (only matters when the theme is "system")
            QApplication.styleHints().colorSchemeChanged.connect(self._on_system_scheme_changed)
        except (AttributeError, TypeError):
            pass
        
        self.logger.info("Main window initialized")
    
    def _setup_title_bar(self):
        """Setup custom title bar"""
        self.title_bar = CustomTitleBar(self)
        # Title bar will be added to main layout in _setup_ui
    
    def _setup_ui(self):
        """Setup user interface"""
        # Main container widget
        main_container = QWidget()
        main_container.setObjectName("mainContainer")
        main_container.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.main_container = main_container
        main_layout = QVBoxLayout(main_container)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)
        
        # Add title bar
        main_layout.addWidget(self.title_bar)
        
        # Uzaktan duyuru satırı (sunucu bir duyuru verene kadar gizli)
        from .notice_bar import NoticeBar
        self.notice_bar = NoticeBar()
        self.notice_bar.dismissed.connect(self._on_notice_dismissed)
        notice_wrap = QHBoxLayout()
        notice_wrap.setContentsMargins(10, 6, 10, 0)
        notice_wrap.addWidget(self.notice_bar)
        main_layout.addLayout(notice_wrap)

        # Central widget for content
        central_widget = QWidget()
        content_layout = QHBoxLayout(central_widget)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)
        
        # Splitter for resizable panels
        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter = splitter
        self._split_done = False
        
        # Left panel: Devices
        left_panel = QWidget()
        # En küçük pencerede kartlarda IP ve "Çevrimdışı" yazısı sağdan kesiliyordu
        left_panel.setMinimumWidth(270)
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(12, 12, 12, 12)
        
        self.device_list = DeviceListWidget()
        self.device_list.device_double_clicked.connect(self._on_device_selected_for_send)
        self.device_list.refresh_requested.connect(self._on_refresh_devices)
        self.device_list.manual_device_requested.connect(self.manual_device_requested.emit)
        self.device_list.device_remove_requested.connect(self._on_device_removed)
        self.device_list.ip_copied.connect(self._on_ip_copied)
        self.device_list.text_send_requested.connect(self._on_device_text_requested)
        self.device_list.folder_send_requested.connect(self._on_device_folder_requested)
        
        left_layout.addWidget(self.device_list)

        # Bu cihazın adı/adresi: karşı taraf bizi bulamıyorsa neye bakacağını (ad, IP, port) tek satırda gösterir
        self.local_info_label = QLabel("")
        self.local_info_label.setObjectName("localInfo")
        set_tone(self.local_info_label, "muted")
        self.local_info_label.setContentsMargins(6, 4, 6, 0)
        left_layout.addWidget(self.local_info_label)
        self._refresh_local_info()

        # Right panel: Transfers and drop zone
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(12)
        
        # Drop zone - more compact
        self.drop_zone = DropZone()
        self.drop_zone.select_btn.clicked.connect(self._select_files)
        self.drop_zone.select_folder_btn.clicked.connect(self._select_folder)
        self.drop_zone.send_text_btn.clicked.connect(lambda: self.open_send_text())
        self.drop_zone.text_dropped.connect(lambda text: self.open_send_text(initial_text=text))
        self.drop_zone.files_dropped.connect(self._on_files_dropped)
        self.device_list.selection_changed.connect(self._refresh_drop_target)
        self._refresh_drop_target()
        self.drop_zone.setMaximumHeight(184)
        
        # Transfer list
        self.transfer_list = TransferListWidget()
        self.transfer_list.pause_transfer.connect(self.pause_transfer_requested.emit)
        self.transfer_list.resume_transfer.connect(self.resume_transfer_requested.emit)
        self.transfer_list.cancel_transfer.connect(self.cancel_transfer_requested.emit)
        self.transfer_list.clear_requested.connect(self._clear_transfer_list)
        self.transfer_list.retry_transfer.connect(self._retry_transfer)
        self.transfer_list.checksum_copied.connect(
            lambda: self.show_status_message(t("sha256_copied", self.lang), 2000, tone="ok"))
        self.transfer_list.retry_target = self._retry_target
        
        # Kurulum aktarımların bitmesini bekliyorsa: "↑ Güncelleme hazır · aktarımlar bitince kurulacak" (yalnızca o sırada)
        self.update_wait_chip = QPushButton()
        self.update_wait_chip.setObjectName("updateWaitChip")
        self.update_wait_chip.setCursor(Qt.CursorShape.PointingHandCursor)
        self.update_wait_chip.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.update_wait_chip.clicked.connect(self._on_update_wait_clicked)
        self.update_wait_chip.hide()
        self._update_wait_text = ""
        chip_row = QHBoxLayout()
        chip_row.setContentsMargins(0, 0, 0, 0)
        chip_row.addWidget(self.update_wait_chip)
        chip_row.addStretch()

        right_layout.addWidget(self.drop_zone, stretch=0)
        right_layout.addLayout(chip_row)
        right_layout.addWidget(self.transfer_list, stretch=1)
        
        # Add panels to splitter
        splitter.addWidget(left_panel)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        
        content_layout.addWidget(splitter)
        main_layout.addWidget(central_widget, 1)
        
        # Set main container as central widget
        self.setCentralWidget(main_container)
        self._size_grip = QSizeGrip(main_container)
        self._size_grip.setFixedSize(18, 18)
        self._size_grip.setCursor(Qt.CursorShape.SizeFDiagCursor)
        self._enable_mouse_tracking(self)
        app = QApplication.instance()
        if app:
            app.installEventFilter(self)
        self._position_size_grip()
        # Gizli durum çubuğunun yerine: içeriğin alt-ortasında kısa bilgi kapsülü (bkz. show_status_message)
        self.toast = InlineToast(main_container)
        # Görev çubuğu düğmesinde toplam aktarım ilerlemesi (Windows; başka yerde sessizce yok)
        self.taskbar = TaskbarProgress(lambda: int(self.winId()) if self.isVisible() else 0)
        self._taskbar_batch = {}
        # Ekran düzeni / ölçek değişince (ekran ekle-çıkar, "Ekranları genişlet" geri alındı, RDP) yeni ekrana oturur
        self.screen_refitter = ScreenRefitter(self, after_refit=self._after_screen_refit)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._position_size_grip()

    def _after_screen_refit(self) -> None:
        """Ekran düzeni / ölçek değişti (bkz. `screen_refit`): başlık düğmeleri ve boyut tutamacı yeni boyuta göre."""
        if hasattr(self, "title_bar"):
            self.title_bar.refresh_window_state()
        self._position_size_grip()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._initial_split()
        taskbar = getattr(self, "taskbar", None)
        if taskbar is not None:
            taskbar.forget()  # tepsiden dönünce görev çubuğu düğmesi yeniden yaratılır: ilerleme yeniden gönderilsin

    def _initial_split(self) -> None:
        """İlk gösterimde sol panel kayıtlı genişlikte; kayıt yoksa pencerenin ~%30'u (270-380 px).
        Sonra bölme 1:2 oranla büyür, kullanıcı sürükleyebilir."""
        total = self.splitter.width()
        if self._split_done or total <= 0:
            return
        self._split_done = True
        saved = self._saved_split_left()
        if saved is not None:
            left = max(270, min(saved, total - 300))  # sağ panel (bırakma alanı) en az 300 px kalsın
        else:
            left = max(270, min(380, int(total * 0.3)))
        self.splitter.setSizes([left, max(0, total - left)])

    # -- pencere konumu / boyutu / bölme hatırlanır ------------------------------------------------------------
    def _saved_split_left(self):
        if not getattr(self, "_remember_geometry", False):
            return None
        try:
            value = int(self.config.get('ui', 'splitter_left', 0) or 0)
        except (TypeError, ValueError):
            return None
        return value if value > 0 else None

    def enable_geometry_memory(self) -> None:
        """Kayıtlı pencere konumunu/boyutunu uygula ve bundan sonra gizlenirken/çıkarken kaydet (Application çağırır)."""
        self._remember_geometry = True
        self._restore_geometry()

    def _restore_geometry(self) -> None:
        """Kayıtlı boyut/konum/ekranı kapla durumu (ekran dışında kaldıysa görünür ekrana sığdırılır)."""
        saved = self.config.get('ui', 'window_geometry', None)
        if not isinstance(saved, dict):
            return
        try:
            rect = QRect(int(saved["x"]), int(saved["y"]), int(saved["w"]), int(saved["h"]))
        except (KeyError, TypeError, ValueError):
            return
        rect.setWidth(max(rect.width(), self.minimumWidth()))
        rect.setHeight(max(rect.height(), self.minimumHeight()))
        screens = [screen.availableGeometry() for screen in QApplication.screens()]
        primary = QApplication.primaryScreen()
        if primary is not None:  # ortalama yedeği birincil ekran olsun
            first = primary.availableGeometry()
            screens = [first] + [area for area in screens if area != first]
        self.setGeometry(clamp_to_screens(rect, screens))
        if saved.get("maximized"):
            self.setWindowState(self.windowState() | Qt.WindowState.WindowMaximized)

    def _save_geometry(self) -> None:
        """Gizlenirken / çıkarken: normal (ekranı kaplamamış) dikdörtgen + ekranı kapla durumu + sol panel genişliği."""
        if not getattr(self, "_remember_geometry", False):
            return
        maximized = bool(self.windowState() & Qt.WindowState.WindowMaximized)
        rect = self.normalGeometry() if maximized else self.geometry()
        if not rect.isValid() or rect.width() <= 0:
            rect = self.geometry()
        geometry = {"x": rect.x(), "y": rect.y(), "w": rect.width(), "h": rect.height(), "maximized": maximized}
        try:
            if self.config.get('ui', 'window_geometry', None) != geometry:
                self.config.set('ui', 'window_geometry', geometry)
            sizes = self.splitter.sizes() if self._split_done else []
            if len(sizes) == 2 and sizes[0] > 0 and self.config.get('ui', 'splitter_left', None) != sizes[0]:
                self.config.set('ui', 'splitter_left', int(sizes[0]))
        except Exception as error:
            self.logger.warning(f"Pencere konumu kaydedilemedi: {error}")

    def restore_from_tray(self) -> None:
        """Tepsiden / bildirimden geri getir: ekranı kaplıyorduysa öyle kalır (eskiden showNormal küçültüyordu)."""
        state = self.windowState()
        if state & Qt.WindowState.WindowMinimized:
            self.setWindowState((state & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive)
        self.show()
        self.raise_()
        self.activateWindow()

    def _position_size_grip(self) -> None:
        grip = getattr(self, "_size_grip", None)
        host = getattr(self, "main_container", None)
        if grip is None or host is None:
            return
        maximized = self.isMaximized() or self.isFullScreen()
        grip.setVisible(not maximized)
        if maximized:
            return
        grip.move(max(0, host.width() - grip.width() - 8),
                  max(0, host.height() - grip.height() - 8))
        grip.raise_()

    _RESIZE_EDGE = 5
    _RESIZE_CORNER = 10

    def _hit_resize_edges(self, pos: QPoint) -> int:
        if self.isMaximized() or self.isFullScreen():
            return 0
        x, y = pos.x(), pos.y()
        w, h = self.width(), self.height()
        if x < 0 or y < 0 or x > w or y > h:
            return 0
        corner = self._RESIZE_CORNER
        edge = self._RESIZE_EDGE
        if x <= corner and y <= corner:
            return 1 | 4
        if x >= w - corner and y <= corner:
            return 2 | 4
        if x <= corner and y >= h - corner:
            return 1 | 8
        if x >= w - corner and y >= h - corner:
            return 2 | 8
        flags = 0
        if x <= edge:
            flags |= 1
        if x >= w - edge:
            flags |= 2
        if y <= edge:
            flags |= 4
        if y >= h - edge:
            flags |= 8
        return flags

    def _cursor_for_edge(self, edge: int):
        if edge in (1 | 4, 2 | 8):
            return Qt.CursorShape.SizeFDiagCursor
        if edge in (2 | 4, 1 | 8):
            return Qt.CursorShape.SizeBDiagCursor
        if edge in (1, 2):
            return Qt.CursorShape.SizeHorCursor
        if edge in (4, 8):
            return Qt.CursorShape.SizeVerCursor
        return None

    def _clear_resize_cursor(self):
        if getattr(self, "_override_shape", None) is not None:
            QApplication.restoreOverrideCursor()
            self._override_shape = None
        self.unsetCursor()

    def _apply_edge_cursor(self, local: QPoint):
        edge = self._hit_resize_edges(local)
        shape = self._cursor_for_edge(edge)
        if not edge or shape is None:
            self._clear_resize_cursor()
            return edge
        if self._override_shape != shape:
            if self._override_shape is None:
                QApplication.setOverrideCursor(QCursor(shape))
            else:
                QApplication.changeOverrideCursor(QCursor(shape))
            self._override_shape = shape
        self.setCursor(shape)
        return edge

    def _apply_resize_delta(self, delta: QPoint):
        geom = self._resize_geom
        if geom is None or not self._resize_edge:
            return
        x, y, w, h = geom.x(), geom.y(), geom.width(), geom.height()
        min_w, min_h = self.minimumWidth(), self.minimumHeight()
        if self._resize_edge & 1:
            x = min(geom.x() + delta.x(), geom.right() - min_w + 1)
            w = geom.right() - x + 1
        if self._resize_edge & 2:
            w = max(min_w, geom.width() + delta.x())
        if self._resize_edge & 4:
            y = min(geom.y() + delta.y(), geom.bottom() - min_h + 1)
            h = geom.bottom() - y + 1
        if self._resize_edge & 8:
            h = max(min_h, geom.height() + delta.y())
        self.setGeometry(x, y, w, h)

    def _event_global_pos(self, event):
        if hasattr(event, "globalPosition"):
            return event.globalPosition().toPoint()
        if hasattr(event, "globalPos"):
            return event.globalPos()
        return QCursor.pos()

    def _enable_mouse_tracking(self, widget):
        if widget is None or isinstance(widget, QMenu):
            return
        widget.setMouseTracking(True)
        widget.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        for child in widget.findChildren(QWidget):
            if isinstance(child, QMenu):
                continue
            child.setMouseTracking(True)
            child.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def leaveEvent(self, event):
        if not self._resize_edge:
            self._clear_resize_cursor()
        super().leaveEvent(event)

    def hideEvent(self, event):
        self._clear_resize_cursor()
        if not event.spontaneous():  # tepsiye gizleme / çıkış (simge durumuna küçültme kendiliğinden olaydır)
            self._save_geometry()
        super().hideEvent(event)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.MouseButton.LeftButton:
            gp = self._event_global_pos(event)
            local = self.mapFromGlobal(gp)
            edge = self._hit_resize_edges(local)
            if edge:
                self._resize_edge = edge
                self._resize_start = gp
                self._resize_geom = self.geometry()
                self._apply_edge_cursor(local)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent):
        gp = self._event_global_pos(event)
        local = self.mapFromGlobal(gp)
        if self._resize_edge and self._resize_start is not None:
            self._apply_resize_delta(gp - self._resize_start)
            event.accept()
            return
        self._apply_edge_cursor(local)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent):
        self._resize_edge = None
        self._resize_start = None
        self._resize_geom = None
        gp = self._event_global_pos(event)
        self._apply_edge_cursor(self.mapFromGlobal(gp))
        super().mouseReleaseEvent(event)

    def eventFilter(self, watched, event):
        et = event.type()
        if et not in (
            QEvent.Type.MouseMove,
            QEvent.Type.HoverMove,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonRelease,
            QEvent.Type.Leave,
        ):
            return super().eventFilter(watched, event)
        if not isinstance(watched, QWidget) or watched.window() is not self:
            return super().eventFilter(watched, event)
        if et == QEvent.Type.Leave:
            if watched is self and not self._resize_edge:
                self._clear_resize_cursor()
            return super().eventFilter(watched, event)
        gp = self._event_global_pos(event)
        local = self.mapFromGlobal(gp)
        if et == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
            edge = self._hit_resize_edges(local)
            if edge:
                self._resize_edge = edge
                self._resize_start = gp
                self._resize_geom = self.geometry()
                self._apply_edge_cursor(local)
                return True
        elif et in (QEvent.Type.MouseMove, QEvent.Type.HoverMove):
            if self._resize_edge and self._resize_start is not None:
                self._apply_resize_delta(gp - self._resize_start)
                return True
            self._apply_edge_cursor(local)
        elif et == QEvent.Type.MouseButtonRelease:
            self._resize_edge = None
            self._resize_start = None
            self._resize_geom = None
            self._apply_edge_cursor(local)
        return super().eventFilter(watched, event)

    
    def _setup_title_bar_menus(self):
        """Başlık çubuğu menüleri: Dosya · Tema · Dil · Renk · Ayarlar (simgeler vektör, rengi vurgudan)."""
        lang = getattr(self, "lang", "tr")
        # File menu button
        self.file_btn = QPushButton(t('file', lang))
        self.file_btn.setProperty("class", "menu-button")
        self.file_btn.setFixedHeight(24)
        file_menu = QMenu(self)
        file_menu.setToolTipsVisible(True)  # gönderilemiyorsa nedeni menüde de ipucu olarak görünür
        self.file_menu = file_menu

        self.send_action = QAction(t('menu_send_file', lang), self)
        self.send_action.setShortcut(QKeySequence("Ctrl+O"))
        self.send_action.triggered.connect(self._select_files)
        file_menu.addAction(self.send_action)

        self.send_folder_action = QAction(t('menu_send_folder', lang), self)
        self.send_folder_action.setShortcut(QKeySequence("Ctrl+Shift+O"))
        self.send_folder_action.triggered.connect(self._select_folder)
        file_menu.addAction(self.send_folder_action)

        self.send_text_action = QAction(t('menu_send_text', lang), self)
        self.send_text_action.setShortcut(QKeySequence("Ctrl+T"))
        self.send_text_action.triggered.connect(lambda: self.open_send_text())
        file_menu.addAction(self.send_text_action)

        file_menu.addSeparator()

        self.exit_action = QAction(t('exit', lang), self)
        # X / Alt+F4 yalnızca tepsiye gizler; uygulamayı gerçekten kapatan: Ctrl+Q, bu "Çıkış" ve tepsi "Çıkış".
        self.exit_action.setShortcut(QKeySequence("Ctrl+Q"))
        self.exit_action.triggered.connect(self.quit_application)
        file_menu.addAction(self.exit_action)

        self.file_btn.setMenu(file_menu)
        # Kısayollar pencereye de bağlanır: yalnızca (hiç açılmamış) menüdeki bir eylemin kısayolu çalışmaz
        self.addAction(self.send_action)
        self.addAction(self.send_folder_action)
        self.addAction(self.send_text_action)
        self.addAction(self.exit_action)

        # Theme menu button (Doğrudan tema seçenekleri)
        self.theme_btn = QPushButton(t('theme', lang))
        self.theme_btn.setProperty("class", "menu-button")
        self.theme_btn.setFixedHeight(24)
        self.theme_btn.setIcon(theme_system_icon())
        self.theme_menu = QMenu(self)

        theme_group = QActionGroup(self)
        theme_group.setExclusive(True)

        current_theme = self.config.get('ui', 'theme', 'system')

        self.system_action = QAction(theme_system_icon(), t("theme_system", lang), self)
        self.system_action.setCheckable(True)
        self.system_action.setChecked(current_theme == "system")
        self.system_action.triggered.connect(lambda: self._change_theme("system"))
        theme_group.addAction(self.system_action)
        self.theme_menu.addAction(self.system_action)

        self.dark_action = QAction(theme_dark_icon(), t("theme_dark", lang), self)
        self.dark_action.setCheckable(True)
        self.dark_action.setChecked(current_theme == "dark")
        self.dark_action.triggered.connect(lambda: self._change_theme("dark"))
        theme_group.addAction(self.dark_action)
        self.theme_menu.addAction(self.dark_action)

        self.light_action = QAction(theme_light_icon(), t("theme_light", lang), self)
        self.light_action.setCheckable(True)
        self.light_action.setChecked(current_theme == "light")
        self.light_action.triggered.connect(lambda: self._change_theme("light"))
        theme_group.addAction(self.light_action)
        self.theme_menu.addAction(self.light_action)

        self.theme_btn.setMenu(self.theme_menu)

        # Global kısayol: Ctrl+H geçmiş
        self.history_action = QAction(history_icon(), t("history", lang), self)
        self.history_action.setShortcut(QKeySequence("Ctrl+H"))
        self.history_action.triggered.connect(self._show_history)
        self.addAction(self.history_action)

        # Language menu button (has vector flag icon)
        self.lang_btn = QPushButton(t('language', lang))
        self.lang_btn.setProperty("class", "menu-button")
        self.lang_btn.setFixedHeight(24)
        self.lang_btn.setIcon(globe_icon(accent_color()))
        lang_menu = QMenu(self)
        lang_group = QActionGroup(self)
        lang_group.setExclusive(True)
        self._lang_actions = {}
        for code, label in language_choices(include_auto=True, lang=lang):
            act = QAction(create_language_icon(code), label, self)
            act.setCheckable(True)
            act.triggered.connect(lambda checked=False, c=code: self._change_language(c))
            lang_group.addAction(act)
            lang_menu.addAction(act)
            self._lang_actions[code] = act
        self.lang_btn.setMenu(lang_menu)

        # Accent Color menu button (has swatch icon)
        self.color_btn = QPushButton(t('accent', lang))
        self.color_btn.setProperty("class", "menu-button")
        self.color_btn.setFixedHeight(24)
        color_menu = QMenu(self)
        color_group = QActionGroup(self)
        color_group.setExclusive(True)
        self._accent_actions = {}
        for key, spec in ACCENTS.items():
            act = QAction(_color_swatch_icon(spec["accent"]), accent_label(key, lang), self)
            act.setCheckable(True)
            act.triggered.connect(lambda checked=False, k=key: self._change_accent(k))
            color_group.addAction(act)
            color_menu.addAction(act)
            self._accent_actions[key] = act
        self.color_btn.setMenu(color_menu)

        # Direct Settings button at far right of menus
        self.settings_btn = QPushButton(t('settings', lang))
        self.settings_btn.setProperty("class", "menu-button")
        self.settings_btn.setFixedHeight(24)
        self.settings_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_btn.clicked.connect(self._open_settings)

        # Ctrl+, her yerde ayarları açar (FlexiKey / MediaCompressor / Lumina ile aynı kısayol)
        self.settings_action = QAction(t('settings', lang), self)
        self.settings_action.setShortcut(QKeySequence("Ctrl+,"))
        self.settings_action.triggered.connect(self._open_settings)
        self.addAction(self.settings_action)

        self.about_action = QAction(t('about', lang), self)
        self.about_action.setShortcut(QKeySequence("F1"))
        self.about_action.triggered.connect(self._show_about)
        self.addAction(self.about_action)

        # Add to title bar in aligned order: Dosya, Tema, Dil, Renk, Ayarlar
        self.title_bar.menu_layout.addWidget(self.file_btn)
        self.title_bar.menu_layout.addWidget(self.theme_btn)
        self.title_bar.menu_layout.addWidget(self.lang_btn)
        self.title_bar.menu_layout.addWidget(self.color_btn)
        self.title_bar.menu_layout.addWidget(self.settings_btn)
        # Menü dışarı tıklanarak kapanınca düğme üzerine gelinmiş (hover) görünümde kalmasın
        for button in (self.file_btn, self.theme_btn, self.lang_btn, self.color_btn):
            settle_after_menu(button, button.menu())
        self._refresh_menu_icons()

    def _refresh_menu_icons(self):
        """Başlık düğmeleri (Dosya, Ayarlar, Dil) tek renk: seçili vurguyla yeniden boyanır. Menü satırları renkli anlam
        simgeleri taşır (Lumina ⋯ menüsüyle aynı): gönder camgöbeği-yeşil uçak, çıkış kırmızı kapı, ayarlar mor dişli,
        hakkında mavi (vurgu) bilgi rozeti."""
        color = accent_color()
        self.file_btn.setIcon(folder_icon(color))
        self.settings_btn.setIcon(settings_gear_icon(color))
        self.lang_btn.setIcon(globe_icon(color))
        self.send_action.setIcon(menu_icon("send"))
        self.send_folder_action.setIcon(menu_icon("folder"))
        self.send_text_action.setIcon(menu_icon("message"))
        self.exit_action.setIcon(menu_icon("exit"))
        self.settings_action.setIcon(menu_icon("settings"))
        self.about_action.setIcon(menu_icon("info"))

    def _setup_statusbar(self):
        """Gönderilen/alınan toplamlar transfer başlığına taşındı; alt çubuk gizlenir."""
        if self.statusBar():
            self.statusBar().hide()
        self.stats_label = None
        self.connection_label = None
    
    def _load_theme(self):
        """Load and apply theme"""
        theme = self.config.get('ui', 'theme', 'system')
        self.apply_theme(theme)
        self._update_theme_menu_checks()
    
    def _on_system_scheme_changed(self, *_):
        if self.config.get('ui', 'theme', 'system') == 'system':
            self._load_theme()

    def _change_theme(self, theme: str):
        """Change theme from menu"""
        self.config.set('ui', 'theme', theme)
        self.apply_theme(theme)
        self.logger.info(f"Theme changed to: {theme}")
        self._update_theme_menu_checks()
        self._sync_tray_menus()

    def _update_theme_menu_checks(self):
        theme = self.config.get('ui', 'theme', 'system')
        if hasattr(self, 'system_action'):
            self.system_action.setChecked(theme == "system")
        if hasattr(self, 'dark_action'):
            self.dark_action.setChecked(theme == "dark")
        if hasattr(self, 'light_action'):
            self.light_action.setChecked(theme == "light")

    def _change_language(self, lang_choice: str):
        """Change language from menu or tray"""
        from ..utils.locales import AUTO_LANGUAGE

        self.config.set('ui', 'language', lang_choice)
        self.lang = get_active_language(self.config)
        self._retranslate_ui()
        self._update_lang_menu_checks()
        self.logger.info(f"Language changed to: {lang_choice}")

    def _change_accent(self, key: str):
        """Change accent color from menu"""
        self.config.set('ui', 'accent', key)
        self.apply_theme(self.config.get('ui', 'theme', 'system'))
        self._update_accent_menu_checks()
        self._sync_tray_menus()
        self.logger.info(f"Accent color changed to: {key}")

    def _update_accent_menu_checks(self, key: str | None = None):
        key = key or accent_key()
        if hasattr(self, '_accent_actions'):
            for k, act in self._accent_actions.items():
                act.setChecked(k == key)
        if hasattr(self, 'color_btn'):
            spec = ACCENTS.get(key, ACCENTS[DEFAULT_ACCENT])
            self.color_btn.setIcon(_color_swatch_icon(spec["accent"]))

    def _update_lang_menu_checks(self):
        from ..utils.locales import AUTO_LANGUAGE
        lang_choice = self.config.get('ui', 'language', AUTO_LANGUAGE)
        if hasattr(self, '_lang_actions'):
            for c, act in self._lang_actions.items():
                act.setChecked(c == lang_choice)
        if hasattr(self, 'lang_btn'):
            self.lang_btn.setIcon(globe_icon())

    def _sync_tray_menus(self):
        tray = getattr(self, 'tray_icon', None)
        if not tray:
            return
        from ..utils.locales import AUTO_LANGUAGE

        tray.set_theme_choice(self.config.get('ui', 'theme', 'system'))
        tray.set_language_choice(
            self.config.get('ui', 'language', AUTO_LANGUAGE),
            active_lang=self.lang,
        )
    
    def apply_theme(self, theme: str, accent: str | None = None):
        """Apply theme to window. `accent`: kaydedilmeden denenecek vurgu (ayarlardaki canlı önizleme)."""
        if theme == "system":
            from ..utils.theme import get_system_theme
            actual_theme = get_system_theme()
            self.logger.info(f"System theme detected: {actual_theme}")
        else:
            actual_theme = theme
        self.current_theme = actual_theme
        app_for_theme = QApplication.instance()
        if app_for_theme is not None:
            app_for_theme.setProperty("tt_dark", actual_theme == "dark")  # kodla cizilen simgeler bunu okur
            # gövde yazısı dört uygulamada 10 pt (Windows varsayılanı 9 pt; Lumina/FlexiKey/MediaCompressor 10 pt)
            base_font = app_for_theme.font()
            if (base_font.pointSizeF() != 10
                    or base_font.hintingPreference() != QFont.HintingPreference.PreferVerticalHinting
                    or base_font.styleStrategy() != QFont.StyleStrategy.PreferAntialias):
                base_font.setPointSizeF(10)
                # MediaCompressor ile aynı: yalnızca düşey ipuçlama + kenar yumuşatma (harf aralıkları bozulmaz)
                base_font.setHintingPreference(QFont.HintingPreference.PreferVerticalHinting)
                base_font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
                app_for_theme.setFont(base_font)

        theme_file = get_asset_path("styles", f"{actual_theme}.qss")
        set_accent_override(accent)  # None: kayıtlı vurgu (önizleme bitti)
        accent_name = accent_key()
        acc_spec = ACCENTS[accent_name]
        
        try:
            if exists(theme_file):
                with open(theme_file, 'r', encoding='utf-8') as f:
                    stylesheet = f.read()
                    icon_dir = get_asset_path("icons").replace('\\', '/')
                    stylesheet = stylesheet.replace("__ASSET_ICONS__", icon_dir)
                    # onay kutusu tiki: seçiliyken beyaz, pasif+seçiliyken soluk gri (FlexiKey/MediaCompressor ile aynı)
                    stylesheet = stylesheet.replace(
                        "__CHECK_TICK_MUTED__", checkmark_png("#9e9e9e" if actual_theme == "dark" else "#616161"))
                    stylesheet = stylesheet.replace("__CHECK_TICK__", checkmark_png("#ffffff"))
                    # açılır liste oku: dört uygulamada aynı çizim, soluk yazı renginde
                    stylesheet = stylesheet.replace(
                        "__COMBO_CHEVRON__", chevron_png("#9e9e9e" if actual_theme == "dark" else "#616161"))

                    # Dynamic accent color replacement
                    if accent_name != "blue":
                        stylesheet = stylesheet.replace("#2196F3", acc_spec["accent"])
                        stylesheet = stylesheet.replace("#1976D2", acc_spec["accent2"])
                        hi_color = acc_spec["hi_dark"] if actual_theme == "dark" else acc_spec["hi_light"]
                        stylesheet = stylesheet.replace("#42A5F5", hi_color)
                        # the remaining Material blues (pressed shades, highlights, group titles) follow the accent too
                        deep = QColor(acc_spec["accent2"])
                        stylesheet = stylesheet.replace("#1565C0", deep.darker(118).name())
                        stylesheet = stylesheet.replace("#0D47A1", deep.darker(160).name())
                        stylesheet = stylesheet.replace("#64B5F6", acc_spec["hi_dark"])
                        stylesheet = stylesheet.replace("#90CAF9", acc_spec["hi_light"])
                        stylesheet = stylesheet.replace("#BBDEFB", acc_spec["hi_light"])
                        # translucent accent tints (selected rows, checked menu items) are written as rgba(), not hex
                        tint = QColor(acc_spec["accent"])
                        stylesheet = stylesheet.replace("rgba(33, 150, 243,", f"rgba({tint.red()}, {tint.green()}, {tint.blue()},")
                        tint_hi = QColor(hi_color)
                        stylesheet = stylesheet.replace("rgba(66, 165, 245,", f"rgba({tint_hi.red()}, {tint_hi.green()}, {tint_hi.blue()},")

                    # Ayarlar kenar çubuğunda seçili sekme: vurguya göre hesaplanan zemin + okunur yazı (Lumina ile aynı)
                    nav_tint, nav_ink = nav_colors(actual_theme, accent_name)
                    stylesheet = stylesheet.replace("__NAV_TINT__", nav_tint).replace("__NAV_INK__", nav_ink)

                    self.setStyleSheet(stylesheet)
                    app = QApplication.instance()
                    if app:
                        app.setStyleSheet(stylesheet)
                    if hasattr(self, "device_list"):
                        self.device_list._update_all_widget_styles()
                    if hasattr(self, "drop_zone"):
                        self.drop_zone.refresh_icon()
                    if hasattr(self, "title_bar"):
                        self.title_bar.refresh_update_ink()
                    if hasattr(self, "toast"):
                        self.toast.refresh_style()
                    self._update_accent_menu_checks(accent_name)
                    self._update_lang_menu_checks()
                    self._refresh_menu_icons()
                    self.logger.info(f"Theme loaded: {actual_theme} (accent: {accent_name})")
            else:
                self.logger.warning(f"Theme file not found: {theme_file}")
                self._apply_basic_style()
        except Exception as e:
            self.logger.error(f"Failed to load theme: {e}")
            self._apply_basic_style()
    
    def _apply_basic_style(self):
        """Apply basic styling when theme file is not available"""
        basic_style = """
            QMainWindow {
                background-color: #1e1e1e;
            }
            QWidget {
                background-color: #1e1e1e;
                color: #e0e0e0;
            }
            QPushButton {
                background-color: #2196F3;
                color: white;
                border: none;
                border-radius: 4px;
                padding: 8px 16px;
            }
            QPushButton:hover {
                background-color: #42A5F5;
            }
        """
        self.setStyleSheet(basic_style)
    
    def _send_target(self):
        """Gönderime hazır hedef cihaz (seçili ve çevrimiçi; birden çok seçimde ilki) ya da None. Hazır değilken
        düğmeler/menü pasiftir; bu yüzden kullanıcıya diyalog gösterilmez, neden bırakma alanındaki hedef satırında
        ve ipucunda yazar."""
        targets = self._send_targets()
        return targets[0] if targets else None

    def _send_targets(self) -> list:
        """Gönderimin gideceği cihazlar: seçili ve çevrimiçi olanların hepsi (liste sırasıyla)."""
        return [d for d in self.device_list.get_selected_devices() if d.is_online]

    def known_devices(self) -> list:
        """Listedeki bütün cihazlar (Gezgin'den gönderimde seçim penceresi için)."""
        return [widget.device for _item, widget in self.device_list.devices.values()]

    def _targets_name(self, targets: list) -> str:
        """Pencere başlıkları / sorular için hedef adı: tek cihazda adı, birden çokta "3 cihaz"."""
        if len(targets) == 1:
            return targets[0].name
        return t("devices_count", self.lang).format(n=len(targets))

    def _select_files(self):
        """Open file dialog to select files"""
        targets = self._send_targets()
        if not targets:
            return
        lang = self.lang
        files, _ = QFileDialog.getOpenFileNames(
            self,
            t("dlg_send_files_title", lang).format(name=self._targets_name(targets)),
            "",
            t("all_files", lang)
        )

        if files:
            self._on_files_dropped(files)

    def _select_folder(self):
        """Open folder dialog to select folder"""
        targets = self._send_targets()
        if not targets:
            return
        lang = self.lang
        folder = QFileDialog.getExistingDirectory(
            self,
            t("dlg_send_folder_title", lang).format(name=self._targets_name(targets)),
            ""
        )

        if folder:
            self._on_folder_selected(folder)

    def _refresh_local_info(self):
        """"Bu cihaz: ad · IP:port" satırını yapılandırmadan yenile."""
        try:
            from ..utils.helpers import get_hostname, get_local_ip
            from ..utils.ports import DEFAULT_TRANSFER_PORT
            name = self.config.get('general', 'device_name', '') or get_hostname()
            port = self.config.get('transfer', 'port', DEFAULT_TRANSFER_PORT)
            self.local_info_label.setText(
                t("local_device_info", self.lang).format(name=name, ip=get_local_ip(), port=port)
            )
        except Exception:
            self.local_info_label.setText("")

    def _refresh_drop_target(self):
        """Birakma alanindaki "Hedef: ..." satirini secili cihaza gore guncelle; gonderim eylemleri de buna uyar."""
        if hasattr(self, "drop_zone") and hasattr(self, "device_list"):
            self.drop_zone.set_targets(self.device_list.get_selected_devices(), self.lang)
            ready = self.drop_zone.ready
            for name in ("send_action", "send_folder_action", "send_text_action"):
                action = getattr(self, name, None)
                if action is not None:
                    action.setEnabled(ready)
                    action.setToolTip("" if ready else plain_tip(self.drop_zone.target_label.text()))

    def _on_files_dropped(self, files: list):
        """Bırakılan / seçilen dosya ve klasörler: seçili bütün çevrimiçi cihazlara tek gönderim olarak gider."""
        self._send_paths(files)

    def _on_folder_selected(self, folder_path: str):
        """Handle folder selected"""
        self._send_paths([folder_path], folder_only=True)

    def _send_paths(self, paths: list, folder_only: bool = False, targets: list | None = None) -> bool:
        """Yolları gruplar (her klasör bir grup, tek dosyalar bir grup) ve hedeflere (verilmezse seçili çevrimiçi
        cihazlara) gönderim ister. Boş klasör uyarılır; 10'dan çok dosyalı klasör için onay istenir. Gönderim
        istendiyse True."""
        from os.path import isdir
        from ..utils.helpers import scan_folder
        lang = self.lang

        if targets is not None:
            targets = [d for d in targets if d is not None and d.is_online]
            if not targets:
                return False
        else:
            targets = self._send_targets()
        if not targets:
            selected = self.device_list.get_selected_device()
            if selected is None:
                MessageBox.information(
                    self,
                    t("msg_target_required_title", lang),
                    t("msg_target_folder_text" if folder_only else "msg_target_files_text", lang)
                )
            else:
                plain_box(  # cihaz adı: düz metin
                    MessageBox.Icon.Warning,
                    self,
                    t("msg_device_unavailable_title", lang),
                    t("msg_device_unavailable_text", lang).format(name=selected.name)
                )
            return False

        groups = []
        loose = []
        for path in paths:
            if not isdir(path):
                loose.append(path)
                continue
            files = [full_path for full_path, _ in scan_folder(path)]
            if not files:
                MessageBox.warning(
                    self,
                    t("msg_folder_empty_title", lang),
                    t("msg_folder_empty_text", lang)
                )
                continue
            if len(files) > 10:
                reply = plain_box(  # cihaz adları: düz metin
                    MessageBox.Icon.Question,
                    self,
                    t("msg_many_files_title", lang),
                    t("msg_many_files_confirm", lang).format(count=len(files), name=self._targets_name(targets)),
                    MessageBox.StandardButton.Yes | MessageBox.StandardButton.No,
                    MessageBox.StandardButton.No
                )
                if reply != MessageBox.StandardButton.Yes:
                    continue
            groups.append({"folder": path, "files": files})
        if loose:
            groups.append({"folder": "", "files": loose})
        if not groups:
            return False
        self.send_groups_requested.emit(groups, targets)  # kartlar hemen görünür: ayrıca ileti yok
        return True

    def _on_device_selected_for_send(self, device: Device):
        """Cihaza çift tık: seç ve (çevrimiçiyse) dosya seçiciyi aç. Çevrimdışıysa yalnızca seçilir; bırakma alanı
        "X çevrimdışı" der ve gönder düğmeleri pasif kalır (diyalog yok)."""
        self.device_list.select_device(device)  # çift tıklanan cihaz tek başına seçilir
        if device.is_online:
            self._select_files()

    def _open_settings(self):
        """Open settings dialog (Ctrl+, ve başlıktaki Ayarlar). Tek pencere: açıkken yeniden açılmaz."""
        existing = getattr(self, "_settings_dialog", None)
        if existing is not None:
            try:
                existing.raise_()
                existing.activateWindow()
                return
            except RuntimeError:
                self._settings_dialog = None
        dialog = SettingsDialog(self)
        self._settings_dialog = dialog
        dialog.forget_device = self.forget_device
        dialog.settings_changed.connect(self._on_settings_changed)
        try:
            dialog.exec()  # İptal/Esc/✕: pencere önizlemeyi kendisi geri alır (reject)
        finally:
            self._settings_dialog = None

    def _on_settings_changed(self):
        """Handle settings changes"""
        self.lang = get_active_language(self.config)
        self._retranslate_ui()
        self._load_theme()
        self._refresh_local_info()
        self._sync_tray_menus()
        refresh_shell_menu(self.lang)  # dil değiştiyse sağ tık öğesinin yazısı da değişir
        self.show_status_message(t("status_saved", self.lang), 2500)

    def preview_appearance(self, theme: str | None = None, language: str | None = None, accent: str | None = None):
        """Ayarlar penceresindeki canlı önizleme: tema/dil/vurgu kaydedilmeden ana pencerede denenir."""
        if language is not None:
            self.lang = get_active_language(language)
            self._retranslate_ui()
        self.apply_theme(theme or self.config.get('ui', 'theme', 'system'), accent=accent)

    def restore_appearance(self):
        """Önizlemeyi geri al: kayıtlı tema/dil/vurguya dön (Ayarlar'da İptal/Esc/✕)."""
        self.lang = get_active_language(self.config)
        self._retranslate_ui()
        self._load_theme()

    def _retranslate_ui(self):
        lang = self.lang
        install_qt_translations(lang)
        self.title_bar.retranslate(lang)
        self.drop_zone.retranslate(lang)
        self.device_list.retranslate(lang)
        if hasattr(self, "local_info_label"):
            self._refresh_local_info()
        self.transfer_list.retranslate(lang)

        self.file_btn.setText(t('file', lang))
        self.send_action.setText(t('menu_send_file', lang))
        self.send_folder_action.setText(t('menu_send_folder', lang))
        self.send_text_action.setText(t('menu_send_text', lang))
        self.exit_action.setText(t('exit', lang))

        if hasattr(self, 'theme_btn'):
            self.theme_btn.setText(t('theme', lang))
            self.theme_btn.setIcon(theme_system_icon())
        if hasattr(self, 'history_action'):
            self.history_action.setText(t("history", lang))
            self.history_action.setIcon(history_icon())
        if hasattr(self, 'theme_menu'):
            self.theme_menu.setTitle(t('theme', lang))
            self.theme_menu.setIcon(theme_system_icon())
        if hasattr(self, 'system_action'):
            self.system_action.setText(t("theme_system", lang))
        if hasattr(self, 'dark_action'):
            self.dark_action.setText(t("theme_dark", lang))
        if hasattr(self, 'light_action'):
            self.light_action.setText(t("theme_light", lang))

        if hasattr(self, 'lang_btn'):
            self.lang_btn.setText(t('language', lang))
        if hasattr(self, 'color_btn'):
            self.color_btn.setText(t('accent', lang))
            for key, act in getattr(self, '_accent_actions', {}).items():
                act.setText(accent_label(key, lang))
        if hasattr(self, 'settings_btn'):
            self.settings_btn.setText(t('settings', lang))
            self.settings_action.setText(t('settings', lang))
        self._update_lang_menu_checks()
        self._update_accent_menu_checks()
        self._refresh_menu_icons()
        self._refresh_drop_target()

        self.about_action.setText(t('about', lang))

        if hasattr(self, 'tray_icon') and self.tray_icon:
            self.tray_icon.retranslate(lang)
            self._sync_tray_menus()

    def _show_history(self):
        """Show transfer history"""
        from .history_dialog import show_history_dialog
        show_history_dialog(self, self.lang)
    
    def _show_about(self):
        """Show about dialog"""
        from ..utils.updater import UpdateChecker
        from .about_dialog import AboutDialog

        checker = UpdateChecker()
        AboutDialog(self, self.lang, checker.get_current_version()).exec()

    def set_update_available(self, version: str = ""):
        """Bekleyen güncellemenin sürümü (boş: yok). Başlıktaki ↑ ve (açıksa) Ayarlar'daki "Güncelle · vX" düğmesi
        hemen güncellenir."""
        self.update_version = version or ""
        self.title_bar.set_update_version(self.update_version)
        for dialog in self.findChildren(SettingsDialog):
            dialog.show_pending_update(self.update_version)

    def show_pending_update(self):
        """Ayarlar'daki düğme ve başlıktaki ↑: güncelleme ayrıntı penceresini açtırır (tepsi satırı doğrudan uygulamaya bağlı)."""
        self.update_requested.emit()

    def set_update_waiting(self, text: str = "") -> None:
        """Kurulum aktarımları bekliyor: baloncuk metni (boş: gizli) ve başlıktaki ↑ ipucu."""
        text = str(text or "")
        if text == self._update_wait_text:
            return
        self._update_wait_text = text
        if text:
            self.update_wait_chip.setText(f"↑  {text}")
            self.update_wait_chip.setToolTip(t("update_wait_tip", self.lang))
        self.update_wait_chip.setVisible(bool(text))
        self.title_bar.set_update_note(text)

    def _on_update_wait_clicked(self) -> None:
        self.update_wait_clicked.emit()

    def update_connection_status(self, connected: bool):
        """Bağlantı durumu (eski status bar etiketi artık kullanılmıyor)."""
        return

    def update_statistics(self, sent: int, received: int):
        """Update transfer statistics"""
        sent_text = format_bytes(sent)
        received_text = format_bytes(received)
        if hasattr(self, "transfer_list"):
            self.transfer_list.set_statistics(sent_text, received_text)
    
    def add_device(self, device: Device):
        """Add device to list"""
        self.device_list.add_device(device)
    
    def update_device(self, device: Device):
        """Update device in list"""
        self.device_list.update_device(device)
    
    def remove_device(self, device: Device):
        """Remove device from list"""
        self.device_list.remove_device(device)
    
    def _on_refresh_devices(self):
        """Yenile: liste ve seçim korunur; sonuç ("✓ N cihaz bulundu") uygulamadan gelir."""
        self.refresh_devices_requested.emit()

    def _on_device_removed(self, device: Device, was_selected: bool = False):
        """Cihaz listeden kaldırıldı: çekirdeğe bildir, birkaç saniye "Geri Al" sun."""
        self.device_remove_requested.emit(device)
        self.show_status_message(
            t("device_removed_toast", self.lang).format(name=device.display_name),
            self.TOAST_UNDO_MS,
            action_text=t("toast_undo", self.lang),
            action=lambda: self._undo_device_removal(device, was_selected),
        )

    def _undo_device_removal(self, device: Device, reselect: bool = False):
        self.device_restore_requested.emit(device)
        self.device_list.add_device(device)
        if reselect:
            self.device_list.select_device(device)

    # -- metin gönder / gelen metin ---------------------------------------------------------------------------
    # Uygulama bağlar: `text_sender(device, text) -> ileti kimliği` (engelleyen; arka planda çağrılır)
    text_sender = None
    # Uygulama bağlar: güvenilenlerden çıkarılan cihazın (sunucudaki) kabul edilmiş gönderim izinleri düşer
    forget_device = None
    MAX_OPEN_TEXT_VIEWS = 5  # art arda gelen metinler ekranı pencereyle doldurmasın (hepsi geçmişte)

    def _on_device_folder_requested(self, device: Device):
        """Cihaz sağ tık "Klasör Gönder…": o cihazı seç ve (çevrimiçiyse) klasör seçiciyi aç."""
        self.device_list.select_device(device)
        if device.is_online:
            self._select_folder()

    def _on_device_text_requested(self, device: Device):
        """Cihaz sağ tık "Metin Gönder": o cihazı seç ve (çevrimiçiyse) gönderme penceresini aç."""
        self.device_list.select_device(device)
        if device.is_online:
            self.open_send_text(device)

    def open_send_text(self, device: Device | None = None, initial_text: str = ""):
        """Seçili (ya da verilen) çevrimiçi cihaza metin gönderme penceresi. Hazır hedef yoksa açılmaz (neden
        bırakma alanındaki hedef satırında yazar)."""
        from .text_dialogs import SendTextDialog

        if device is not None:
            targets = [device] if device.is_online else []  # verilen cihaz çevrimdışıysa başka cihaza açılmaz
        else:
            targets = self._send_targets()
        sender = self.text_sender
        if not targets or sender is None:
            return None
        if len(targets) == 1:
            target = targets[0]
            dialog = SendTextDialog(self, self.lang, target.display_name, lambda text: sender(target, text), initial_text)
            dialog.job_started.connect(lambda job: job.finished.connect(
                lambda ok, message_id, error: self._on_text_send_finished(target, job.text, ok, message_id, error,
                                                                          dialog)))
        else:
            fan_out = _TextFanOut(sender, targets, self.lang)
            dialog = SendTextDialog(self, self.lang, self._targets_name(targets), fan_out.send, initial_text)
            dialog.job_started.connect(lambda job: job.finished.connect(
                lambda *_result: [self._on_text_send_finished(d, job.text, ok, mid, err, dialog)
                                  for d, ok, mid, err in fan_out.take_results()]))
        self._send_text_dialog = dialog
        try:
            dialog.exec()
        finally:
            self._send_text_dialog = None
        return dialog

    def _on_text_send_finished(self, device: Device, text: str, ok: bool, message_id: str, error: str, dialog=None):
        """Gönderim sonucu (pencere açık da kapalı da olsa): başarıda geçmişe yazılır ve durum satırı söyler; hata
        pencere açıksa orada satır içinde görünür, kapatıldıysa durum satırında."""
        from ..models.text_message import TextMessage
        from ..models.transfer import TransferDirection
        from ..utils.error_text import localize_error

        lang = self.lang
        if ok:
            message = TextMessage(message_id or "-", text, device.display_name, device.ip, TransferDirection.SEND)
            try:
                from ..models.database import get_database
                get_database().add_text_message(message)
            except Exception as db_error:
                self.logger.error(f"Gönderilen metin geçmişe yazılamadı: {db_error}")
            self.show_status_message(t("text_sent_status", lang).format(name=device.display_name), 3000)
        elif dialog is None or not dialog.isVisible():
            self.show_status_message(t("text_send_failed_status", lang).format(
                name=device.display_name, error=localize_error(error, lang)), 8000)

    def show_received_text(self, message) -> bool:
        """Gelen metni kendi penceresinde gösterir (pencere tepsideyken de görünür). Açık pencere sayısı sınırdaysa
        yalnızca durum satırı söyler; metin her durumda geçmiştedir. Pencere açıldıysa True."""
        from PyQt6 import sip

        # Kapanan pencere silinir (WA_DeleteOnClose): ölü sarmalayıcıya dokunmak her sonraki metni düşürüyordu
        views = [view for view in getattr(self, "_text_views", []) if not sip.isdeleted(view) and view.isVisible()]
        self._text_views = views
        if len(views) >= self.MAX_OPEN_TEXT_VIEWS:
            return False
        view = self.open_text_view(message, modal=False)
        views.append(view)
        return True

    def open_text_view(self, message, modal: bool = True, parent=None):
        """Metni gösteren pencere (gelen metin, geçmişten açılan kayıt). "Kopyala" panoya alıp kapatır."""
        from .text_dialogs import TextViewDialog

        view = TextViewDialog(parent or self, self.lang, message)
        view.copied.connect(lambda: self.show_status_message(t("text_copied_status", self.lang), 2500, tone="ok"))
        if modal:
            view.exec()
        else:
            view.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            # Açık kalabilen pencere: ekran düzeni / ölçek değişince ana pencere gibi yeniden oturur
            view.screen_refitter = ScreenRefitter(view)
            view.show()
            view.raise_()
            view.activateWindow()
            QApplication.alert(view)  # Windows öne almaya izin vermezse görev çubuğu düğmesi yanıp söner
        return view

    def _on_ip_copied(self, ip: str):
        self.show_status_message(t("ip_copied", self.lang).format(ip=ip), 2000, tone="ok")
    
    def add_transfer(self, transfer: Transfer):
        """Add transfer to list"""
        self.transfer_list.add_transfer(transfer)
    
    def update_transfer(self, transfer: Transfer):
        """Update transfer in UI list immediately"""
        self.transfer_list.update_transfer(transfer)
    
    def _retry_target(self, transfer: Transfer):
        """Yeniden gönderimin cihazı: transferin gittiği cihaz listede ve çevrimiçiyse o Device, değilse None."""
        entry = self.device_list.devices.get(f"{transfer.device_ip}:{transfer.device_port}")
        device = entry[1].device if entry else None
        return device if device is not None and device.is_online else None

    def _retry_transfer(self, transfer_id: str):
        """Sağ tık "Tekrar Dene": başarısız / iptal edilen gönderim, dosya seçilip gönderilmiş gibi aynı cihaza yeniden
        gider (`send_files_requested`); eski kartın yerini yeni kart alır."""
        entry = self.transfer_list.transfers.get(transfer_id)
        if entry is None:
            return
        transfer = entry[1].transfer
        if not transfer.is_failed:
            return
        reason = self.transfer_list.retry_block(transfer)
        if reason:  # menü açıkken cihaz düşmüş ya da dosya silinmiş olabilir
            plain_box(MessageBox.Icon.Warning, self, t("retry", self.lang), reason)  # cihaz / dosya adı: düz metin
            return
        device = self._retry_target(transfer)
        self.transfer_list.remove_transfer(transfer_id)
        self.send_files_requested.emit([transfer.filepath], device, "")

    def _clear_transfer_list(self):
        """Clear all completed and failed transfers from list"""
        # Get all completed/failed transfers
        to_remove = []
        for transfer_id, (_, widget) in self.transfer_list.transfers.items():
            if widget.transfer.is_complete or widget.transfer.is_failed or widget.transfer.status.value == 'cancelled':
                to_remove.append(transfer_id)
        
        # Remove them
        for transfer_id in to_remove:
            self.transfer_list.remove_transfer(transfer_id)
        
        # Liste gözle görülür biçimde boşalır: ayrıca ileti gösterilmez

    def clear_all_transfer_history(self):
        """Tepsi menüsünden veya kullanıcı talebiyle transfer listesini ve geçmiş veritabanını temizle"""
        self._clear_transfer_list()
        try:
            from ..models.database import get_database
            get_database().clear_history()
        except Exception:
            pass
        self.show_status_message(t('history_cleared', self.lang), 3000)
    
    def show_notice(self, notice):
        """Sunucudan gelen duyuruyu göster (kullanıcı bu duyuruyu daha önce kapattıysa gösterme)."""
        from ..utils.config import get_config
        if get_config().get('advanced', 'dismissed_notice', '') == notice.id:
            return
        self.notice_bar.show_notice(notice)

    def _on_notice_dismissed(self, notice_id: str):
        from ..utils.config import get_config
        get_config().set('advanced', 'dismissed_notice', notice_id)

    def show_status_message(self, message: str, timeout: int = 3000, tone: str | None = None,
                            action_text: str = "", action=None):
        """Kısa bilgi: pencere içi kapsülde (durum çubuğu gizli). Baştaki "✓"/"✕" tonu belirler, simge olarak çizilir."""
        text = str(message or "").strip()
        if not text:
            return
        if tone is None:
            tone = "ok" if text[0] == "✓" else "err" if text[0] in "✕✗" else "info"
        if text[0] in "✓✕✗":
            text = text[1:].strip()
        self.toast.show_message(text, timeout, tone=tone, action_text=action_text, action=action)

    # -- görev çubuğu ilerlemesi / dikkat çekme ----------------------------------------------------------------
    def refresh_taskbar_progress(self, active_transfers) -> None:
        """Görev çubuğu düğmesinde süren aktarımların toplam ilerlemesi. Toplu iş (aynı anda süren aktarımlar) bitene
        dek bitenler de hesapta kalır; yoksa her biten dosyada çubuk geri giderdi."""
        active = [tr for tr in (active_transfers or []) if getattr(tr, "is_active", False)]
        if not active:
            self._taskbar_batch.clear()
            self.taskbar.clear()
            return
        for tr in active:
            self._taskbar_batch[tr.transfer_id] = tr
        total = done = 0
        for tr in self._taskbar_batch.values():
            if tr.is_failed or tr.status.value == "cancelled":
                continue
            size = max(0, int(tr.filesize or 0))
            total += size
            done += size if tr.is_complete else min(size, int(tr.bytes_transferred or 0))
        paused = all(tr.status.value == "paused" for tr in active)
        self.taskbar.update(done / total if total else 0.0, paused=paused)

    def notify_transfers_finished(self) -> None:
        """Aktarımlar bitti ve pencere önde değil: görev çubuğu düğmesi yanıp söner (pencereye geçilince durur)."""
        if self.isVisible() and not self.isActiveWindow():
            QApplication.alert(self, 0)
    
    def quit_application(self):
        """Really quit the application"""
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._clear_resize_cursor()
        if self.isVisible():
            self._save_geometry()
        QApplication.quit()
    
    def changeEvent(self, event: QEvent):
        try:
            if event.type() == QEvent.Type.WindowStateChange:
                # Düğme, başlığa çift tıklama, Win+Yukarı/Aşağı, Aero Snap, görev çubuğu: hepsi buradan geçer
                if hasattr(self, "title_bar"):
                    self.title_bar.refresh_window_state()
                self._position_size_grip()
        except Exception as e:
            self.logger.error(f"Error in changeEvent: {e}")
        super().changeEvent(event)
    
    def closeEvent(self, event):
        """X / Alt+F4: pencere yalnızca tepsiye gizlenir. Uygulamayı gerçekten kapatan yollar: Ctrl+Q, Dosya > Çıkış
        ve tepsi "Çıkış" (`quit_application`); Windows kapanırken/oturum biterken kapanış engellenmez."""
        from PyQt6.QtGui import QGuiApplication
        gui_app = QGuiApplication.instance()
        if gui_app is not None and gui_app.isSavingSession():  # Windows kapanıyor/oturum bitiyor: kapanmayı engelleme
            self._clear_resize_cursor()
            self._save_geometry()
            event.accept()
            return
        self._clear_resize_cursor()
        event.ignore()
        self.hide()
