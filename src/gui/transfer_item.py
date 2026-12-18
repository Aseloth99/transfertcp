"""Transfer item widget"""

from PyQt6.QtWidgets import (QApplication, QWidget, QListWidget, QListWidgetItem, QLabel, 
                            QHBoxLayout, QVBoxLayout, QPushButton, QProgressBar, QMenu)
import os
import time

from PyQt6.QtCore import Qt, pyqtSignal, QRect, QSize, QTimer
from PyQt6.QtGui import QFont, QCursor, QPainter, QColor, QPalette

from ..models.transfer import Transfer, TransferStatus, TransferDirection
from ..utils.error_text import localize_error
from ..utils.helpers import format_bytes, format_duration, format_eta, format_speed
from ..utils.locales import configured_language, t
from ..utils.transfer_labels import wait_labels
from . import history_dialog
from .icons import menu_icon
from .widgets.card_list import CardListWidget
from .widgets.elided_label import ElidedLabel
from .widgets.glyph_icons import glyph_color, glyph_icon
from .widgets.tone import set_tone
from .widgets.plain_text import plain_label, plain_tip
from .widgets.smooth_progress import SmoothProgressBar


class _BadgeLabel(QLabel):
    """Durum rozeti: zemin ve renk QSS'ten (QLabel#transferBadge[badge=...]), simge o renkle vektör çizilir.

    Eskiden "✓", "!", "II" karakterleri yazılıyordu: yazı tipine göre ince, kaymış ya da farklı boyda görünüyordu."""

    _GLYPH = 20

    def __init__(self, parent=None):
        super().__init__(parent)
        self._glyph = ""

    def glyph(self) -> str:
        return self._glyph

    def set_glyph(self, kind: str) -> None:
        if kind != self._glyph:
            self._glyph = kind
            self.update()

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        if not self._glyph:
            return
        size = self._GLYPH
        color = self.palette().color(QPalette.ColorRole.WindowText).name()
        painter = QPainter(self)
        glyph_icon(self._glyph, color, size).paint(
            painter, QRect((self.width() - size) // 2, (self.height() - size) // 2, size, size)
        )
        painter.end()


class TransferItemWidget(QWidget):
    """Custom widget for transfer list item"""

    # Hız / kalan süre yazısı saniyede ~2 kez yenilenir ve hafifçe yumuşatılır (100 ms'de bir değişince titriyordu)
    SPEED_REFRESH_S = 0.5
    SPEED_SMOOTHING = 0.5  # yeni örneğin ağırlığı (model hızı zaten EMA; bu yalnızca gösterilen değeri sakinleştirir)

    pause_clicked = pyqtSignal(str)  # transfer_id
    resume_clicked = pyqtSignal(str)
    cancel_clicked = pyqtSignal(str)
    
    def __init__(self, transfer: Transfer, parent=None):
        super().__init__(parent)
        self.transfer = transfer
        self.lang = configured_language()
        self._shown_speed = 0.0
        self._speed_stamp = None  # son hız yazısının zamanı (monotonic)
        self._speed_text = ""
        self.setObjectName("TransferItemWidget")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        
        # Update timer - faster updates for smoother progress
        # Create timer BEFORE calling _update_ui() to avoid AttributeError
        self.update_timer = QTimer()
        self.update_timer.timeout.connect(self._update_ui)
        
        self._setup_ui()
        self._update_ui()
        
        # Start timer after UI is set up
        self.update_timer.start(100)  # Update every 100ms for smoother progress
        
        # Connect to transfer status changes to update count
        # Note: Transfer object doesn't have signals, so we'll update count in _update_ui
    
    def _setup_ui(self):
        """Kart düzeni: solda durum rozeti, sağda üç satır (ad + düğmeler / ilerleme çubuğu / bilgi + hız)."""
        relative_path = getattr(self.transfer, "relative_path", None)
        is_folder_transfer = relative_path is not None
        self.is_folder_transfer = is_folder_transfer

        root = QHBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(12)

        # Rozet: yön oku (gönderim yukarı, alma aşağı); bitince onay, hatada ünlem simgesi (bkz. _update_badge)
        self.direction_label = _BadgeLabel()
        self.direction_label.setObjectName("transferBadge")
        self.direction_label.setFixedSize(38, 38)
        root.addWidget(self.direction_label, 0, Qt.AlignmentFlag.AlignVCenter)

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(5)

        # Üst satır: ad (klasör aktarımında "klasör / dosya") ve düğmeler
        if is_folder_transfer:
            folder_name = relative_path.split("/")[0] if "/" in relative_path else t("folder_default", self.lang)
            display_text = f"{folder_name} / {self.transfer.filename}"
        else:
            display_text = self.transfer.filename
        self.filename_label = ElidedLabel(display_text)
        font = QFont()
        font.setPointSize(10)
        font.setBold(True)
        self.filename_label.setFont(font)

        self.pause_btn = QPushButton()
        self.pause_btn.setObjectName("transferActionBtn")
        self.pause_btn.setFixedSize(28, 28)
        self.pause_btn.setIconSize(QSize(14, 14))
        self.pause_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.pause_btn.clicked.connect(lambda: self._on_pause_clicked())
        self.pause_btn.setToolTip(t("pause_local_tooltip", self.lang))

        self.cancel_btn = QPushButton()
        self.cancel_btn.setObjectName("transferCancelBtn")
        self.cancel_btn.setFixedSize(28, 28)
        self.cancel_btn.setIconSize(QSize(14, 14))
        self.cancel_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.cancel_btn.clicked.connect(lambda: self._on_cancel_clicked())
        self.cancel_btn.setToolTip(t("cancel_tooltip", self.lang))
        self._set_icon(self.pause_btn, "pause")
        self._set_icon(self.cancel_btn, "close")

        top_layout = QHBoxLayout()
        top_layout.setSpacing(6)
        top_layout.addWidget(self.filename_label, 1)
        top_layout.addWidget(self.pause_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        top_layout.addWidget(self.cancel_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        # Orta satır: ince ilerleme çubuğu ve yüzde
        self.progress_bar = SmoothProgressBar()
        self.progress_bar.setObjectName("transferBar")
        self.progress_bar.setMinimum(0)
        self.progress_bar.setMaximum(100)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setFixedHeight(8)
        self.progress_bar.setProperty("state", "running")
        self.percent_label = QLabel("0%")
        self.percent_label.setObjectName("transferPercent")
        self.percent_label.setFixedWidth(44)
        self.percent_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        bar_layout = QHBoxLayout()
        bar_layout.setSpacing(10)
        bar_layout.addWidget(self.progress_bar, 1, Qt.AlignmentFlag.AlignVCenter)
        bar_layout.addWidget(self.percent_label)

        # Alt satır: bilgi (sol) ve hız / kalan süre (sağ)
        self.info_label = plain_label(QLabel())  # cihaz adı / hata gerekçesi karşıdan gelebilir
        info_font = QFont()
        info_font.setPointSize(8)
        self.info_label.setFont(info_font)
        set_tone(self.info_label, "body")
        self.speed_label = plain_label(QLabel())
        self.speed_label.setFont(info_font)
        set_tone(self.speed_label, "muted")
        info_layout = QHBoxLayout()
        info_layout.setSpacing(8)
        info_layout.addWidget(self.info_label)
        info_layout.addStretch()
        info_layout.addWidget(self.speed_label)

        column.addLayout(top_layout)
        column.addLayout(bar_layout)
        column.addLayout(info_layout)
        root.addLayout(column, 1)

        self.setFixedHeight(86)
        self._update_badge()
        if is_folder_transfer:
            self.setProperty("isFolderTransfer", True)

    def _dark(self) -> bool:
        """Tema koyu mu (MainWindow.apply_theme uygulama özelliğine yazar)?"""
        app = QApplication.instance()
        value = app.property("tt_dark") if app is not None else None
        return True if value is None else bool(value)

    def _set_icon(self, button: QPushButton, kind: str, tone: str = "normal") -> None:
        button.setIcon(glyph_icon(kind, glyph_color(self._dark(), tone), 16))

    def _update_badge(self) -> None:
        """Rozet: çalışırken yön oku; bitince onay, hatada ünlem, iptalde çarpı (renk tonu QSS'te `badge` özelliğinden)."""
        status = self.transfer.status
        send = self.transfer.direction == TransferDirection.SEND
        if status == TransferStatus.COMPLETED:
            glyph, tone = "check", "ok"
        elif status == TransferStatus.FAILED:
            glyph, tone = "alert", "err"
        elif status == TransferStatus.CANCELLED:
            glyph, tone = "close", "muted"
        elif status == TransferStatus.PAUSED:
            glyph, tone = "pause", "warn"
        else:
            glyph, tone = ("arrow_up" if send else "arrow_down"), ("info" if send else "ok")
        self.direction_label.set_glyph(glyph)
        if self.direction_label.property("badge") != tone:
            self.direction_label.setProperty("badge", tone)
            style = self.direction_label.style()
            style.unpolish(self.direction_label)
            style.polish(self.direction_label)

    def _set_bar_state(self, state: str) -> None:
        if self.progress_bar.property("state") != state:
            self.progress_bar.setProperty("state", state)
            style = self.progress_bar.style()
            style.unpolish(self.progress_bar)
            style.polish(self.progress_bar)

    def _update_ui(self):
        """Update UI based on transfer state"""
        transfer = self.transfer
        
        # Update progress bar
        if transfer.status == TransferStatus.COMPLETED or transfer.is_complete:
            progress = 100
        else:
            progress = int(transfer.progress)
        self.progress_bar.setValue(progress)
        pct = t("pct", self.lang).format(progress)  # "%41" in Turkish, "41%" in English
        self.progress_bar.setFormat(pct)
        self.percent_label.setText(pct)
        
        # Update status
        status_text = self._get_status_text()
        
        # Update info label
        size_text = f"{format_bytes(transfer.bytes_transferred)} / {format_bytes(transfer.filesize)}"
        device_text = f"{transfer.device_name}"
        
        # Track previous status to detect changes
        previous_status = getattr(self, '_previous_status', None)
        status_changed = previous_status != transfer.status
        self._previous_status = transfer.status
        
        lang = self.lang
        if transfer.status == TransferStatus.COMPLETED:
            verified = bool(getattr(transfer, "integrity_verified", False) and transfer.checksum)
            key = "transfer_info_verified" if verified else "transfer_info_completed"
            self.info_label.setText(t(key, lang).format(device=device_text))
            self.info_label.setToolTip(plain_tip(t("integrity_tooltip", lang).format(hash=transfer.checksum))
                                       if verified else "")
            set_tone(self.info_label, "ok")
            elapsed = transfer.elapsed_time
            size_str = format_bytes(transfer.filesize)
            if elapsed > 0:
                self.speed_label.setText(f"{size_str} · {format_duration(elapsed, lang)}")
            else:
                self.speed_label.setText(size_str)
            set_tone(self.speed_label, "muted")
            self.update_timer.stop()
            # Update count when transfer completes
            if status_changed:
                self._notify_count_update()
        elif transfer.status == TransferStatus.FAILED:
            self.info_label.setText(t("transfer_info_failed", lang).format(error=localize_error(transfer.error_message or t("unknown_error", lang), lang)))
            set_tone(self.info_label, "err")
            self.speed_label.setText(format_bytes(transfer.filesize))
            set_tone(self.speed_label, "muted")
            self.update_timer.stop()
            # Update count when transfer fails
            if status_changed:
                self._notify_count_update()
        elif transfer.status == TransferStatus.CANCELLED:
            self.info_label.setText(t("transfer_info_cancelled", lang).format(device=device_text))
            set_tone(self.info_label, "warn")
            self.speed_label.setText(format_bytes(transfer.filesize))
            set_tone(self.speed_label, "muted")
            self.update_timer.stop()
            # Update count when transfer is cancelled
            if status_changed:
                self._notify_count_update()
        else:
            # Bekleme türü: sırada / yeniden deneniyor / onay bekliyor / bekliyor
            wait = wait_labels(transfer, lang)
            if wait is not None and wait[0] is not None:
                self.info_label.setText(wait[0])
                set_tone(self.info_label, "warn")
                self.speed_label.setText("")
            else:
                self.info_label.setText(f"{size_text} · {device_text}")
                set_tone(self.info_label, "body")

            # Update speed and ETA
            if transfer.status == TransferStatus.TRANSFERRING and transfer.speed > 0:
                self.speed_label.setText(self._speed_eta_text(lang))
            elif transfer.status == TransferStatus.PAUSED:
                self.speed_label.setText(t("transfer_status_paused", lang))
            elif wait is not None:
                self.speed_label.setText(wait[1])
            else:
                self.speed_label.setText("")

        
        # Düğmeler: duraklat/devam simgesi duruma göre; bitmiş transferde ikisi de gizli
        if transfer.status == TransferStatus.TRANSFERRING:
            self._set_icon(self.pause_btn, "pause")
            self.pause_btn.setToolTip(t("pause_tooltip", lang))
            self.pause_btn.setVisible(True)
            self.pause_btn.setEnabled(True)
            self.cancel_btn.setVisible(True)
            self.cancel_btn.setEnabled(True)
        elif transfer.status == TransferStatus.PAUSED:
            self._set_icon(self.pause_btn, "play")
            self.pause_btn.setToolTip(t("resume_tooltip", lang))
            self.pause_btn.setVisible(True)
            self.pause_btn.setEnabled(True)
            self.cancel_btn.setVisible(True)
            self.cancel_btn.setEnabled(True)
        elif transfer.is_complete or transfer.is_failed or transfer.status == TransferStatus.CANCELLED:
            self.pause_btn.setVisible(False)
            self.cancel_btn.setVisible(False)
        else:
            # PENDING, CONNECTING, etc. - show cancel button, hide pause button
            self.pause_btn.setVisible(False)
            self.cancel_btn.setVisible(True)
            self.cancel_btn.setEnabled(True)
        self._set_icon(self.cancel_btn, "close")

        # Çubuk ve rozet rengi temadan gelir (QProgressBar#transferBar[state=...]); vurgu rengini de izler
        if transfer.status == TransferStatus.COMPLETED:
            self._set_bar_state("completed")
        elif transfer.status == TransferStatus.FAILED:
            self._set_bar_state("failed")
        elif transfer.status == TransferStatus.PAUSED:
            self._set_bar_state("paused")
        else:
            self._set_bar_state("running")
        self._update_badge()

    def _speed_eta_text(self, lang: str, now: float | None = None) -> str:
        """Hız (3 anlamlı basamak) ve kalan süre ("~2 dk"); en çok SPEED_REFRESH_S'de bir değişir."""
        now = time.monotonic() if now is None else now
        if self._speed_stamp is not None and 0 <= now - self._speed_stamp < self.SPEED_REFRESH_S and self._speed_text:
            return self._speed_text
        sample = float(self.transfer.speed or 0.0)
        if self._shown_speed <= 0 or self._speed_stamp is None:
            self._shown_speed = sample
        else:
            alpha = self.SPEED_SMOOTHING
            self._shown_speed = alpha * sample + (1 - alpha) * self._shown_speed
        self._speed_stamp = now
        text = format_speed(self._shown_speed)
        remaining = max(0, int(self.transfer.filesize or 0) - int(self.transfer.bytes_transferred or 0))
        if self._shown_speed > 0 and remaining > 0 and self.transfer.bytes_transferred:
            eta = format_eta(remaining / self._shown_speed, lang)
            text = f"{text} · {eta} {t('eta_left', lang)}"
        self._speed_text = text
        return text

    def _get_status_text(self) -> str:
        """Get status text"""
        lang = self.lang
        status_map = {
            TransferStatus.PENDING: t("transfer_status_pending", lang),
            TransferStatus.CONNECTING: t("transfer_status_connecting", lang),
            TransferStatus.TRANSFERRING: t("transfer_status_transferring", lang),
            TransferStatus.PAUSED: t("transfer_status_paused", lang),
            TransferStatus.COMPLETED: t("transfer_status_completed", lang),
            TransferStatus.FAILED: t("transfer_status_failed", lang),
            TransferStatus.CANCELLED: t("transfer_status_cancelled", lang),
        }
        return status_map.get(self.transfer.status, t("transfer_status_unknown", lang))

    def retranslate(self, lang: str | None = None):
        if lang is not None:
            self.lang = lang
        self._speed_stamp = None  # hız yazısı yeni dilde hemen yenilensin
        self.pause_btn.setToolTip(t("pause_local_tooltip", self.lang))
        self.cancel_btn.setToolTip(t("cancel_tooltip", self.lang))
        self._update_ui()
    
    def _on_pause_clicked(self):
        """Handle pause/resume button click"""
        if self.transfer.status == TransferStatus.PAUSED:
            self.resume_clicked.emit(self.transfer.transfer_id)
        else:
            self.pause_clicked.emit(self.transfer.transfer_id)
    
    def _notify_count_update(self):
        """Notify parent to update transfer count"""
        parent = self.parent()
        while parent:
            if isinstance(parent, TransferListWidget):
                parent._update_count()
                break
            parent = parent.parent()
    
    def _on_cancel_clicked(self):
        """Handle cancel button click"""
        self.cancel_clicked.emit(self.transfer.transfer_id)


_FINISHED = (TransferStatus.COMPLETED, TransferStatus.FAILED, TransferStatus.CANCELLED)


class _TransferRow(QListWidgetItem):
    """Sıra anahtarı: devam edenler üstte (en yeni önce), bitenler altta (en son biten önce)."""

    def __init__(self, seq: int):
        super().__init__()
        self.key = (0, -seq)

    def __lt__(self, other):
        return self.key < getattr(other, "key", (0, 0))


EMPTY_HINT_COLORS = {"dark": ("#ffffff", "#c8c8c8"), "light": ("#1a1a1a", "#616161")}


class _EmptyHintList(CardListWidget):
    """Liste bosken ortada kisa bir aciklama cizer; ilk transfer eklenince kendiliginden kaybolur."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._title = ""
        self._hint = ""

    def set_hint(self, title: str, hint: str) -> None:
        self._title, self._hint = title, hint
        self.viewport().update()

    def paintEvent(self, event):
        super().paintEvent(event)
        if self.count() > 0 or not self._title:
            return
        app = QApplication.instance()
        dark = True if app is None or app.property("tt_dark") is None else bool(app.property("tt_dark"))
        painter = QPainter(self.viewport())
        rect = self.viewport().rect()
        # Cihaz panelindeki "Henüz cihaz yok" ile aynı tonlar: başlık ana metin rengi, açıklama ikincil metin
        title_color, hint_color = EMPTY_HINT_COLORS["dark" if dark else "light"]
        painter.setPen(QColor(title_color))
        title_font = QFont(self.font())
        title_font.setPointSizeF(self.font().pointSizeF() + 2 if self.font().pointSizeF() > 0 else 12)
        title_font.setBold(True)
        painter.setFont(title_font)
        painter.drawText(
            rect.adjusted(24, rect.height() // 2 - 40, -24, 0),
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop,
            self._title,
        )
        painter.setFont(self.font())
        painter.setPen(QColor(hint_color))
        painter.drawText(
            rect.adjusted(48, rect.height() // 2 - 8, -48, 0),
            int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop) | int(Qt.TextFlag.TextWordWrap),
            self._hint,
        )
        painter.end()


class TransferListWidget(QWidget):
    """Transfer list widget"""
    
    pause_transfer = pyqtSignal(str)
    resume_transfer = pyqtSignal(str)
    cancel_transfer = pyqtSignal(str)
    cancel_all_requested = pyqtSignal()
    clear_requested = pyqtSignal()
    retry_transfer = pyqtSignal(str)  # sağ tık "Tekrar Dene": başarısız / iptal edilen gönderim yeniden gönderilir
    checksum_copied = pyqtSignal()  # sağ tık "SHA-256'yı Kopyala": pencere "Kopyalandı" der

    # Biten kart bu kadar yerinde kalır (kullanıcı tamamlandığını görsün), sonra bitenlerin arasına iner
    REGROUP_DELAY_MS = 1500

    def __init__(self, parent=None):
        super().__init__(parent)
        self.transfers = {}  # key: transfer_id, value: (item, widget)
        self._seq = 0  # ekleme / bitiş sırası (bkz. _regroup)
        self._finished_at = {}  # transfer_id -> bitişin görüldüğü an (monotonic); henüz aşağı inmemiş kartlar
        self._regroup_timer = QTimer(self)
        self._regroup_timer.setSingleShot(True)
        self._regroup_timer.timeout.connect(self._regroup)
        # Tekrar Dene'nin gideceği cihaz: transfer -> çevrimiçi Device ya da None (ana pencere cihaz listesinden verir)
        self.retry_target = None
        self._setup_ui()
    
    def _setup_ui(self):
        """Setup UI"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        
        # Header
        header = QWidget()
        self._header = header
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(4, 0, 4, 4)
        header_layout.setSpacing(8)
        
        self.lang = configured_language()
        self._sent_text = format_bytes(0)
        self._received_text = format_bytes(0)
        self.title_label = QLabel(t("transfers", self.lang))
        font = QFont()
        font.setPointSize(12)
        font.setBold(True)
        self.title_label.setFont(font)
        
        self.clear_btn = QPushButton(t("clear_list", self.lang))
        self.clear_btn.setObjectName("clearListBtn")
        self.clear_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.clear_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clear_btn.clicked.connect(self.clear_requested.emit)
        self.clear_btn.hide()

        self.cancel_all_btn = QPushButton(t("cancel_all_transfers", self.lang))
        self.cancel_all_btn.setObjectName("cancelAllBtn")
        self.cancel_all_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.cancel_all_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.cancel_all_btn.clicked.connect(self._on_cancel_all_clicked)
        self.cancel_all_btn.hide()
        
        self.stats_label = QLabel()
        self.stats_label.setObjectName("transferStats")
        stats_font = QFont()
        stats_font.setPointSize(9)
        stats_font.setWeight(QFont.Weight.DemiBold)
        self.stats_label.setFont(stats_font)
        self.stats_label.setMinimumWidth(1)  # tam metin pencerenin en küçük genişliğini büyütmesin; sığmazsa _render_stats kısaltır
        
        self.count_label = QLabel(t("active_count", self.lang).format(count=0))
        set_tone(self.count_label, "muted")
        
        header_layout.addWidget(self.title_label)
        header_layout.addWidget(self.clear_btn)
        header_layout.addWidget(self.cancel_all_btn)
        header_layout.addStretch()
        header_layout.addWidget(self.stats_label)
        header_layout.addWidget(self.count_label)
        
        # Transfer list
        self.list_widget = _EmptyHintList()
        self.list_widget.set_hint(t("transfers_empty_title", self.lang), t("transfers_empty_hint", self.lang))
        self.list_widget.setObjectName("transfer_list_view")
        self.list_widget.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_widget.setSpacing(6)
        # Sağ tık menüsü: seçimi değiştirmez (cihaz listesindeki gibi), kartın düğmeleriyle aynı yollara gider
        self.list_widget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self._show_context_menu)
        
        layout.addWidget(header)
        layout.addWidget(self.list_widget)
        self._render_stats()

    def _render_stats(self):
        """Toplamları yaz; başlık satırına sığmıyorsa kısa biçime geç (dar pencerede "Alınan: 217.2…" kesiliyordu)."""
        full = t("stats_sent_received", self.lang).format(sent=self._sent_text, received=self._received_text)
        compact = f"↑ {self._sent_text}  ·  ↓ {self._received_text}"
        others = [w for w in (self.title_label, self.clear_btn, self.cancel_all_btn, self.count_label)
                  if not w.isHidden()]
        layout = self._header.layout()
        margins = layout.contentsMargins()
        room = (self._header.width() - margins.left() - margins.right()
                - sum(w.sizeHint().width() for w in others) - layout.spacing() * len(others))
        fits = self.stats_label.fontMetrics().horizontalAdvance(full) <= room
        self.stats_label.setText(full if fits else compact)
        self.stats_label.setToolTip("" if fits else plain_tip(full))

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._render_stats()
    
    def add_transfer(self, transfer: Transfer):
        """Add transfer to list"""
        transfer_id = transfer.transfer_id
        
        # Check if already exists (e.g. sender retrying)
        if transfer_id in self.transfers:
            item, widget = self.transfers[transfer_id]
            widget.transfer = transfer
            widget._previous_status = None
            if hasattr(widget, 'update_timer') and not widget.update_timer.isActive():
                widget.update_timer.start(100)
            widget._update_ui()
            self._update_count()
            return
        
        viewport = self.list_widget.viewport() if hasattr(self.list_widget, 'viewport') else self.list_widget
        widget = TransferItemWidget(transfer, parent=viewport)
        widget.pause_clicked.connect(self.pause_transfer.emit)
        widget.resume_clicked.connect(self.resume_transfer.emit)
        widget.cancel_clicked.connect(self.cancel_transfer.emit)
        
        self._seq += 1
        item = _TransferRow(self._seq)
        item.setSizeHint(QSize(0, 86))
        self.list_widget.insertItem(0, item)
        self.list_widget.setItemWidget(item, widget)
        
        # Store reference
        self.transfers[transfer_id] = (item, widget)
        
        # Update count
        self._update_count()
    
    def update_transfer(self, transfer: Transfer):
        """Force immediate UI update for a transfer without waiting for timer"""
        if transfer.transfer_id in self.transfers:
            _, widget = self.transfers[transfer.transfer_id]
            widget.transfer = transfer
            widget._update_ui()
            self._update_count()
    
    def remove_transfer(self, transfer_id: str):
        """Remove transfer from list"""
        if transfer_id in self.transfers:
            item, widget = self.transfers[transfer_id]
            
            # Stop update timer
            if hasattr(widget, 'update_timer'):
                widget.update_timer.stop()
            
            # Remove from list
            row = self.list_widget.row(item)
            self.list_widget.takeItem(row)
            
            # Remove from dict
            del self.transfers[transfer_id]
            self._finished_at.pop(transfer_id, None)

            # Update count
            self._update_count()
    
    # ------------------------------------------------------------------ sağ tık menüsü
    def transfer_id_at(self, pos) -> str | None:
        """Liste görünümündeki (viewport) noktanın altındaki kartın transfer kimliği."""
        item = self.list_widget.itemAt(pos)
        for transfer_id, (row, _) in self.transfers.items():
            if row is item:
                return transfer_id
        return None

    def _show_context_menu(self, pos):
        transfer_id = self.transfer_id_at(pos) if pos is not None else None
        menu = self.context_menu(transfer_id) if transfer_id else None
        if menu is None:
            return
        try:
            menu.exec(self.list_widget.viewport().mapToGlobal(pos))
        finally:
            menu.deleteLater()

    def retry_block(self, transfer: Transfer) -> str:
        """Tekrar Dene neden kapalı ("" = yeniden gönderilebilir)."""
        if transfer.direction != TransferDirection.SEND:
            return t("retry_sender_only", self.lang)
        if getattr(transfer, "relative_path", None) is not None:
            return t("retry_folder_item", self.lang)  # tek dosya klasör yapısı olmadan gider: klasör yeniden gönderilir
        if not transfer.filepath or not os.path.isfile(transfer.filepath):
            return t("history_file_missing", self.lang)
        if self.retry_target is None or self.retry_target(transfer) is None:
            return t("drop_target_offline", self.lang).format(name=transfer.device_name)
        return ""

    def context_menu(self, transfer_id: str) -> QMenu | None:
        """Kartın menüsü: Duraklat/Sürdür · İptal · — · Dosyayı Aç · Klasörde Göster · — · Tekrar Dene · Listeden Kaldır.

        Duruma uymayan satır görünür kalır ama pasiftir (soluk yazı ve simge; nedeni varsa ipucunda)."""
        entry = self.transfers.get(transfer_id)
        if entry is None:
            return None
        widget = entry[1]
        transfer = widget.transfer
        status, lang = transfer.status, self.lang
        menu = QMenu(self)
        menu.setObjectName("transferMenu")
        menu.setToolTipsVisible(True)

        paused = status == TransferStatus.PAUSED
        pause = menu.addAction(menu_icon("play" if paused else "pause"), t("menu_resume" if paused else "menu_pause", lang))
        pause.setEnabled(status in (TransferStatus.TRANSFERRING, TransferStatus.PAUSED))  # kartın düğmesiyle aynı an
        pause.triggered.connect(lambda *_: widget._on_pause_clicked())
        cancel = menu.addAction(menu_icon("exit"), t("cancel", lang))
        cancel.setEnabled(status not in _FINISHED)
        cancel.triggered.connect(lambda *_: widget._on_cancel_clicked())
        menu.addSeparator()

        path = transfer.filepath or ""
        done = status == TransferStatus.COMPLETED
        exists = done and os.path.isfile(path)
        open_act = menu.addAction(menu_icon("file"), t("open_file", lang))
        open_act.triggered.connect(lambda *_: history_dialog.open_path(path))
        reveal = menu.addAction(menu_icon("folder"), t("show_in_folder", lang))
        reveal.triggered.connect(lambda *_: history_dialog.reveal_path(path))
        for action in (open_act, reveal):
            action.setEnabled(exists)
            if done and not exists:
                action.setToolTip(t("history_file_missing", lang))
        copy_hash = menu.addAction(menu_icon("copy"), t("copy_sha256", lang))
        checksum = str(transfer.checksum or "") if done else ""
        copy_hash.setEnabled(bool(checksum))
        copy_hash.triggered.connect(lambda *_: self._copy_checksum(checksum))
        menu.addSeparator()

        retry = menu.addAction(menu_icon("update"), t("retry", lang))
        if status in (TransferStatus.FAILED, TransferStatus.CANCELLED):
            reason = self.retry_block(transfer)
            retry.setEnabled(not reason)
            if reason:
                retry.setToolTip(plain_tip(reason))
        else:
            retry.setEnabled(False)
        retry.triggered.connect(lambda *_: self.retry_transfer.emit(transfer_id))
        remove = menu.addAction(menu_icon("trash"), t("remove_from_list", lang))
        remove.setEnabled(not transfer.is_active)
        remove.triggered.connect(lambda *_: self.remove_transfer(transfer_id))
        return menu

    def _copy_checksum(self, checksum: str) -> None:
        if checksum:
            QApplication.clipboard().setText(checksum)
            self.checksum_copied.emit()

    def _on_cancel_all_clicked(self):
        """Cancel all active transfers"""
        for transfer_id, (_, widget) in list(self.transfers.items()):
            if widget.transfer.is_active:
                self.cancel_transfer.emit(transfer_id)
        self.cancel_all_requested.emit()
        self._update_count()

    def _regroup(self):
        """Biten transfer devam edenlerin altına iner; yeniden denenen tekrar üste çıkar (kartlar korunur).

        Biten kart hemen yer değiştirmez: REGROUP_DELAY_MS boyunca yerinde "Tamamlandı" olarak görünür."""
        changed = False
        now = time.monotonic()
        wait_ms = None
        for transfer_id, (item, widget) in self.transfers.items():
            finished = widget.transfer.status in _FINISHED
            if finished == (item.key[0] == 1):
                if not finished:
                    self._finished_at.pop(transfer_id, None)
                continue
            if finished:
                seen = self._finished_at.setdefault(transfer_id, now)
                left_ms = self.REGROUP_DELAY_MS - (now - seen) * 1000.0
                if left_ms > 0:
                    wait_ms = left_ms if wait_ms is None else min(wait_ms, left_ms)
                    continue
                self._finished_at.pop(transfer_id, None)
            else:
                self._finished_at.pop(transfer_id, None)
            self._seq += 1
            item.key = (1 if finished else 0, -self._seq)
            changed = True
        if changed:
            self.list_widget.sortItems(Qt.SortOrder.AscendingOrder)
        if wait_ms is not None:
            self._regroup_timer.start(max(1, int(wait_ms) + 1))

    def _update_count(self):
        """Update transfer count label and button visibilities"""
        self._regroup()
        active_count = sum(1 for _, widget in self.transfers.values() 
                          if widget.transfer.is_active)
        self.count_label.setText(t("active_count", self.lang).format(count=active_count))
        
        # Show 'Listeyi Temizle' only when there is at least one transfer
        if len(self.transfers) > 0:
            self.clear_btn.show()
        else:
            self.clear_btn.hide()

        # Show 'Gönderimleri İptal Et' only when there are more than 3 active transfers (> 3)
        # Hide when active count drops below 4 (<= 3)
        if active_count > 3:
            self.cancel_all_btn.show()
        else:
            self.cancel_all_btn.hide()
        self._render_stats()

    def retranslate(self, lang: str | None = None):
        if lang is not None:
            self.lang = lang
        self.title_label.setText(t("transfers", self.lang))
        self.list_widget.set_hint(t("transfers_empty_title", self.lang), t("transfers_empty_hint", self.lang))
        self.clear_btn.setText(t("clear_list", self.lang))
        self.cancel_all_btn.setText(t("cancel_all_transfers", self.lang))
        self._update_count()
        for _, widget in self.transfers.values():
            widget.retranslate(self.lang)

    def set_statistics(self, sent: str, received: str):
        if hasattr(self, "stats_label"):
            self._sent_text = sent
            self._received_text = received
            self._render_stats()

