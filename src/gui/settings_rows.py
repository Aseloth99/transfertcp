"""Ayarlar penceresinin yapı taşları (Lumina 1.3 düzeni; MediaCompressor / TransferTCP / FlexiKey'de bayt bayt aynı
dosya, yalnızca PyQt6'ya bağlı).

Windows 11 Ayarlar düzeni: solda tek renk simgeli sekmeler, sağda sayfalar. Her sayfa bir başlık ve gruplanmış
satırlardan oluşur; her ayar tek satırdır: solda simge (onay kutusunda kutunun kendisi), ortada başlık ve kısa
açıklama, sağda kontrol. İlgili satırlar başlıklı bir kartta toplanır, aralarında ince çizgi olur.

Renkler uygulamanın stil sayfasından nesne adlarıyla gelir:
    QLabel#section_header (sayfa başlığı), QLabel#group_caption, QFrame#setting_card, QFrame#row_divider,
    QWidget#setting_row, QLabel#row_title, QLabel#row_desc, QLabel#row_value, QLabel#feature_text,
    QFrame#about_hero, QLabel#about_name, QLabel#about_version, QWidget#settings_page, QLabel#sidebar_version.
"""

from __future__ import annotations

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtGui import QFont, QFontMetrics, QIcon
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

ROW_ICON = 18       # satır simgesi = onay kutusu göstergesi (18 px): başlıklar aynı hizadan başlar
ROW_GAP = 10        # simge/gösterge ile başlık arası (onay kutusunun `spacing: 10px` değeri)
ROW_PAD_X = 14
ROW_PAD_Y = 11
CONTROL_WIDTH = 196  # sağdaki açılır kutuların genişliği (dil adları sığar)
NAV_HEIGHT = 38
NAV_ICON = 18


def _dpr(widget: QWidget) -> float:
    try:
        return max(1.0, float(widget.devicePixelRatioF() or 1.0))
    except RuntimeError:
        return 1.0


def set_label_icon(label: QLabel, icon: QIcon, size: int = ROW_ICON) -> None:
    """Simgeyi etiketin ekran ölçeğinde (DPR) keskin çizer."""
    label.setPixmap(icon.pixmap(QSize(size, size), _dpr(label)))


class SettingRow(QWidget):
    """Bir ayar satırı: [simge] başlık + açıklama [kontrol]. `body` başlığın altına (aynı hizada) ek içerik alır."""

    def __init__(self, icon: str | None, title: str, desc: str = "", control: QWidget | None = None,
                 parent: QWidget | None = None, control_top: bool = False) -> None:
        super().__init__(parent)
        self.setObjectName("setting_row")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.icon_name = icon
        outer = QHBoxLayout(self)
        outer.setContentsMargins(ROW_PAD_X, ROW_PAD_Y, ROW_PAD_X, ROW_PAD_Y)
        outer.setSpacing(ROW_GAP)

        self.icon_label = QLabel(self)
        self.icon_label.setObjectName("row_icon")
        self.icon_label.setFixedSize(ROW_ICON, ROW_ICON)
        self.icon_label.setVisible(icon is not None)
        # simge başlığın ilk satırıyla hizalı (açıklama ya da ek içerik altında uzasa da)
        outer.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignTop)

        texts = QVBoxLayout()
        texts.setContentsMargins(0, 0, 0, 0)
        texts.setSpacing(2)
        self.lbl_title = QLabel(title, self)
        self.lbl_title.setObjectName("row_title")
        self.lbl_title.setWordWrap(True)
        texts.addWidget(self.lbl_title)
        self.lbl_desc: QLabel | None = None
        if desc:
            self.lbl_desc = QLabel(desc, self)
            self.lbl_desc.setObjectName("row_desc")
            self.lbl_desc.setWordWrap(True)
            texts.addWidget(self.lbl_desc)
        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(6)
        texts.addLayout(self.body)
        outer.addLayout(texts, 1)

        self.control = control
        self.controls = QHBoxLayout()
        self.controls.setContentsMargins(0, 0, 0, 0)
        self.controls.setSpacing(8)
        if control is not None:
            control.setParent(self)
            self.controls.addWidget(control)
        outer.addLayout(self.controls, 0)
        outer.setAlignment(self.controls, Qt.AlignmentFlag.AlignTop if control_top else Qt.AlignmentFlag.AlignVCenter)

    def add_control(self, widget: QWidget) -> QWidget:
        """Sağa ikinci bir kontrol (ör. "Gözat" yanında, "Temizle" düğmesi)."""
        widget.setParent(self)
        self.controls.addWidget(widget)
        return widget

    def set_icon_color(self, color) -> None:
        if self.icon_name is None:
            return
        from .settings_icons import settings_icon

        set_label_icon(self.icon_label, settings_icon(self.icon_name, color))


class CheckRow(QWidget):
    """Onay kutusu satırı: kutunun kendi yazısı başlıktır (beş uygulamada aynı metinler); açıklama yazının hizasında."""

    def __init__(self, checkbox: QCheckBox, desc: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("setting_row")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.checkbox = checkbox
        lay = QVBoxLayout(self)
        lay.setContentsMargins(ROW_PAD_X, ROW_PAD_Y, ROW_PAD_X, ROW_PAD_Y)
        lay.setSpacing(2)
        checkbox.setParent(self)
        lay.addWidget(checkbox)
        self.lbl_desc: QLabel | None = None
        if desc:
            self.lbl_desc = QLabel(desc, self)
            self.lbl_desc.setObjectName("row_desc")
            self.lbl_desc.setWordWrap(True)
            self.lbl_desc.setContentsMargins(ROW_ICON + ROW_GAP, 0, 0, 0)
            lay.addWidget(self.lbl_desc)


class SettingGroup(QWidget):
    """İsteğe bağlı grup başlığı + satırları çizgiyle ayrılmış tek kart."""

    def __init__(self, caption: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("setting_group")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.lbl_caption: QLabel | None = None
        if caption:
            self.lbl_caption = QLabel(caption, self)
            self.lbl_caption.setObjectName("group_caption")
            lay.addWidget(self.lbl_caption)
        self.card = QFrame(self)
        self.card.setObjectName("setting_card")
        self.rows_layout = QVBoxLayout(self.card)
        self.rows_layout.setContentsMargins(0, 0, 0, 0)
        self.rows_layout.setSpacing(0)
        lay.addWidget(self.card)
        self.rows: list[QWidget] = []

    def add(self, row: QWidget) -> QWidget:
        if self.rows_layout.count():
            line = QFrame(self.card)
            line.setObjectName("row_divider")
            line.setFixedHeight(1)
            self.rows_layout.addWidget(line)
        row.setParent(self.card)
        self.rows_layout.addWidget(row)
        self.rows.append(row)
        return row


def make_page(title: str = "") -> tuple[QWidget, QVBoxLayout, QLabel | None]:
    """Kaydırmasız sayfa: isteğe bağlı başlık (nötr 16 px / 700, `section_header`) ve 14 px aralıklı gruplar."""
    page = QWidget()
    page.setObjectName("settings_page")
    page.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    layout = QVBoxLayout(page)
    layout.setContentsMargins(6, 2, 6, 2)
    layout.setSpacing(14)
    header = None
    if title:
        header = QLabel(title, page)
        header.setObjectName("section_header")
        layout.addWidget(header)
    return page, layout, header


class HeroCard(QFrame):
    """Hakkında sayfasının kimlik kartı: uygulama simgesi, ad, sürüm satırı ve altına eklenen bağlantı."""

    def __init__(self, name: str, version_line: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("setting_card")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(14)
        self.icon_label = QLabel(self)
        self.icon_label.setObjectName("about_icon")
        self.icon_label.setFixedSize(48, 48)
        lay.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignVCenter)
        self.texts = QVBoxLayout()
        self.texts.setContentsMargins(0, 0, 0, 0)
        self.texts.setSpacing(2)
        self.lbl_name = QLabel(name, self)
        self.lbl_name.setObjectName("about_name")
        self.texts.addWidget(self.lbl_name)
        self.lbl_version = QLabel(version_line, self)
        self.lbl_version.setObjectName("about_version")
        self.lbl_version.setWordWrap(True)
        self.texts.addWidget(self.lbl_version)
        lay.addLayout(self.texts, 1)

    def add_line(self, widget: QWidget) -> QWidget:
        widget.setParent(self)
        self.texts.addWidget(widget, 0, Qt.AlignmentFlag.AlignLeft)
        return widget

    def set_app_icon(self, icon: QIcon) -> None:
        set_label_icon(self.icon_label, icon, 48)


def feature_rows(group: SettingGroup, lines: list[str]) -> list[SettingRow]:
    """Öne çıkanlar: her satırda vurgu renginde tik, satırlar arasında çizgi yok (tek liste)."""
    group.rows_layout.setContentsMargins(0, 4, 0, 4)
    rows = []
    for line in lines:
        row = SettingRow("check", line)
        row.layout().setContentsMargins(ROW_PAD_X, 5, ROW_PAD_X, 5)
        row.lbl_title.setObjectName("feature_text")
        row.setParent(group.card)
        group.rows_layout.addWidget(row)
        rows.append(row)
    return rows


def make_nav_button(text: str, parent: QWidget) -> QPushButton:
    btn = QPushButton(text, parent)
    btn.setObjectName("nav_btn")
    btn.setCheckable(True)
    btn.setAutoExclusive(True)
    btn.setFixedHeight(NAV_HEIGHT)
    btn.setIconSize(QSize(NAV_ICON, NAV_ICON))
    btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


def page_width(dialog_width: int, sidebar: QWidget, margin: int = 12, gap: int = 14) -> int:
    """Sayfa alanının genişliği: içerik genişliği - kenar boşlukları - kenar çubuğu - ara (2 px çerçeve payıyla)."""
    return dialog_width - 2 * margin - sidebar.width() - gap - 2


def fit_pages(stack: QWidget, width: int) -> int:
    """Sayfalar kaydırmasızdır: sarılan açıklamalar `width` genişliğinde kaç satır tutuyorsa o kadar yükseklik gerekir.
    Yığının en küçük yüksekliği en uzun sayfaya eşitlenir; pencere o yükseklikte açılır (Qt üst pencerenin boyunu
    sarılan yazıların gerçek satır sayısına göre hesaplamaz, sayfa kısa kalıp açıklamaları kırpıyordu)."""
    best = 0
    for index in range(stack.count()):
        page = stack.widget(index)
        # sizeHint sarılan yazıları dar bir tahminle ölçer (fazla satır, gereğinden uzun pencere): asıl ölçü heightForWidth
        height = page.heightForWidth(width) if page.hasHeightForWidth() else -1
        if height <= 0:
            height = page.sizeHint().height()
        best = max(best, height, page.minimumSizeHint().height())
    stack.setMinimumHeight(best)
    return best


def fit_sidebar(sidebar: QWidget, buttons: list[QPushButton], minimum: int = 168) -> None:
    """Seçili sekme kalın yazılır; en uzun ad kalınken de sığsın (Lumina ile aynı hesap)."""
    font = QFont(buttons[0].font())
    font.setPixelSize(13)
    font.setBold(True)
    text = max(QFontMetrics(font).horizontalAdvance(b.text().replace("&&", "&")) for b in buttons)
    # 8 + 8 kenar boşluğu + 2 çerçeve, 3 vurgu çizgisi + 7 sol dolgu, 18 simge + 6 ara, 16 sağ dolgu, 8 nefes payı
    sidebar.setFixedWidth(max(minimum, text + 76))
