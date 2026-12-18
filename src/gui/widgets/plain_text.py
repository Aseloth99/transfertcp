"""Karşı cihazdan gelen metin (cihaz adı, dosya adı, hata gerekçesi) ekranda düz metin olarak gösterilir.

QLabel varsayılan olarak (AutoText) "<" ile başlayan etiket benzeri metni HTML sayar: `<img src=...>` adlı bir cihaz
yerel ya da ağ (UNC) dosyası yükletebilir, uzun HTML arayüzü dondurabilirdi. İpuçları (tooltip) da aynı sezgiyle
HTML olarak yorumlanır; bu yüzden "<" içeren ipucu kaçışlanıp açıkça zengin metin olarak verilir.
"""

from __future__ import annotations

import html

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QLabel


def plain_label(label: QLabel) -> QLabel:
    """Etiketi düz metin yapar (HTML yorumlanmaz) ve geri döner."""
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def plain_tip(text: object) -> str:
    """İpucu metni: "<" yoksa olduğu gibi; varsa kaçışlanmış zengin metin (aynen görünür, HTML çalışmaz)."""
    value = text if isinstance(text, str) else ("" if text is None else str(text))
    if "<" not in value and "&" not in value:
        return value
    return "<qt>" + html.escape(value, quote=False).replace("\n", "<br>") + "</qt>"
