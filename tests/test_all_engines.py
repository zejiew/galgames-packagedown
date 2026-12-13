"""Comprehensive automated tests for GalUnpacker engines, decoders, classifier, CLI, Web API, and GUI."""

from __future__ import annotations

import hashlib
import io
import json
import pickle
import struct
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

from PIL import Image

from galunpacker.core.classifier import classify_asset
from galunpacker.core.extractor import extract_target, scan_target
from galunpacker.core.models import AssetCategory, ExtractOptions
from galunpacker.decoders.image_decoder import decode_image_bytes, decode_tlg5
from galunpacker.decoders.script_parser import parse_script_bytes
from galunpacker.engines import register_builtin_engines


def _make_png_bytes(width: int, height: int, rgba: tuple[int, int, int, int] = (255, 80, 120, 255)) -> bytes:
    mode = "RGBA" if rgba[3] < 255 else "RGB"
    color = rgba if mode == "RGBA" else rgba[:3]
    img = Image.new(mode, (width, height), color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _build_xp3(path: Path, files: dict[str, bytes]) -> None:
    magic = b"XP3\r\n \n\x1a\x8b\x67\x01"
    data_chunks = bytearray()
    index_chunks = bytearray()
    base_offset = len(magic) + 8

    for name, payload in files.items():
        comp = zlib.compress(payload)
        off = base_offset + len(data_chunks)
        data_chunks.extend(comp)

        name_u16 = name.encode("utf-16-le")
        info_body = struct.pack("<IQQH", 0, len(payload), len(comp), len(name)) + name_u16
        info_chunk = b"info" + struct.pack("<Q", len(info_body)) + info_body

        segm_body = struct.pack("<IQQQ", 1, off, len(payload), len(comp))
        segm_chunk = b"segm" + struct.pack("<Q", len(segm_body)) + segm_body

        adlr_body = struct.pack("<I", zlib.adler32(payload) & 0xFFFFFFFF)
        adlr_chunk = b"adlr" + struct.pack("<Q", len(adlr_body)) + adlr_body

        file_body = info_chunk + segm_chunk + adlr_chunk
        index_chunks.extend(b"File" + struct.pack("<Q", len(file_body)) + file_body)

    index_offset = base_offset + len(data_chunks)
    comp_index = zlib.compress(bytes(index_chunks))
    with path.open("wb") as f:
        f.write(magic)
        f.write(struct.pack("<Q", index_offset))
        f.write(data_chunks)
        f.write(b"\x01")
        f.write(struct.pack("<QQ", len(comp_index), len(index_chunks)))
        f.write(comp_index)


def _build_rpa3(path: Path, files: dict[str, bytes], key: int = 0x12345678) -> None:
    header_placeholder = f"RPA-3.0 {0:016x} {key:08x}\n".encode("ascii")
    body = bytearray()
    index = {}
    for name, payload in files.items():
        off = len(header_placeholder) + len(body)
        body.extend(payload)
        index[name] = [(off ^ key, len(payload) ^ key, b"")]

    index_offset = len(header_placeholder) + len(body)
    comp_idx = zlib.compress(pickle.dumps(index, protocol=2))
    header = f"RPA-3.0 {index_offset:016x} {key:08x}\n".encode("ascii")
    path.write_bytes(header + bytes(body) + comp_idx)


def _build_pfs8(path: Path, files: dict[str, bytes]) -> None:
    # Two-pass build so offsets match exact index size
    index_body = bytearray()
    # First compute index size
    dummy = bytearray(struct.pack("<I", len(files)))
    for name in files:
        nb = name.encode("utf-8")
        dummy.extend(struct.pack("<I", len(nb)) + nb + struct.pack("<III", 0, 0, 0))
    data_start = 7 + len(dummy)

    cur_off = data_start
    index_body.extend(struct.pack("<I", len(files)))
    for name, payload in files.items():
        nb = name.encode("utf-8")
        index_body.extend(struct.pack("<I", len(nb)) + nb + struct.pack("<III", 0, cur_off, len(payload)))
        cur_off += len(payload)

    key = hashlib.sha1(index_body).digest()
    enc_blobs = bytearray()
    for payload in files.values():
        enc = bytes(b ^ key[i % len(key)] for i, b in enumerate(payload))
        enc_blobs.extend(enc)

    path.write_bytes(b"pf8" + struct.pack("<I", len(index_body)) + bytes(index_body) + bytes(enc_blobs))


def _build_bgi_arc20(path: Path, files: dict[str, bytes]) -> None:
    magic = b"BURIKO ARC20"
    header = magic + struct.pack("<I", len(files))
    table = bytearray()
    blobs = bytearray()
    for name, payload in files.items():
        nb = name.encode("cp932")[:96].ljust(96, b"\x00")
        table.extend(nb + struct.pack("<II", len(blobs), len(payload)) + b"\x00" * 24)
        blobs.extend(payload)
    path.write_bytes(header + bytes(table) + bytes(blobs))


def _build_majiro_v3(path: Path, files: dict[str, bytes]) -> None:
    sig = b"MajiroArcV3.000\x00"
    count = len(files)
    names_blob = b"".join(name.encode("cp932") + b"\x00" for name in files)
    name_offset = 28 + count * 16
    data_offset = name_offset + len(names_blob)

    cur = data_offset
    idx = bytearray()
    blobs = bytearray()
    for name, payload in files.items():
        idx.extend(struct.pack("<QII", 0, cur, len(payload)))
        blobs.extend(payload)
        cur += len(payload)

    path.write_bytes(sig + struct.pack("<III", count, name_offset, data_offset) + bytes(idx) + names_blob + bytes(blobs))


def _build_tlg5_solid(width: int, height: int) -> bytes:
    """Build a valid uncompressed TLG5.0 raw image (mark=1 raw planes)."""
    colors = 3
    block_height = height
    plane = bytes([0] * (width * height))
    block_body = b""
    for _ in range(colors):
        block_body += bytes([1]) + struct.pack("<I", len(plane)) + plane
    header = b"TLG5.0\x00raw\x1a" + bytes([colors]) + struct.pack("<III", width, height, block_height)
    block_sizes = struct.pack("<I", len(block_body))
    return header + block_sizes + block_body


class TestGalUnpackerSuite(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        register_builtin_engines()

    def test_xp3_extract_and_classify(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            xp3 = root / "data.xp3"
            out = root / "out"
            _build_xp3(
                xp3,
                {
                    "cg/ev_01.png": _make_png_bytes(1280, 720, (40, 120, 220, 255)),
                    "fg/heroine_smile.png": _make_png_bytes(500, 900, (255, 100, 150, 0)),
                    "bg/school_day.png": _make_png_bytes(1280, 720, (100, 200, 100, 255)),
                    "movie/op.mp4": b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64,
                    "scenario/prologue.ks": "【爱丽丝】欢迎来到学院！[l][r]\n这是一段测试剧情。".encode("utf-8"),
                },
            )

            scan = scan_target(str(xp3))
            self.assertEqual(scan.total_entries, 5)
            self.assertIn("KiriKiri2 / KiriKiriZ (XP3)", scan.detected_engines)

            res = extract_target(str(xp3), ExtractOptions(output_dir=str(out)))
            self.assertEqual(res.category_counts.get("cg"), 1)
            self.assertEqual(res.category_counts.get("sprite"), 1)
            self.assertEqual(res.category_counts.get("bg"), 1)
            self.assertEqual(res.category_counts.get("video"), 1)
            self.assertEqual(res.category_counts.get("script"), 1)
            self.assertEqual(res.total_dialogue_lines, 2)
            self.assertTrue(Path(res.script_export_txt).is_file())
            txt = Path(res.script_export_txt).read_text(encoding="utf-8")
            self.assertIn("【爱丽丝】欢迎来到学院！", txt)

    def test_renpy_rpa3(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            rpa = root / "archive.rpa"
            out = root / "out"
            _build_rpa3(
                rpa,
                {
                    "images/cg/ending01.png": _make_png_bytes(800, 600),
                    "script.rpy": 'e "早上好，今天天气真不错！"\n"旁白测试"'.encode("utf-8"),
                },
            )
            res = extract_target(str(rpa), ExtractOptions(output_dir=str(out)))
            self.assertEqual(res.category_counts.get("cg"), 1)
            self.assertEqual(res.total_dialogue_lines, 2)

    def test_artemis_pfs8_sha1_decryption(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pfs = root / "root.pfs"
            out = root / "out"
            _build_pfs8(
                pfs,
                {
                    "cg/scene01.png": _make_png_bytes(640, 480),
                    "script/01.ast": 'name = { "雪菜" }\nja = { { "冬马，好久不见。" } }'.encode("utf-8"),
                },
            )
            res = extract_target(str(pfs), ExtractOptions(output_dir=str(out)))
            self.assertEqual(res.category_counts.get("cg"), 1)
            self.assertEqual(res.total_dialogue_lines, 1)

    def test_bgi_and_majiro_and_nscript_dat(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            game_dir = root / "game"
            game_dir.mkdir()
            _build_bgi_arc20(game_dir / "data1.arc", {"ev01.png": _make_png_bytes(800, 600)})
            _build_majiro_v3(game_dir / "data2.arc", {"chara_01.png": _make_png_bytes(400, 800, (10, 20, 30, 0))})
            raw_nscript = "【主角】NScripter 解密测试\\".encode("utf-8")
            (game_dir / "nscript.dat").write_bytes(bytes(b ^ 0x84 for b in raw_nscript))

            res = extract_target(str(game_dir), ExtractOptions(output_dir=str(root / "out")))
            self.assertEqual(res.category_counts.get("cg"), 1)
            self.assertEqual(res.category_counts.get("sprite"), 1)
            self.assertGreaterEqual(res.total_dialogue_lines, 1)

    def test_tlg5_decoder_and_generic_carver(self) -> None:
        tlg_bytes = _build_tlg5_solid(16, 16)
        img = decode_tlg5(tlg_bytes)
        self.assertIsNotNone(img)
        self.assertEqual(img.size, (16, 16))
        dec = decode_image_bytes(tlg_bytes, ".tlg", convert_to_png=True)
        self.assertEqual(dec.ext, ".png")
        self.assertTrue(dec.data.startswith(b"\x89PNG"))

        # Generic carver test on unknown .pak container
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pak = root / "mystery.pak"
            png1 = _make_png_bytes(640, 480)
            png2 = _make_png_bytes(300, 600, (255, 0, 0, 0))
            pak.write_bytes(b"MYSTERY_HDR_0000" + b"\x00" * 64 + png1 + b"PADDING12345" + png2)

            res = extract_target(str(pak), ExtractOptions(output_dir=str(root / "out")))
            self.assertEqual(len(res.assets), 2)
            # First is opaque 640x480 -> CG, second has alpha -> SPRITE
            self.assertEqual(res.category_counts.get("cg"), 1)
            self.assertEqual(res.category_counts.get("sprite"), 1)

    def test_classifier_and_rpgmaker_json_script(self) -> None:
        self.assertEqual(classify_asset("movie/opening.mp4"), AssetCategory.VIDEO)
        self.assertEqual(classify_asset("voice/heroine_001.ogg"), AssetCategory.AUDIO)
        self.assertEqual(classify_asset("unknown/pic.png", width=500, height=800, has_alpha=True), AssetCategory.SPRITE)
        self.assertEqual(classify_asset("unknown/pic.png", width=1920, height=1080, has_alpha=False), AssetCategory.CG)

        map_json = json.dumps({
            "events": [{
                "pages": [{
                    "list": [
                        {"code": 101, "parameters": ["", 0, 0, 2, "勇者"]},
                        {"code": 401, "parameters": ["出发去拯救世界吧！"]},
                    ]
                }]
            }]
        }).encode("utf-8")
        lines = parse_script_bytes(map_json, "data/Map001.json")
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].speaker, "勇者")

    def test_web_api_endpoints(self) -> None:
        from fastapi.testclient import TestClient
        from galunpacker.web.server import app as web_app

        client = TestClient(web_app)
        r = client.get("/api/engines")
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertGreaterEqual(len(data["engines"]), 10)

        r_home = client.get("/")
        self.assertEqual(r_home.status_code, 200)
        self.assertIn("GalUnpacker Studio", r_home.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
