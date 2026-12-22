"""Draws the small sizes of the icon (tray, title bar, taskbar) on the pixel grid and rebuilds icon.ico.

    py -3 scripts/icons.py

The large picture (icon.png, 128 px and up) is the drawing of 1.x; shrunk to 16-48 px its thin arrows turn grey, so the
small ones are drawn here: the same colours, the square to the edge, thicker white arrows whose shafts fill whole pixels.
"""
from pathlib import Path

from PIL import Image, ImageDraw

ICONS = Path(__file__).resolve().parent.parent / "src-tauri" / "icons"
TOP, BOTTOM = (26, 118, 214), (0, 168, 200)
SS = 16  # drawn this much larger, then averaged

# size: shaft thickness, top row of the upper shaft, side margin, half height of the head (all in pixels)
GRID = {
    16: (2, 4, 2.5, 3.0),
    20: (2, 5, 3.0, 3.6),
    24: (3, 6, 3.5, 4.4),
    32: (3, 9, 5.0, 5.4),
    40: (4, 11, 6.5, 6.8),
    48: (5, 13, 8.0, 8.2),
    64: (6, 18, 11.0, 10.6),
}


def tile(size: int) -> Image.Image:
    big = size * SS
    shade = Image.new("RGB", (big, big))
    line = Image.linear_gradient("L").resize((big * 2, big * 2)).rotate(45, resample=Image.BICUBIC)
    line = line.crop((big // 2, big // 2, big // 2 + big, big // 2 + big))
    low, high = line.getextrema()
    line = line.point(lambda v: round((v - low) * 255 / (high - low)))
    shade = Image.composite(Image.new("RGB", (big, big), BOTTOM), Image.new("RGB", (big, big), TOP), line)
    mask = Image.new("L", (big, big), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, big - 1, big - 1), radius=round(big * 0.24), fill=255)
    shade.putalpha(mask)
    return shade


def arrows(size: int) -> Image.Image:
    thick, row, margin, half = GRID[size]
    big = size * SS
    layer = Image.new("L", (big, big), 0)
    draw = ImageDraw.Draw(layer)

    def arrow(y0: float, right: bool) -> None:
        middle = y0 + thick / 2
        x0, x1 = margin, size - margin
        def at(x: float, y: float) -> tuple[float, float]:
            return ((x if right else size - x) * SS, y * SS)
        a, b = at(x0, y0), at(x1 - thick * 0.6, y0 + thick)
        draw.rectangle((min(a[0], b[0]), a[1], max(a[0], b[0]) - 1, b[1] - 1), fill=255)
        width = round(thick * SS)
        tip = at(x1 - thick * 0.62, middle)
        for side in (-1, 1):
            end = at(x1 - thick * 0.62 - half + thick / 2, middle + side * (half - thick / 2))
            draw.line((tip, end), fill=255, width=width)
            for x, y in (tip, end):
                draw.ellipse((x - width / 2, y - width / 2, x + width / 2, y + width / 2), fill=255)

    arrow(row, True)
    arrow(size - row - thick, False)
    return layer


def small(size: int) -> Image.Image:
    picture = tile(size)
    white = Image.new("RGBA", picture.size, (255, 255, 255, 255))
    picture = Image.composite(white, picture, arrows(size))
    return picture.resize((size, size), Image.BOX)


def main() -> None:
    drawn = {size: small(size) for size in GRID}
    for size in (16, 20, 24, 32, 40, 48):
        drawn[size].save(ICONS / f"tray_{size}.png", optimize=True)
    drawn[32].save(ICONS / "32x32.png", optimize=True)
    drawn[64].save(ICONS / "64x64.png", optimize=True)
    large = Image.open(ICONS / "icon.png").convert("RGBA")
    frames = [drawn[s] for s in sorted(drawn)] + [large.resize((s, s), Image.LANCZOS) for s in (128, 256)]
    frames[-1].save(ICONS / "icon.ico", sizes=[f.size for f in frames], append_images=frames[:-1])


if __name__ == "__main__":
    main()
