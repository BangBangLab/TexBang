#!/usr/bin/env python3
"""Redraw the TexBang 2.5D flat-facet brand mark everywhere it lives as a file.

Run when the mark changes; the output is committed, so an ordinary checkout
and an ordinary install never need this or Pillow.

    .venv/bin/python scripts/make-icons.py

It writes:

    frontend/public/icon.png    512 px, for desktop shortcuts
    frontend/public/favicon.ico 16 to 256, for Windows shortcuts
    docs/logo.svg               the mark the README shows

and prints the inline favicon SVG data URI for `frontend/index.html`.

Geometry matches `frontend/src/Logo.tsx` (48x48 viewBox): Layered Supernova
Facet in pure flat solid colour blocks (zero gradients, zero blurry shadows),
using the default Apricot Celadon non-blue 2.5D palette.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

try:
    from PIL import Image, ImageDraw
except ModuleNotFoundError:  # pragma: no cover - a developer-only script
    sys.exit("this needs Pillow: .venv/bin/python scripts/make-icons.py")

ROOT = Path(__file__).resolve().parent.parent

# Default Apricot Celadon 2.5D flat-facet palette (non-blue, zero gradient).
TILE_BG = "#FAECD2"       # warm cream tile for standalone OS desktop icons
TILE_EDGE = "#D4B684"     # crisp 2.5D bottom ledge on standalone tile
PEN_HI = "#D95D3A"        # lit terracotta facet
PEN_MID = "#AC3114"       # primary terracotta facet
PEN_LO = "#8A260E"        # shaded terracotta facet
PEN_LIP = "#5C1606"       # solid 2.5D extrusion thickness
HINT_HI = "#1FA28A"       # lit celadon-jade facet
HINT_LO = "#007161"       # shaded celadon-jade facet
HINT_LIP = "#00463C"      # solid 2.5D celadon extrusion
SPARK = "#F2B63D"         # golden burst shard
SPARK_LIP = "#9A6208"     # golden shard extrusion
SLASH_TOP = "#FFFFFF"     # lit TeX backslash top facet
SLASH_SIDE = "#F3D3C8"    # shaded TeX backslash lower facet

BOX = 48.0
SUPERSAMPLE = 8
ICO_SIZES = (16, 32, 48, 64, 128, 256)

# Polygon list in exact painter's order: (points, fill)
DIAG_STAR = [
    (9.5, 9.5), (24.0, 14.5), (38.5, 9.5), (33.5, 24.0),
    (38.5, 38.5), (24.0, 33.5), (9.5, 38.5), (14.5, 24.0),
]
CARD_STAR = [
    (24.0, 2.5), (30.2, 16.6), (44.5, 22.8), (30.2, 29.0),
    (24.0, 43.2), (17.8, 29.0), (3.5, 22.8), (17.8, 16.6),
]
SHARD_TR = [(41.5, 5.5), (45.0, 9.0), (41.5, 12.5), (38.0, 9.0)]
SHARD_BL = [(6.8, 34.0), (9.5, 36.8), (6.8, 39.6), (4.1, 36.8)]
SLASH_FULL = [(16.8, 13.2), (21.8, 11.8), (31.4, 32.2), (26.4, 33.6)]
SLASH_UPPER = [(16.8, 13.2), (21.8, 11.8), (26.8, 22.5), (21.8, 23.9)]


def shift(pts: list[tuple[float, float]], dx: float, dy: float) -> list[tuple[float, float]]:
    return [(x + dx, y + dy) for x, y in pts]


def rotated_square(cx: float, cy: float, half: float, deg: float) -> list[tuple[float, float]]:
    rad = math.radians(deg)
    c, s = math.cos(rad), math.sin(rad)
    corners = [(-half, -half), (half, -half), (half, half), (-half, half)]
    return [(cx + x * c - y * s, cy + x * s + y * c) for x, y in corners]


SHARD_TL = rotated_square(8.4, 9.2, 1.8, 45.0)

LAYERS: list[tuple[list[tuple[float, float]], str]] = [
    # Back diagonal burst
    (shift(DIAG_STAR, 1.2, 2.8), HINT_LIP),
    (DIAG_STAR, HINT_LO),
    ([(9.5, 9.5), (24.0, 14.5), (24.0, 24.0), (14.5, 24.0)], HINT_HI),
    ([(38.5, 9.5), (24.0, 14.5), (24.0, 24.0)], HINT_HI),
    # Front cardinal supernova star
    (shift(CARD_STAR, 1.2, 3.0), PEN_LIP),
    ([(24.0, 2.5), (24.0, 22.8), (17.8, 16.6)], PEN_HI),
    ([(3.5, 22.8), (24.0, 22.8), (17.8, 16.6)], PEN_HI),
    ([(24.0, 2.5), (30.2, 16.6), (24.0, 22.8)], PEN_MID),
    ([(30.2, 16.6), (44.5, 22.8), (24.0, 22.8)], PEN_MID),
    ([(3.5, 22.8), (24.0, 22.8), (17.8, 29.0)], PEN_MID),
    ([(17.8, 29.0), (24.0, 22.8), (24.0, 43.2)], PEN_MID),
    ([(44.5, 22.8), (30.2, 29.0), (24.0, 22.8)], PEN_LO),
    ([(30.2, 29.0), (24.0, 43.2), (24.0, 22.8)], PEN_LO),
    # Orbiting burst shards
    (shift(SHARD_TR, 0.7, 1.4), SPARK_LIP),
    (SHARD_TR, SPARK),
    (shift(SHARD_BL, 0.6, 1.2), SPARK_LIP),
    (SHARD_BL, SPARK),
    (SHARD_TL, SPARK),
    # Chiseled 2.5D TeX backslash core
    (shift(SLASH_FULL, 1.2, 2.2), PEN_LIP),
    (SLASH_FULL, SLASH_SIDE),
    (SLASH_UPPER, SLASH_TOP),
]


def draw(size: int) -> Image.Image:
    """Render the mark onto a warm 2.5D tile for desktop/OS icons."""
    px = size * SUPERSAMPLE
    scale = px / BOX
    image = Image.new("RGBA", (px, px), (0, 0, 0, 0))
    canvas = ImageDraw.Draw(image)

    def u(value: float) -> float:
        return value * scale

    # Warm cream rounded tile with crisp solid 2.5D bottom ledge
    canvas.rounded_rectangle(
        (u(1.0), u(3.2), u(47.0), u(47.0)),
        radius=u(10.5),
        fill=TILE_EDGE,
    )
    canvas.rounded_rectangle(
        (u(1.0), u(1.0), u(47.0), u(44.2)),
        radius=u(10.5),
        fill=TILE_BG,
    )

    # Place mark at 84% scale centred on the lit top tile
    pad = 0.84
    ox = (BOX * (1 - pad)) / 2
    oy = (44.2 - BOX * pad) / 2 + 0.6
    for pts, fill in LAYERS:
        mapped = [(u(ox + x * pad), u(oy + y * pad)) for x, y in pts]
        canvas.polygon(mapped, fill=fill)

    return image.resize((size, size), Image.LANCZOS)


def fmt_pts(pts: list[tuple[float, float]]) -> str:
    return " ".join(f"{x:g},{y:g}" for x, y in pts)


def svg(standalone: bool = True) -> str:
    """Flat-facet vector SVG for docs/logo.svg and inline favicon."""
    body = "".join(
        f'<polygon points="{fmt_pts(pts)}" fill="{fill}"/>'
        for pts, fill in LAYERS
    )
    if standalone:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" width="96" height="96" '
            'viewBox="0 0 48 48" role="img" aria-label="TexBang">'
            "<title>TexBang</title>"
            f"{body}</svg>"
        )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" '
        'viewBox="0 0 48 48" role="img" aria-label="TexBang">'
        f"{body}</svg>"
    )


def data_uri() -> str:
    return svg(standalone=False).replace("%", "%25").replace("#", "%23")


def main() -> None:
    public = ROOT / "frontend" / "public"
    public.mkdir(parents=True, exist_ok=True)

    png = public / "icon.png"
    draw(512).save(png)

    ico = public / "favicon.ico"
    largest = draw(max(ICO_SIZES))
    largest.save(ico, sizes=[(n, n) for n in ICO_SIZES])

    logo = ROOT / "docs" / "logo.svg"
    logo.write_text(svg(standalone=True) + "\n", encoding="utf-8")

    for path in (png, ico, logo):
        print(f"  wrote {path.relative_to(ROOT)}")
    print()
    print("  frontend/index.html favicon:")
    print(f"    <link rel=\"icon\" href='data:image/svg+xml,{data_uri()}' />")


if __name__ == "__main__":
    main()
