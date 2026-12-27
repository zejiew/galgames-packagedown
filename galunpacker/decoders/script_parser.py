"""Multi-engine Galgame scenario script parser & readable dialogue extractor.

Supports:
- KiriKiri .ks (with [ruby]/[r]/[p] state handling) and binary .scn (PSB / MDF)
- Ren'Py .rpy and compiled .rpyc (RCE-safe sandboxed AST unpickler)
- Artemis .ast
- RPG Maker Map*.json / CommonEvents.json (dialogue, choices, scroll text)
- NScripter nscript.dat / 0.txt
- Clean binary isolation & fast CJK encoding detection
"""

from __future__ import annotations

import codecs
import io
import json
import pickle
import re
import struct
import zlib
from pathlib import Path
from typing import Any, List, Optional, Set, Tuple

import chardet

from galunpacker.core.models import DialogueLine

# Regex patterns for engine-specific scripts
_KS_TAG_RE = re.compile(r"\[[^\]]*\]")
_KS_SPEAKER_RE = re.compile(r"【([^】]+)】\s*(.*)")
_KS_RESET_RE = re.compile(r"\[(p|cm|er|ct|pg)\b", re.IGNORECASE)
_KS_RUBY_RE = re.compile(r"\[ruby\s+[^\]]*\]", re.IGNORECASE)
_RENPY_DIALOGUE_RE = re.compile(r'^\s*(?:([A-Za-z0-9_]+)\s+)?"((?:[^"\\]|\\.)+)"\s*$')
_ARTEMIS_NAME_RE = re.compile(r'name\s*=\s*\{\s*"([^"]+)"')
_ARTEMIS_TEXT_RE = re.compile(r'ja\s*=\s*\{\s*\{\s*"([^"]+)"|zh\s*=\s*\{\s*\{\s*"([^"]+)"|text\s*=\s*"([^"]+)"')
_NSCRIPT_CMD_RE = re.compile(r"^\s*[a-zA-Z_;*!]")
_CJK_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_PSB_IDENT_RE = re.compile(r"^[A-Za-z0-9_./:\-+\\@#%$= ]+$")

# Script extensions that are engine code or unsupported compiled binary bytecode
_SKIP_DIALOGUE_EXTS = {".tjs", ".mjo", ".ws2", ".snr", ".mes"}


def _looks_binary(data: bytes) -> bool:
    """Detect non-text binary streams (excluding UTF-16 BOM text) to avoid polluting dialogue exports."""
    if not data:
        return True
    if data.startswith((b"\xff\xfe", b"\xfe\xff", b"\xef\xbb\xbf")):
        return False
    sample = data[:4096]
    nul_count = sample.count(0)
    if nul_count > 0:
        # Allow BOM-less UTF-16LE/BE only if alternating zero bytes decode to clean printable text
        even_zeros = sample[0::2].count(0)
        odd_zeros = sample[1::2].count(0)
        half = max(1, len(sample) // 2)
        if max(even_zeros, odd_zeros) / half > 0.35 and min(even_zeros, odd_zeros) / half < 0.05:
            utf16_enc = "utf-16-le" if odd_zeros > even_zeros else "utf-16-be"
            try:
                even_len = len(sample) & ~1
                decoded = sample[:even_len].decode(utf16_enc)
                bad_ctrl = sum(1 for ch in decoded if ord(ch) < 32 and ch not in ("\r", "\n", "\t"))
                if decoded and (bad_ctrl / len(decoded)) < 0.02:
                    return False
            except UnicodeDecodeError:
                pass
        if nul_count / len(sample) > 0.01:
            return True
    ctrl = sum(1 for b in sample if b < 9 or (14 <= b < 32))
    return (ctrl / len(sample)) > 0.05


_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_CJK_PUNCT_RE = re.compile(r"[「」『』【】、。，！？…—：；（）《》\u3000]")
_COMMON_HAN_RE = re.compile(r"[\u4e00-\u9fff]")
_EXT_A_HAN_RE = re.compile(r"[\u3400-\u4dbf]")
_MOJIBAKE_HINT_RE = re.compile(r"[\uff61-\uff9f\ue000-\uf8ff]")


def _cjk_decode_score(text: str) -> int:
    """Score decoded text quality distinguishing genuine CP932 Japanese from GB18030 Chinese."""
    if not text:
        return -10**9
    sample = text[:8192]
    kana = len(_KANA_RE.findall(sample))
    punct = len(_CJK_PUNCT_RE.findall(sample))
    han = len(_COMMON_HAN_RE.findall(sample))
    ext_a = len(_EXT_A_HAN_RE.findall(sample))
    mojibake = len(_MOJIBAKE_HINT_RE.findall(sample))
    repl = sample.count("\ufffd")
    ctrl = sum(1 for ch in sample if ord(ch) < 32 and ch not in ("\r", "\n", "\t"))
    return kana * 6 + punct * 5 + han * 2 - ext_a * 3 - mojibake * 4 - repl * 50 - ctrl * 20


def decode_text_auto(data: bytes) -> Tuple[str, str]:
    """Decode script bytes accurately across UTF-8, UTF-16, CP932 (Shift-JIS), GB18030, Big5."""
    if data.startswith(b"\xff\xfe"):
        return data.decode("utf-16-le", errors="replace").lstrip("\ufeff"), "utf-16-le"
    if data.startswith(b"\xfe\xff"):
        return data.decode("utf-16-be", errors="replace").lstrip("\ufeff"), "utf-16-be"
    if data.startswith(b"\xef\xbb\xbf"):
        return data.decode("utf-8-sig", errors="replace"), "utf-8-sig"

    # Try UTF-8 strictly first
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass

    # Score CJK encodings first (much faster and far more accurate for Shift-JIS than chardet)
    best_text: Optional[str] = None
    best_enc = "utf-8"
    best_score = -(10**9)

    for cand in ("cp932", "gb18030", "big5"):
        try:
            decoded = data.decode(cand)
        except UnicodeDecodeError:
            continue
        score = _cjk_decode_score(decoded)
        if score > best_score:
            best_score = score
            best_text = decoded
            best_enc = cand

    if best_text is not None and best_score >= 0:
        return best_text, best_enc

    # Fallback to chardet for non-CJK or mixed encodings
    det = chardet.detect(data[:16384])
    enc = (det.get("encoding") or "").lower()
    for cand in (enc, "cp932", "gb18030", "utf-16-le", "latin-1"):
        if not cand:
            continue
        try:
            return data.decode(cand), cand
        except Exception:
            continue
    return data.decode("utf-8", errors="replace"), "utf-8"


# ---------------------------------------------------------------------------
# Safe Ren'Py .rpyc AST dialogue extractor (zero arbitrary code execution)
# ---------------------------------------------------------------------------

class _RpycStub:
    """Harmless inert placeholder for Ren'Py AST classes during sandboxed unpickling."""

    _rpyc_module: str = ""
    _rpyc_class: str = ""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self._args = args
        self.__dict__.update(kwargs)

    def __setstate__(self, state: Any) -> None:
        if isinstance(state, dict):
            self.__dict__.update(state)
        elif isinstance(state, tuple) and len(state) == 2 and isinstance(state[1], dict):
            self.__dict__.update(state[1])


_RPYC_STUB_CACHE: dict[tuple[str, str], type] = {}


def _get_rpyc_stub(module: str, name: str) -> type:
    key = (module, name)
    cls = _RPYC_STUB_CACHE.get(key)
    if cls is None:
        cls = type(name, (_RpycStub,), {"_rpyc_module": module, "_rpyc_class": name})
        _RPYC_STUB_CACHE[key] = cls
    return cls


def _safe_rpyc_codecs_encode(obj: Any, encoding: str = "latin1") -> bytes:
    if encoding.lower().replace("-", "") not in ("latin1", "iso88591", "utf8", "ascii"):
        raise pickle.UnpicklingError(f"Blocked codec in rpyc: {encoding}")
    return codecs.encode(obj, encoding)


class _SafeRpycUnpickler(pickle.Unpickler):
    """Sandboxed unpickler for compiled Ren'Py `.rpyc` ASTs."""

    _SAFE_GLOBALS = {
        ("_codecs", "encode"): _safe_rpyc_codecs_encode,
        ("__builtin__", "bytes"): bytes,
        ("builtins", "bytes"): bytes,
        ("__builtin__", "set"): set,
        ("builtins", "set"): set,
        ("__builtin__", "frozenset"): frozenset,
        ("builtins", "frozenset"): frozenset,
        ("collections", "OrderedDict"): dict,
    }

    def find_class(self, module: str, name: str) -> Any:
        allowed = self._SAFE_GLOBALS.get((module, name))
        if allowed is not None:
            return allowed
        if module == "renpy" or module.startswith("renpy.") or module == "store" or module.startswith("store."):
            return _get_rpyc_stub(module, name)
        raise pickle.UnpicklingError(f"Blocked unsafe global in rpyc: {module}.{name}")


def _extract_rpyc_ast_bytes(data: bytes) -> Optional[bytes]:
    """Extract zlib-decompressed AST pickle bytes from RENPY RPC2 or legacy .rpyc."""
    if data.startswith(b"RENPY RPC2"):
        pos = 10
        slots: dict[int, bytes] = {}
        while pos + 12 <= len(data):
            slot_id, start, length = struct.unpack_from("<III", data, pos)
            pos += 12
            if slot_id == 0:
                break
            if start + length <= len(data):
                slots[slot_id] = data[start : start + length]
        for preferred in (1, 2):
            if preferred in slots:
                try:
                    return zlib.decompress(slots[preferred])
                except zlib.error:
                    continue
        return None
    try:
        return zlib.decompress(data)
    except zlib.error:
        return None


def _parse_renpy_rpyc(data: bytes, source_file: str) -> List[DialogueLine]:
    raw_pickle = _extract_rpyc_ast_bytes(data)
    if not raw_pickle:
        return []
    try:
        root = _SafeRpycUnpickler(io.BytesIO(raw_pickle), encoding="latin1").load()
    except Exception:
        return []

    lines: List[DialogueLine] = []
    visited: Set[int] = set()

    def walk(obj: Any) -> None:
        if obj is None or isinstance(obj, (int, float, bool, str, bytes)):
            return
        oid = id(obj)
        if oid in visited:
            return
        visited.add(oid)

        if isinstance(obj, _RpycStub):
            cname = obj._rpyc_class
            d = obj.__dict__
            line_no = int(d.get("linenumber") or 0)
            if cname in ("Say", "TranslateSay"):
                what = d.get("what")
                who = d.get("who")
                if isinstance(what, str) and what.strip():
                    speaker = who.strip() if isinstance(who, str) else ""
                    lines.append(DialogueLine(speaker, what.strip(), source_file, line_no))
            elif cname == "TranslateString":
                new_text = d.get("new") or d.get("old")
                if isinstance(new_text, str) and new_text.strip():
                    lines.append(DialogueLine("", new_text.strip(), source_file, line_no))
            elif cname == "Menu":
                items = d.get("items")
                if isinstance(items, (list, tuple)):
                    for item in items:
                        if isinstance(item, (list, tuple)) and item:
                            caption = item[0]
                            if isinstance(caption, str) and caption.strip():
                                lines.append(DialogueLine("选项", caption.strip(), source_file, line_no))
                            if len(item) >= 3:
                                walk(item[2])
                    return

            for key in ("block", "entries", "stmts", "children", "next", "items"):
                if key in d:
                    walk(d[key])
            return

        if isinstance(obj, (list, tuple)):
            for item in obj:
                walk(item)
        elif isinstance(obj, dict):
            for val in obj.values():
                walk(val)

    walk(root)
    return lines


# ---------------------------------------------------------------------------
# KiriKiri binary .scn (PSB / MDF) dialogue string extractor
# ---------------------------------------------------------------------------

def _read_psb_int_array(data: bytes, offset: int) -> Optional[List[int]]:
    if offset >= len(data):
        return None
    t = data[offset]
    if not (0x0D <= t <= 0x10):
        return None
    cnt_bytes = t - 0x0C
    pos = offset + 1
    if pos + cnt_bytes + 1 > len(data):
        return None
    count = int.from_bytes(data[pos : pos + cnt_bytes], "little")
    pos += cnt_bytes
    elem_t = data[pos]
    pos += 1
    if not (0x0D <= elem_t <= 0x10):
        return None
    elem_bytes = elem_t - 0x0C
    if pos + count * elem_bytes > len(data):
        return None
    return [
        int.from_bytes(data[pos + i * elem_bytes : pos + (i + 1) * elem_bytes], "little")
        for i in range(count)
    ]


def _parse_kirikiri_psb(data: bytes, source_file: str) -> List[DialogueLine]:
    """Unwrap MDF/PSB binary scenario container and extract clean dialogue strings."""
    if data.startswith(b"mdf\x00") and len(data) > 8:
        try:
            data = zlib.decompress(data[8:])
        except zlib.error:
            return []

    if not data.startswith(b"PSB\x00") or len(data) < 28:
        return []

    _version, encrypt = struct.unpack_from("<HH", data, 4)
    if encrypt != 0:
        # Encrypted PSB header — cannot reliably extract strings without game key
        return []

    offset_strings, offset_strings_data = struct.unpack_from("<II", data, 16)
    str_offsets = _read_psb_int_array(data, offset_strings)
    if not str_offsets or offset_strings_data >= len(data):
        return []

    lines: List[DialogueLine] = []
    seen_order = 0
    for off in str_offsets:
        start = offset_strings_data + off
        if start >= len(data):
            continue
        end = data.find(b"\x00", start)
        if end == -1:
            end = len(data)
        raw_s = data[start:end]
        if not raw_s:
            continue
        try:
            s = raw_s.decode("utf-8").strip()
        except UnicodeDecodeError:
            continue
        if len(s) < 2 or _PSB_IDENT_RE.match(s):
            continue
        if _CJK_CHAR_RE.search(s):
            seen_order += 1
            m_spk = _KS_SPEAKER_RE.match(s)
            if m_spk:
                lines.append(DialogueLine(m_spk.group(1), m_spk.group(2), source_file, seen_order))
            else:
                lines.append(DialogueLine("", s, source_file, seen_order))
    return lines


# ---------------------------------------------------------------------------
# Text-based scenario parsers
# ---------------------------------------------------------------------------

def _parse_kirikiri_ks(text: str, source_file: str) -> List[DialogueLine]:
    lines: List[DialogueLine] = []
    current_speaker = ""
    for idx, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            current_speaker = ""
            continue
        if line.startswith((";", "*", "@", "//")):
            m_name = re.search(r'(?:name|speaker|cn)\s*=\s*"?([^"\s\]]+)"?', line)
            if m_name and line.startswith("@"):
                current_speaker = m_name.group(1)
            elif line.startswith(("@cm", "@er", "@ct", "@p")):
                current_speaker = ""
            continue

        # Check [nm t="Speaker"] inline tag
        m_tag_name = re.search(r'\[(?:nm|name|cn|speaker)\s+[^]]*?["=]([^"\]]+)["\]]', line)
        if m_tag_name:
            current_speaker = m_tag_name.group(1).strip()

        has_reset = bool(_KS_RESET_RE.search(line))
        # Preserve base text while stripping [ruby ...] and other control tags
        no_ruby = _KS_RUBY_RE.sub("", line)
        cleaned = _KS_TAG_RE.sub("", no_ruby).strip()
        if not cleaned:
            if has_reset:
                current_speaker = ""
            continue

        m_spk = _KS_SPEAKER_RE.match(cleaned)
        if m_spk:
            current_speaker = m_spk.group(1).strip()
            body = m_spk.group(2).strip()
            if body:
                lines.append(DialogueLine(current_speaker, body, source_file, idx))
        else:
            # Narration lines without quote marks after a reset should not inherit previous speaker
            speaker_for_line = current_speaker
            if speaker_for_line and not cleaned.startswith(("「", "『", "（", "(", '"', "“")):
                # Only keep inherited speaker if it was explicitly set on this line or line is quoted dialogue
                if not m_tag_name and lines and lines[-1].speaker == speaker_for_line and lines[-1].text.startswith(("「", "『")):
                    speaker_for_line = ""
                    current_speaker = ""
            lines.append(DialogueLine(speaker_for_line, cleaned, source_file, idx))

        if has_reset:
            current_speaker = ""
    return lines


def _parse_renpy_rpy(text: str, source_file: str) -> List[DialogueLine]:
    lines: List[DialogueLine] = []
    for idx, raw_line in enumerate(text.splitlines(), 1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith(
            (
                "#", "define ", "default ", "label ", "scene ", "show ", "hide ",
                "play ", "stop ", "jump ", "call ", "return", "init ", "screen ",
                "style ", "transform ",
            )
        ):
            continue
        m = _RENPY_DIALOGUE_RE.match(raw_line)
        if m:
            speaker = (m.group(1) or "").strip()
            body = m.group(2).replace('\\"', '"').replace("\\n", "\n").strip()
            if body:
                lines.append(DialogueLine(speaker, body, source_file, idx))
    return lines


def _parse_artemis_ast(text: str, source_file: str) -> List[DialogueLine]:
    lines: List[DialogueLine] = []
    current_speaker = ""
    for idx, raw_line in enumerate(text.splitlines(), 1):
        m_name = _ARTEMIS_NAME_RE.search(raw_line)
        if m_name:
            current_speaker = m_name.group(1).strip()
        m_txt = _ARTEMIS_TEXT_RE.search(raw_line)
        if m_txt:
            body = next((g for g in m_txt.groups() if g), "").strip()
            if body:
                lines.append(DialogueLine(current_speaker, body, source_file, idx))
    return lines


def _parse_rpgmaker_json(text: str, source_file: str) -> List[DialogueLine]:
    lines: List[DialogueLine] = []
    try:
        data = json.loads(text)
    except Exception:
        return lines

    seq = 0

    def emit(speaker: str, body: str) -> None:
        nonlocal seq
        seq += 1
        lines.append(DialogueLine(speaker, body, source_file, seq))

    def walk_commands(cmd_list: list) -> None:
        speaker = ""
        buf: List[str] = []
        scroll_buf: List[str] = []

        def flush_msg() -> None:
            if buf:
                emit(speaker, "\n".join(buf))
                buf.clear()

        def flush_scroll() -> None:
            if scroll_buf:
                emit("", "\n".join(scroll_buf))
                scroll_buf.clear()

        for cmd in cmd_list:
            if not isinstance(cmd, dict):
                continue
            code = cmd.get("code")
            params = cmd.get("parameters", [])
            if code == 101:
                flush_msg()
                flush_scroll()
                speaker = str(params[4]) if len(params) >= 5 and params[4] else ""
            elif code == 401 and params:
                buf.append(str(params[0]))
            elif code == 102 and params and isinstance(params[0], list):
                flush_msg()
                flush_scroll()
                choices = [str(c) for c in params[0] if str(c).strip()]
                if choices:
                    emit("选项", " / ".join(choices))
            elif code == 405 and params:
                flush_msg()
                scroll_buf.append(str(params[0]))
            else:
                flush_msg()
                flush_scroll()
        flush_msg()
        flush_scroll()

    if isinstance(data, dict) and "events" in data:
        for ev in data.get("events") or []:
            if not isinstance(ev, dict):
                continue
            for page in ev.get("pages") or []:
                if isinstance(page, dict) and isinstance(page.get("list"), list):
                    walk_commands(page["list"])
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and isinstance(item.get("list"), list):
                walk_commands(item["list"])
    return lines


def _parse_nscripter(text: str, source_file: str) -> List[DialogueLine]:
    lines: List[DialogueLine] = []
    for idx, raw_line in enumerate(text.splitlines(), 1):
        s = raw_line.strip()
        if not s or _NSCRIPT_CMD_RE.match(s):
            continue
        cleaned = s.rstrip("\\/@")
        if cleaned:
            m = _KS_SPEAKER_RE.match(cleaned)
            if m:
                lines.append(DialogueLine(m.group(1), m.group(2), source_file, idx))
            else:
                lines.append(DialogueLine("", cleaned, source_file, idx))
    return lines


def _parse_generic_text(text: str, source_file: str) -> List[DialogueLine]:
    lines: List[DialogueLine] = []
    for idx, raw_line in enumerate(text.splitlines(), 1):
        s = raw_line.strip()
        if not s or len(s) < 2 or s.startswith(("#", "//", ";", "/*")):
            continue
        if _CJK_CHAR_RE.search(s) or ('"' in s and len(s) < 500):
            m = _KS_SPEAKER_RE.match(s)
            if m:
                lines.append(DialogueLine(m.group(1), m.group(2), source_file, idx))
            else:
                lines.append(DialogueLine("", s, source_file, idx))
    return lines


def parse_script_bytes(data: bytes, filename: str) -> List[DialogueLine]:
    """Parse scenario script bytes into structured DialogueLine objects."""
    ext = Path(filename).suffix.lower()
    name_lower = Path(filename).name.lower()

    # 1. Code files & unsupported compiled binary bytecode: keep raw file, skip dialogue dump
    if ext in _SKIP_DIALOGUE_EXTS:
        return []

    # 2. Compiled Ren'Py .rpyc AST
    if ext == ".rpyc":
        return _parse_renpy_rpyc(data, filename)

    # 3. KiriKiri binary .scn (PSB / MDF)
    if data.startswith((b"PSB\x00", b"mdf\x00")):
        return _parse_kirikiri_psb(data, filename)

    # 4. Reject any other raw binary blobs before text decoding
    if _looks_binary(data):
        return []

    if ext == ".json":
        text, _ = decode_text_auto(data)
        return _parse_rpgmaker_json(text, filename)

    text, _ = decode_text_auto(data)
    if ext in (".ks", ".scn"):
        return _parse_kirikiri_ks(text, filename)
    if ext == ".rpy":
        return _parse_renpy_rpy(text, filename)
    if ext == ".ast":
        return _parse_artemis_ast(text, filename)
    if name_lower in ("nscript_decrypted.txt", "0.txt", "nscript.txt"):
        return _parse_nscripter(text, filename)

    return _parse_generic_text(text, filename)


def export_dialogues(dialogues: List[DialogueLine], output_dir: Path) -> Tuple[str, str]:
    """Export all parsed dialogues to both readable TXT and structured JSON."""
    script_dir = output_dir / "script"
    script_dir.mkdir(parents=True, exist_ok=True)
    txt_path = script_dir / "all_dialogues.txt"
    json_path = script_dir / "all_dialogues.json"

    txt_lines: List[str] = []
    last_source = None
    for d in dialogues:
        if d.source_file != last_source:
            txt_lines.append(f"\n========== {d.source_file} ==========")
            last_source = d.source_file
        if d.speaker:
            txt_lines.append(f"【{d.speaker}】{d.text}")
        else:
            txt_lines.append(d.text)

    txt_path.write_text("\n".join(txt_lines).strip() + "\n", encoding="utf-8")
    json_payload = [
        {
            "speaker": d.speaker,
            "text": d.text,
            "source_file": d.source_file,
            "line_number": d.line_number,
        }
        for d in dialogues
    ]
    json_path.write_text(json.dumps(json_payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(txt_path), str(json_path)
