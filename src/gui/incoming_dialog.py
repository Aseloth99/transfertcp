"""Gelen gönderim penceresi: kim, ne gönderiyor (dosya listesi, boyutlar) ve kabul edilsin mi?

Kabul kapısının sorusu (`core.admission.IncomingRequest`) burada yanıtlanır. Pencere:

* göndericinin adını, adresini ve (yeni / kimliği değişen cihazda) kimlik parmak izini gösterir;
* kimlik uyarısı varsa (sertifika değişti, kimlik kanıtlanmadı, adres değişti, bu adreste başka cihaz vardı) kırmızı
  satırla söyler (o zaman "Reddet" vurgulu düğmedir);
* teklifteki üst düzey öğeleri (dosya ya da klasör: dosya sayısı ve boyut; adlar diske yazılacakları hâliyle) listeler,
  toplamı yazar; teklifsiz (eski sürüm) onayın sorulmadan alacağı dosyaları açıkça söyler;
* "bu cihazdan bundan sonra sormadan kabul et" kutusunu (kimliği kanıtlanan bağlantıda) her zaman BOŞ sunar;
* Enter / varsayılan düğme her durumda "Reddet"tir (başka yere yazarken açılan pencere kazara kabul edilmesin);
* karşıdan gelen her metin (ad, dosya adı) düz metin olarak gösterilir (HTML yorumlanmaz);
* soru süresi dolar ya da gönderici vazgeçerse kendiliğinden kapanır (yanıt "hayır" sayılır).
"""

from __future__ import annotations

import unicodedata

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..core import admission
from ..core.crypto import format_fingerprint
from ..utils.filenames import clean_display_name
from ..utils.helpers import format_bytes
from ..utils.locales import t
from .chrome_dialog import ChromeDialog
from .icons import menu_icon
from .settings_rows import SettingGroup, SettingRow, set_label_icon
from .widgets.elided_label import ElidedLabel
from .widgets.plain_text import plain_label, plain_tip
from .widgets.tone import set_tone

VISIBLE_ITEMS = 6     # bu kadar öğeden fazlası kaydırılır
MAX_LISTED = 200      # pencerede en çok bu kadar öğe satırı (kalanı "+N öğe daha")


def display_name(name: str) -> str:
    """Öğe adının pencerede gösterilen hâli: görünmez biçim karakterleri atılır, boşluk dizileri (NBSP dahil) tek
    boşluk olur (uzun boşlukla uzantıyı görüş dışına itme). Kaydedilen ad değişmez."""
    text = "".join(ch for ch in str(name) if unicodedata.category(ch) != "Cf")
    return " ".join(text.split()) or str(name)


def files_text(count: int, lang: str) -> str:
    return t("files_one" if count == 1 else "files_many", lang).format(n=count)


def item_detail(item: dict, lang: str) -> str:
    """Öğe satırının sağı: dosyada boyut; klasörde dosya sayısı (ve biliniyorsa boyut)."""
    size = item.get("size")
    if not item.get("folder"):
        return format_bytes(size) if isinstance(size, int) else ""
    parts = [files_text(int(item.get("files") or 1), lang)]
    if isinstance(size, int):
        parts.append(format_bytes(size))
    return " · ".join(parts)


def headline(request, lang: str) -> str:
    name = clean_display_name(request.device_name) or request.ip  # sunucu zaten temizler; pencere de güvenmez
    if request.kind == admission.KIND_TEXT:
        return t("incoming_text_text", lang).format(name=name)
    count = int(request.total_files or 1)
    if count == 1:
        return t("incoming_one_file_text", lang).format(name=name)
    return t("incoming_files_text", lang).format(name=name, count=count)


def warning_text(request, lang: str) -> str:
    return {
        admission.CERT_CHANGED: t("incoming_warn_cert", lang),
        admission.UNVERIFIED: t("incoming_warn_unverified", lang),
        admission.MISMATCH: t("incoming_warn_mismatch", lang),
        admission.MOVED: t("incoming_warn_moved", lang),
    }.get(request.state, "")


def grant_text(request, lang: str) -> str:
    """Teklifsiz (eski sürüm) gönderimde onayın bırakacağı izin: sorulmadan alınacaklar açıkça yazılır."""
    note = getattr(request, "grant_note", None)
    if not note:
        return ""
    if note[0] == "folder":
        return t("incoming_grant_folder", lang).format(n=note[1]) if note[1] > 0 else ""
    return t("incoming_grant_window", lang).format(n=note[1], seconds=note[2], size=format_bytes(note[3]))


class IncomingDialog(ChromeDialog):
    """Yanıt düğmeye basılır basılmaz `request.answer(kabul, her_zaman)` ile iletilir (pencere kapanmayı beklemez: üst
    üste açılan iki soruda alttaki göndericiyi bekletmesin). `approved` / `always` sonucu ayrıca tutulur."""

    def __init__(self, parent, lang: str, request) -> None:
        super().__init__(parent, t("incoming_title", lang))
        self.lang = lang
        self.request = request
        self.approved = False
        self.always = False
        self.setModal(True)
        self.body.setObjectName("manualDeviceDialog")  # düğme/ipucu stilleri diğer küçük pencerelerle aynı

        layout = QVBoxLayout(self.body)
        layout.setContentsMargins(18, 14, 18, 16)
        layout.setSpacing(10)

        # Başlık: kim, ne kadar
        head = QHBoxLayout()
        head.setSpacing(12)
        badge = QLabel()
        badge.setFixedSize(30, 30)
        set_label_icon(badge, menu_icon("message" if request.kind == admission.KIND_TEXT else "send"), 30)
        head.addWidget(badge, 0, Qt.AlignmentFlag.AlignTop)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.headline = plain_label(QLabel(headline(request, lang)))
        self.headline.setObjectName("incomingHeadline")
        self.headline.setWordWrap(True)
        self.headline.setStyleSheet("font-size: 11pt; font-weight: 600;")
        texts.addWidget(self.headline)
        who = request.ip
        if request.state in (admission.UNKNOWN, admission.MISMATCH, admission.CERT_CHANGED, admission.UNVERIFIED,
                             admission.MOVED):
            who = t("incoming_device_line", lang).format(ip=request.ip,
                                                         fingerprint=format_fingerprint(request.fingerprint))
        self.who = plain_label(QLabel(who))
        self.who.setObjectName("manualDialogHint")
        self.who.setWordWrap(True)
        self.who.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        texts.addWidget(self.who)
        head.addLayout(texts, 1)
        layout.addLayout(head)

        # Kimlik uyarısı / ilk kez gönderen cihaz notu
        self.warning = None
        warn = warning_text(request, lang)
        if warn:
            self.warning = plain_label(QLabel(warn))
            self.warning.setWordWrap(True)
            set_tone(self.warning, "err")
            layout.addWidget(self.warning)
        else:
            key = {"first_proof": "incoming_note_first_proof", "no_proof": "incoming_note_no_proof"}.get(
                getattr(request, "note", None) or "")
            if request.state == admission.UNKNOWN:
                key = "incoming_new_device"
            if key:
                note = plain_label(QLabel(t(key, lang)))
                note.setWordWrap(True)
                set_tone(note, "muted")
                layout.addWidget(note)

        # Öğe listesi (dosya / klasör) ve toplam
        self.items_group = None
        self.total_label = None
        if request.kind != admission.KIND_TEXT and request.items:
            self.items_group = SettingGroup()
            for item in request.items[:MAX_LISTED]:
                row = SettingRow(None, "", "", self._detail_label(item))
                row.lbl_title.setVisible(False)
                shown = display_name(item["name"])
                name = ElidedLabel(shown, mode=Qt.TextElideMode.ElideMiddle)  # uzantı her zaman görünür
                name.setObjectName("row_title")
                name.setToolTip(plain_tip(shown))
                row.body.addWidget(name)
                row.icon_label.setVisible(True)
                set_label_icon(row.icon_label, menu_icon("folder" if item.get("folder") else "file"))
                self.items_group.add(row)
            extra = len(request.items) - MAX_LISTED
            if extra > 0:
                more = SettingRow(None, t("incoming_more", lang).format(n=extra))
                self.items_group.add(more)
            area = QScrollArea()
            area.setObjectName("incomingItems")
            area.setWidgetResizable(True)
            area.setFrameShape(QScrollArea.Shape.NoFrame)
            area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            area.setStyleSheet("QScrollArea#incomingItems, QScrollArea#incomingItems > QWidget > QWidget"
                               " { background: transparent; }")
            area.setWidget(self.items_group)
            self._items_area = area
            layout.addWidget(area, 1)
            total = files_text(int(request.total_files or 0), lang)
            if isinstance(request.total_bytes, int):
                total = f"{total} · {format_bytes(request.total_bytes)}"
            self.total_label = plain_label(QLabel(t("incoming_total", lang).format(total=total)))
            set_tone(self.total_label, "muted")
            self.total_label.setAlignment(Qt.AlignmentFlag.AlignRight)
            layout.addWidget(self.total_label)

        # Teklifsiz onayın izni (eski sürüm gönderici): sorulmadan alınacaklar
        self.grant_label = None
        grant = grant_text(request, lang)
        if grant:
            self.grant_label = plain_label(QLabel(grant))
            self.grant_label.setWordWrap(True)
            set_tone(self.grant_label, "muted")
            layout.addWidget(self.grant_label)

        # "Sormadan kabul et" (yalnızca kimliği kanıtlanan / ilk kez görülen bağlantıda)
        self.always_check = None
        if request.offers_always:
            key = "incoming_always_known" if request.known and request.state != admission.MISMATCH \
                else "incoming_always_new"
            self.always_check = QCheckBox(t(key, lang))
            self.always_check.setChecked(False)  # kalıcı güven yalnızca kullanıcının bilinçli seçimiyle
            layout.addWidget(self.always_check)

        row = QHBoxLayout()
        row.setSpacing(8)
        hint = QLabel(t("incoming_timeout_hint", lang))
        set_tone(hint, "muted")
        hint.setStyleSheet("font-size: 8.5pt;")
        row.addWidget(hint)
        row.addStretch(1)
        self.decline_button = QPushButton(t("trust_reject", lang))
        self.decline_button.setObjectName("manualSecondaryButton")
        self.decline_button.clicked.connect(self._decline)
        self.accept_button = QPushButton(t("trust_accept", lang))
        self.accept_button.setObjectName("manualPrimaryButton")
        self.accept_button.clicked.connect(self._accept)
        row.addWidget(self.decline_button)
        row.addWidget(self.accept_button)
        layout.addSpacing(2)
        layout.addLayout(row)

        # Enter her durumda "Reddet"e basar (pencere başka yere yazarken açılabilir; kabul bilinçli bir tıklama
        # olmalı). Uyarı varsa vurgulu düğme de "Reddet"tir.
        if self.warning is not None:
            self.decline_button.setObjectName("manualPrimaryButton")
            self.accept_button.setObjectName("manualSecondaryButton")
        self.accept_button.setAutoDefault(False)
        self.decline_button.setDefault(True)
        self.decline_button.setFocus()

        # Soru süresi doldu / gönderici vazgeçti / başka yerden yanıtlandı: pencere kapanır
        self._watch = QTimer(self)
        self._watch.setInterval(250)
        self._watch.timeout.connect(self._check_expired)
        self._watch.start()

    def _detail_label(self, item: dict) -> QLabel:
        label = plain_label(QLabel(item_detail(item, self.lang)))
        label.setObjectName("row_value")
        return label

    @property
    def expired(self) -> bool:
        return self.request.event.is_set()

    def _check_expired(self) -> None:
        if self.expired:
            self._watch.stop()
            self.approved = False
            self.reject()

    def _accept(self) -> None:
        if self.expired:
            self._check_expired()
            return
        self.approved = True
        self.always = bool(self.always_check is not None and self.always_check.isChecked())
        self._answer()
        self.accept()

    def _decline(self) -> None:
        self.approved = False
        self.always = False
        self._answer()
        self.reject()

    def _answer(self) -> None:
        answer = getattr(self.request, "answer", None)
        if answer is not None:
            answer(self.approved, self.always)
        else:  # eski tür soru (yalnızca event): yine yanıtlanır
            self.request.approved = self.approved
            self.request.event.set()

    def reject(self) -> None:
        """Esc / pencere çarpısı da "Reddet" sayılır (soru yanıtsız kalıp göndericiyi bekletmesin)."""
        if not self.request.event.is_set():
            self.approved = False
            self.always = False
            self._answer()
        super().reject()

    def done(self, result: int) -> None:  # noqa: D401 (Qt adı)
        self._watch.stop()
        super().done(result)

    def prepare_content(self) -> None:
        # Liste en çok VISIBLE_ITEMS satır yüksekliğinde; fazlası kaydırılır
        if self.items_group is not None:
            self.items_group.ensurePolished()
            rows = self.items_group.rows[:VISIBLE_ITEMS]
            height = sum(r.sizeHint().height() for r in rows) + max(0, len(rows) - 1) + 2
            self._items_area.setFixedHeight(max(44, height))
            self._items_area.setMinimumWidth(440)
        self.fit_content(min_content_w=480, extra_w=4, extra_h=4)
