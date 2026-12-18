"""Metin gönder / gelen metin pencereleri (özel üst çubuklu, `ChromeDialog`).

Gönderme penceresi gönderimi arka planda yapar: hata satır içinde görünür ve yazılan metin kaybolmaz, başarıda pencere
kapanır. Gelen metin penceresi metni seçilebilir gösterir; "Kopyala" panoya alıp kapatır, metin tek bir bağlantıysa
"Bağlantıyı Aç" da çıkar. Aynı pencere geçmişten açılan kayıtları da gösterir.
"""

from __future__ import annotations

import threading
from typing import Callable

from PyQt6.QtCore import QEvent, QObject, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QGuiApplication
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QVBoxLayout

from ..core.protocol import Protocol
from ..models.text_message import TextMessage, single_link
from ..models.transfer import TransferDirection
from ..utils.error_text import localize_error
from ..utils.locales import t
from .chrome_dialog import ChromeDialog
from .widgets.plain_text import plain_label, plain_tip
from .widgets.tone import set_tone


def _format_count(value: int, lang: str) -> str:
    """100000 -> "100.000" (TR) / "100,000" (EN)."""
    text = f"{value:,}"
    return text.replace(",", ".") if lang == "tr" else text


def _format_moment(message: TextMessage, lang: str) -> str:
    return message.time.strftime("%d.%m.%Y %H:%M" if lang == "tr" else "%Y-%m-%d %H:%M")


class TextSendJob(QObject):
    """Metni arka planda gönderir; sonuç `finished(ok, message_id, error)` ile ana iş parçacığına gelir.

    `send_fn(text)` engelleyen gönderim işlevidir (ileti kimliğini döner, hata olursa istisna). Sinyal bağlandıktan
    SONRA `start()` çağrılmalı; aksi halde çok hızlı biten bir gönderimin sonucu kaçabilir.
    """

    finished = pyqtSignal(bool, str, str)

    def __init__(self, send_fn: Callable[[str], str], text: str, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._send_fn = send_fn
        self.text = text

    def start(self) -> None:
        threading.Thread(target=self._run, name="text-send", daemon=True).start()

    def _run(self) -> None:
        try:
            message_id = str(self._send_fn(self.text) or "")
        except Exception as error:  # gönderim hatası: metni kullanıcıya dönük
            self.finished.emit(False, "", str(error) or error.__class__.__name__)
        else:
            self.finished.emit(True, message_id, "")


class _SubmitFilter(QObject):
    """Metin kutusunda Ctrl+Enter = gönder (düz Enter yeni satırdır)."""

    def __init__(self, on_submit: Callable[[], None], parent: QObject) -> None:
        super().__init__(parent)
        self._on_submit = on_submit

    def eventFilter(self, watched, event):  # noqa: N802 (Qt adı)
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self._on_submit()
                return True
        return super().eventFilter(watched, event)


class SendTextDialog(ChromeDialog):
    """Seçili cihaza kısa metin/bağlantı gönderir.

    `send_fn(text) -> message_id` arka planda çağrılır. Sonuç `job_started(job)` ile dışarı da duyurulur: pencere
    gönderim sürerken kapatılsa bile ana pencere sonucu (geçmiş + durum satırı) işleyebilsin.
    """

    job_started = pyqtSignal(object)  # TextSendJob

    def __init__(self, parent, lang: str, device_name: str, send_fn: Callable[[str], str],
                 initial_text: str = "") -> None:
        super().__init__(parent, t("send_text_title", lang).format(name=device_name))
        self.lang = lang
        self.setModal(True)
        self.body.setObjectName("manualDeviceDialog")  # alan/düğme stilleri "IP ile Cihaz Ekle" ile aynı
        self._send_fn = send_fn
        self._job: TextSendJob | None = None
        self.sent_message_id = ""

        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(10)

        hint = QLabel(t("send_text_hint", lang))
        hint.setObjectName("manualDialogHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.edit = QPlainTextEdit()
        self.edit.setObjectName("textMessageField")
        self.edit.setPlaceholderText(t("send_text_placeholder", lang))
        self.edit.setTabChangesFocus(True)
        self.edit.setMinimumSize(460, 150)
        self.edit.installEventFilter(_SubmitFilter(self._submit, self))
        if initial_text:
            self.edit.setPlainText(initial_text)
        self.edit.textChanged.connect(self._on_text_changed)
        layout.addWidget(self.edit, 1)

        # Hata/durum satırı (yer kaplamaz; yalnızca bir şey söylenecekse görünür)
        self.status_label = plain_label(QLabel(""))  # alıcının hata metni karşıdan gelir: HTML yorumlanmaz
        self.status_label.setWordWrap(True)
        self.status_label.setVisible(False)
        layout.addWidget(self.status_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        shortcut = QLabel(t("send_text_shortcut", lang))
        set_tone(shortcut, "muted")
        shortcut.setStyleSheet("font-size: 8.5pt;")
        row.addWidget(shortcut)
        row.addStretch(1)
        self.cancel_button = QPushButton(t("cancel", lang))
        self.cancel_button.setObjectName("manualSecondaryButton")
        self.cancel_button.clicked.connect(self.reject)
        self.send_button = QPushButton(t("send_text_button", lang))
        self.send_button.setObjectName("manualPrimaryButton")
        self.send_button.clicked.connect(self._submit)
        row.addWidget(self.cancel_button)
        row.addWidget(self.send_button)
        layout.addSpacing(2)
        layout.addLayout(row)

        self._sync_state()
        self.edit.setFocus()

    # -- durum -----------------------------------------------------------------------------------------------
    @property
    def sending(self) -> bool:
        return self._job is not None

    def _too_long(self) -> bool:
        return len(self.edit.toPlainText()) > Protocol.TEXT_MAX_CHARS

    def _on_text_changed(self) -> None:
        if not self.sending and self.status_label.property("tone") == "err":
            self._show_status("")  # metin değişti: eski hata (gönderim ya da uzunluk) artık geçerli değil
        self._sync_state()

    def _sync_state(self) -> None:
        text = self.edit.toPlainText()
        if self._too_long():
            self._show_status(t("send_text_too_long", self.lang).format(
                max=_format_count(Protocol.TEXT_MAX_CHARS, self.lang)), "err")
        self.send_button.setEnabled(bool(text.strip()) and not self._too_long() and not self.sending)

    def _show_status(self, text: str, tone: str = "muted") -> None:
        changed = self.status_label.text() != text or self.status_label.isVisible() != bool(text)
        self.status_label.setText(text)
        set_tone(self.status_label, tone)
        self.status_label.setVisible(bool(text))
        if changed and self._prepared:
            self.prepare_content()

    # -- gönderim --------------------------------------------------------------------------------------------
    def _submit(self) -> None:
        text = self.edit.toPlainText()
        if self.sending or not text.strip() or self._too_long():
            return
        job = TextSendJob(self._send_fn, text, self.parent() or None)
        self._job = job
        job.finished.connect(self._on_finished)
        self.job_started.emit(job)
        self.edit.setReadOnly(True)
        self._show_status(t("send_text_sending", self.lang), "muted")
        self._sync_state()
        job.start()

    def _on_finished(self, ok: bool, message_id: str, error: str) -> None:
        self._job = None
        if not self.isVisible():
            return  # pencere gönderim sürerken kapatıldı: sonucu ana pencere işler
        self.edit.setReadOnly(False)
        if ok:
            self.sent_message_id = message_id
            self.accept()
            return
        self._show_status(localize_error(error, self.lang), "err")
        self._sync_state()
        self.edit.setFocus()

    def prepare_content(self) -> None:
        self.fit_content(min_content_w=480, extra_w=4, extra_h=4)


class TextViewDialog(ChromeDialog):
    """Gelen (ya da geçmişten açılan) metni gösterir. "Kopyala" panoya alır ve kapatır."""

    copied = pyqtSignal()

    def __init__(self, parent, lang: str, message: TextMessage) -> None:
        incoming = message.direction == TransferDirection.RECEIVE
        super().__init__(parent, t("received_text_title" if incoming else "sent_text_title", lang))
        self.lang = lang
        self.message = message
        self.body.setObjectName("manualDeviceDialog")

        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(10)

        header = QLabel(t("text_from" if incoming else "text_to", lang).format(
            name=message.device_name, time=_format_moment(message, lang)))
        header.setObjectName("manualDialogHint")
        header.setTextFormat(Qt.TextFormat.PlainText)  # gönderenin adı karşıdan geldi: HTML yorumlanmaz
        header.setWordWrap(True)
        header.setToolTip(message.device_ip)
        layout.addWidget(header)

        self.view = QPlainTextEdit()
        self.view.setObjectName("textMessageField")
        self.view.setPlainText(message.text)
        self.view.setReadOnly(True)
        self.view.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.view.setMinimumSize(460, 150)
        layout.addWidget(self.view, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.link = single_link(message.text)
        self.open_button = None
        if self.link:
            self.open_button = QPushButton(t("open_link", lang))
            self.open_button.setObjectName("manualSecondaryButton")
            self.open_button.setToolTip(plain_tip(self.link))
            self.open_button.clicked.connect(self._open_link)
            row.addWidget(self.open_button)
        row.addStretch(1)
        self.close_button = QPushButton(t("close", lang))
        self.close_button.setObjectName("manualSecondaryButton")
        self.close_button.clicked.connect(self.reject)
        self.copy_button = QPushButton(t("copy_text", lang))
        self.copy_button.setObjectName("manualPrimaryButton")
        self.copy_button.setToolTip(t("copy_text_tip", lang))
        self.copy_button.setDefault(True)
        self.copy_button.clicked.connect(self.copy_and_close)
        row.addWidget(self.close_button)
        row.addWidget(self.copy_button)
        layout.addSpacing(2)
        layout.addLayout(row)
        self.copy_button.setFocus()

    def copy_and_close(self) -> None:
        QGuiApplication.clipboard().setText(self.message.text)
        self.copied.emit()
        self.accept()

    def _open_link(self) -> None:
        QDesktopServices.openUrl(QUrl(self.link))
        self.accept()

    def prepare_content(self) -> None:
        self.fit_content(min_content_w=480, extra_w=4, extra_h=4)
