"""Draw the app icons (PNG) with plain Python — no image library needed.

    .venv/bin/python scripts/make_icons.py

The icon: a dark rounded square with a calendar page and a check mark.
Each pixel is sampled 4×4 times (supersampling) so the edges are smooth.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "planner" / "web" / "static" / "icons"
BG = (15, 17, 23)
PAGE = (230, 232, 239)
ACCENT = (139, 157, 255)
CHECK = (52, 211, 153)


def _rounded(x: float, y: float, x0: float, y0: float, x1: float, y1: float, r: float) -> bool:
    if not (x0 <= x <= x1 and y0 <= y <= y1):
        return False
    cx = min(max(x, x0 + r), x1 - r)
    cy = min(max(y, y0 + r), y1 - r)
    return (x - cx) ** 2 + (y - cy) ** 2 <= r * r


def _near_segment(x, y, ax, ay, bx, by, w) -> bool:
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
    px, py = ax + t * dx, ay + t * dy
    return (x - px) ** 2 + (y - py) ** 2 <= w * w


def color_at(u: float, v: float, full_bleed: bool) -> tuple[int, int, int, int]:
    """u, v in 0..1. Returns RGBA."""
    if not full_bleed and not _rounded(u, v, 0, 0, 1, 1, 0.22):
        return (0, 0, 0, 0)
    if _rounded(u, v, 0.2, 0.22, 0.8, 0.8, 0.07):  # calendar page
        if v < 0.36:
            return (*ACCENT, 255)  # header band
        if _near_segment(u, v, 0.35, 0.57, 0.46, 0.68, 0.035) or _near_segment(u, v, 0.46, 0.68, 0.66, 0.46, 0.035):
            return (*CHECK, 255)
        return (*PAGE, 255)
    for rx in (0.34, 0.66):  # rings
        if _rounded(u, v, rx - 0.03, 0.16, rx + 0.03, 0.28, 0.03):
            return (*PAGE, 255)
    return (*BG, 255)


def png(size: int, full_bleed: bool = False, ss: int = 4) -> bytes:
    rows = []
    for py in range(size):
        row = bytearray([0])  # filter type 0
        for px in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(ss):
                for sx in range(ss):
                    c = color_at((px + (sx + 0.5) / ss) / size, (py + (sy + 0.5) / ss) / size, full_bleed)
                    for i in range(4):
                        acc[i] += c[i]
            row += bytes(a // (ss * ss) for a in acc)
        rows.append(bytes(row))
    raw = zlib.compress(b"".join(rows), 9)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", raw) + chunk(b"IEND", b"")


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "icon-192.png").write_bytes(png(192))
    (OUT / "icon-512.png").write_bytes(png(512, ss=2))
    (OUT / "maskable-512.png").write_bytes(png(512, full_bleed=True, ss=2))  # Android crops it to a circle/squircle
    (OUT / "apple-touch-icon.png").write_bytes(png(180, full_bleed=True))  # iOS rounds the corners itself
    print("icons written to", OUT)
