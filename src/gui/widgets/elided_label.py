"""Tek satirlik etiket: uzun metni "…" ile kisaltir (tam metin ipucunda), kesip atmaz."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel, QSizePolicy

from .plain_text import plain_tip


class ElidedLabel(QLabel):
    """`mode`: kısaltmanın yeri. Karşıdan gelen dosya adlarında ORTA kullanılır: uzantı (adın sonu) her zaman görünür
    ("tatil.jpg" + 150 boşluk + ".exe" sağdan kısaltılınca ".exe" gizlenirdi)."""

    def __init__(self, text: str = "", parent=None, mode: Qt.TextElideMode = Qt.TextElideMode.ElideRight):
        super().__init__("", parent)
        self._full = ""
        self._mode = mode
        self.setTextFormat(Qt.TextFormat.PlainText)  # ad/dosya adı karşı cihazdan gelebilir: HTML yorumlanmaz
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.set_full_text(text)

    def full_text(self) -> str:
        return self._full

    def set_full_text(self, text: str) -> None:
        self._full = text
        self._refit()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._refit()

    def _refit(self) -> None:
        shown = self.fontMetrics().elidedText(self._full, self._mode, max(0, self.width()))
        super().setText(shown)
        self.setToolTip(plain_tip(self._full) if shown != self._full else "")
