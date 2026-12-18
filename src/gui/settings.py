"""Ayarlar penceresi — Lumina 1.3 düzeni: kenar çubuğu + gruplanmış satırlar, kaydırmasız."""

from __future__ import annotations

from PyQt6.QtCore import Qt, pyqtSignal, QSize, QRectF, QTimer
from PyQt6.QtGui import QColor, QIcon, QPainter, QPen
from PyQt6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from ..utils.config import DEFAULT_CHUNK_SIZE, DEFAULT_MAX_CONCURRENT_TRANSFERS, get_config
from ..utils.helpers import get_hostname, get_local_ip
from ..utils.paths import get_default_download_dir, get_download_folder
from ..utils.ports import DEFAULT_TRANSFER_PORT
from ..utils.locales import AUTO_LANGUAGE, get_active_language, language_choices, t, create_language_icon
from .widgets.stepper_spinbox import StepperSpinBox
from .widgets.glyph_icons import glyph_color
from .icons import trash_icon, history_icon
from .chrome_dialog import ChromeDialog
from .message_box import MessageBox
from .notice_bar import LinkLabel
from .palette import ACCENTS, DEFAULT_ACCENT, accent_label, is_dark, nav_colors, update_accent_text
from .settings_icons import settings_icon
from .settings_rows import (
    CONTROL_WIDTH,
    CheckRow,
    HeroCard,
    SettingGroup,
    SettingRow,
    feature_rows,
    fit_pages,
    fit_sidebar,
    make_nav_button,
    make_page,
    page_width,
)


class AccentSwatch(QAbstractButton):
    """Vurgu rengi örneği: dolu daire; seçiliyken dışında halka. Üzerine gelince büyür."""

    SIZE = 28  # dört uygulamada aynı ölçü

    def __init__(self, key: str, color: str, tooltip: str, parent=None):
        super().__init__(parent)
        self.key = key
        self._color = QColor(color)
        self.setCheckable(True)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(tooltip)
        self.setAccessibleName(tooltip)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        radius = 10.5 if (self.underMouse() or self.isChecked()) else 9.5
        center = self.rect().center()
        cx, cy = center.x() + 0.5, center.y() + 0.5
        if self.isChecked():
            ring = QColor("#f5f5f5" if is_dark() else "#1a1a1a")
            painter.setPen(QPen(ring, 2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(cx - 13, cy - 13, 26, 26))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(QRectF(cx - radius, cy - radius, radius * 2, radius * 2))

    def enterEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self.update()
        super().leaveEvent(event)


class SettingsDialog(ChromeDialog):
    """Ayarlar penceresi (özel üst çubuklu; Lumina 1.3 düzeni). Solda tek renk simgeli sekmeler (Genel, Görünüm,
    Transfer, Güvenlik, Ağ, Gelişmiş, Hakkında) ve altta sürüm; sağda sayfalar. Her sayfa bir başlık ve gruplanmış
    satırlardan oluşur: solda simge ya da onay kutusu, ortada başlık ve kısa açıklama, sağda kontrol
    (`settings_rows`). Tema, dil ve vurgu seçimi ana pencerede canlı önizlenir; Kaydet kalıcı yapar, İptal/Esc/✕ eski
    görünüme döndürür."""

    settings_changed = pyqtSignal()

    _FIELD_H = 36
    _MIN_W = 760        # içerik genişliği (kenar çubuğu + sayfa): sağda 220 px alanla açıklamalar tek satıra sığsın
    _BODY_SPACING = 14
    _SPIN_W = 220       # "0 MB/s (0 = sınırsız)" + artır/azalt düğmeleri sığsın
    PAGE_GENERAL, PAGE_APPEARANCE, PAGE_TRANSFER, PAGE_SECURITY, PAGE_NETWORK, PAGE_ADVANCED, PAGE_ABOUT = range(7)
    # (sekme adı anahtarı, simge)
    NAV = (("tab_general", "general"), ("tab_appearance", "appearance"), ("tab_transfer", "transfer"),
           ("security", "security"), ("tab_network", "network"), ("tab_advanced_short", "advanced"),
           ("about", "about"))

    def __init__(self, parent=None):
        self.config = get_config()
        self.lang = get_active_language(self.config)
        super().__init__(parent, t("settings_title", self.lang))
        self._update_checker = None
        self._checking_updates = False
        self._previewed = False
        self._loading = True  # yükleme sırasında önizleme tetiklenmesin
        self._accent_key = DEFAULT_ACCENT
        self._accent_btns: dict[str, AccentSwatch] = {}
        self._rows: list[SettingRow] = []          # simgeli satırlar: tema değişince simgeler yeniden boyanır
        self._feature_rows: list[SettingRow] = []

        self.body.setObjectName("settingsDialog")
        self.setModal(True)

        self._setup_ui()
        self._load_settings()
        self._loading = False

    def _current_version(self) -> str:
        from ..utils.updater import UpdateChecker
        return UpdateChecker().get_current_version()

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self.body)
        root.setContentsMargins(12, 12, 12, 14)
        root.setSpacing(14)

        body_row = QHBoxLayout()
        body_row.setContentsMargins(0, 0, 0, 0)
        body_row.setSpacing(self._BODY_SPACING)

        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        side_layout = QVBoxLayout(self.sidebar)
        side_layout.setContentsMargins(8, 8, 8, 10)
        side_layout.setSpacing(4)

        self.stack = QStackedWidget()
        self.stack.setObjectName("settingsStack")
        self.page_headers: list[QLabel] = []

        self.nav_buttons: list[QPushButton] = []
        builders = (self._create_general_tab, self._create_appearance_tab, self._create_transfer_tab,
                    self._create_security_tab, self._create_network_tab, self._create_advanced_tab,
                    self._create_about_tab)
        for index, (build, (key, _icon)) in enumerate(zip(builders, self.NAV)):
            self.stack.addWidget(build())
            # "&" düğme yazısında hızlandırıcı sayılıp kaybolmasın ("Network & Advanced"): kaçışlı yazılır
            btn = make_nav_button(t(key, self.lang).replace("&", "&&"), self.sidebar)
            btn.clicked.connect(lambda _=False, i=index: self._switch_tab(i))
            side_layout.addWidget(btn)
            self.nav_buttons.append(btn)
        side_layout.addStretch()
        # Kenar çubuğunun dibinde sürüm (Windows 11 Ayarlar'daki gibi; Hakkında'yı açmadan görünür)
        self.lbl_sidebar_version = QLabel(f"TransferTCP {self._current_version()}", self.sidebar)
        self.lbl_sidebar_version.setObjectName("sidebar_version")
        self.lbl_sidebar_version.setContentsMargins(10, 0, 0, 0)
        side_layout.addWidget(self.lbl_sidebar_version)
        self._fit_sidebar()
        self.nav_buttons[0].setChecked(True)
        self.stack.setCurrentIndex(0)

        body_row.addWidget(self.sidebar)
        body_row.addWidget(self.stack, 1)

        # Alt satır: Varsayılanlara Sıfırla solda; İptal ve ana düğme (Kaydet) en sağda
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(8)

        self.reset_btn = QPushButton(t("reset_defaults", self.lang))
        self.reset_btn.setObjectName("settingsFooterBtn")
        self.reset_btn.clicked.connect(self._reset_settings)

        self.cancel_btn = QPushButton(t("cancel", self.lang))
        self.cancel_btn.setObjectName("settingsFooterBtn")
        self.cancel_btn.clicked.connect(self.reject)

        self.save_btn = QPushButton(t("save", self.lang))
        self.save_btn.setObjectName("settingsFooterBtn")
        self.save_btn.setProperty("class", "primary")
        self.save_btn.clicked.connect(self._save_settings)
        self.save_btn.setDefault(True)

        footer.addWidget(self.reset_btn)
        footer.addStretch()
        footer.addWidget(self.cancel_btn)
        footer.addWidget(self.save_btn)

        root.addLayout(body_row, 1)
        root.addLayout(footer)

        for cb in self.findChildren(QCheckBox):
            cb.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._apply_icons()

    def _fit_sidebar(self) -> None:
        """Seçili sekme kalın yazılır; en uzun ad kalınken de sığsın (Lumina ile aynı hesap)."""
        fit_sidebar(self.sidebar, self.nav_buttons)

    def _switch_tab(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        for i, btn in enumerate(self.nav_buttons):
            btn.setChecked(i == index)
        self._refresh_nav_icons()

    def prepare_content(self) -> None:
        """Pencereyi en uzun sayfaya göre sabit boyutla (kaydırmasız; sarılan açıklamalar sayfa genişliğinde ölçülür)."""
        self.ensurePolished()
        for widget in self.findChildren(QWidget):
            widget.ensurePolished()
        # Güncelleme satırı pencere açıkken "↑ Güncelle · vX" düğmesine dönüşebilir: en uzun hâliyle ölçülür. Yoksa
        # sabit boyutlu pencerede yer kalmıyor, Qt aradaki boşluğu ezip düğmeleri birbirine değdiriyordu.
        button_was_hidden = self.update_open_btn.isHidden()
        status_was_hidden = self.update_status.isHidden()
        self.update_open_btn.setVisible(True)
        self.update_status.setVisible(False)
        try:
            fit_pages(self.stack, page_width(self._MIN_W, self.sidebar, gap=self._BODY_SPACING))
        finally:
            self.update_open_btn.setVisible(not button_was_hidden)
            self.update_status.setVisible(not status_was_hidden)
        # Yükseklik sarılan yazıların bu genişlikteki gerçek satır sayısıyla (heightForWidth) ölçülür: sizeHint onları
        # dar bir tahminle ölçüp pencereyi gereğinden uzun açıyordu (`fit_content` ikisinin büyüğünü alır)
        lay = self.layout()
        lay.invalidate()
        lay.activate()
        chrome = self.chrome_size()
        width = max(lay.sizeHint().width(), self._MIN_W + chrome.width())
        height = lay.totalHeightForWidth(width) if lay.hasHeightForWidth() else lay.sizeHint().height()
        self.setFixedSize(width, max(height, lay.totalMinimumSize().height()))

    # ------------------------------------------------------------------ yapı
    def _row(self, icon: str | None, title: str, desc: str = "", control=None, control_top: bool = False) -> SettingRow:
        row = SettingRow(icon, title, desc, control, control_top=control_top)
        self._rows.append(row)
        return row

    def _page(self, title_key: str):
        page, layout, header = make_page(t(title_key, self.lang))
        self.page_headers.append(header)
        return page, layout

    def _prepare_field(self, widget: QWidget, width: int = CONTROL_WIDTH) -> QWidget:
        """Satırın sağındaki alan: 36 px yükseklik (dört uygulamada aynı) ve sabit genişlik."""
        widget.setFixedHeight(self._FIELD_H)
        if width:
            widget.setFixedWidth(width)
        if isinstance(widget, QLineEdit):
            widget.setObjectName("settingsLineEdit")
        elif isinstance(widget, QComboBox):
            widget.setObjectName("settingsCombo")
        elif isinstance(widget, (QSpinBox, StepperSpinBox)):
            widget.setObjectName("settingsSpin")
        return widget

    def _button(self, text: str = "") -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("settingsFooterBtn")
        button.setFixedHeight(self._FIELD_H)
        button.setCursor(Qt.CursorShape.PointingHandCursor)
        return button

    @staticmethod
    def _value_label() -> QLabel:
        label = QLabel()
        label.setObjectName("row_value")
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        return label

    # ------------------------------------------------------------------ 1. Genel
    def _create_general_tab(self) -> QWidget:
        page, layout = self._page("tab_general")

        self.language_combo = QComboBox()
        self.language_combo.setIconSize(QSize(22, 15))
        for code, label in language_choices(include_auto=True, lang=self.lang):
            self.language_combo.addItem(create_language_icon(code), label, code)
        self._prepare_field(self.language_combo, 0)
        self.language_combo.setMinimumWidth(CONTROL_WIDTH)
        self.language_combo.currentIndexChanged.connect(self._preview)
        lang_group = SettingGroup()
        lang_group.add(self._row("globe", t("language", self.lang), t("settings_lang_desc", self.lang),
                                 self.language_combo))
        layout.addWidget(lang_group)

        startup_group = SettingGroup(t("group_startup", self.lang))
        self.auto_start_check = QCheckBox(t("auto_start", self.lang))
        self.auto_start_check.stateChanged.connect(self._on_auto_start_changed)
        startup_group.add(CheckRow(self.auto_start_check, t("auto_start_desc", self.lang)))
        self.start_minimized_check = QCheckBox(t("start_minimized", self.lang))
        startup_group.add(CheckRow(self.start_minimized_check, t("start_minimized_desc", self.lang)))
        layout.addWidget(startup_group)

        notif_group = SettingGroup(t("group_notifications", self.lang))
        self.notifications_check = QCheckBox(t("show_notifications", self.lang))
        notif_group.add(CheckRow(self.notifications_check, t("show_notifications_desc", self.lang)))
        self.sounds_check = QCheckBox(t("play_sounds", self.lang))
        notif_group.add(CheckRow(self.sounds_check, t("play_sounds_desc", self.lang)))
        layout.addWidget(notif_group)

        # Dosya Gezgini: sağ tık "TransferTCP ile Gönder" + "Gönder" menüsü (yalnızca Windows'ta)
        from ..utils import shell_menu
        self.shell_menu_check = QCheckBox(t("shell_menu", self.lang))
        self.shell_group = SettingGroup(t("group_explorer", self.lang))
        self.shell_group.add(CheckRow(self.shell_menu_check, t("shell_menu_desc", self.lang)))
        self.shell_group.setVisible(shell_menu.supported())
        layout.addWidget(self.shell_group)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ 2. Görünüm
    def _create_appearance_tab(self) -> QWidget:
        page, layout = self._page("tab_appearance")

        self.theme_combo = QComboBox()
        self.theme_combo.addItems([
            t("theme_system", self.lang),
            t("theme_dark", self.lang),
            t("theme_light", self.lang),
        ])
        self._prepare_field(self.theme_combo)
        self.theme_combo.currentIndexChanged.connect(self._preview)
        group = SettingGroup()
        group.add(self._row("theme", t("theme", self.lang), t("settings_theme_desc", self.lang), self.theme_combo))

        # Renk (vurgu): 10 renk tek sırada; seçili rengin adı satırın sağında. Seçim ana pencerede canlı önizlenir.
        self.accent_name_label = QLabel()
        self.accent_name_label.setObjectName("row_value")
        accent_row = group.add(self._row("accent", t("accent", self.lang), t("accent_desc", self.lang),
                                         self.accent_name_label, control_top=True))
        dots = QHBoxLayout()
        dots.setContentsMargins(0, 6, 0, 2)
        dots.setSpacing(8)
        self.accent_group = QButtonGroup(self)
        self.accent_group.setExclusive(True)
        for key, spec in ACCENTS.items():
            tip = accent_label(key, self.lang) + (f" {t('accent_default', self.lang)}" if key == DEFAULT_ACCENT else "")
            swatch = AccentSwatch(key, spec["accent"], tip, accent_row)
            swatch.clicked.connect(lambda checked=False, k=key: self._on_accent_chosen(k))
            self.accent_group.addButton(swatch)
            dots.addWidget(swatch)
            self._accent_btns[key] = swatch
        dots.addStretch()
        accent_row.body.addLayout(dots)
        layout.addWidget(group)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ 3. Transfer
    def _create_transfer_tab(self) -> QWidget:
        page, layout = self._page("tab_transfer")

        # Gelen dosyalar: nereye kaydedilir, bitince açılır mı, aynı adlı dosyanın üzerine yazılır mı
        incoming = SettingGroup(t("group_incoming", self.lang))
        self.download_folder_edit = QLineEdit()
        self._prepare_field(self.download_folder_edit, 0)
        self.browse_btn = self._button(t("browse", self.lang))
        self.browse_btn.clicked.connect(self._browse_folder)
        folder_row = incoming.add(self._row("folder", t("download_folder", self.lang),
                                            t("download_folder_desc", self.lang)))
        folder_field = QHBoxLayout()
        folder_field.setContentsMargins(0, 6, 0, 0)
        folder_field.setSpacing(8)
        folder_field.addWidget(self.download_folder_edit, 1)
        folder_field.addWidget(self.browse_btn)
        folder_row.body.addLayout(folder_field)
        self.auto_open_check = QCheckBox(t("auto_open", self.lang))
        incoming.add(CheckRow(self.auto_open_check, t("auto_open_desc", self.lang)))
        self.overwrite_check = QCheckBox(t("overwrite_existing", self.lang))
        incoming.add(CheckRow(self.overwrite_check, t("overwrite_existing_desc", self.lang)))
        layout.addWidget(incoming)

        # Hız ve sıra: hız sınırı (gönderim VE alım, dosya başına) ve aynı anda gönderilen dosya sayısı
        sending = SettingGroup(t("group_sending", self.lang))
        self.speed_limit_spin = StepperSpinBox()
        self.speed_limit_spin.setRange(0, 1000)
        self.speed_limit_spin.setValue(0)
        self.speed_limit_spin.setSuffix(t("speed_limit_suffix", self.lang))
        sending.add(self._row("gauge", t("speed_limit", self.lang), t("speed_limit_desc", self.lang),
                              self._prepare_field(self.speed_limit_spin, self._SPIN_W)))
        self.max_concurrent_spin = StepperSpinBox()
        self.max_concurrent_spin.setRange(1, 10)
        self.max_concurrent_spin.setValue(DEFAULT_MAX_CONCURRENT_TRANSFERS)
        sending.add(self._row("layers", t("concurrent_transfers", self.lang), t("concurrent_transfers_desc", self.lang),
                              self._prepare_field(self.max_concurrent_spin, self._SPIN_W)))
        layout.addWidget(sending)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ 4. Güvenlik
    def _create_security_tab(self) -> QWidget:
        page, layout = self._page("security")

        group = SettingGroup()
        self.encryption_check = QCheckBox(t("encryption_enabled", self.lang))
        group.add(CheckRow(self.encryption_check, t("encryption_desc", self.lang)))
        self.accept_anyone_check = QCheckBox(t("accept_from_anyone", self.lang))
        group.add(CheckRow(self.accept_anyone_check, t("accept_from_anyone_hint", self.lang)))
        layout.addWidget(group)

        identity = SettingGroup(t("security_identity_group", self.lang))
        fingerprint_row = identity.add(self._row("idcard", t("your_fingerprint", self.lang).rstrip(": "), " "))
        self.fingerprint_label = fingerprint_row.lbl_desc
        self.fingerprint_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.manage_trusted_btn = self._button(t("trusted_manage", self.lang))
        self.manage_trusted_btn.clicked.connect(self._open_trusted_devices)
        self.clear_trusted_btn = self._button()
        self.clear_trusted_btn.setIcon(trash_icon(glyph_color(is_dark(), "muted")))  # nötr; kırmızı onay kutusunda
        self.clear_trusted_btn.setIconSize(QSize(18, 18))
        self.clear_trusted_btn.setFixedSize(self._FIELD_H, self._FIELD_H)
        self.clear_trusted_btn.setToolTip(t("clear_trusted", self.lang))
        self.clear_trusted_btn.setAccessibleName(t("clear_trusted", self.lang))
        self.clear_trusted_btn.clicked.connect(self._clear_trusted_devices)
        trusted_row = identity.add(self._row("shield_check", t("trusted_devices_title", self.lang), " ",
                                             self.manage_trusted_btn))
        trusted_row.add_control(self.clear_trusted_btn)
        self.trusted_label = trusted_row.lbl_desc
        layout.addWidget(identity)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ 5. Ağ
    def _create_network_tab(self) -> QWidget:
        page, layout = self._page("tab_network")

        device_group = SettingGroup(t("group_device_settings", self.lang))
        self.device_name_edit = QLineEdit()
        self.device_name_edit.setPlaceholderText(get_hostname())
        device_group.add(self._row("text", t("device_name", self.lang), t("device_visible_hint", self.lang),
                                   self._prepare_field(self.device_name_edit)))
        self.hostname_value = self._value_label()
        device_group.add(self._row("laptop", t("computer_name", self.lang), t("computer_name_desc", self.lang),
                                   self.hostname_value))
        self.local_ip_value = self._value_label()
        device_group.add(self._row("network", t("local_ip", self.lang), t("local_ip_desc", self.lang),
                                   self.local_ip_value))
        layout.addWidget(device_group)

        connection = SettingGroup(t("group_network_settings", self.lang))
        self.port_spin = StepperSpinBox()
        self.port_spin.setRange(1024, 65535)
        self.port_spin.setValue(DEFAULT_TRANSFER_PORT)
        connection.add(self._row("plug", t("port", self.lang), t("port_desc", self.lang),
                                 self._prepare_field(self.port_spin, self._SPIN_W)))
        self.chunk_size_combo = QComboBox()
        self.chunk_size_combo.addItems(["512 KB", "1 MB", "2 MB", "4 MB"])
        self.chunk_size_combo.setCurrentText("1 MB")
        connection.add(self._row("chunks", t("chunk_size", self.lang), t("chunk_size_desc", self.lang),
                                 self._prepare_field(self.chunk_size_combo, self._SPIN_W)))
        layout.addWidget(connection)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ 6. Gelişmiş
    def _create_advanced_tab(self) -> QWidget:
        page, layout = self._page("tab_advanced_short")

        log_group = SettingGroup(t("group_logging", self.lang))
        self.logging_check = QCheckBox(t("enable_logging", self.lang))
        log_group.add(CheckRow(self.logging_check, t("enable_logging_desc", self.lang)))
        self.log_level_combo = QComboBox()
        log_levels = [
            ("DEBUG", t("log_debug", self.lang)),
            ("INFO", t("log_info", self.lang)),
            ("WARNING", t("log_warning", self.lang)),
            ("ERROR", t("log_error", self.lang)),
        ]
        for val, label in log_levels:
            self.log_level_combo.addItem(label, val)
        log_group.add(self._row("level", t("log_level", self.lang), t("log_level_desc", self.lang),
                                self._prepare_field(self.log_level_combo)))
        layout.addWidget(log_group)

        history_group = SettingGroup(t("group_history", self.lang))
        self.history_btn = self._button(t("history_open", self.lang))
        self.history_btn.setIcon(history_icon(glyph_color(is_dark(), "muted")))
        self.history_btn.setIconSize(QSize(18, 18))
        self.history_btn.clicked.connect(self._open_history)
        self.clear_history_btn = self._button()
        self.clear_history_btn.setIcon(trash_icon(glyph_color(is_dark(), "muted")))  # nötr; kırmızı onay kutusunda
        self.clear_history_btn.setIconSize(QSize(18, 18))
        self.clear_history_btn.setFixedSize(self._FIELD_H, self._FIELD_H)
        self.clear_history_btn.setToolTip(t("clear_history", self.lang))
        self.clear_history_btn.clicked.connect(self._clear_history_direct)
        history_row = history_group.add(self._row("history", t("history", self.lang), t("history_desc", self.lang),
                                                  self.history_btn))
        history_row.add_control(self.clear_history_btn)
        layout.addWidget(history_group)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ 7. Hakkında
    def _create_about_tab(self) -> QWidget:
        page, layout, _header = make_page()

        # Kimlik kartı: simge, ad, sürüm ve tanım, site bağlantısı
        from ..utils.remote_notice import SITE_URL

        self.hero = HeroCard("TransferTCP", f"{t('about_version_short', self.lang).format(self._current_version())}"
                                            f" — {t('about_tagline', self.lang)}")
        self.link_site = self.hero.add_line(LinkLabel("macik.com.tr", SITE_URL))
        layout.addWidget(self.hero)

        # Öne çıkanlar: her satırda vurgu renginde tik
        self.features = SettingGroup(t("about_highlights", self.lang))
        self._feature_rows = feature_rows(self.features, [t(key, self.lang) for key in (
            "about_feature_discovery", "about_feature_bidirectional", "about_feature_controls",
            "about_feature_fast", "about_feature_e2ee")])
        layout.addWidget(self.features)

        # Güncellemeler: iki kutu her uygulamada aynı ("Otomatik Kontrol Et" + "Otomatik Kur"; kur, kontrol kapalıyken
        # pasif), ortak kısa ipucu
        update_group = SettingGroup(t("group_updates", self.lang))
        self.auto_update_check = QCheckBox(t("auto_update", self.lang))
        self.auto_update_install = QCheckBox(t("auto_update_install", self.lang))
        self.auto_update_check.toggled.connect(self.auto_update_install.setEnabled)
        for box in (self.auto_update_check, self.auto_update_install):
            box.setToolTip(t("auto_update_tip", self.lang))  # ikisinde de aynı kısa ipucu
        update_group.add(CheckRow(self.auto_update_check))
        install_row = update_group.add(CheckRow(self.auto_update_install, t("auto_update_tip", self.lang)))
        self.update_hint = install_row.lbl_desc

        status = QFrame()
        status.setObjectName("setting_row")
        status_row = QHBoxLayout(status)
        status_row.setContentsMargins(14, 11, 14, 11)
        status_row.setSpacing(12)
        self.check_update_btn = self._button(t("check_now", self.lang))
        self.check_update_btn.setCursor(Qt.CursorShape.ArrowCursor)
        self.update_status = QLabel("")
        self.update_status.setObjectName("updateStatus")
        self.update_status.setWordWrap(True)
        from .widgets.update_check_ui import UpdateCheckAnimator
        self.update_check = UpdateCheckAnimator(self.check_update_btn, self.update_status, self)
        self.check_update_btn.clicked.connect(self._check_updates_manually)
        # Yeni sürüm varsa durum metni yerine bu düğme görünür; güncelleme penceresini açar (tıklamak kurmaz)
        self.update_open_btn = self._button()
        self.update_open_btn.setProperty("class", "primary")
        self.update_open_btn.clicked.connect(self._open_pending_update)
        self.update_open_btn.setVisible(False)
        status_row.addWidget(self.check_update_btn)
        status_row.addWidget(self.update_status, 1)
        status_row.addWidget(self.update_open_btn)
        status_row.addStretch()
        update_group.add(status)
        layout.addWidget(update_group)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------ simgeler
    def _icon_colors(self) -> tuple[str, str]:
        """(satır simgesi, sekme simgesi) renkleri: temanın yazı rengi ve soluk yazı rengi."""
        return ("#e8e8e8", "#9e9e9e") if is_dark() else ("#1a1a1a", "#616161")

    def _refresh_nav_icons(self) -> None:
        _tint, active = nav_colors("dark" if is_dark() else "light")
        idle = self._icon_colors()[1]
        for btn, (_key, icon) in zip(self.nav_buttons, self.NAV):
            btn.setIcon(settings_icon(icon, active if btn.isChecked() else idle))

    def _apply_icons(self) -> None:
        """Sekme, satır ve öne çıkanlar simgeleri güncel tema/vurgu renginde (tema canlı değişince de)."""
        if not getattr(self, "nav_buttons", None):
            return
        self._refresh_nav_icons()
        text, muted = self._icon_colors()
        for row in self._rows:
            row.set_icon_color(text)
        accent = update_accent_text(is_dark())
        for row in self._feature_rows:
            row.set_icon_color(accent)
        owner = self.parent()
        icon = owner.windowIcon() if owner is not None else QIcon()
        if icon.isNull():
            icon = QApplication.windowIcon()
        self.hero.set_app_icon(icon)
        self.history_btn.setIcon(history_icon(glyph_color(is_dark(), "muted")))
        self.clear_history_btn.setIcon(trash_icon(glyph_color(is_dark(), "muted")))
        self.clear_trusted_btn.setIcon(trash_icon(glyph_color(is_dark(), "muted")))

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._apply_icons()  # ekranın ölçeği belli: simgeler bu DPR'de keskin çizilir

    def _browse_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self,
            t("select_download_folder", self.lang),
            self.download_folder_edit.text() or get_default_download_dir(),
        )
        if folder:
            self.download_folder_edit.setText(folder)

    def _load_settings(self):
        self.device_name_edit.setText(self.config.get("general", "device_name", ""))
        self.hostname_value.setText(get_hostname())
        try:
            self.local_ip_value.setText(get_local_ip())
        except Exception:
            self.local_ip_value.setText("—")

        from ..utils.startup import is_in_startup
        self.auto_start_check.setChecked(is_in_startup())
        self._shell_menu_loaded = self._shell_menu_state()
        self.shell_menu_check.setChecked(self._shell_menu_loaded)
        self._fill_form(self.config.get)
        self._show_update_status()
        self._refresh_security_labels()

    def _fill_form(self, get) -> None:
        """Form alanlarını `get(bölüm, anahtar, yedek)` ile doldurur: kayıtlı ayarlar ya da varsayılanlar.
        Cihaz adı ve "Açılışta Başlat" kutusu burada DEĞİL (biri kimlik, öteki sistem durumu)."""
        self.start_minimized_check.setChecked(get("general", "start_minimized", True))
        self.notifications_check.setChecked(get("general", "notifications_enabled", True))
        self.sounds_check.setChecked(get("general", "play_sounds", True))

        self.download_folder_edit.setText(get_download_folder(get("transfer", "download_folder", "")))
        self.port_spin.setValue(get("transfer", "port", DEFAULT_TRANSFER_PORT))

        chunk_size = get("transfer", "chunk_size", DEFAULT_CHUNK_SIZE)
        chunk_map = {524288: "512 KB", 1048576: "1 MB", 2097152: "2 MB", 4194304: "4 MB"}
        self.chunk_size_combo.setCurrentText(chunk_map.get(chunk_size, "1 MB"))

        self.speed_limit_spin.setValue(get("transfer", "speed_limit", 0) // 1048576)
        self.max_concurrent_spin.setValue(get("transfer", "max_concurrent_transfers", DEFAULT_MAX_CONCURRENT_TRANSFERS))
        self.auto_open_check.setChecked(get("transfer", "auto_open_file", False))
        self.overwrite_check.setChecked(get("transfer", "overwrite_existing", True))

        theme = get("ui", "theme", "system")
        theme_map = {"system": 0, "dark": 1, "light": 2}
        self.theme_combo.setCurrentIndex(theme_map.get(theme, 0))
        lang = get("ui", "language", AUTO_LANGUAGE)
        lang_idx = self.language_combo.findData(lang)
        if lang_idx >= 0:
            self.language_combo.setCurrentIndex(lang_idx)
        saved_accent = get("ui", "accent", DEFAULT_ACCENT)
        self._set_accent(saved_accent if saved_accent in ACCENTS else DEFAULT_ACCENT)

        self.logging_check.setChecked(get("advanced", "enable_logging", True))
        current_log_level = get("advanced", "log_level", "WARNING")
        log_idx = self.log_level_combo.findData(current_log_level)
        if log_idx >= 0:
            self.log_level_combo.setCurrentIndex(log_idx)
        else:
            self.log_level_combo.setCurrentText(current_log_level)
        self.auto_update_check.setChecked(get("advanced", "auto_update_check", True))
        self.auto_update_install.setChecked(get("advanced", "auto_update_install", True))
        self.auto_update_install.setEnabled(self.auto_update_check.isChecked())
        self.encryption_check.setChecked(get("advanced", "encryption_enabled", True))
        self.accept_anyone_check.setChecked(get("advanced", "accept_from_anyone", False))

    def _save_settings(self):
        self.config.set("general", "device_name", self.device_name_edit.text())

        from ..utils.startup import add_to_startup, remove_from_startup
        if self.auto_start_check.isChecked():
            start_minimized = self.start_minimized_check.isChecked()
            if add_to_startup(minimized=start_minimized):
                self.config.set("general", "auto_start", True)
            else:
                MessageBox.warning(
                    self,
                    t("warning", self.lang),
                    t("autostart_failed", self.lang),
                )
                self.auto_start_check.setChecked(False)
        else:
            remove_from_startup()
            self.config.set("general", "auto_start", False)

        self._apply_shell_menu(lang=self.language_combo.currentData() or self.lang)

        self.config.set("general", "start_minimized", self.start_minimized_check.isChecked())
        self.config.set("general", "notifications_enabled", self.notifications_check.isChecked())
        self.config.set("general", "play_sounds", self.sounds_check.isChecked())

        self.config.set("transfer", "download_folder", self.download_folder_edit.text())
        self.config.set("transfer", "port", self.port_spin.value())

        chunk_map = {"512 KB": 524288, "1 MB": 1048576, "2 MB": 2097152, "4 MB": 4194304}
        self.config.set("transfer", "chunk_size", chunk_map.get(self.chunk_size_combo.currentText(), DEFAULT_CHUNK_SIZE))
        self.config.set("transfer", "speed_limit", self.speed_limit_spin.value() * 1048576)
        self.config.set("transfer", "max_concurrent_transfers", self.max_concurrent_spin.value())
        self.config.set("transfer", "auto_open_file", self.auto_open_check.isChecked())
        self.config.set("transfer", "overwrite_existing", self.overwrite_check.isChecked())

        self.config.set("ui", "theme", self._selected_theme())
        lang = self.language_combo.currentData() or self.lang
        self.config.set("ui", "language", lang)
        self.config.set("ui", "accent", self._accent_key)

        enable_logging = self.logging_check.isChecked()
        log_level = self.log_level_combo.currentData() or "WARNING"
        self.config.set("advanced", "enable_logging", enable_logging)
        self.config.set("advanced", "log_level", log_level)
        self.config.set("advanced", "auto_update_check", self.auto_update_check.isChecked())
        self.config.set("advanced", "auto_update_install", self.auto_update_install.isChecked())
        self.config.set("advanced", "encryption_enabled", self.encryption_check.isChecked())
        self.config.set("advanced", "accept_from_anyone", self.accept_anyone_check.isChecked())

        from ..utils.logger import get_logger
        logger = get_logger()
        logger.set_level(log_level)
        logger.set_enabled(enable_logging)

        self.settings_changed.emit()
        self.accept()

    # ------------------------------------------------------------------ canlı önizleme
    def _set_accent(self, key: str) -> None:
        self._accent_key = key
        button = self._accent_btns.get(key)
        if button is not None:
            button.setChecked(True)
        self.accent_name_label.setText(accent_label(key, self.lang))

    def _on_accent_chosen(self, key: str) -> None:
        self._set_accent(key)
        self._preview()

    def _selected_theme(self) -> str:
        idx = self.theme_combo.currentIndex()
        return ["system", "dark", "light"][idx] if 0 <= idx <= 2 else "system"

    def _preview(self, *_args) -> None:
        """Tema/dil/vurgu seçimini kaydetmeden ana pencerede dener; çerçevemiz de yeni vurguyu alır."""
        if self._loading:
            return
        owner = self.parent()
        preview = getattr(owner, "preview_appearance", None)
        if callable(preview):
            self._previewed = True
            preview(theme=self._selected_theme(), language=self.language_combo.currentData() or AUTO_LANGUAGE,
                    accent=self._accent_key)
            self.refresh_chrome()
            self._apply_icons()  # sekme/satır simgeleri ve geçmiş düğmeleri yeni tema/vurgu renginde

    def reject(self) -> None:  # noqa: D401
        """İptal / Esc / ✕: önizlenen tema, dil ve vurgu eski hâline döner."""
        owner = self.parent()
        restore = getattr(owner, "restore_appearance", None)
        if callable(restore) and getattr(self, "_previewed", False):
            restore()
        super().reject()

    def _get_update_checker(self):
        parent_window = self.parent()
        if parent_window is not None and hasattr(parent_window, "update_checker"):
            return parent_window.update_checker
        from ..utils.updater import UpdateChecker
        return UpdateChecker()

    def _on_check_message(self, level: str, _title: str, _message: str):
        if level != "info":
            self._check_failed = True

    def _check_updates_manually(self):
        if self._checking_updates:
            return
        checker = self._get_update_checker()
        if checker is None:
            return
        if self._update_checker is not checker:
            if self._update_checker is not None:
                try:
                    self._update_checker.manual_check_finished.disconnect(self._on_manual_update_done)
                    self._update_checker.check_message.disconnect(self._on_check_message)
                except TypeError:
                    pass
            self._update_checker = checker
            checker.manual_check_finished.connect(self._on_manual_update_done)
            checker.check_message.connect(self._on_check_message)

        self._checking_updates = True
        self._check_failed = False
        self.update_open_btn.setVisible(False)  # denetim bitince yeni sürüm hâlâ varsa geri gelir
        self.update_status.setVisible(True)
        self.update_check.start(t("checking_updates", self.lang))
        checker.check_for_updates(show_message=True)

    def _pending_update_version(self) -> str:
        pending = getattr(self.parent(), "update_version", "")
        return pending if isinstance(pending, str) else ""

    def _show_update_status(self, failed: bool = False, checked: bool = False):
        """Pop-up yerine ayarlardaki durum satırı: güncel / denetlenemedi; yeni sürüm varsa satır yerine düğme."""
        pending = self._pending_update_version()
        if pending:
            self.show_pending_update(pending)
            return
        if failed:
            text = t("update_status_failed", self.lang)
        elif checked:
            from ..utils.updater import UpdateChecker
            text = t("update_status_current", self.lang).format(version=UpdateChecker().get_current_version())
        else:
            text = ""
        self.update_status.setText(text)
        self.update_status.setVisible(bool(text))

    def show_pending_update(self, version: str):
        """Yeni sürüm varsa "↑ Güncelle · vX" düğmesi durum metninin yerini alır (FlexiKey'deki gibi)."""
        version = str(version or "")
        self.update_open_btn.setVisible(bool(version))
        self.update_status.setVisible(not version and bool(self.update_status.text()))
        if version:
            self.update_open_btn.setText("↑  " + t("update_pill", self.lang).format(version=version))
            self.update_open_btn.setToolTip(t("update_pill_tip", self.lang).format(version=version))

    def _open_pending_update(self):
        """Ayarlar kapanır (kaydedilmemiş değişiklikler uygulanmaz) ve güncelleme penceresi açılır: Ayarlar kalıcı
        (modal) olduğundan üstünde açılan güncelleme penceresi tıklanamazdı."""
        window = self.parent()
        self.reject()
        if window is not None and hasattr(window, "show_pending_update"):
            QTimer.singleShot(0, window.show_pending_update)

    def _on_manual_update_done(self):
        self._checking_updates = False
        pending = self._pending_update_version()
        if pending:
            self.update_check.cancel()
            self.update_status.clear()  # "Kontrol ediliyor…" sonradan geri görünmesin
            self.show_pending_update(pending)
        elif getattr(self, "_check_failed", False):
            self.update_check.finish("fail", t("update_status_failed", self.lang))
        else:
            from ..utils.updater import UpdateChecker
            version = UpdateChecker().get_current_version()
            self.update_check.finish("ok", t("update_status_current", self.lang).format(version=version))

    def _on_auto_start_changed(self, state):
        pass

    @staticmethod
    def _shell_menu():
        from ..utils.shell_menu import ShellMenu
        return ShellMenu()

    def _shell_menu_state(self) -> bool:
        from ..utils import shell_menu
        if not shell_menu.supported():
            return False
        try:
            return self._shell_menu().is_enabled()
        except Exception:
            return False

    def _apply_shell_menu(self, lang: str) -> None:
        """Sağ tık menüsü kutusu değiştiyse kayıtları yazar/siler (değişmediyse dokunmaz; dil değiştiyse yazı
        uygulama dili kaydedilince yenilenir, bkz. app). Yazılamazsa uyarır ve kutu eski hâline döner."""
        from ..utils import shell_menu
        wanted = self.shell_menu_check.isChecked()
        if not shell_menu.supported() or wanted == getattr(self, "_shell_menu_loaded", False):
            return
        menu = self._shell_menu()
        lang = get_active_language(lang)
        ok = menu.enable(t("shell_menu_verb", lang)) if wanted else menu.disable()
        if ok:
            self._shell_menu_loaded = wanted
            self.config.set("general", "shell_menu", wanted)
            return
        MessageBox.warning(self, t("warning", self.lang), t("shell_menu_failed", self.lang))
        self.shell_menu_check.setChecked(not wanted)

    def _open_trusted_devices(self):
        from .trusted_devices_dialog import TrustedDevicesDialog
        dialog = TrustedDevicesDialog(self, self.lang, on_forget=self.forget_device)
        dialog.exec()
        dialog.deleteLater()
        self._refresh_security_labels()

    # Uygulama bağlar: güvenilenlerden çıkarılan cihazın kabul edilmiş gönderim izinleri de düşer
    forget_device = None

    def _refresh_security_labels(self):
        from ..core.crypto import format_fingerprint, get_local_fingerprint, list_trusted_devices
        try:
            fingerprint = format_fingerprint(get_local_fingerprint())
        except Exception:
            fingerprint = "—"
        self.fingerprint_label.setText(fingerprint)  # satır başlığı "Bu cihazın donanım kimliği"; altında yalnızca değer
        count = len(list_trusted_devices())
        self.trusted_label.setText(t("trusted_count", self.lang).format(count=count))

    def _clear_trusted_devices(self):
        from .trust_dialog import ask_confirm
        from ..core.crypto import clear_trusted_devices
        from ..core.crypto import list_trusted_devices
        if not ask_confirm(
            self,
            t("clear_trusted", self.lang),
            t("trusted_clear_confirm", self.lang),
            t("yes", self.lang),
            t("no", self.lang),
        ):
            return
        fingerprints = [str(d.get("fingerprint") or "") for d in list_trusted_devices()]
        clear_trusted_devices()
        if self.forget_device is not None:
            for fingerprint in fingerprints:
                self.forget_device(fingerprint)
        self._refresh_security_labels()  # sonuç satır içi: "0 güvenilen cihaz"

    def _open_history(self):
        from .history_dialog import show_history_dialog
        show_history_dialog(self, self.lang)

    def _clear_history_direct(self):
        from .trust_dialog import ask_confirm
        if not ask_confirm(
            self,
            t("clear_history", self.lang),
            t("clear_history_confirm", self.lang),
            t("yes", self.lang),
            t("no", self.lang),
        ):
            return
        from ..models.database import get_database
        get_database().clear_history()
        self.clear_history_btn.setEnabled(False)  # sonuç satır içi: temizlenecek bir şey kalmadı
        self.clear_history_btn.setToolTip(t("history_cleared", self.lang))

    def _reset_settings(self):
        """Önce sorar; yalnızca FORMU varsayılanlarla doldurur. Kaydet'e basılana kadar hiçbir şey yazılmaz
        (İptal her şeyi geri alır). Cihaz adı korunur; ilk kurulum bayrağına dokunulmaz. "Açılışta Başlat" da
        olduğu gibi kalır: uygulamanın tercihi değil Windows'un başlangıç kaydıdır; sıfırlama ardından Kaydet onu
        sessizce kapatıyordu."""
        from .trust_dialog import ask_confirm
        if not ask_confirm(
            self,
            t("reset_confirm_title", self.lang),
            t("reset_confirm_text", self.lang),
            t("yes", self.lang),
            t("no", self.lang),
        ):
            return
        defaults = self.config.defaults()

        def get(section, key, fallback=None):
            return defaults.get(section, {}).get(key, fallback)

        self._loading = True  # alanlar tek tek değişirken ara önizleme tetiklenmesin
        try:
            self._fill_form(get)
        finally:
            self._loading = False
        self._preview()  # tema/dil/vurgu ana pencerede denenir; İptal eski görünüme döndürür
