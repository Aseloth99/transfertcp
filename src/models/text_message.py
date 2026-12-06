"""Metin iletisi (kısa yazı ya da bağlantı): güvenilen bir cihaza gönderilen / ondan gelen tek parça metin."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime

from .transfer import TransferDirection

PREVIEW_CHARS = 120
_URL_RE = re.compile(r"^(https?://)[^\s]+$", re.IGNORECASE)


@dataclass
class TextMessage:
    message_id: str
    text: str
    device_name: str
    device_ip: str
    direction: TransferDirection
    time: datetime = field(default_factory=datetime.now)

    @property
    def history_id(self) -> str:
        """Geçmiş tablosundaki benzersiz kimlik (dosya transferlerinin kimlikleriyle çakışmasın)."""
        return f"text-{self.direction.value}-{self.message_id}"

    @property
    def preview(self) -> str:
        return text_preview(self.text)

    @property
    def link(self) -> str:
        return single_link(self.text)


def text_preview(text: str, limit: int = PREVIEW_CHARS) -> str:
    """Tek satırlık önizleme: satır sonları ve art arda boşluklar tek boşluk olur, uzunsa "…" ile kısalır."""
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def single_link(text: str) -> str:
    """Metnin tamamı tek bir http(s) bağlantısıysa onu döner (arayüz "Bağlantıyı aç" gösterir), değilse ""."""
    candidate = str(text or "").strip()
    return candidate if _URL_RE.match(candidate) else ""
