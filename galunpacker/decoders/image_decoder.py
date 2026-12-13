"""Galgame image decoder (including native KiriKiri TLG5/TLG0) and PNG converter."""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass
from typing import Optional, Tuple

from PIL import Image


@dataclass(slots=True)
class ImageDecodeResult:
    data: bytes
    ext: str
    converted_from: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    has_alpha: Optional[bool] = None


def _tlg5_lzss_decompress(src: bytes, out_len: int) -> bytes:
    """Fast TLG5 LZSS decompression (4096-byte ring buffer)."""
    out = bytearray(out_len)
    ring = bytearray(4096)
    r = 0
    pos = 0
    out_pos = 0
    src_len = len(src)
    flags = 0

    while out_pos < out_len and pos < src_len:
        flags >>= 1
        if (flags & 0x100) == 0:
            flags = src[pos] | 0xFF00
            pos += 1
        if flags & 1:
            if pos + 2 > src_len:
                break
            b0 = src[pos]
            b1 = src[pos + 1]
            pos += 2
            offset = b0 | ((b1 & 0x0F) << 8)
            length = ((b1 & 0xF0) >> 4) + 3
            for _ in range(length):
                if out_pos >= out_len:
                    break
                c = ring[offset]
                out[out_pos] = c
                ring[r] = c
                out_pos += 1
                offset = (offset + 1) & 0xFFF
                r = (r + 1) & 0xFFF
        else:
            if pos >= src_len:
                break
            c = src[pos]
            pos += 1
            out[out_pos] = c
            ring[r] = c
            out_pos += 1
            r = (r + 1) & 0xFFF

    return bytes(out)


def decode_tlg5(data: bytes) -> Optional[Image.Image]:
    """Decode KiriKiri TLG5.0 raw image stream (also unwraps TLG0.0 SDS container)."""
    if data.startswith(b"TLG0.0\x00sds\x1a"):
        if len(data) < 15:
            return None
        raw_len = struct.unpack_from("<I", data, 11)[0]
        data = data[15 : 15 + raw_len]

    if not data.startswith(b"TLG5.0\x00raw\x1a"):
        return None
    if len(data) < 24:
        return None

    colors = data[11]
    if colors not in (3, 4):
        return None
    width, height, block_height = struct.unpack_from("<III", data, 12)
    if width == 0 or height == 0 or block_height == 0:
        return None

    block_count = (height - 1) // block_height + 1
    pos = 24 + block_count * 4  # skip block_sizes table
    if pos > len(data):
        return None

    rgba = bytearray(width * height * 4)
    prev_line = bytearray(width * colors)

    for y_blk in range(0, height, block_height):
        blk_h = min(block_height, height - y_blk)
        planes = []
        for _c in range(colors):
            if pos + 5 > len(data):
                return None
            mark = data[pos]
            plane_size = struct.unpack_from("<I", data, pos + 1)[0]
            pos += 5
            chunk = data[pos : pos + plane_size]
            pos += plane_size
            if mark == 0:
                plane = _tlg5_lzss_decompress(chunk, width * blk_h)
            else:
                plane = chunk
            planes.append(plane)

        for y in range(blk_h):
            row_off = y * width
            b_acc = g_acc = r_acc = a_acc = 0
            dst_base = (y_blk + y) * width * 4
            for x in range(width):
                idx = row_off + x
                b_val = planes[0][idx]
                g_val = planes[1][idx]
                r_val = planes[2][idx]
                a_val = planes[3][idx] if colors == 4 else 0

                b_val = (b_val + g_val) & 0xFF
                r_val = (r_val + g_val) & 0xFF

                b_acc = (b_acc + b_val) & 0xFF
                g_acc = (g_acc + g_val) & 0xFF
                r_acc = (r_acc + r_val) & 0xFF
                if colors == 4:
                    a_acc = (a_acc + a_val) & 0xFF

                p_idx = x * colors
                pb = (prev_line[p_idx] + b_acc) & 0xFF
                pg = (prev_line[p_idx + 1] + g_acc) & 0xFF
                pr = (prev_line[p_idx + 2] + r_acc) & 0xFF
                prev_line[p_idx] = pb
                prev_line[p_idx + 1] = pg
                prev_line[p_idx + 2] = pr
                if colors == 4:
                    pa = (prev_line[p_idx + 3] + a_acc) & 0xFF
                    prev_line[p_idx + 3] = pa
                else:
                    pa = 255

                d = dst_base + x * 4
                rgba[d] = pr
                rgba[d + 1] = pg
                rgba[d + 2] = pb
                rgba[d + 3] = pa

    mode = "RGBA" if colors == 4 else "RGB"
    img = Image.frombytes("RGBA", (width, height), bytes(rgba))
    return img if mode == "RGBA" else img.convert("RGB")


def _image_has_meaningful_alpha(img: Image.Image) -> bool:
    """Check if an image actually uses transparency (useful to detect character sprites/立绘)."""
    if img.mode not in ("RGBA", "LA", "PA"):
        if img.mode == "P" and "transparency" in img.info:
            return True
        return False
    alpha = img.getchannel("A")
    extrema = alpha.getextrema()
    return extrema[0] < 250


def inspect_image_bytes(data: bytes) -> Tuple[Optional[int], Optional[int], Optional[bool]]:
    """Return (width, height, has_alpha) for standard image bytes."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            return img.width, img.height, _image_has_meaningful_alpha(img)
    except Exception:
        return None, None, None


def decode_image_bytes(data: bytes, ext: str, convert_to_png: bool = True) -> ImageDecodeResult:
    """Decode special Galgame image formats (TLG5, BMP, TGA, DDS, WebP) and optionally convert to PNG."""
    ext_lower = ext.lower()

    # 1. Native KiriKiri TLG5 / TLG0
    if ext_lower == ".tlg" or data.startswith((b"TLG5.0\x00raw\x1a", b"TLG0.0\x00sds\x1a")):
        img = decode_tlg5(data)
        if img is not None:
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            return ImageDecodeResult(
                data=buf.getvalue(),
                ext=".png",
                converted_from=ext_lower or ".tlg",
                width=img.width,
                height=img.height,
                has_alpha=_image_has_meaningful_alpha(img),
            )

    # 2. Standard Pillow-supported formats
    try:
        with Image.open(io.BytesIO(data)) as img:
            w, h = img.width, img.height
            has_alpha = _image_has_meaningful_alpha(img)
            if convert_to_png and ext_lower in (".bmp", ".tga", ".dds", ".tif", ".tiff", ".webp", ".pcx"):
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                return ImageDecodeResult(
                    data=buf.getvalue(),
                    ext=".png",
                    converted_from=ext_lower,
                    width=w,
                    height=h,
                    has_alpha=has_alpha,
                )
            return ImageDecodeResult(
                data=data,
                ext=ext_lower,
                width=w,
                height=h,
                has_alpha=has_alpha,
            )
    except Exception:
        return ImageDecodeResult(data=data, ext=ext_lower)
