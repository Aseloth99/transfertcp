"""Ayarlar penceresinin tek renkli çizgi simgeleri (Lumina 1.3 düzeni; MediaCompressor / TransferTCP / FlexiKey'de
bayt bayt aynı dosya).

Kenar çubuğu sekmeleri ve ayar satırları Windows 11 Ayarlar'daki gibi tek renk çizgi simge kullanır: renk çağırandan
gelir (sekmede soluk yazı rengi, seçili sekmede vurgu tonu, satırda yazı rengi). Hepsi 32'lik ızgarada çizilir; 32 ve
48 px kopyası olur (%100/%150 ölçekte keskin). Yalnızca PyQt6'ya bağlıdır.
"""

from __future__ import annotations

from math import cos, pi, sin

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF

_W = 2.0  # çizgi kalınlığı (32'lik ızgarada; 18 px'te ~1,1 px)


def _pen(color: QColor, width: float = _W) -> QPen:
    pen = QPen(color, width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _hidpi_icon(draw) -> QIcon:
    """`draw(painter)` 32x32'lik ızgarada çizer; 32 ve 48 px kopyalar."""
    icon = QIcon()
    for size in (32, 48):
        pix = QPixmap(size, size)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(size / 32.0, size / 32.0)
        draw(p)
        p.end()
        icon.addPixmap(pix)
    return icon


def _line(p: QPainter, x1: float, y1: float, x2: float, y2: float) -> None:
    p.drawLine(QPointF(x1, y1), QPointF(x2, y2))


def _poly(p: QPainter, *pts: tuple[float, float]) -> None:
    p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in pts]))


def _stroke(p: QPainter, c: QColor, width: float = _W) -> None:
    p.setPen(_pen(c, width))
    p.setBrush(Qt.BrushStyle.NoBrush)


def _fill(p: QPainter, c: QColor) -> None:
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(c))


# ------------------------------------------------------------------------------------------------ Lumina 1.3
def _gear(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    p.drawEllipse(QPointF(16, 16), 4.2, 4.2)
    path = QPainterPath()
    teeth = 8
    for i in range(teeth * 2):
        a0 = (i * 180.0 / teeth - 90.0 / teeth * 0.55) * pi / 180.0
        a1 = (i * 180.0 / teeth + 90.0 / teeth * 0.55) * pi / 180.0
        r = 11.2 if i % 2 == 0 else 8.6
        pts = (QPointF(16 + r * cos(a0), 16 + r * sin(a0)), QPointF(16 + r * cos(a1), 16 + r * sin(a1)))
        if i == 0:
            path.moveTo(pts[0])
        else:
            path.lineTo(pts[0])
        path.lineTo(pts[1])
    path.closeSubpath()
    p.drawPath(path)


def _palette(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    path = QPainterPath()
    # damla biçimli palet: sağ altta başparmak oyuğu
    path.moveTo(16, 5.5)
    path.cubicTo(23.5, 5.5, 27, 10.5, 26.5, 15.5)
    path.cubicTo(26.2, 19.0, 22.8, 19.6, 20.6, 19.2)
    path.cubicTo(18.4, 18.8, 17.2, 20.6, 18.2, 22.6)
    path.cubicTo(19.4, 25.0, 17.8, 26.6, 15.4, 26.5)
    path.cubicTo(9.6, 26.2, 5.5, 21.6, 5.5, 16.0)
    path.cubicTo(5.5, 10.2, 10.2, 5.5, 16, 5.5)
    p.drawPath(path)
    _fill(p, c)
    for x, y in ((11.0, 13.2), (15.6, 10.2), (20.6, 11.6), (10.6, 19.0)):
        p.drawEllipse(QPointF(x, y), 1.75, 1.75)


def _info(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    p.drawEllipse(QPointF(16, 16), 10.5, 10.5)
    _fill(p, c)
    p.drawEllipse(QPointF(16, 10.8), 1.5, 1.5)
    p.setPen(_pen(c, _W))
    _line(p, 16, 14.8, 16, 21.6)


def _globe(p: QPainter, c: QColor) -> None:
    _stroke(p, c, 1.8)
    p.drawEllipse(QPointF(16, 16), 10.5, 10.5)
    p.drawEllipse(QPointF(16, 16), 4.6, 10.5)
    _line(p, 5.5, 16, 26.5, 16)
    _line(p, 7.4, 10.6, 24.6, 10.6)
    _line(p, 7.4, 21.4, 24.6, 21.4)


def _theme(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    p.drawEllipse(QPointF(16, 16), 10, 10)
    half = QPainterPath()
    half.moveTo(16, 6)
    half.arcTo(QRectF(6, 6, 20, 20), 90, 180)
    half.closeSubpath()
    _fill(p, c)
    p.drawPath(half)


def _apps(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    for x, y in ((6, 6), (17.5, 6), (6, 17.5), (17.5, 17.5)):
        p.drawRoundedRect(QRectF(x, y, 8.5, 8.5), 2, 2)


def _open_with(p: QPainter, c: QColor) -> None:
    """Dosya sayfası + üstünde sağa çıkan ok ('Birlikte Aç', 'Dosyayı Aç')."""
    _stroke(p, c)
    page = QPainterPath()
    page.moveTo(17, 5.5)
    page.lineTo(9, 5.5)
    page.quadTo(6.5, 5.5, 6.5, 8)
    page.lineTo(6.5, 24)
    page.quadTo(6.5, 26.5, 9, 26.5)
    page.lineTo(21, 26.5)
    page.quadTo(23.5, 26.5, 23.5, 24)
    page.lineTo(23.5, 20)
    p.drawPath(page)
    _line(p, 14, 18, 26, 6)
    _line(p, 19, 6, 26, 6)
    _line(p, 26, 6, 26, 13)


def _folder(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    path = QPainterPath()
    path.moveTo(5, 10)
    path.quadTo(5, 7.5, 7.5, 7.5)
    path.lineTo(12.5, 7.5)
    path.lineTo(15, 10)
    path.lineTo(24.5, 10)
    path.quadTo(27, 10, 27, 12.5)
    path.lineTo(27, 22.5)
    path.quadTo(27, 25, 24.5, 25)
    path.lineTo(7.5, 25)
    path.quadTo(5, 25, 5, 22.5)
    path.closeSubpath()
    p.drawPath(path)


def _update(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    p.drawArc(QRectF(6, 6, 20, 20), 30 * 16, 300 * 16)
    _fill(p, c)
    p.drawPolygon(QPolygonF([QPointF(27.4, 5.6), QPointF(27.4, 13.0), QPointF(20.2, 11.0)]))


def _check(p: QPainter, c: QColor) -> None:
    _stroke(p, c, 2.6)
    _poly(p, (8, 16.5), (13.5, 22), (24.5, 10.5))


# ------------------------------------------------------------------------------------------------ sistem
def _power(p: QPainter, c: QColor) -> None:
    """Açılışta Başlat: üstü açık halka + dikey çizgi."""
    _stroke(p, c)
    p.drawArc(QRectF(6.5, 7.0, 19, 19), 125 * 16, 290 * 16)
    _line(p, 16, 4.8, 16, 14.5)


def _bell(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    path = QPainterPath()
    path.moveTo(7.0, 22.0)
    path.quadTo(9.5, 19.6, 9.5, 15.5)
    path.lineTo(9.5, 13.5)
    path.cubicTo(9.5, 9.6, 12.4, 7.0, 16, 7.0)
    path.cubicTo(19.6, 7.0, 22.5, 9.6, 22.5, 13.5)
    path.lineTo(22.5, 15.5)
    path.quadTo(22.5, 19.6, 25.0, 22.0)
    path.closeSubpath()
    p.drawPath(path)
    _line(p, 16, 4.6, 16, 7.0)
    p.drawArc(QRectF(12.8, 22.6, 6.4, 5.0), 180 * 16, 180 * 16)


def _tray(p: QPainter, c: QColor) -> None:
    """Simge durumunda (tepside) başlat: küçülen pencere, görev çubuğu ve tepsideki simge."""
    _stroke(p, c)
    p.drawRoundedRect(QRectF(4.5, 5.0, 17, 12), 2.2, 2.2)
    _line(p, 9.0, 11.0, 17.0, 11.0)
    _line(p, 4.5, 26.0, 27.5, 26.0)
    _poly(p, (16.5, 17.0), (22.0, 22.5))
    _poly(p, (22.0, 18.0), (22.0, 22.5), (17.5, 22.5))
    _fill(p, c)
    p.drawEllipse(QPointF(25.5, 22.5), 1.7, 1.7)


def _monitor(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    p.drawRoundedRect(QRectF(4.5, 6.0, 23, 15.5), 2.5, 2.5)
    _line(p, 16, 21.5, 16, 25.5)
    _line(p, 10.5, 26.0, 21.5, 26.0)


def _remote(p: QPainter, c: QColor) -> None:
    """Uzak masaüstü: ekran + içinde dışarı çıkan ok."""
    _monitor(p, c)
    _line(p, 12.0, 17.5, 19.5, 10.0)
    _poly(p, (14.5, 10.0), (19.5, 10.0), (19.5, 15.0))


def _laptop(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    p.drawRoundedRect(QRectF(7.0, 7.5, 18, 12.5), 2, 2)
    path = QPainterPath()
    path.moveTo(7.0, 20.0)
    path.lineTo(25.0, 20.0)
    path.lineTo(27.5, 24.5)
    path.lineTo(4.5, 24.5)
    path.closeSubpath()
    p.drawPath(path)


def _network(p: QPainter, c: QColor) -> None:
    """Ağ / IP: üç düğüm."""
    _stroke(p, c)
    p.drawEllipse(QPointF(16, 7.5), 3.2, 3.2)
    p.drawEllipse(QPointF(8.0, 24.0), 3.2, 3.2)
    p.drawEllipse(QPointF(24.0, 24.0), 3.2, 3.2)
    _line(p, 16, 10.7, 16, 16.5)
    _poly(p, (9.6, 21.2), (12.0, 16.5), (20.0, 16.5), (22.4, 21.2))


def _upload(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    _poly(p, (6, 19.5), (6, 25.5), (26, 25.5), (26, 19.5))
    _line(p, 16, 20.5, 16, 6.5)
    _poly(p, (10.5, 12.0), (16, 6.5), (21.5, 12.0))


def _download(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    _poly(p, (6, 19.5), (6, 25.5), (26, 25.5), (26, 19.5))
    _line(p, 16, 6.5, 16, 20.0)
    _poly(p, (10.5, 14.5), (16, 20.0), (21.5, 14.5))


def _backup(p: QPainter, c: QColor) -> None:
    """Yedekleme: arşiv kutusu."""
    _stroke(p, c)
    p.drawRoundedRect(QRectF(5.0, 7.0, 22, 6), 1.5, 1.5)
    path = QPainterPath()
    path.moveTo(7.0, 13.0)
    path.lineTo(7.0, 23.0)
    path.quadTo(7.0, 25.5, 9.5, 25.5)
    path.lineTo(22.5, 25.5)
    path.quadTo(25.0, 25.5, 25.0, 23.0)
    path.lineTo(25.0, 13.0)
    p.drawPath(path)
    _line(p, 13.0, 17.5, 19.0, 17.5)


# ------------------------------------------------------------------------------------------------ medya
def _chip(p: QPainter, c: QColor) -> None:
    """Donanım hızlandırma (GPU): yonga."""
    _stroke(p, c)
    p.drawRoundedRect(QRectF(9, 9, 14, 14), 2.5, 2.5)
    p.drawRoundedRect(QRectF(13, 13, 6, 6), 1, 1)
    for k in (12.5, 16, 19.5):
        _line(p, k, 5.5, k, 9)
        _line(p, k, 23, k, 26.5)
        _line(p, 5.5, k, 9, k)
        _line(p, 23, k, 26.5, k)


def _film(p: QPainter, c: QColor) -> None:
    """FFmpeg: film şeridi."""
    _stroke(p, c)
    p.drawRoundedRect(QRectF(5, 6.5, 22, 19), 2.5, 2.5)
    _line(p, 10.5, 6.5, 10.5, 25.5)
    _line(p, 21.5, 6.5, 21.5, 25.5)
    for y in (11.3, 16, 20.7):
        _line(p, 5, y, 10.5, y)
        _line(p, 21.5, y, 27, y)


# ------------------------------------------------------------------------------------------------ aktarım / güvenlik
def _transfer(p: QPainter, c: QColor) -> None:
    """İki yönlü aktarım: sağa ve sola ok."""
    _stroke(p, c)
    _line(p, 6, 11, 25, 11)
    _poly(p, (20.5, 6.5), (25, 11), (20.5, 15.5))
    _line(p, 26, 21, 7, 21)
    _poly(p, (11.5, 16.5), (7, 21), (11.5, 25.5))


def _shield_path() -> QPainterPath:
    path = QPainterPath()
    path.moveTo(16, 4.5)
    path.lineTo(25.5, 8.0)
    path.lineTo(25.5, 15.0)
    path.cubicTo(25.5, 21.2, 21.4, 25.4, 16, 27.5)
    path.cubicTo(10.6, 25.4, 6.5, 21.2, 6.5, 15.0)
    path.lineTo(6.5, 8.0)
    path.closeSubpath()
    return path


def _shield(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    p.drawPath(_shield_path())


def _shield_check(p: QPainter, c: QColor) -> None:
    _shield(p, c)
    _poly(p, (11.5, 16.0), (14.8, 19.3), (20.5, 13.0))


def _lock(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    p.drawRoundedRect(QRectF(7.5, 14.5, 17, 12), 2.5, 2.5)
    path = QPainterPath()
    path.moveTo(11.5, 14.5)
    path.lineTo(11.5, 11.0)
    path.arcTo(QRectF(11.5, 6.5, 9, 9), 180, -180)
    path.lineTo(20.5, 14.5)
    p.drawPath(path)
    _fill(p, c)
    p.drawEllipse(QPointF(16, 20.5), 1.6, 1.6)


def _idcard(p: QPainter, c: QColor) -> None:
    """Donanım kimliği: kimlik kartı."""
    _stroke(p, c)
    p.drawRoundedRect(QRectF(4.5, 7.5, 23, 17), 2.5, 2.5)
    p.drawEllipse(QPointF(11.2, 14.0), 2.6, 2.6)
    p.drawArc(QRectF(7.0, 18.0, 8.4, 6.0), 0, 180 * 16)
    _line(p, 18.0, 13.0, 24.0, 13.0)
    _line(p, 18.0, 17.5, 22.5, 17.5)


def _inbox(p: QPainter, c: QColor) -> None:
    """Gelen kutusu (sormadan kabul et)."""
    _stroke(p, c)
    path = QPainterPath()
    path.moveTo(5.0, 17.0)
    path.lineTo(9.5, 8.0)
    path.lineTo(22.5, 8.0)
    path.lineTo(27.0, 17.0)
    path.lineTo(27.0, 23.0)
    path.quadTo(27.0, 25.5, 24.5, 25.5)
    path.lineTo(7.5, 25.5)
    path.quadTo(5.0, 25.5, 5.0, 23.0)
    path.closeSubpath()
    p.drawPath(path)
    _poly(p, (5.0, 17.0), (11.0, 17.0), (13.0, 20.0), (19.0, 20.0), (21.0, 17.0), (27.0, 17.0))


def _page_path() -> QPainterPath:
    path = QPainterPath()
    path.moveTo(8.0, 4.5)
    path.lineTo(19.0, 4.5)
    path.lineTo(24.5, 10.0)
    path.lineTo(24.5, 27.5)
    path.lineTo(8.0, 27.5)
    path.closeSubpath()
    return path


def _log(p: QPainter, c: QColor) -> None:
    """Günlük: satırlı sayfa."""
    _stroke(p, c)
    p.drawPath(_page_path())
    _poly(p, (19.0, 4.5), (19.0, 10.0), (24.5, 10.0))
    _line(p, 11.5, 15.0, 21.0, 15.0)
    _line(p, 11.5, 19.0, 21.0, 19.0)
    _line(p, 11.5, 23.0, 17.5, 23.0)


def _level(p: QPainter, c: QColor) -> None:
    """Düzey: artan üç çubuk."""
    _stroke(p, c)
    p.drawRoundedRect(QRectF(6.0, 18.5, 5, 7.5), 1.2, 1.2)
    p.drawRoundedRect(QRectF(13.5, 12.5, 5, 13.5), 1.2, 1.2)
    p.drawRoundedRect(QRectF(21.0, 6.5, 5, 19.5), 1.2, 1.2)


def _history(p: QPainter, c: QColor) -> None:
    """Geçmiş: geri dönen ok ve saat kolları."""
    _stroke(p, c)
    p.drawArc(QRectF(6, 6, 20, 20), 150 * 16, -300 * 16)
    _poly(p, (16, 10.5), (16, 16), (19.8, 18.4))
    _fill(p, c)
    p.drawPolygon(QPolygonF([QPointF(4.0, 7.0), QPointF(4.6, 14.2), QPointF(11.2, 11.4)]))


def _sound(p: QPainter, c: QColor) -> None:
    _stroke(p, c)
    path = QPainterPath()
    path.moveTo(5.5, 12.5)
    path.lineTo(10.0, 12.5)
    path.lineTo(15.5, 7.5)
    path.lineTo(15.5, 24.5)
    path.lineTo(10.0, 19.5)
    path.lineTo(5.5, 19.5)
    path.closeSubpath()
    p.drawPath(path)
    p.drawArc(QRectF(13.0, 11.0, 7.5, 10.0), -55 * 16, 110 * 16)
    p.drawArc(QRectF(12.5, 6.5, 14.0, 19.0), -55 * 16, 110 * 16)


def _plug(p: QPainter, c: QColor) -> None:
    """Port: fiş."""
    _stroke(p, c)
    p.drawRoundedRect(QRectF(9.5, 11.0, 13, 9.5), 2.5, 2.5)
    _line(p, 13.0, 5.5, 13.0, 11.0)
    _line(p, 19.0, 5.5, 19.0, 11.0)
    _line(p, 16.0, 20.5, 16.0, 27.0)


def _chunks(p: QPainter, c: QColor) -> None:
    """Parça boyutu: bölmeli şerit."""
    _stroke(p, c)
    p.drawRoundedRect(QRectF(4.5, 10.0, 23, 12), 2.5, 2.5)
    for x in (10.25, 16.0, 21.75):
        _line(p, x, 10.0, x, 22.0)


def _gauge(p: QPainter, c: QColor) -> None:
    """Hız sınırı: gösterge."""
    _stroke(p, c)
    p.drawArc(QRectF(5.0, 7.0, 22, 22), -25 * 16, 230 * 16)
    _line(p, 16.0, 18.0, 21.5, 11.5)
    _fill(p, c)
    p.drawEllipse(QPointF(16.0, 18.0), 2.0, 2.0)


def _layers(p: QPainter, c: QColor) -> None:
    """Eşzamanlı aktarım: üst üste katmanlar."""
    _stroke(p, c)
    p.drawPolygon(QPolygonF([QPointF(16, 5.0), QPointF(27, 10.5), QPointF(16, 16.0), QPointF(5, 10.5)]))
    _poly(p, (5.0, 15.5), (16.0, 21.0), (27.0, 15.5))
    _poly(p, (5.0, 20.5), (16.0, 26.0), (27.0, 20.5))


def _replace(p: QPainter, c: QColor) -> None:
    """Üzerine yaz: sayfa ve içinde dönen ok."""
    _stroke(p, c)
    p.drawPath(_page_path())
    _poly(p, (19.0, 4.5), (19.0, 10.0), (24.5, 10.0))
    p.setPen(_pen(c, 1.8))
    p.drawArc(QRectF(11.5, 13.5, 9.5, 9.5), 70 * 16, 260 * 16)
    _fill(p, c)
    p.drawPolygon(QPolygonF([QPointF(20.8, 11.6), QPointF(21.6, 16.6), QPointF(16.8, 14.6)]))


def _sliders(p: QPainter, c: QColor) -> None:
    """Gelişmiş: kaydırıcılar."""
    _stroke(p, c)
    for y, x in ((9.0, 11.0), (16.0, 21.0), (23.0, 14.0)):
        if x - 3.0 > 5.0:
            _line(p, 5.0, y, x - 3.0, y)
        _line(p, x + 3.0, y, 27.0, y)
        p.drawEllipse(QPointF(x, y), 3.0, 3.0)


def _text(p: QPainter, c: QColor) -> None:
    """Ad / metin alanı: satır ve imleç."""
    _stroke(p, c)
    p.drawRoundedRect(QRectF(4.5, 9.5, 23, 13), 2.5, 2.5)
    _line(p, 9.0, 16.0, 17.0, 16.0)
    _line(p, 21.0, 12.5, 21.0, 19.5)


_DRAWERS = {
    # sekmeler
    "general": _gear,
    "appearance": _palette,
    "about": _info,
    "backup": _backup,
    "transfer": _transfer,
    "security": _shield,
    "advanced": _sliders,
    # satırlar
    "globe": _globe,
    "theme": _theme,
    "accent": _palette,
    "apps": _apps,
    "open_with": _open_with,
    "folder": _folder,
    "update": _update,
    "check": _check,
    "power": _power,
    "bell": _bell,
    "tray": _tray,
    "monitor": _monitor,
    "remote": _remote,
    "laptop": _laptop,
    "network": _network,
    "upload": _upload,
    "download": _download,
    "chip": _chip,
    "film": _film,
    "shield": _shield,
    "shield_check": _shield_check,
    "lock": _lock,
    "idcard": _idcard,
    "inbox": _inbox,
    "log": _log,
    "level": _level,
    "history": _history,
    "sound": _sound,
    "plug": _plug,
    "chunks": _chunks,
    "gauge": _gauge,
    "layers": _layers,
    "replace": _replace,
    "text": _text,
    "info": _info,
}
NAMES = frozenset(_DRAWERS)
_CACHE: dict[tuple[str, str], QIcon] = {}


def settings_icon(name: str, color: str | QColor) -> QIcon:
    """`name` simgesi `color` renginde (önbellekli; QApplication kurulduktan sonra çağrılmalı)."""
    col = QColor(color)
    key = (name, col.name(QColor.NameFormat.HexArgb))
    icon = _CACHE.get(key)
    if icon is None:
        draw = _DRAWERS[name]
        icon = _hidpi_icon(lambda p: draw(p, col))
        _CACHE[key] = icon
    return icon
