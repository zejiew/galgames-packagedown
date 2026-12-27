"""Comprehensive automated tests for GalUnpacker engines, decoders, classifier, CLI, Web API, and GUI."""

from __future__ import annotations

import bz2
import hashlib
import io
import json
import pickle
import struct
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
import zipfile
import zlib
from pathlib import Path

from PIL import Image

from galunpacker.core.classifier import classify_asset, classify_audio_subcategory
from galunpacker.core.crypto import xor_repeating_key, xor_single_byte
from galunpacker.core.extractor import extract_target, scan_target
from galunpacker.core.models import AssetCategory, ExtractOptions
from galunpacker.core.registry import registry
from galunpacker.decoders.image_decoder import decode_image_bytes, decode_tlg5, decode_tlg6, inspect_image_bytes
from galunpacker.decoders.script_parser import decode_text_auto, parse_script_bytes
from galunpacker.engines import register_builtin_engines
from galunpacker.engines.base import ArchiveEncryptionError
from galunpacker.engines.renpy_rpa import RenPyRPAEngine
from galunpacker.engines.rpgmaker import _decrypt_rgss_bytes
from galunpacker.engines import unity_engine as unity_mod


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


def _build_rpa3(path: Path, files: dict[str, bytes], key: int = 0x12345678, prefix_len: int = 0) -> None:
    header_placeholder = f"RPA-3.0 {0:016x} {key:08x}\n".encode("ascii")
    body = bytearray()
    index = {}
    for name, payload in files.items():
        prefix = payload[:prefix_len] if prefix_len else b""
        rest = payload[prefix_len:] if prefix_len else payload
        off = len(header_placeholder) + len(body)
        body.extend(rest)
        index[name] = [(off ^ key, len(rest) ^ key, prefix)]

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
                prefix_len=8,
            )
            res = extract_target(str(rpa), ExtractOptions(output_dir=str(out)))
            self.assertEqual(res.category_counts.get("cg"), 1)
            self.assertEqual(res.total_dialogue_lines, 2)
            # Also verify empty-prefix RPA (uses __builtin__.bytes in pickle protocol 2)
            rpa_empty = root / "archive_empty_prefix.rpa"
            _build_rpa3(rpa_empty, {"images/cg/ending02.png": _make_png_bytes(800, 600)}, prefix_len=0)
            res2 = extract_target(str(rpa_empty), ExtractOptions(output_dir=str(root / "out2")))
            self.assertEqual(res2.category_counts.get("cg"), 1)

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

    def test_fast_xor_and_rgss_crypto(self) -> None:
        sample = bytes((i * 37 + 13) & 0xFF for i in range(150_003))
        self.assertEqual(xor_single_byte(sample, 0x84), bytes(b ^ 0x84 for b in sample))
        self.assertEqual(xor_single_byte(sample, 0x00), sample)

        key20 = hashlib.sha1(b"artemis-test").digest()
        expected_rep = bytes(sample[i] ^ key20[i % len(key20)] for i in range(len(sample)))
        self.assertEqual(xor_repeating_key(sample, key20), expected_rep)
        self.assertEqual(xor_repeating_key(b"short", key20), bytes(b ^ key20[i] for i, b in enumerate(b"short")))

        # Verify RGSS LCG keystream matches naive reference even on non-multiple-of-4 size
        rgss_sample = bytes(range(256)) * 3 + b"\x01\x02\x03"
        key = 0xDEADCAFE
        expected_rgss = bytearray(rgss_sample)
        cur = key
        for i in range(0, len(expected_rgss), 4):
            kb = struct.pack("<I", cur)
            for j in range(4):
                if i + j < len(expected_rgss):
                    expected_rgss[i + j] ^= kb[j]
            cur = (cur * 7 + 3) & 0xFFFFFFFF
        self.assertEqual(_decrypt_rgss_bytes(rgss_sample, key), bytes(expected_rgss))

    def test_rpa_blocks_malicious_pickle_rce(self) -> None:
        executed = []

        class _Exploit:
            def __reduce__(self):
                return (eval, ("1+1",))

        with tempfile.TemporaryDirectory() as td:
            rpa = Path(td) / "evil.rpa"
            malicious_idx = zlib.compress(pickle.dumps({"a": _Exploit()}, protocol=2))
            header = f"RPA-3.0 {34:016x} {0:08x}\n".encode("ascii")
            # Ensure header length matches exact offset
            offset = len(header)
            header = f"RPA-3.0 {offset:016x} {0:08x}\n".encode("ascii")
            rpa.write_bytes(header + malicious_idx)

            eng = RenPyRPAEngine()
            with self.assertRaises(pickle.UnpicklingError):
                eng.list_entries(rpa)
            self.assertFalse(executed)

    def test_unity_streaming_and_read_entry_with_mock(self) -> None:
        img = Image.new("RGBA", (64, 64), (20, 180, 240, 128))
        load_calls = []

        class _FakeObj:
            def __init__(self, path_id: int, type_name: str, payload_obj):
                self.path_id = path_id
                self.type = types.SimpleNamespace(name=type_name)
                self._payload = payload_obj

            def read(self):
                return self._payload

        fake_objects = [
            _FakeObj(101, "Texture2D", types.SimpleNamespace(m_Name="cg_01", image=img)),
            _FakeObj(102, "TextAsset", types.SimpleNamespace(m_Name="chapter1", m_Script="【汐】你好世界")),
            _FakeObj(103, "AudioClip", types.SimpleNamespace(m_Name="bgm01", samples={"bgm01.ogg": b"OggS\x00\x02dummy"})),
        ]

        class _FakeUnityPy:
            @staticmethod
            def load(path_str: str):
                load_calls.append(path_str)
                return types.SimpleNamespace(objects=fake_objects)

        with tempfile.TemporaryDirectory() as td:
            bundle = Path(td) / "scene.bundle"
            bundle.write_bytes(b"UnityFS\x00" + b"\x00" * 64)
            out = Path(td) / "out"

            with mock.patch.object(unity_mod, "HAS_UNITYPY", True), mock.patch.object(
                unity_mod, "UnityPy", _FakeUnityPy, create=True
            ):
                eng = unity_mod.UnityArchiveEngine()
                entries = eng.list_entries(bundle)
                self.assertEqual(len(entries), 3)

                # Direct read_entry must return real non-empty bytes matching path_id
                tex_bytes = eng.read_entry(bundle, entries[0])
                self.assertTrue(tex_bytes.startswith(b"\x89PNG"))
                txt_bytes = eng.read_entry(bundle, entries[1])
                self.assertIn("你好世界", txt_bytes.decode("utf-8"))

                # extract_target must use single-pass streaming (only 1 UnityPy.load call)
                load_calls.clear()
                res = extract_target(str(bundle), ExtractOptions(output_dir=str(out)))
                self.assertEqual(len(load_calls), 1)
                self.assertEqual(len(res.assets), 3)
                self.assertEqual(res.total_dialogue_lines, 1)

    def test_pre_filter_skips_excluded_categories(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            xp3 = root / "mixed.xp3"
            out = root / "out"
            _build_xp3(
                xp3,
                {
                    "cg/big_cg.png": _make_png_bytes(1280, 720),
                    "movie/op.mp4": b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64,
                    "scenario/ch1.ks": "【星汐】只提取剧本测试[l]".encode("utf-8"),
                },
            )

            eng = registry.get("kirikiri_xp3")
            read_names = []
            orig_read = eng.read_entry_from_file

            def spy_read(fh, path, entry):
                read_names.append(entry.name)
                return orig_read(fh, path, entry)

            with mock.patch.object(eng, "read_entry_from_file", side_effect=spy_read):
                # Only 1 matched entry (ch1.ks) uses direct read_entry, which calls read_entry_from_file
                res = extract_target(
                    str(xp3),
                    ExtractOptions(output_dir=str(out), categories=[AssetCategory.SCRIPT]),
                )

            self.assertEqual(read_names, ["scenario/ch1.ks"])
            self.assertEqual(len(res.assets), 1)
            self.assertEqual(res.category_counts.get("script"), 1)

    def test_extraction_cancellation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            xp3 = root / "cancel.xp3"
            out = root / "out"
            _build_xp3(xp3, {f"cg/ev_{i:02d}.png": _make_png_bytes(64, 64) for i in range(10)})
            ev = threading.Event()
            ev.set()
            res = extract_target(str(xp3), ExtractOptions(output_dir=str(out)), cancel_event=ev)
            self.assertTrue(res.cancelled)
            self.assertEqual(len(res.assets), 0)

    def test_generic_carver_exif_jpeg_mp4_and_dedup(self) -> None:
        # Build a valid JPEG with an APP1 Exif segment containing an embedded thumbnail (FF D8 ... FF D9)
        img = Image.new("RGB", (64, 64), (120, 40, 200))
        jbuf = io.BytesIO()
        img.save(jbuf, format="JPEG")
        base_jpeg = jbuf.getvalue()
        fake_exif_thumb = b"Exif\x00\x00" + b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"
        app1 = b"\xff\xe1" + struct.pack(">H", len(fake_exif_thumb) + 2) + fake_exif_thumb
        jpeg_with_exif = base_jpeg[:2] + app1 + base_jpeg[2:]

        # Build a valid minimal ISO BMFF MP4 with an embedded PNG inside mdat to verify dedup
        embedded_png = _make_png_bytes(32, 32)
        ftyp = struct.pack(">I", 20) + b"ftypisom" + struct.pack(">I", 0) + b"isom"
        moov_body = b"\x00" * 40
        moov = struct.pack(">I", 8 + len(moov_body)) + b"moov" + moov_body
        mdat_body = b"\x00" * 32 + embedded_png + b"\x00" * 32
        mdat = struct.pack(">I", 8 + len(mdat_body)) + b"mdat" + mdat_body
        mp4_blob = ftyp + moov + mdat

        with tempfile.TemporaryDirectory() as td:
            pak = Path(td) / "blob.pak"
            out = Path(td) / "out"
            pak.write_bytes(b"BLOBHEADER" + b"\x00" * 64 + jpeg_with_exif + b"\x00" * 32 + mp4_blob + b"\x00" * 16)

            res = extract_target(str(pak), ExtractOptions(output_dir=str(out)))
            self.assertEqual(len(res.assets), 2)
            cats = {a.category for a in res.assets}
            self.assertIn(AssetCategory.VIDEO, cats)
            jpg_asset = next(a for a in res.assets if a.original_name.endswith(".jpg"))
            self.assertEqual(Path(jpg_asset.output_path).read_bytes(), jpeg_with_exif)
            mp4_asset = next(a for a in res.assets if a.original_name.endswith(".mp4"))
            self.assertEqual(Path(mp4_asset.output_path).read_bytes(), mp4_blob)

    def test_standard_zip_cjk_filename_and_session(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            zpath = Path(td) / "doujin.zip"
            out = Path(td) / "out"
            jp_name = "cg/テスト_01.png"
            jp_bytes = "テスト".encode("cp932")  # 6 bytes
            placeholder = "X" * len(jp_bytes)
            with zipfile.ZipFile(zpath, "w") as zf:
                zf.writestr(f"cg/{placeholder}_01.png", _make_png_bytes(640, 480))
                zf.writestr("scenario/01.ks", "【花音】ZIP测试成功[l]".encode("utf-8"))
            # Patch ASCII placeholder bytes in both local & central headers with raw CP932 bytes (UTF-8 flag stays 0)
            raw_zip = zpath.read_bytes().replace(placeholder.encode("ascii"), jp_bytes)
            zpath.write_bytes(raw_zip)

            res = extract_target(str(zpath), ExtractOptions(output_dir=str(out)))
            self.assertEqual(len(res.assets), 2)
            names = {a.original_name for a in res.assets}
            self.assertIn(jp_name, names)

    def test_web_security_and_cancel_api(self) -> None:
        from fastapi.testclient import TestClient
        from galunpacker.web.server import app as web_app

        client = TestClient(web_app)
        # Arbitrary local file read must be blocked with 403
        outside_file = Path(__file__).resolve()
        r_asset = client.get("/api/asset", params={"path": str(outside_file)})
        self.assertEqual(r_asset.status_code, 403)
        r_dlg = client.get("/api/dialogues", params={"json_path": str(outside_file)})
        self.assertEqual(r_dlg.status_code, 403)

        # Invalid category returns 400
        r_bad = client.post("/api/extract", json={"target_path": str(outside_file), "output_dir": ".", "categories": ["invalid_cat"]})
        self.assertEqual(r_bad.status_code, 400)

        # Unknown job cancel returns 404
        r_404 = client.post("/api/jobs/nonexistent/cancel")
        self.assertEqual(r_404.status_code, 404)

        # Real extraction grants scoped read access only to files inside its output_dir
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            xp3 = root / "web_test.xp3"
            out = root / "out"
            _build_xp3(
                xp3,
                {
                    "cg/ev01.png": _make_png_bytes(640, 480),
                    "scenario/01.ks": "【<系统>】<script>alert(1)</script>[l]".encode("utf-8"),
                },
            )
            r_ext = client.post("/api/extract", json={"target_path": str(xp3), "output_dir": str(out)})
            self.assertEqual(r_ext.status_code, 200)
            job_id = r_ext.json()["job_id"]

            job_data = None
            for _ in range(50):
                job_data = client.get(f"/api/jobs/{job_id}").json()
                if job_data["status"] in ("done", "error", "cancelled"):
                    break
                time.sleep(0.05)

            self.assertIsNotNone(job_data)
            self.assertEqual(job_data["status"], "done")
            extracted_png = next(a["output_path"] for a in job_data["result"]["assets"] if a["category"] == "cg")
            dlg_json = job_data["result"]["script_export_json"]

            self.assertEqual(client.get("/api/asset", params={"path": extracted_png}).status_code, 200)
            r_dlg_ok = client.get("/api/dialogues", params={"json_path": dlg_json})
            self.assertEqual(r_dlg_ok.status_code, 200)
            self.assertEqual(r_dlg_ok.json()["total"], 1)
            # Sibling file outside output_dir must still be rejected
            self.assertEqual(client.get("/api/asset", params={"path": str(xp3)}).status_code, 403)
            self.assertEqual(client.get("/api/thumb", params={"path": str(xp3)}).status_code, 403)

            # Thumbnail endpoint works on extracted image and downscales properly
            r_thumb = client.get("/api/thumb", params={"path": extracted_png, "size": 128})
            self.assertEqual(r_thumb.status_code, 200)
            self.assertIn(r_thumb.headers["content-type"], ("image/webp", "image/png"))
            with Image.open(io.BytesIO(r_thumb.content)) as timg:
                self.assertLessEqual(max(timg.size), 128)

    def test_tlg6_native_decoder_and_fast_header_inspect(self) -> None:
        # Build a valid 8x8 3-color TLG6.0 raw image:
        # - 1x1 block with filter_type = 0 (MED, chroma 0) encoded as 1 literal LZSS byte
        # - Channel 0 (B): 1 non-zero value + 63 zeros (wait: simplest exact Golomb stream = 64 zeros -> solid black!)
        #   Let's also encode a non-zero first pixel on R channel so pixels are non-trivial (e.g. R=1, G=0, B=0 across all 8x8 via MED!)
        # Bit stream for 64 zeros:
        #   bit 0 = 0 (starts with zero run)
        #   run length 64 = (1 << 6) + 0 => 6 zero bits + 1 one bit (7 bits) + 6 zero value bits = 13 bits
        #   total 14 bits: bit0=0, bits1..6=0, bit7=1, bits8..13=0 => 0x0080 (2 bytes: b"\x80\x00")
        zero_64_bits = b"\x80\x00"
        # Bit stream for [1] followed by 63 zeros:
        #   bit0=1 (non-zero run), run length 1: bit1=1 (0 leading zeros -> bit_count=0, count=1)
        #   Golomb for +1: at a=0,n=3 => k=0 (TVPTLG6GolombCompressed[3][0]=2 -> k=0).
        #     v_encoded=0 (0 leading zeros -> 1 bit '1', 0 remainder bits) => v=0 -> sign=-1 -> (0^-1)+(-1)+1 = -1? Wait:
        #     sign = (v&1)-1: for v_raw=1 (bit_count=1 => "01"): sign=0, v=0 => val = (0^0)+0+1 = 1!
        #     Wait: let's encode v_raw=1 => bits "01" at bits 2..3 (bit2=0, bit3=1).
        #   Then zero run of 63 = (1 << 5) + 31 => 5 zeros + '1' + 5 ones (0b11111)
        #     bits 4..8 = 00000, bit9 = 1, bits 10..14 = 11111
        #   Assemble LSB-first integer:
        #     bit0=1, bit1=1, bit2=0, bit3=1, bits4..8=0, bit9=1, bits10..14=11111
        r_bits_int = (1 << 0) | (1 << 1) | (1 << 3) | (1 << 9) | (0x1F << 10)
        r_bits = r_bits_int.to_bytes(3, "little")

        # LZSS stream for 1 byte (filter_type=0): flag=0x00 (literal), byte=0x00
        ft_lzss = b"\x00\x00"
        body = (
            b"TLG6.0\x00raw\x1a"
            + bytes([3, 0, 0, 0])
            + struct.pack("<III", 8, 8, 64)
            + struct.pack("<I", len(ft_lzss))
            + ft_lzss
            # Channel 0 (B): 64 zeros (14 bits)
            + struct.pack("<I", 14) + zero_64_bits
            # Channel 1 (G): 64 zeros (14 bits)
            + struct.pack("<I", 14) + zero_64_bits
            # Channel 2 (R): [1] + 63 zeros (15 bits) -> MED propagates R=1 across entire 8x8 block!
            + struct.pack("<I", 15) + r_bits
        )
        # Wrap inside TLG0.0 SDS container to test unwrapping too
        tlg0 = b"TLG0.0\x00sds\x1a" + struct.pack("<I", len(body)) + body

        img = decode_tlg6(tlg0)
        self.assertIsNotNone(img)
        self.assertEqual(img.size, (8, 8))
        self.assertEqual(img.getpixel((0, 0)), (1, 0, 0))
        self.assertEqual(img.getpixel((7, 7)), (1, 0, 0))

        dec = decode_image_bytes(tlg0, ".tlg", convert_to_png=True)
        self.assertEqual(dec.ext, ".png")
        self.assertTrue(dec.data.startswith(b"\x89PNG"))
        self.assertEqual((dec.width, dec.height, dec.has_alpha), (8, 8, False))

        # Fast PNG & JPEG header inspection
        png_rgb = _make_png_bytes(320, 180, (10, 20, 30, 255))
        self.assertEqual(inspect_image_bytes(png_rgb), (320, 180, False))
        jbuf = io.BytesIO()
        Image.new("RGB", (400, 240), (10, 20, 30)).save(jbuf, format="JPEG")
        self.assertEqual(inspect_image_bytes(jbuf.getvalue()), (400, 240, False))

    def test_xp3_sfx_exe_chained_index_and_encryption_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. Self-extracting .exe with embedded XP3 + chained index (flag 0x81)
            exe_path = root / "game_sfx.exe"
            pe_stub = b"MZ" + b"\x00" * 5100
            xp3_magic = b"XP3\r\n \n\x1a\x8b\x67\x01"
            p1 = _make_png_bytes(640, 480)
            p2 = "【汐】内嵌EXE与链式索引测试[p]".encode("utf-8")
            c1 = zlib.compress(p1)
            c2 = zlib.compress(p2)

            base_rel = len(xp3_magic) + 8
            off1 = base_rel
            off2 = off1 + len(c1)

            def make_file_chunk(name: str, raw: bytes, comp: bytes, off: int, flags: int = 0) -> bytes:
                nu16 = name.encode("utf-16-le")
                info_b = struct.pack("<IQQH", flags, len(raw), len(comp), len(name)) + nu16
                segm_b = struct.pack("<IQQQ", 1, off, len(raw), len(comp))
                adlr_b = struct.pack("<I", zlib.adler32(raw) & 0xFFFFFFFF)
                fb = (
                    b"info" + struct.pack("<Q", len(info_b)) + info_b
                    + b"segm" + struct.pack("<Q", len(segm_b)) + segm_b
                    + b"adlr" + struct.pack("<Q", len(adlr_b)) + adlr_b
                )
                return b"File" + struct.pack("<Q", len(fb)) + fb

            idx1_raw = make_file_chunk("cg/sfx01.png", p1, c1, off1)
            idx2_raw = make_file_chunk("scenario/ch1.ks", p2, c2, off2)
            idx1_comp = zlib.compress(idx1_raw)
            idx2_comp = zlib.compress(idx2_raw)

            idx1_rel_off = off2 + len(c2)
            idx2_rel_off = idx1_rel_off + 1 + 16 + len(idx1_comp) + 8

            xp3_blob = (
                xp3_magic
                + struct.pack("<Q", idx1_rel_off)
                + c1
                + c2
                + bytes([0x81])  # compressed + chained continuation
                + struct.pack("<QQ", len(idx1_comp), len(idx1_raw))
                + idx1_comp
                + struct.pack("<Q", idx2_rel_off)
                + bytes([0x01])  # compressed final index
                + struct.pack("<QQ", len(idx2_comp), len(idx2_raw))
                + idx2_comp
            )
            exe_path.write_bytes(pe_stub + xp3_blob)

            scan = scan_target(str(exe_path))
            self.assertEqual(scan.total_entries, 2)
            res = extract_target(str(exe_path), ExtractOptions(output_dir=str(root / "out_sfx")))
            self.assertEqual(res.category_counts.get("cg"), 1)
            self.assertEqual(res.total_dialogue_lines, 1)

            # 2. Commercially encrypted XP3 (bad Adler32 on encrypted entry) raises ArchiveEncryptionError
            enc_xp3 = root / "cxdec.xp3"
            garbled = zlib.compress(b"NOT_MATCHING_ADLER32_DATA")
            nu16 = "cg/secret.png".encode("utf-16-le")
            info_b = struct.pack("<IQQH", 0x80000000, len(b"NOT_MATCHING_ADLER32_DATA"), len(garbled), len("cg/secret.png")) + nu16
            segm_b = struct.pack("<IQQQ", 1, base_rel, len(b"NOT_MATCHING_ADLER32_DATA"), len(garbled))
            adlr_b = struct.pack("<I", 0x12345678)
            fb = (
                b"info" + struct.pack("<Q", len(info_b)) + info_b
                + b"segm" + struct.pack("<Q", len(segm_b)) + segm_b
                + b"adlr" + struct.pack("<Q", len(adlr_b)) + adlr_b
            )
            idx_c = zlib.compress(b"File" + struct.pack("<Q", len(fb)) + fb)
            enc_xp3.write_bytes(
                xp3_magic
                + struct.pack("<Q", base_rel + len(garbled))
                + garbled
                + bytes([0x01])
                + struct.pack("<QQ", len(idx_c), len(b"File" + struct.pack("<Q", len(fb)) + fb))
                + idx_c
            )
            xp3_eng = registry.get("kirikiri_xp3")
            enc_entries = xp3_eng.list_entries(enc_xp3)
            with self.assertRaises(ArchiveEncryptionError):
                xp3_eng.read_entry(enc_xp3, enc_entries[0])

    def test_catsystem2_encrypted_and_artemis_pf2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # CatSystem2 encrypted KIF with __key__.dat
            kif = root / "scene.int"
            rec_key = b"__key__.dat".ljust(64, b"\x00") + struct.pack("<II", 0, 0)
            rec_dat = b"cg01.hg3".ljust(64, b"\x00") + struct.pack("<II", 152, 16)
            kif.write_bytes(b"KIF\x00" + struct.pack("<I", 2) + rec_key + rec_dat + b"\xaa" * 16)
            cs_eng = registry.get("catsystem_int")
            entries = cs_eng.list_entries(kif)
            self.assertEqual(len(entries), 1)
            self.assertTrue(entries[0].is_encrypted)
            with self.assertRaises(ArchiveEncryptionError):
                cs_eng.read_entry(kif, entries[0])

            # Artemis pf2 (20-byte entry metadata)
            pf2 = root / "legacy.pfs"
            payload = _make_png_bytes(640, 480)
            name_b = b"cg/pf2_01.png"
            data_offset = 7 + 4 + 4 + len(name_b) + 20
            idx = struct.pack("<II", 1, len(name_b)) + name_b + struct.pack("<IIIII", 0, 0, 0, data_offset, len(payload))
            pf2.write_bytes(b"pf2" + struct.pack("<I", len(idx)) + idx + payload)
            res = extract_target(str(pf2), ExtractOptions(output_dir=str(root / "out_pf2")))
            self.assertEqual(res.category_counts.get("cg"), 1)

    def test_nscripter_nbz_spb_and_rpgmaker_www(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            # 1. NSA with NBZ (comp_type=4) and SPB (comp_type=1, solid 4x4 image)
            nsa = root / "arc.nsa"
            txt_raw = "【测试】NBZ解压成功".encode("utf-8")
            nbz_blob = struct.pack(">I", len(txt_raw)) + bz2.compress(txt_raw)
            # 4x4 SPB solid color: 3 planes, each = 8-bit color + four 3-bit zeros (repeats x4 = 16 pixels)
            # Per plane: 8 + 4*3 = 20 bits -> 3 planes = 60 bits -> 8 bytes
            # Plane 0 (B)=0x40, Plane 1 (G)=0x80, Plane 2 (R)=0xC0, all nbit=0
            bits = (0x40 << 52) | (0x80 << 32) | (0xC0 << 12)
            spb_blob = struct.pack(">HH", 4, 4) + bits.to_bytes(8, "big")

            name1 = b"scenario/0.txt\x00"
            name2 = b"cg/solid.bmp\x00"
            base_off = 6 + len(name1) + 13 + len(name2) + 13
            nsa_bytes = (
                struct.pack(">HI", 2, base_off)
                + name1 + struct.pack(">BIII", 4, 0, len(nbz_blob), len(txt_raw))
                + name2 + struct.pack(">BIII", 1, len(nbz_blob), len(spb_blob), 4 * 4 * 3 + 54)
                + nbz_blob
                + spb_blob
            )
            nsa.write_bytes(nsa_bytes)
            res_nsa = extract_target(str(nsa), ExtractOptions(output_dir=str(root / "out_nsa")))
            self.assertEqual(res_nsa.category_counts.get("cg"), 1)
            self.assertEqual(res_nsa.total_dialogue_lines, 1)

            # 2. RPG Maker MV www/ directory structure + System.json key decryption
            mv_root = root / "mv_game"
            (mv_root / "www" / "data").mkdir(parents=True)
            (mv_root / "www" / "img" / "pictures").mkdir(parents=True)
            (mv_root / "www" / "audio" / "bgm").mkdir(parents=True)
            hex_key = "00112233445566778899aabbccddeeff"
            key_bytes = bytes.fromhex(hex_key)
            (mv_root / "www" / "data" / "System.json").write_text(
                json.dumps({"encryptionKey": hex_key}), encoding="utf-8"
            )
            png_raw = _make_png_bytes(640, 480)
            enc_png = b"RPGMV\x00\x00\x00" + b"\x00" * 8 + bytes(png_raw[i] ^ key_bytes[i] for i in range(16)) + png_raw[16:]
            (mv_root / "www" / "img" / "pictures" / "cg01.rpgmvp").write_bytes(enc_png)
            ogg_raw = b"OggS\x00\x02" + b"\x00" * 32
            enc_ogg = b"RPGMV\x00\x00\x00" + b"\x00" * 8 + bytes(ogg_raw[i] ^ key_bytes[i] for i in range(16)) + ogg_raw[16:]
            (mv_root / "www" / "audio" / "bgm" / "theme.rpgmvo").write_bytes(enc_ogg)

            res_mv = extract_target(str(mv_root), ExtractOptions(output_dir=str(root / "out_mv")))
            bgm_asset = next(a for a in res_mv.assets if a.category == AssetCategory.AUDIO)
            self.assertEqual(bgm_asset.subcategory, "bgm")
            self.assertTrue(Path(bgm_asset.output_path).read_bytes().startswith(b"OggS\x00\x02"))
            self.assertIn("img/pictures/cg01.png", [a.original_name for a in res_mv.assets])

    def test_audio_subcategories_and_tightened_classifier(self) -> None:
        self.assertEqual(classify_audio_subcategory("voice/heroine_001.ogg"), "voice")
        self.assertEqual(classify_audio_subcategory("bgm/main_theme.ogg"), "bgm")
        self.assertEqual(classify_audio_subcategory("se/cursor_click.wav"), "se")

        # Tightened classifier should not misclassify scenes/chapters as UI
        self.assertEqual(classify_asset("bg/bar_night.png", width=1280, height=720, has_alpha=False), AssetCategory.BG)
        self.assertEqual(classify_asset("cg/part1_ev01.png", width=1280, height=720, has_alpha=False), AssetCategory.CG)
        self.assertEqual(classify_asset("ui/btn_start.png", width=200, height=60, has_alpha=True), AssetCategory.UI)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            game = root / "audio_game"
            (game / "bgm").mkdir(parents=True)
            (game / "bgm" / "track01.ogg").write_bytes(b"OggS\x00\x02" + b"\x00" * 32)
            (game / "heroine_vo01.ogg").write_bytes(b"OggS\x00\x02" + b"\x00" * 32)
            (game / "sfx_click.wav").write_bytes(b"RIFF\x24\x00\x00\x00WAVE" + b"\x00" * 32)

            out = root / "out"
            res = extract_target(str(game), ExtractOptions(output_dir=str(out)))
            self.assertEqual(res.category_counts.get("audio"), 3)
            # Ensure bgm/track01.ogg does not double-nest as audio/bgm/bgm/track01.ogg
            self.assertTrue((out / "audio" / "bgm" / "track01.ogg").is_file())
            self.assertTrue((out / "audio" / "voice" / "heroine_vo01.ogg").is_file())
            self.assertTrue((out / "audio" / "se" / "sfx_click.wav").is_file())

    def test_script_parser_rpyc_psb_tjs_and_ks_state(self) -> None:
        # 1. Safe compiled Ren'Py .rpyc AST extraction (authentic protocol-2 Say + Menu AST)
        who_b = "星汐".encode("utf-8")
        what_b = "欢迎回家！".encode("utf-8")
        choice_b = "进入教室".encode("utf-8")
        say_op = (
            b"crenpy.ast\nSay\n)\x81}"
            b"(X\x03\x00\x00\x00whoX" + struct.pack("<I", len(who_b)) + who_b
            + b"X\x04\x00\x00\x00whatX" + struct.pack("<I", len(what_b)) + what_b
            + b"X\x0a\x00\x00\x00linenumberK\x0aub"
        )
        menu_op = (
            b"crenpy.ast\nMenu\n)\x81}"
            b"(X\x05\x00\x00\x00items](X" + struct.pack("<I", len(choice_b)) + choice_b
            + b"X\x04\x00\x00\x00True]ta"
            b"X\x0a\x00\x00\x00linenumberK\x14ub"
        )
        fake_rpyc_pickle = b"\x80\x02](" + say_op + menu_op + b"e."
        comp = zlib.compress(fake_rpyc_pickle)
        # Slot 1 at offset 10 + 24 = 34
        rpyc_blob = b"RENPY RPC2" + struct.pack("<III", 1, 34, len(comp)) + struct.pack("<III", 0, 0, 0) + comp
        rpyc_lines = parse_script_bytes(rpyc_blob, "script.rpyc")
        self.assertEqual(len(rpyc_lines), 2)
        self.assertEqual(rpyc_lines[0].speaker, "星汐")
        self.assertEqual(rpyc_lines[0].text, "欢迎回家！")
        self.assertEqual(rpyc_lines[1].speaker, "选项")
        self.assertEqual(rpyc_lines[1].text, "进入教室")

        # 2. Malicious .rpyc must be blocked safely
        class _BadRpyc:
            def __reduce__(self):
                return (eval, ("1+1",))

        evil_rpyc = zlib.compress(pickle.dumps(_BadRpyc(), protocol=2))
        self.assertEqual(parse_script_bytes(evil_rpyc, "evil.rpyc"), [])

        # 3. KiriKiri binary MDF + PSB .scn string extraction
        s1 = "【雪菜】PSB 剧本解析测试".encode("utf-8") + b"\x00"
        s2 = b"internal_key_name\x00"
        strings_data = s1 + s2
        # PSB int array of 2 uint8 offsets: [0, len(s1)]
        str_offsets_arr = bytes([0x0D, 2, 0x0D, 0, len(s1)])
        offset_strings = 28
        offset_strings_data = 28 + len(str_offsets_arr)
        psb = (
            b"PSB\x00"
            + struct.pack("<HH", 3, 0)  # version=3, encrypt=0
            + struct.pack("<IIIII", 0, 0, offset_strings, offset_strings_data, 0)
            + str_offsets_arr
            + strings_data
        )
        mdf = b"mdf\x00" + struct.pack("<I", len(psb)) + zlib.compress(psb)
        psb_lines = parse_script_bytes(mdf, "scenario/ep01.scn")
        self.assertEqual(len(psb_lines), 1)
        self.assertEqual(psb_lines[0].speaker, "雪菜")
        self.assertEqual(psb_lines[0].text, "PSB 剧本解析测试")

        # 4. .tjs code and raw binary blobs must be isolated
        self.assertEqual(parse_script_bytes('var x = "hello";'.encode("utf-8"), "system/init.tjs"), [])
        self.assertEqual(parse_script_bytes(b"\x00\x01\x02\x03\x00\xff" * 40, "raw.scn"), [])

        # 5. Shift-JIS & GB18030 fast CJK scoring + .ks speaker reset + RPG Maker choices
        sjis_ks = "【アリス】「おはよう！」[p]\n静かな朝だった。[l]".encode("cp932")
        decoded, enc = decode_text_auto(sjis_ks)
        self.assertEqual(enc, "cp932")
        gbk_ks = "【星汐】「早上好，今天天气真不错！」[p]\n阳光洒进教室。".encode("gb18030")
        decoded_cn, enc_cn = decode_text_auto(gbk_ks)
        self.assertEqual(enc_cn, "gb18030")
        self.assertIn("今天天气真不错", decoded_cn)
        ks_lines = parse_script_bytes(sjis_ks, "ch1.ks")
        self.assertEqual(len(ks_lines), 2)
        self.assertEqual(ks_lines[0].speaker, "アリス")
        self.assertEqual(ks_lines[1].speaker, "")  # Narration must NOT inherit speaker after [p]

        rpg_json = json.dumps({
            "events": [{
                "pages": [{
                    "list": [
                        {"code": 102, "parameters": [["去学校", "留在家"]]},
                        {"code": 405, "parameters": ["很久很久以前……"]},
                    ]
                }]
            }]
        }).encode("utf-8")
        rpg_lines = parse_script_bytes(rpg_json, "data/Map002.json")
        self.assertEqual(len(rpg_lines), 2)
        self.assertEqual(rpg_lines[0].speaker, "选项")
        self.assertIn("去学校", rpg_lines[0].text)
        self.assertEqual(rpg_lines[1].line_number, 2)

    def test_yuris_ypf_and_rgssad_v1_v3_and_path_traversal(self) -> None:
        from galunpacker.core.extractor import _safe_rel_path

        # 1. Path traversal & Windows-illegal chars sanitization
        safe = _safe_rel_path("../../etc/evil:name*?.png")
        self.assertNotIn("..", safe.parts)
        self.assertEqual(safe.as_posix(), "etc/evil_name__.png")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # 2. YU-RIS YPF (compressed entry with XOR-0xFF name)
            ypf_path = root / "pac.ypf"
            payload = _make_png_bytes(640, 480)
            comp = zlib.compress(payload)
            name_raw = "cg/yuris_01.png".encode("cp932")
            obf_name = xor_single_byte(name_raw, 0xFF)
            data_offset = 32 + 4 + 1 + len(obf_name) + 18
            entry_idx = (
                struct.pack("<I", 0)
                + bytes([len(name_raw) ^ 0xFF])
                + obf_name
                + bytes([0, 1])  # file_type=0, is_comp=1
                + struct.pack("<III", len(payload), len(comp), data_offset)
                + struct.pack("<I", 0)  # trailing 4 bytes in 18-byte footer
            )
            hdr = b"YPF\x00" + struct.pack("<III", 0x1D0, 1, len(entry_idx)) + b"\x00" * 16
            ypf_path.write_bytes(hdr + entry_idx + comp)

            res_ypf = extract_target(str(ypf_path), ExtractOptions(output_dir=str(root / "out_ypf")))
            self.assertEqual(res_ypf.category_counts.get("cg"), 1)
            self.assertEqual(Path(res_ypf.assets[0].output_path).read_bytes(), payload)

            # 3. RPG Maker RGSSAD v1 & RGSS3A v3 archives
            rgss1 = root / "Game.rgssad"
            key = 0xDEADCAFE
            name_b = "Graphics/Pictures/ev01.png".encode("utf-8")
            out_buf = bytearray(b"RGSSAD\x00\x01")
            out_buf.extend(struct.pack("<I", len(name_b) ^ key))
            key = (key * 7 + 3) & 0xFFFFFFFF
            enc_name = bytearray(name_b)
            for i in range(len(enc_name)):
                enc_name[i] ^= key & 0xFF
                key = (key * 7 + 3) & 0xFFFFFFFF
            out_buf.extend(enc_name)
            out_buf.extend(struct.pack("<I", len(payload) ^ key))
            key = (key * 7 + 3) & 0xFFFFFFFF
            out_buf.extend(_decrypt_rgss_bytes(payload, key))
            rgss1.write_bytes(bytes(out_buf))
            res_v1 = extract_target(str(rgss1), ExtractOptions(output_dir=str(root / "out_rgss1")))
            self.assertEqual(res_v1.category_counts.get("cg"), 1)
            self.assertEqual(Path(res_v1.assets[0].output_path).read_bytes(), payload)

            rgss3 = root / "Game.rgss3a"
            base_key = 0x13572468
            mkey = (base_key * 9 + 3) & 0xFFFFFFFF
            file_key = 0xCAFEBABE
            mkey_b = struct.pack("<I", mkey)
            enc_n3 = bytes(name_b[i] ^ mkey_b[i % 4] for i in range(len(name_b)))
            data_off3 = 12 + 16 + len(enc_n3) + 16
            rec3 = struct.pack("<IIII", data_off3 ^ mkey, len(payload) ^ mkey, file_key ^ mkey, len(name_b) ^ mkey)
            term3 = struct.pack("<IIII", 0 ^ mkey, 0 ^ mkey, 0 ^ mkey, 0 ^ mkey)
            rgss3.write_bytes(
                b"RGSSAD\x00\x03"
                + struct.pack("<I", base_key)
                + rec3
                + enc_n3
                + term3
                + _decrypt_rgss_bytes(payload, file_key)
            )
            res_v3 = extract_target(str(rgss3), ExtractOptions(output_dir=str(root / "out_rgss3")))
            self.assertEqual(res_v3.category_counts.get("cg"), 1)
            self.assertEqual(Path(res_v3.assets[0].output_path).read_bytes(), payload)

    def test_cli_json_options_and_external_plugin(self) -> None:
        from typer.testing import CliRunner
        from galunpacker.cli.app import app as cli_app

        runner = CliRunner()
        r_eng = runner.invoke(cli_app, ["engines", "--json"])
        self.assertEqual(r_eng.exit_code, 0)
        eng_json = json.loads(r_eng.stdout)
        self.assertGreaterEqual(len(eng_json["engines"]), 12)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            xp3 = root / "cli.xp3"
            out = root / "out"
            _build_xp3(xp3, {"cg/ev01.png": _make_png_bytes(640, 480)})

            # Inspect --json
            r_ins = runner.invoke(cli_app, ["inspect", str(xp3), "--json"])
            self.assertEqual(r_ins.exit_code, 0)
            ins_data = json.loads(r_ins.stdout)
            self.assertEqual(ins_data["total_entries"], 1)

            # Invalid category exits cleanly with code 2
            r_bad = runner.invoke(cli_app, ["extract", str(xp3), "-o", str(out), "-c", "nonexistent"])
            self.assertEqual(r_bad.exit_code, 2)

            # Extract --json + --no-overwrite
            r_ext = runner.invoke(cli_app, ["extract", str(xp3), "-o", str(out), "--json", "-w", "2"])
            self.assertEqual(r_ext.exit_code, 0)
            ext_data = json.loads(r_ext.stdout)
            self.assertEqual(ext_data["total_assets"], 1)

            # Custom external plugin via --plugin-dir
            plug_dir = root / "plugins"
            plug_dir.mkdir()
            (plug_dir / "dummy_engine.py").write_text(
                "from pathlib import Path\n"
                "from galunpacker.core.models import ArchiveEntry\n"
                "from galunpacker.engines.base import BaseArchiveEngine\n"
                "class DummyTestEngine(BaseArchiveEngine):\n"
                "    engine_id = 'dummy_test_plug'\n"
                "    name = 'Dummy Plugin'\n"
                "    extensions = ('.dmy',)\n"
                "    description = 'test'\n"
                "    def can_handle(self, path: Path, header: bytes) -> bool: return header.startswith(b'DMY!')\n"
                "    def list_entries(self, path: Path): return [ArchiveEntry('scenario/a.txt', 4, 4, archive_path=str(path), engine_id=self.engine_id)]\n"
                "    def read_entry(self, path: Path, entry: ArchiveEntry) -> bytes: return path.read_bytes()[4:]\n",
                encoding="utf-8",
            )
            r_plug = runner.invoke(cli_app, ["engines", "--plugin-dir", str(plug_dir), "--json"])
            self.assertEqual(r_plug.exit_code, 0)
            ids = {e["id"] for e in json.loads(r_plug.stdout)["engines"]}
            self.assertIn("dummy_test_plug", ids)
            # Clean up test plugin from global registry
            registry._engines.pop("dummy_test_plug", None)

    def test_gui_virtual_table_filter_logs_and_qsettings(self) -> None:
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QSettings
        from PySide6.QtWidgets import QApplication
        from galunpacker.core.logging_utils import get_logger
        from galunpacker.gui.main_window import GalUnpackerMainWindow

        qt_app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as td:
            ini = str(Path(td) / "settings.ini")
            s1 = QSettings(ini, QSettings.Format.IniFormat)
            win = GalUnpackerMainWindow(settings=s1)
            win.asset_model.set_rows([
                ("cg/ev01.png", "cg", "CG 插画", "1280×720", "/tmp/ev01.png"),
                ("fg/alice.png", "sprite", "角色立绘", "500×900", "/tmp/alice.png"),
                ("bgm/theme.ogg", "audio", "BGM / 语音 / 音效 (BGM)", "40.0 KB", "/tmp/theme.ogg"),
            ])
            self.assertEqual(win.asset_proxy.rowCount(), 3)

            # Filter by category
            idx_sprite = win.category_filter.findData("sprite")
            win.category_filter.setCurrentIndex(idx_sprite)
            self.assertEqual(win.asset_proxy.rowCount(), 1)

            # Filter by search query across all categories
            win.category_filter.setCurrentIndex(0)
            win.asset_search.setText("theme")
            self.assertEqual(win.asset_proxy.rowCount(), 1)

            # Live Qt log handler captures galunpacker logger records
            get_logger("test_gui").info("GUI_LOG_SENTINEL_123")
            qt_app.processEvents()
            self.assertIn("GUI_LOG_SENTINEL_123", win.runtime_log.toPlainText())

            # Settings persistence round-trip
            win.workers_spin.setValue(4)
            win.chk_overwrite.setChecked(False)
            win.rpgmaker_key_edit.setText("0123456789abcdef0123456789abcdef")
            win.save_settings()
            win.close()

            s2 = QSettings(ini, QSettings.Format.IniFormat)
            win2 = GalUnpackerMainWindow(settings=s2)
            self.assertEqual(win2.workers_spin.value(), 4)
            self.assertFalse(win2.chk_overwrite.isChecked())
            self.assertEqual(win2.rpgmaker_key_edit.text(), "0123456789abcdef0123456789abcdef")
            win2.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
