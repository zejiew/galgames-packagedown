"""Galgame image decoder (native KiriKiri TLG5/TLG6/TLG0, fast header inspect) and PNG converter."""

from __future__ import annotations

import io
import struct
from dataclasses import dataclass
from typing import Optional, Tuple

from PIL import Image

TLG0_MAGIC = b"TLG0.0\x00sds\x1a"
TLG5_MAGIC = b"TLG5.0\x00raw\x1a"
TLG6_MAGIC = b"TLG6.0\x00raw\x1a"
TLG_MAGICS = (TLG0_MAGIC, TLG5_MAGIC, TLG6_MAGIC)


@dataclass(slots=True)
class ImageDecodeResult:
    data: bytes
    ext: str
    converted_from: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    has_alpha: Optional[bool] = None


def _tlg_lzss_decompress(src: bytes, out_len: int, ring: bytearray, r: int = 0) -> Tuple[bytes, int]:
    """KiriKiri TLG5/TLG6 LZSS decompression with shared 4096-byte ring buffer and extended length."""
    out = bytearray(out_len)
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
            if length == 18:
                if pos >= src_len:
                    break
                length += src[pos]
                pos += 1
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

    return bytes(out), r


def _unwrap_tlg0(data: bytes) -> bytes:
    """Unwrap TLG0.0 SDS container to underlying TLG5.0 or TLG6.0 raw stream."""
    if data.startswith(TLG0_MAGIC):
        if len(data) < 15:
            return b""
        raw_len = struct.unpack_from("<I", data, 11)[0]
        return data[15 : 15 + raw_len]
    return data


def decode_tlg5(data: bytes) -> Optional[Image.Image]:
    """Decode KiriKiri TLG5.0 raw image stream (also unwraps TLG0.0 SDS container)."""
    data = _unwrap_tlg0(data)
    if not data.startswith(TLG5_MAGIC):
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
    ring = bytearray(4096)
    ring_pos = 0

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
                plane, ring_pos = _tlg_lzss_decompress(chunk, width * blk_h, ring, ring_pos)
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

    img = Image.frombytes("RGBA", (width, height), bytes(rgba))
    return img if colors == 4 else img.convert("RGB")


# ---------------------------------------------------------------------------
# Native KiriKiri TLG6.0 decoder (W.Dee Golomb-Rice + MED/AVG + 16 chroma filters)
# ---------------------------------------------------------------------------

_TLG6_W_BLOCK_SIZE = 8
_TLG6_H_BLOCK_SIZE = 8
_TLG6_GOLOMB_N_COUNT = 4
_TLG6_LZ_BITS = 12
_TLG6_LZ_SIZE = 1 << _TLG6_LZ_BITS
_TLG6_LZ_MASK = _TLG6_LZ_SIZE - 1

_TLG6_GOLOMB_COMPRESSED = (
    (3, 7, 15, 27, 63, 108, 223, 448, 130),
    (3, 5, 13, 24, 51, 95, 192, 384, 257),
    (2, 5, 12, 21, 39, 86, 155, 320, 384),
    (2, 3, 9, 18, 33, 61, 129, 258, 511),
)


def _build_tlg6_tables() -> Tuple[bytes, list[list[int]]]:
    lz_table = bytearray(_TLG6_LZ_SIZE)
    for i in range(_TLG6_LZ_SIZE):
        cnt = 0
        j = 1
        while j != _TLG6_LZ_SIZE and (i & j) == 0:
            j <<= 1
            cnt += 1
        cnt += 1
        if j == _TLG6_LZ_SIZE:
            cnt = 0
        lz_table[i] = cnt

    rows = _TLG6_GOLOMB_N_COUNT * 2 * 128
    golomb_table = [[0] * _TLG6_GOLOMB_N_COUNT for _ in range(rows)]
    for n in range(_TLG6_GOLOMB_N_COUNT):
        a = 0
        for i in range(9):
            for _ in range(_TLG6_GOLOMB_COMPRESSED[n][i]):
                golomb_table[a][n] = i
                a += 1
    return bytes(lz_table), golomb_table


_TLG6_LEADING_ZERO_TABLE, _TLG6_GOLOMB_BIT_LENGTH_TABLE = _build_tlg6_tables()


def _tlg6_decode_golomb(pixelbuf: list[int], offset: int, pixel_count: int, bit_pool: bytes, is_first: bool) -> None:
    """Decode Golomb-Rice entropy coded channel residuals into packed uint32 `pixelbuf`."""
    # Pad bit_pool so 32-bit little-endian peeks near the end never go out of bounds
    buf = bit_pool + b"\x00" * 16
    lz_table = _TLG6_LEADING_ZERO_TABLE
    gb_table = _TLG6_GOLOMB_BIT_LENGTH_TABLE
    unpack_u32 = struct.unpack_from

    bit_pool_index = 0
    bit_pos = 1
    zero = (buf[0] & 1) == 0
    n = _TLG6_GOLOMB_N_COUNT - 1
    a = 0
    mask = (~(0xFF << offset)) & 0xFFFFFFFF

    pixel = 0
    while pixel < pixel_count:
        t = unpack_u32("<I", buf, bit_pool_index)[0] >> bit_pos
        b = lz_table[t & _TLG6_LZ_MASK]
        bit_count = b
        while b == 0:
            bit_count += _TLG6_LZ_BITS
            bit_pos += _TLG6_LZ_BITS
            bit_pool_index += bit_pos >> 3
            bit_pos &= 7
            t = unpack_u32("<I", buf, bit_pool_index)[0] >> bit_pos
            b = lz_table[t & _TLG6_LZ_MASK]
            bit_count += b
        bit_pos += b
        bit_pool_index += bit_pos >> 3
        bit_pos &= 7

        bit_count -= 1
        count = 1 << bit_count
        count += (unpack_u32("<I", buf, bit_pool_index)[0] >> bit_pos) & (count - 1)

        bit_pos += bit_count
        bit_pool_index += bit_pos >> 3
        bit_pos &= 7

        if zero:
            end_px = min(pixel + count, pixel_count)
            if is_first:
                for p_i in range(pixel, end_px):
                    pixelbuf[p_i] = 0
            else:
                for p_i in range(pixel, end_px):
                    pixelbuf[p_i] &= mask
            pixel = end_px
            zero = False
        else:
            for _ in range(count):
                if pixel >= pixel_count:
                    break
                k = gb_table[a][n]
                t = unpack_u32("<I", buf, bit_pool_index)[0] >> bit_pos
                if t != 0:
                    b = lz_table[t & _TLG6_LZ_MASK]
                    bit_count = b
                    while b == 0:
                        bit_count += _TLG6_LZ_BITS
                        bit_pos += _TLG6_LZ_BITS
                        bit_pool_index += bit_pos >> 3
                        bit_pos &= 7
                        t = unpack_u32("<I", buf, bit_pool_index)[0] >> bit_pos
                        b = lz_table[t & _TLG6_LZ_MASK]
                        bit_count += b
                    bit_count -= 1
                else:
                    bit_pool_index += 5
                    bit_count = buf[bit_pool_index - 1]
                    bit_pos = 0
                    t = unpack_u32("<I", buf, bit_pool_index)[0]
                    b = 0

                v = (bit_count << k) + ((t >> b) & ((1 << k) - 1))
                sign = (v & 1) - 1
                v >>= 1
                a += v
                val_byte = ((v ^ sign) + sign + 1) & 0xFF
                if is_first:
                    pixelbuf[pixel] = val_byte
                else:
                    pixelbuf[pixel] = (pixelbuf[pixel] & mask) | (val_byte << offset)
                pixel += 1

                bit_pos += b + k
                bit_pool_index += bit_pos >> 3
                bit_pos &= 7

                n -= 1
                if n < 0:
                    a >>= 1
                    n = _TLG6_GOLOMB_N_COUNT - 1
            zero = True


def _tvp_packed_bytes_add(a: int, b: int) -> int:
    tmp = ((((a & b) << 1) + ((a ^ b) & 0xFEFEFEFE)) & 0x01010100)
    return (a + b - tmp) & 0xFFFFFFFF


def _tvp_make_gt_mask(a: int, b: int) -> int:
    tmp2 = (~b) & 0xFFFFFFFF
    tmp = (((a & tmp2) + (((a ^ tmp2) >> 1) & 0x7F7F7F7F)) & 0x80808080)
    return (((tmp >> 7) + 0x7F7F7F7F) ^ 0x7F7F7F7F) & 0xFFFFFFFF


def _tvp_med(a: int, b: int, c: int, v: int) -> int:
    aa_gt_bb = _tvp_make_gt_mask(a, b)
    a_xor_b = (a ^ b) & aa_gt_bb
    aa = a_xor_b ^ a
    bb = a_xor_b ^ b
    n = _tvp_make_gt_mask(c, bb)
    nn = _tvp_make_gt_mask(aa, c)
    m = (~(n | nn)) & 0xFFFFFFFF
    pred = ((n & aa) | (nn & bb) | (((bb & m) - (c & m) + (aa & m)) & 0xFFFFFFFF)) & 0xFFFFFFFF
    return _tvp_packed_bytes_add(pred, v)


def _tvp_avg(a: int, b: int, _c: int, v: int) -> int:
    pred = (((a & b) + (((a ^ b) & 0xFEFEFEFE) >> 1)) + ((a ^ b) & 0x01010101)) & 0xFFFFFFFF
    return _tvp_packed_bytes_add(pred, v)


def _tlg6_apply_chroma(chroma_id: int, v: int) -> int:
    """Apply inverse TLG6 color correlation filter (0..15) to packed 0xAARRGGBB value."""
    if chroma_id == 0:
        return v
    b = v & 0xFF
    g = (v >> 8) & 0xFF
    r = (v >> 16) & 0xFF
    a = v & 0xFF000000

    if chroma_id == 1:
        r = (r + g) & 0xFF
        b = (b + g) & 0xFF
    elif chroma_id == 2:
        g = (g + b) & 0xFF
        r = (r + g) & 0xFF
    elif chroma_id == 3:
        g = (g + r) & 0xFF
        b = (b + g) & 0xFF
    elif chroma_id == 4:
        b = (b + r) & 0xFF
        g = (g + b) & 0xFF
        r = (r + g) & 0xFF
    elif chroma_id == 5:
        b = (b + r) & 0xFF
        g = (g + b) & 0xFF
    elif chroma_id == 6:
        b = (b + g) & 0xFF
    elif chroma_id == 7:
        g = (g + b) & 0xFF
    elif chroma_id == 8:
        r = (r + g) & 0xFF
    elif chroma_id == 9:
        r = (r + b) & 0xFF
        g = (g + r) & 0xFF
        b = (b + g) & 0xFF
    elif chroma_id == 10:
        g = (g + r) & 0xFF
        b = (b + r) & 0xFF
    elif chroma_id == 11:
        r = (r + b) & 0xFF
        g = (g + b) & 0xFF
    elif chroma_id == 12:
        r = (r + b) & 0xFF
        g = (g + r) & 0xFF
    elif chroma_id == 13:
        b = (b + g) & 0xFF
        r = (r + b) & 0xFF
        g = (g + r) & 0xFF
    elif chroma_id == 14:
        g = (g + r) & 0xFF
        b = (b + g) & 0xFF
        r = (r + b) & 0xFF
    elif chroma_id == 15:
        b2 = (b << 1) & 0xFF
        r = (r + b2) & 0xFF
        g = (g + b2) & 0xFF
    return a | (r << 16) | (g << 8) | b


def _tlg6_decode_line(
    prevline: list[int],
    prevline_idx: int,
    curline: list[int],
    curline_idx: int,
    width: int,
    start_block: int,
    block_limit: int,
    filter_types: bytes,
    ft_idx: int,
    skip_block_bytes: int,
    inbuf: list[int],
    inbuf_idx: int,
    initial_p: int,
    oddskip: int,
    direction: int,
) -> None:
    if start_block != 0:
        prevline_idx += start_block * _TLG6_W_BLOCK_SIZE
        curline_idx += start_block * _TLG6_W_BLOCK_SIZE
        p = curline[curline_idx - 1]
        up = prevline[prevline_idx - 1]
    else:
        p = up = initial_p

    inbuf_idx += skip_block_bytes * start_block
    step = 1 if (direction & 1) else -1

    for i in range(start_block, block_limit):
        w = width - i * _TLG6_W_BLOCK_SIZE
        if w > _TLG6_W_BLOCK_SIZE:
            w = _TLG6_W_BLOCK_SIZE
        ww = w
        if step == -1:
            inbuf_idx += ww - 1
        if i & 1:
            inbuf_idx += oddskip * ww

        ft = filter_types[ft_idx + i]
        if ft > 31:
            return
        use_avg = (ft & 1) != 0
        chroma_id = ft >> 1

        for _ in range(w):
            u = prevline[prevline_idx]
            val = _tlg6_apply_chroma(chroma_id, inbuf[inbuf_idx])
            if use_avg:
                p = _tvp_avg(p, u, up, val)
            else:
                p = _tvp_med(p, u, up, val)
            up = u
            curline[curline_idx] = p
            curline_idx += 1
            prevline_idx += 1
            inbuf_idx += step

        if step == 1:
            inbuf_idx += skip_block_bytes - ww
        else:
            inbuf_idx += skip_block_bytes + 1
        if i & 1:
            inbuf_idx -= oddskip * ww


def decode_tlg6(data: bytes) -> Optional[Image.Image]:
    """Decode KiriKiri TLG6.0 raw image stream (also unwraps TLG0.0 SDS container)."""
    data = _unwrap_tlg0(data)
    if not data.startswith(TLG6_MAGIC) or len(data) < 31:
        return None

    colors = data[11]
    if colors not in (1, 3, 4):
        return None
    width, height, _max_bit_length = struct.unpack_from("<III", data, 15)
    if width == 0 or height == 0:
        return None

    x_block_count = (width - 1) // _TLG6_W_BLOCK_SIZE + 1
    y_block_count = (height - 1) // _TLG6_H_BLOCK_SIZE + 1
    main_count = width // _TLG6_W_BLOCK_SIZE
    fraction = width - main_count * _TLG6_W_BLOCK_SIZE

    pos = 27
    ft_comp_size = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    if pos + ft_comp_size > len(data):
        return None

    # Initialize TLG6 LZSS dictionary for filter_types
    lzss_text = bytearray(4096)
    p = 0
    for i in range(32):
        for j in range(16):
            lzss_text[p : p + 4] = bytes((i, i, i, i))
            lzss_text[p + 4 : p + 8] = bytes((j, j, j, j))
            p += 8

    filter_types, _ = _tlg_lzss_decompress(
        data[pos : pos + ft_comp_size],
        x_block_count * y_block_count,
        lzss_text,
        0,
    )
    pos += ft_comp_size

    image_bits = [0] * (width * height)
    pixelbuf = [0] * (width * _TLG6_H_BLOCK_SIZE + 1)
    zerocolor = 0xFF000000 if colors in (1, 3) else 0x00000000
    prevline = [zerocolor] * width
    prevline_idx = 0

    for y in range(0, height, _TLG6_H_BLOCK_SIZE):
        ylim = min(y + _TLG6_H_BLOCK_SIZE, height)
        pixel_count = (ylim - y) * width

        for c in range(colors):
            if pos + 4 > len(data):
                return None
            bit_length = struct.unpack_from("<I", data, pos)[0]
            pos += 4
            method = (bit_length >> 30) & 3
            bit_length &= 0x3FFFFFFF
            byte_length = (bit_length + 7) // 8
            if pos + byte_length > len(data):
                return None
            bit_pool = data[pos : pos + byte_length]
            pos += byte_length

            if method != 0:
                return None  # Only Golomb method (0) is defined in TLG6.0 spec
            if c == 0 and colors != 1:
                _tlg6_decode_golomb(pixelbuf, 0, pixel_count, bit_pool, is_first=True)
            else:
                _tlg6_decode_golomb(pixelbuf, c * 8, pixel_count, bit_pool, is_first=False)

        ft_idx = (y // _TLG6_H_BLOCK_SIZE) * x_block_count
        skip_bytes = (ylim - y) * _TLG6_W_BLOCK_SIZE

        for yy in range(y, ylim):
            curline_idx = yy * width
            direction = (yy & 1) ^ 1
            oddskip = (ylim - yy - 1) - (yy - y)
            if main_count != 0:
                start = min(width, _TLG6_W_BLOCK_SIZE) * (yy - y)
                _tlg6_decode_line(
                    prevline, prevline_idx,
                    image_bits, curline_idx,
                    width, 0, main_count,
                    filter_types, ft_idx,
                    skip_bytes,
                    pixelbuf, start,
                    zerocolor, oddskip, direction,
                )
            if main_count != x_block_count:
                ww = min(fraction, _TLG6_W_BLOCK_SIZE)
                start = ww * (yy - y)
                _tlg6_decode_line(
                    prevline, prevline_idx,
                    image_bits, curline_idx,
                    width, main_count, x_block_count,
                    filter_types, ft_idx,
                    skip_bytes,
                    pixelbuf, start,
                    zerocolor, oddskip, direction,
                )
            prevline = image_bits
            prevline_idx = curline_idx

    if colors == 1:
        gray = bytes(px & 0xFF for px in image_bits)
        return Image.frombytes("L", (width, height), gray).convert("RGB")

    raw_bgra = struct.pack(f"<{width * height}I", *image_bits)
    img = Image.frombytes("RGBA", (width, height), raw_bgra, "raw", "BGRA")
    return img if colors == 4 else img.convert("RGB")


def decode_tlg(data: bytes) -> Optional[Image.Image]:
    """Decode KiriKiri TLG5.0, TLG6.0, or TLG0.0 SDS wrapped image."""
    inner = _unwrap_tlg0(data)
    if inner.startswith(TLG5_MAGIC):
        return decode_tlg5(inner)
    if inner.startswith(TLG6_MAGIC):
        return decode_tlg6(inner)
    return None


def _image_has_meaningful_alpha(img: Image.Image) -> bool:
    """Check if an image actually uses transparency (useful to detect character sprites/立绘)."""
    if img.mode not in ("RGBA", "LA", "PA"):
        if img.mode == "P" and "transparency" in img.info:
            return True
        return False
    alpha = img.getchannel("A")
    extrema = alpha.getextrema()
    return extrema[0] < 250


def _fast_png_header(data: bytes) -> Optional[Tuple[int, int, Optional[bool]]]:
    """Read PNG IHDR dimensions and alpha presence without decoding pixels when opaque."""
    if len(data) < 26 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    width, height = struct.unpack_from(">II", data, 16)
    color_type = data[25]
    # 0 = Grayscale, 2 = RGB -> guaranteed opaque unless tRNS chunk exists
    if color_type in (0, 2):
        if b"tRNS" not in data[:4096]:
            return width, height, False
    return width, height, None


def _fast_jpeg_header(data: bytes) -> Optional[Tuple[int, int, bool]]:
    """Read JPEG SOF dimensions without full pixel decode (JPEG never has alpha)."""
    if len(data) < 12 or not data.startswith(b"\xff\xd8"):
        return None
    pos = 2
    n = len(data)
    while pos + 4 <= n:
        if data[pos] != 0xFF:
            break
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = data[pos]
        pos += 1
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > n:
            break
        seg_len = (data[pos] << 8) | data[pos + 1]
        if seg_len < 2 or pos + seg_len > n:
            break
        if marker in (0xC0, 0xC1, 0xC2, 0xC3) and seg_len >= 7:
            height, width = struct.unpack_from(">HH", data, pos + 3)
            return width, height, False
        if marker == 0xDA:
            break
        pos += seg_len
    return None


def inspect_image_bytes(data: bytes) -> Tuple[Optional[int], Optional[int], Optional[bool]]:
    """Return (width, height, has_alpha) using fast header paths before Pillow decode."""
    fast_png = _fast_png_header(data)
    if fast_png is not None and fast_png[2] is not None:
        return fast_png

    fast_jpg = _fast_jpeg_header(data)
    if fast_jpg is not None:
        return fast_jpg

    try:
        with Image.open(io.BytesIO(data)) as img:
            return img.width, img.height, _image_has_meaningful_alpha(img)
    except Exception:
        return None, None, None


def decode_image_bytes(data: bytes, ext: str, convert_to_png: bool = True) -> ImageDecodeResult:
    """Decode special Galgame image formats (TLG5/TLG6/TLG0, BMP, TGA, DDS, WebP) and convert to PNG."""
    ext_lower = ext.lower()

    # 1. Native KiriKiri TLG5 / TLG6 / TLG0
    if ext_lower == ".tlg" or data.startswith(TLG_MAGICS):
        img = decode_tlg(data)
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

    # 2. Fast header-only inspection when no conversion is needed (PNG/JPG)
    if not convert_to_png or ext_lower not in (".bmp", ".tga", ".dds", ".tif", ".tiff", ".webp", ".pcx"):
        w, h, has_alpha = inspect_image_bytes(data)
        return ImageDecodeResult(data=data, ext=ext_lower, width=w, height=h, has_alpha=has_alpha)

    # 3. Standard Pillow-supported formats converted to PNG
    try:
        with Image.open(io.BytesIO(data)) as img:
            w, h = img.width, img.height
            has_alpha = _image_has_meaningful_alpha(img)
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
    except Exception:
        return ImageDecodeResult(data=data, ext=ext_lower)
