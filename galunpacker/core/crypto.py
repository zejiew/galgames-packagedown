"""Fast pure-Python XOR and stream crypto utilities for Galgame archive engines."""

from __future__ import annotations

from functools import lru_cache


@lru_cache(maxsize=256)
def _single_byte_xor_table(key: int) -> bytes:
    k = key & 0xFF
    return bytes(i ^ k for i in range(256))


def xor_single_byte(data: bytes, key: int) -> bytes:
    """C-speed single-byte XOR using bytes.translate."""
    k = key & 0xFF
    if k == 0 or not data:
        return data
    return data.translate(_single_byte_xor_table(k))


def xor_repeating_key(data: bytes, key: bytes, chunk_blocks: int = 2048) -> bytes:
    """High-speed repeating-key XOR using chunked big-integer arithmetic.

    Processes `chunk_blocks * len(key)` bytes per iteration in C-level int XOR,
    typically 20-50x faster than a Python per-byte loop with zero extra deps.
    """
    if not data or not key:
        return data
    key_len = len(key)
    if key_len == 1:
        return xor_single_byte(data, key[0])

    data_len = len(data)
    if data_len <= key_len:
        k_int = int.from_bytes(key[:data_len], "big")
        d_int = int.from_bytes(data, "big")
        return (d_int ^ k_int).to_bytes(data_len, "big")

    out = bytearray(data_len)
    block_size = key_len * max(1, chunk_blocks)
    # Build repeating key integer once for full chunks
    if data_len >= block_size:
        full_key_bytes = key * chunk_blocks
        full_key_int = int.from_bytes(full_key_bytes, "big")
    else:
        full_key_int = 0

    mv = memoryview(data)
    pos = 0
    while pos + block_size <= data_len:
        d_int = int.from_bytes(mv[pos : pos + block_size], "big")
        out[pos : pos + block_size] = (d_int ^ full_key_int).to_bytes(block_size, "big")
        pos += block_size

    rem = data_len - pos
    if rem > 0:
        reps, tail = divmod(rem, key_len)
        rem_key = key * reps + key[:tail]
        d_int = int.from_bytes(mv[pos:], "big")
        k_int = int.from_bytes(rem_key, "big")
        out[pos:] = (d_int ^ k_int).to_bytes(rem, "big")

    return bytes(out)
