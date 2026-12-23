"""Render dashboard PNG/ICO favicons from the AAO mark geometry (stdlib + Pillow)."""

import math
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dashboard"

BLUE = "#2a78d6"
ORANGE = "#eb6834"
BG = "#fcfcfb"


def _hex_rgb(color):
    color = color.lstrip("#")
    return tuple(int(color[i : i + 2], 16) for i in (0, 2, 4))


def draw_mark(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = max(1, size // 16)
    d.rounded_rectangle(
        [pad, pad, size - pad - 1, size - pad - 1],
        radius=max(4, size // 5),
        fill=_hex_rgb(BG),
    )
    cx = cy = size / 2
    hub_r = size * 0.145
    node_r = size * 0.085
    orbit = size * 0.28
    blue = _hex_rgb(BLUE)
    orange = _hex_rgb(ORANGE)
    angles = (-90, 30, 150)
    nodes = []
    for i, deg in enumerate(angles):
        rad = math.radians(deg)
        nx = cx + orbit * math.cos(rad)
        ny = cy + orbit * math.sin(rad)
        nodes.append((nx, ny))
        d.line([cx, cy, nx, ny], fill=blue, width=max(1, size // 18))
    lw = max(2, size // 14)
    d.ellipse([cx - hub_r, cy - hub_r, cx + hub_r, cy + hub_r], outline=blue, width=lw)
    for i, (nx, ny) in enumerate(nodes):
        fill = orange if i == 0 else blue
        d.ellipse([nx - node_r, ny - node_r, nx + node_r, ny + node_r], fill=fill)
    return img


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    draw_mark(32).save(OUT / "favicon-32.png")
    draw_mark(180).save(OUT / "apple-touch-icon.png")
    draw_mark(48).save(
        OUT / "favicon.ico",
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48)],
    )
    print("wrote", OUT / "favicon.ico", OUT / "favicon-32.png", OUT / "apple-touch-icon.png")


if __name__ == "__main__":
    main()