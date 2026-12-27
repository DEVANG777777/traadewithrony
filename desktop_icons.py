"""Generate crisp 256x256 PNG-in-ICO desktop icons using only Python stdlib."""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def _encode_png(width: int, height: int, rgba: bytearray) -> bytes:
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)
        raw.extend(rgba[y * stride : (y + 1) * stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=9)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", idat)
        + _png_chunk(b"IEND", b"")
    )


def _write_ico(path: Path, png_bytes: bytes, size: int = 256) -> None:
    # Single PNG-compressed image inside ICO container (supported since Windows Vista)
    dim_byte = 0 if size >= 256 else size
    ico_hdr = struct.pack("<HHH", 0, 1, 1)
    ico_dir = struct.pack("<BBBBHHII", dim_byte, dim_byte, 0, 0, 1, 32, len(png_bytes), 22)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ico_hdr + ico_dir + png_bytes)


def _blend_px(buf: bytearray, w: int, h: int, x: int, y: int, r: int, g: int, b: int, a: float) -> None:
    if not (0 <= x < w and 0 <= y < h) or a <= 0:
        return
    idx = (y * w + x) * 4
    da = buf[idx + 3] / 255.0
    out_a = a + da * (1.0 - a)
    if out_a <= 0:
        return
    buf[idx] = int(min(255, max(0, (r * a + buf[idx] * da * (1.0 - a)) / out_a)))
    buf[idx + 1] = int(min(255, max(0, (g * a + buf[idx + 1] * da * (1.0 - a)) / out_a)))
    buf[idx + 2] = int(min(255, max(0, (b * a + buf[idx + 2] * da * (1.0 - a)) / out_a)))
    buf[idx + 3] = int(min(255, max(0, out_a * 255.0)))


def _in_rounded_rect(x: float, y: float, size: int, pad: float, radius: float) -> bool:
    cx = min(max(x, pad + radius), size - pad - radius)
    cy = min(max(y, pad + radius), size - pad - radius)
    return (x - cx) ** 2 + (y - cy) ** 2 <= radius ** 2


def _draw_rect(buf: bytearray, size: int, x0: int, y0: int, x1: int, y1: int, rgb: tuple[int, int, int], alpha: float = 1.0) -> None:
    for y in range(max(0, y0), min(size, y1)):
        for x in range(max(0, x0), min(size, x1)):
            _blend_px(buf, size, size, x, y, rgb[0], rgb[1], rgb[2], alpha)


def _draw_line(buf: bytearray, size: int, x0: float, y0: float, x1: float, y1: float, thickness: float, rgb: tuple[int, int, int]) -> None:
    dx, dy = x1 - x0, y1 - y0
    length_sq = dx * dx + dy * dy
    if length_sq == 0:
        return
    pad = int(thickness + 2)
    for y in range(max(0, int(min(y0, y1)) - pad), min(size, int(max(y0, y1)) + pad + 1)):
        for x in range(max(0, int(min(x0, x1)) - pad), min(size, int(max(x0, x1)) + pad + 1)):
            t = max(0.0, min(1.0, ((x - x0) * dx + (y - y0) * dy) / length_sq))
            px, py = x0 + t * dx, y0 + t * dy
            dist = math.hypot(x - px, y - py)
            if dist <= thickness:
                a = 1.0 if dist <= thickness - 1.0 else max(0.0, thickness - dist)
                _blend_px(buf, size, size, x, y, rgb[0], rgb[1], rgb[2], a)


def make_app_icon(out_path: Path) -> None:
    s = 256
    buf = bytearray(s * s * 4)
    for y in range(s):
        t = y / (s - 1)
        for x in range(s):
            tx = x / (s - 1)
            if _in_rounded_rect(x, y, s, 10, 54):
                g_mix = 0.55 * t + 0.45 * tx
                r = int(12 + (29 - 12) * g_mix)
                g = int(28 + (78 - 28) * g_mix)
                b = int(68 + (216 - 68) * g_mix)
                _blend_px(buf, s, s, x, y, r, g, b, 1.0)
            # Subtle inner highlight border
            if _in_rounded_rect(x, y, s, 10, 54) and not _in_rounded_rect(x, y, s, 16, 48):
                _blend_px(buf, s, s, x, y, 147, 197, 253, 0.35)

    # Crisp candlesticks (bullish green & bearish red)
    candles = [
        # (cx, body_top, body_bot, wick_top, wick_bot, color)
        (64, 138, 178, 118, 196, (16, 185, 129)),
        (106, 112, 154, 96, 172, (244, 63, 94)),
        (148, 92, 142, 76, 164, (16, 185, 129)),
        (190, 66, 118, 50, 138, (52, 211, 153)),
    ]
    for cx, bt, bb, wt, wb, rgb in candles:
        _draw_rect(buf, s, cx - 3, wt, cx + 3, wb, rgb, 1.0)
        _draw_rect(buf, s, cx - 13, bt, cx + 13, bb, rgb, 1.0)

    # Bright gold/white upward momentum line
    pts = [(48, 188), (104, 148), (146, 124), (206, 60)]
    for p0, p1 in zip(pts, pts[1:]):
        _draw_line(buf, s, p0[0], p0[1], p1[0], p1[1], 5.5, (254, 240, 138))
    # Arrowhead at (206, 60)
    _draw_line(buf, s, 206, 60, 179, 64, 5.5, (254, 240, 138))
    _draw_line(buf, s, 206, 60, 202, 87, 5.5, (254, 240, 138))

    # Subtle bottom bar accent
    _draw_rect(buf, s, 44, 212, 212, 219, (191, 219, 254), 0.75)

    _write_ico(out_path, _encode_png(s, s, buf), s)


def make_stop_icon(out_path: Path) -> None:
    s = 256
    buf = bytearray(s * s * 4)
    for y in range(s):
        t = y / (s - 1)
        for x in range(s):
            if _in_rounded_rect(x, y, s, 10, 54):
                r = int(153 + (220 - 153) * (1.0 - t * 0.6))
                g = int(27 + (38 - 27) * (1.0 - t * 0.6))
                b = int(27 + (38 - 27) * (1.0 - t * 0.6))
                _blend_px(buf, s, s, x, y, r, g, b, 1.0)
            if _in_rounded_rect(x, y, s, 10, 54) and not _in_rounded_rect(x, y, s, 16, 48):
                _blend_px(buf, s, s, x, y, 254, 202, 202, 0.4)

    # White rounded stop square
    for y in range(84, 172):
        for x in range(84, 172):
            if _in_rounded_rect(x - 84, y - 84, 88, 0, 16):
                _blend_px(buf, s, s, x, y, 255, 255, 255, 0.96)

    _write_ico(out_path, _encode_png(s, s, buf), s)


if __name__ == "__main__":
    make_app_icon(STATIC_DIR / "app_icon.ico")
    make_stop_icon(STATIC_DIR / "stop_icon.ico")
    print("ICONS_GENERATED_OK")
