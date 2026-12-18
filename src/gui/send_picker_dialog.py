"""Gezgin'den gelen gönderim ("TransferTCP ile Gönder" sağ tık öğesi ya da "Gönder" menüsü): hangi cihazlara?

Seçilen dosya/klasörlerin özeti ve ağdaki çevrimiçi cihazlar (birden çok seçilebilir) gösterilir. Liste saniyede bir
yenilenir: uygulama yeni açıldıysa cihazlar birkaç saniye içinde belirir. Çevrimdışı olan cihaz pasifleşir.
"""

from __future__ import annotations

import os
from typing import Callable, Iterable, Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
)

from ..utils.helpers import format_bytes
from ..utils.locales import t
from ..utils.ports import DEFAULT_TRANSFER_PORT
from .chrome_dialog import ChromeDialog
from .settings_rows import CheckRow, SettingGroup
from .widgets.plain_text import plain_label, plain_tip
from .widgets.tone import set_tone

VISIBLE_ROWS = 6
NAMES_SHOWN = 3


def _key(device) -> str:
    return f"{device.ip}:{device.port}"


def summarize(paths: list, lang: str) -> tuple:
    """(özet satırı, ad satırı): "2 dosya ve 1 klasör · 4,2 MB" (boyut yalnızca tek dosyalar için) ve ilk adlar."""
    files = [p for p in paths if not os.path.isdir(p)]
    folders = [p for p in paths if os.path.isdir(p)]
    parts = []
    if files:
        parts.append(t("files_one" if len(files) == 1 else "files_many", lang).format(n=len(files)))
    if folders:
        parts.append(t("folders_one" if len(folders) == 1 else "folders_many", lang).format(n=len(folders)))
    summary = t("and_join", lang).join(parts)
    if files and not folders:
        size = 0
        for path in files:
            try:
                size += os.path.getsize(path)
            except OSError:
                pass
        summary = f"{summary} · {format_bytes(size)}"
    names = [os.path.basename(os.path.normpath(p)) or p for p in paths[:NAMES_SHOWN]]
    line = ", ".join(names)
    if len(paths) > NAMES_SHOWN:
        line += " " + t("incoming_more", lang).format(n=len(paths) - NAMES_SHOWN)
    return summary, line


class SendPickerDialog(ChromeDialog):
    def __init__(self, parent, lang: str, paths: list, devices: Callable[[], Iterable],
                 preselect: Iterable = ()) -> None:
        super().__init__(parent, t("send_picker_title", lang))
        self.lang = lang
        self.paths = list(paths)
        self._devices = devices
        self._preselect = {_key(d) for d in preselect if d is not None}
        self._choices: dict[str, tuple] = {}  # anahtar -> (cihaz, onay kutusu, satır)
        self._touched = False  # kullanıcı bir kutuya dokundu: kendiliğinden seçim yapılmaz
        self.setModal(True)
        self.body.setObjectName("manualDeviceDialog")

        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(10)

        summary, names = summarize(self.paths, lang)
        self.summary_label = plain_label(QLabel(summary))  # dosya adları: HTML yorumlanmaz
        self.summary_label.setStyleSheet("font-size: 11pt; font-weight: 600;")
        self.summary_label.setWordWrap(True)
        layout.addWidget(self.summary_label)
        self.names_label = plain_label(QLabel(names))
        self.names_label.setObjectName("manualDialogHint")
        self.names_label.setWordWrap(True)
        self.names_label.setToolTip(plain_tip("\n".join(self.paths[:30])))
        layout.addWidget(self.names_label)

        caption = QLabel(t("send_picker_devices", lang))
        caption.setObjectName("group_caption")
        layout.addWidget(caption)

        self.group = SettingGroup()
        self.area = QScrollArea()
        self.area.setObjectName("sendPickerArea")
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QScrollArea.Shape.NoFrame)
        self.area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.area.setStyleSheet("QScrollArea#sendPickerArea, QScrollArea#sendPickerArea > QWidget > QWidget"
                                " { background: transparent; }")
        self.area.setWidget(self.group)
        layout.addWidget(self.area, 1)

        self.empty_label = QLabel(t("send_picker_empty", lang))
        self.empty_label.setWordWrap(True)
        set_tone(self.empty_label, "muted")
        layout.addWidget(self.empty_label)

        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        self.cancel_button = QPushButton(t("cancel", lang))
        self.cancel_button.setObjectName("manualSecondaryButton")
        self.cancel_button.clicked.connect(self.reject)
        self.send_button = QPushButton(t("send_picker_send", lang))
        self.send_button.setObjectName("manualPrimaryButton")
        self.send_button.setDefault(True)
        self.send_button.clicked.connect(self._send)
        row.addWidget(self.cancel_button)
        row.addWidget(self.send_button)
        layout.addSpacing(2)
        layout.addLayout(row)

        self.refresh()
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self.refresh)
        self._timer.start()

    def add_paths(self, paths: list) -> None:
        """Pencere açıkken Gezgin'den yeni yollar geldi: listeye eklenir (aynısı iki kez eklenmez)."""
        for path in paths:
            if path not in self.paths:
                self.paths.append(path)
        summary, names = summarize(self.paths, self.lang)
        self.summary_label.setText(summary)
        self.names_label.setText(names)
        self.names_label.setToolTip(plain_tip("\n".join(self.paths[:30])))

    # -- cihazlar ---------------------------------------------------------------------------------------------
    def refresh(self) -> None:
        """Yeni çevrimiçi cihazları ekler, çevrimdışı olanları pasifleştirir (seçimler korunur)."""
        try:
            devices = list(self._devices() or [])
        except Exception:  # noqa: BLE001 - liste alınamadıysa eldeki kalsın
            devices = []
        current = {_key(d): d for d in devices}
        added = False
        for key, device in current.items():
            if key in self._choices or not device.is_online:
                continue
            check = QCheckBox(device.display_name)
            # Ana pencerede seçili cihaz(lar) seçili gelir; seçim yoksa ve henüz tek cihaz varsa o seçili gelir
            auto = not self._preselect and not self._touched and not self._choices
            check.setChecked(key in self._preselect or auto)
            check.toggled.connect(self._sync)
            check.clicked.connect(self._on_user_click)
            address = device.ip if device.port == DEFAULT_TRANSFER_PORT else f"{device.ip}:{device.port}"
            row = CheckRow(check, address)
            self.group.add(row)
            self._choices[key] = (device, check, row)
            added = True
        for key, (device, check, row) in self._choices.items():
            live = current.get(key)
            online = bool(live is not None and live.is_online)
            if live is not None:
                self._choices[key] = (live, check, row)
            check.setEnabled(online)
            if not online and check.isChecked():
                check.setChecked(False)
            check.setToolTip("" if online else plain_tip(t("drop_target_offline", self.lang).format(
                name=device.display_name)))
        if added and not self._preselect and not self._touched and len(self._choices) > 1:
            # Birden çok cihaz belirdi: kendiliğinden yapılan "tek cihaz" seçimi kalkar, kullanıcı seçer
            for _device, check, _row in self._choices.values():
                check.setChecked(False)
        has = bool(self._choices)
        self.area.setVisible(has)
        self.empty_label.setVisible(not has)
        self._sync()
        if added and self._prepared:
            self.prepare_content()

    def _on_user_click(self, *_args) -> None:
        self._touched = True

    def selected_devices(self) -> list:
        return [device for device, check, _row in self._choices.values() if check.isChecked() and check.isEnabled()]

    def _sync(self, *_args) -> None:
        count = len(self.selected_devices())
        self.send_button.setEnabled(count > 0)
        self.send_button.setText(t("send_picker_send", self.lang) if count <= 1
                                 else t("send_picker_send_n", self.lang).format(n=count))

    def _send(self) -> None:
        if self.selected_devices():
            self._timer.stop()
            self.accept()

    def done(self, result: int) -> None:  # noqa: D401 (Qt adı)
        self._timer.stop()
        super().done(result)

    def prepare_content(self) -> None:
        rows = [row for _d, _c, row in list(self._choices.values())[:VISIBLE_ROWS]]
        if rows:
            self.group.ensurePolished()
            self.area.setFixedHeight(sum(r.sizeHint().height() for r in rows) + max(0, len(rows) - 1) + 2)
        self.fit_content(min_content_w=420, extra_w=4, extra_h=4)
