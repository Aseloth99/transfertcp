"""Güvenilen cihazlar: her cihaz için "Sormadan Kabul Et" ayarı, tek tek kaldırma ve hepsini kaldırma.

Değişiklikler hemen kaydedilir (Geçmiş penceresi gibi; Ayarlar'ın Kaydet/İptal'inden bağımsız). Bir cihaz kaldırılınca
o cihazın kabul edilmiş gönderim izinleri de düşer (`on_forget`), sonraki gönderiminde yeniden onay istenir.
"""

from __future__ import annotations

from datetime import datetime
from typing import Callable, Optional

from PyQt6.QtCore import QSize, Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
)

from ..core import crypto
from ..utils.locales import t
from .chrome_dialog import ChromeDialog
from .icons import trash_icon
from .settings_rows import SettingGroup, SettingRow
from .trust_dialog import ask_confirm
from .widgets.glyph_icons import glyph_color
from .widgets.tone import set_tone
from .widgets.plain_text import plain_label

VISIBLE_ROWS = 5


def _is_dark() -> bool:
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance()
    value = app.property("tt_dark") if app is not None else None
    return True if value is None else bool(value)


def _seen_text(stamp, lang: str) -> str:
    try:
        moment = datetime.fromisoformat(str(stamp)).astimezone()
    except (TypeError, ValueError):
        return ""
    return moment.strftime("%d.%m.%Y %H:%M")


def device_description(record: dict, lang: str) -> str:
    """"Kimlik: AA BB … · Son görülme: … · Sertifika doğrulandı" satırı."""
    parts = [t("trusted_identity", lang).format(fingerprint=crypto.format_fingerprint(record.get("fingerprint", ""))[:23])]
    seen = _seen_text(record.get("last_seen"), lang)
    if seen:
        parts.append(t("trusted_last_seen", lang).format(time=seen))
    parts.append(t("trusted_cert_pinned" if record.get("cert_sha256") else "trusted_cert_not_pinned", lang))
    return " · ".join(parts)


class TrustedDevicesDialog(ChromeDialog):
    def __init__(self, parent=None, lang: str = "tr", on_forget: Optional[Callable[[str], None]] = None) -> None:
        super().__init__(parent, t("trusted_devices_title", lang))
        self.lang = lang
        self._on_forget = on_forget
        self.setModal(True)
        self.body.setObjectName("manualDeviceDialog")

        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(10)

        hint = QLabel(t("trusted_dialog_hint", lang))
        hint.setObjectName("manualDialogHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.area = QScrollArea()
        self.area.setObjectName("trustedDevicesArea")
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QScrollArea.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setStyleSheet("QScrollArea#trustedDevicesArea, QScrollArea#trustedDevicesArea > QWidget > QWidget"
                                " { background: transparent; }")
        layout.addWidget(self.area, 1)

        self.empty_label = QLabel(t("trusted_empty", lang))
        self.empty_label.setWordWrap(True)
        set_tone(self.empty_label, "muted")
        layout.addWidget(self.empty_label)

        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setVisible(False)
        layout.addWidget(self.status_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.clear_button = QPushButton(t("trusted_remove_all", lang))
        self.clear_button.setObjectName("manualSecondaryButton")
        self.clear_button.clicked.connect(self._remove_all)
        row.addWidget(self.clear_button)
        row.addStretch(1)
        self.close_button = QPushButton(t("close", lang))
        self.close_button.setObjectName("manualPrimaryButton")
        self.close_button.setDefault(True)
        self.close_button.clicked.connect(self.accept)
        row.addWidget(self.close_button)
        layout.addSpacing(2)
        layout.addLayout(row)

        self.rows: dict[str, SettingRow] = {}
        self.checks: dict[str, QCheckBox] = {}
        self.group: Optional[SettingGroup] = None
        self.reload()

    # -- liste ------------------------------------------------------------------------------------------------
    def reload(self) -> None:
        self.rows.clear()
        self.checks.clear()
        records = crypto.list_trusted_devices()
        records.sort(key=lambda r: str(r.get("device_name") or "").casefold())
        self.group = SettingGroup()
        color = glyph_color(_is_dark(), "normal")
        for record in records:
            fp = str(record.get("fingerprint") or "").lower()
            if not fp:
                continue
            check = QCheckBox(t("trusted_auto_accept", self.lang))
            if record.get("cert_sha256"):
                check.setChecked(crypto.auto_accepts(record))
                check.setToolTip(t("trusted_auto_accept_tip", self.lang))
            else:
                # Kimliği (sertifikası) henüz kanıtlanmamış kayıt hiçbir zaman sorulmadan kabul edilmez: kutu kapalı ve
                # pasif; cihaz bir sonraki onayda kimliğini kanıtlayınca açılabilir
                check.setChecked(False)
                check.setEnabled(False)
                check.setToolTip(t("trusted_auto_accept_unpinned_tip", self.lang))
            check.toggled.connect(lambda on, f=fp: self._set_auto(f, on))
            row = SettingRow("laptop", str(record.get("device_name") or "?"),
                             device_description(record, self.lang), check)
            row.set_icon_color(color)
            plain_label(row.lbl_title)  # ad karşı cihazdan geldi: HTML yorumlanmaz
            if row.lbl_desc is not None:
                plain_label(row.lbl_desc)
            remove = QPushButton()
            remove.setObjectName("manualSecondaryButton")
            remove.setIcon(trash_icon(glyph_color(_is_dark(), "muted")))
            remove.setIconSize(QSize(16, 16))
            remove.setFixedSize(36, 36)
            remove.setToolTip(t("trusted_remove", self.lang))
            remove.setAccessibleName(t("trusted_remove", self.lang))
            remove.clicked.connect(lambda _=False, f=fp: self._remove(f))
            row.add_control(remove)
            self.group.add(row)
            self.rows[fp] = row
            self.checks[fp] = check
        self.area.setWidget(self.group)
        has = bool(self.rows)
        self.area.setVisible(has)
        self.empty_label.setVisible(not has)
        self.clear_button.setEnabled(has)
        if self._prepared:
            self.prepare_content()

    def _show_status(self, text: str, tone: str = "muted") -> None:
        self.status_label.setText(text)
        set_tone(self.status_label, tone)
        self.status_label.setVisible(bool(text))

    # -- eylemler ---------------------------------------------------------------------------------------------
    def _set_auto(self, fingerprint: str, enabled: bool) -> None:
        if not crypto.set_auto_accept(fingerprint, enabled):
            self._show_status(t("trusted_save_failed", self.lang), "err")
            check = self.checks.get(fingerprint)
            if check is not None:
                check.blockSignals(True)
                check.setChecked(not enabled)
                check.blockSignals(False)
            return
        # Kapatılınca bu cihazın açık izinleri de düşer (kabul edilmiş teklifin henüz gelmemiş dosyaları dahil):
        # bundan sonraki her dosya yeniden sorulur
        if not enabled and self._on_forget is not None:
            self._on_forget(fingerprint)
        self._show_status("")

    def _remove(self, fingerprint: str) -> None:
        if not crypto.remove_trusted_device(fingerprint):
            self._show_status(t("trusted_save_failed", self.lang), "err")
            return
        if self._on_forget is not None:
            self._on_forget(fingerprint)
        self._show_status("")
        self.reload()

    def _remove_all(self) -> None:
        if not self.rows:
            return
        if not ask_confirm(self, t("trusted_remove_all", self.lang), t("trusted_clear_confirm", self.lang),
                           t("trusted_remove_all", self.lang), t("cancel", self.lang)):
            return
        fingerprints = list(self.rows)
        crypto.clear_trusted_devices()
        if self._on_forget is not None:
            for fingerprint in fingerprints:
                self._on_forget(fingerprint)
        self.reload()

    def prepare_content(self) -> None:
        if self.group is not None and self.rows:
            self.group.ensurePolished()
            rows = list(self.rows.values())[:VISIBLE_ROWS]
            height = sum(r.sizeHint().height() for r in rows) + max(0, len(rows) - 1) + 2
            self.area.setFixedHeight(height)
        self.fit_content(min_content_w=560, extra_w=4, extra_h=4)
