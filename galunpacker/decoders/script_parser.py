"""Multi-engine Galgame scenario script parser & readable dialogue extractor."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import List, Tuple

import chardet

from galunpacker.core.models import DialogueLine

# Regex patterns for engine-specific scripts
_KS_TAG_RE = re.compile(r"\[[^\]]*\]")
_KS_SPEAKER_RE = re.compile(r"【([^】]+)】\s*(.*)")
_RENPY_DIALOGUE_RE = re.compile(r'^\s*(?:([A-Za-z0-9_]+)\s+)?"((?:[^"\\]|\\.)+)"\s*$')
_ARTEMIS_NAME_RE = re.compile(r'name\s*=\s*\{\s*"([^"]+)"')
_ARTEMIS_TEXT_RE = re.compile(r'ja\s*=\s*\{\s*\{\s*"([^"]+)"|zh\s*=\s*\{\s*\{\s*"([^"]+)"|text\s*=\s*"([^"]+)"')
_NSCRIPT_CMD_RE = re.compile(r"^\s*[a-zA-Z_;*!]")


def decode_text_auto(data: bytes) -> Tuple[str, str]:
    """Decode script bytes automatically across UTF-8, UTF-16LE/BE, Shift-JIS (cp932), GB18030."""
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

    # Try chardet hint, then common CJK Galgame encodings
    det = chardet.detect(data[:16384])
    enc = (det.get("encoding") or "").lower()
    candidates = []
    if enc:
        candidates.append(enc)
    candidates.extend(["cp932", "gb18030", "big5", "utf-16-le", "latin-1"])

    for cand in candidates:
        try:
            return data.decode(cand), cand
        except Exception:
            continue
    return data.decode("utf-8", errors="replace"), "utf-8"


def _parse_kirikiri_ks(text: str, source_file: str) -> List[DialogueLine]:
    lines: List[DialogueLine] = []
    current_speaker = ""
    for idx, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line or line.startswith((";", "*", "@", "//")):
            # Check @nm / @name style speaker macros
            m_name = re.search(r'(?:name|speaker|cn)\s*=\s*"?([^"\s\]]+)"?', line)
            if m_name and line.startswith("@"):
                current_speaker = m_name.group(1)
            continue

        # Check [nm t="Speaker"] inline tag
        m_tag_name = re.search(r'\[(?:nm|name|cn|speaker)\s+[^]]*?["=]([^"\]]+)["\]]', line)
        if m_tag_name:
            current_speaker = m_tag_name.group(1).strip()

        cleaned = _KS_TAG_RE.sub("", line).strip()
        if not cleaned:
            continue

        m_spk = _KS_SPEAKER_RE.match(cleaned)
        if m_spk:
            current_speaker = m_spk.group(1).strip()
            body = m_spk.group(2).strip()
            if body:
                lines.append(DialogueLine(current_speaker, body, source_file, idx))
        else:
            lines.append(DialogueLine(current_speaker, cleaned, source_file, idx))
    return lines


def _parse_renpy_rpy(text: str, source_file: str) -> List[DialogueLine]:
    lines: List[DialogueLine] = []
    for idx, raw_line in enumerate(text.splitlines(), 1):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith(("#", "define ", "default ", "label ", "scene ", "show ", "hide ", "play ", "stop ", "jump ", "call ", "return", "init ", "screen ", "style ", "transform ")):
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

    def walk_commands(cmd_list: list) -> None:
        speaker = ""
        buf: List[str] = []
        for cmd in cmd_list:
            if not isinstance(cmd, dict):
                continue
            code = cmd.get("code")
            params = cmd.get("parameters", [])
            if code == 101:
                if buf:
                    lines.append(DialogueLine(speaker, "\n".join(buf), source_file, 0))
                    buf.clear()
                speaker = str(params[4]) if len(params) >= 5 and params[4] else ""
            elif code == 401 and params:
                buf.append(str(params[0]))
            else:
                if buf:
                    lines.append(DialogueLine(speaker, "\n".join(buf), source_file, 0))
                    buf.clear()
        if buf:
            lines.append(DialogueLine(speaker, "\n".join(buf), source_file, 0))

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
        # Keep lines that contain CJK characters or quoted dialogue
        if re.search(r"[\u3040-\u30ff\u3400-\u9fff]", s) or ('"' in s and len(s) < 500):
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
