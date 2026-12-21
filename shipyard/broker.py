"""Bridge for commissioning and launching Shipbroker (ship.v1) packages in Shipyard."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import math
import os
import posixpath
import re
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

from .adapters import scrubbed_env
from .compatibility import derive_tags, derive_tags_with_metadata, validate_tags
from .config import render_default_config
from .logbook import Logbook

SHIP_SCHEMA_ID = "https://futr.work/shipbroker/spec/schemas/ship.v1.schema.json"
REQUIRED_SECTIONS = ("hull", "bridge", "engine_room", "rudder", "rigging", "cargo", "logbook", "sea_trials")
_MAX_MANIFEST_BYTES = 2 * 1024 * 1024
_MAX_YAML_DEPTH = 64
_VALID_SHIP_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SECRET_OUTPUT_RE = re.compile(
    r"(?:ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|sk-[A-Za-z0-9_-]{16,}|-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----)"
)
_CTRL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u2028\u2029]")
_NON_ASCII_WS_RE = re.compile(r"[\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]")
_INVISIBLE_KEY_RE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")

_NON_FINITE_RE = re.compile(r"^[+-]?(?:\.inf|\.nan)$", re.IGNORECASE)
_BLOCK_SCALAR_HEADER_RE = re.compile(r"^([|>])(?:([+-])([1-9])?|([1-9])([+-])?)?$")
_SIMPLE_ESCAPES = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "b": "\b",
    "f": "\f",
    "a": "\a",
    "v": "\v",
    "e": "\x1b",
    "0": "\x00",
    " ": " ",
    "N": "\u0085",
    "_": "\u00a0",
    "L": "\u2028",
    "P": "\u2029",
}


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"non-finite numeric literal is not allowed: {token}")


def _parse_finite_float(token: str) -> float:
    num = float(token)
    if not math.isfinite(num):
        raise ValueError(f"non-finite numeric literal is not allowed: {token}")
    return num


def _strict_json_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, val in pairs:
        if key in out:
            raise ValueError(f"duplicate JSON/YAML mapping key: {key!r}")
        out[key] = val
    return out


def _reject_surrogates(value: Any, depth: int = 0) -> Any:
    if depth > _MAX_YAML_DEPTH:
        raise ValueError("YAML nesting depth exceeds limit")
    if isinstance(value, str):
        for ch in value:
            if 0xD800 <= ord(ch) <= 0xDFFF:
                raise ValueError("unpaired unicode surrogate is not allowed")
        return value
    if isinstance(value, list):
        for item in value:
            _reject_surrogates(item, depth + 1)
        return value
    if isinstance(value, dict):
        for k, v in value.items():
            _reject_surrogates(k, depth + 1)
            _reject_surrogates(v, depth + 1)
        return value
    return value


def _strict_json_loads(raw: str) -> Any:
    data = json.loads(
        raw,
        parse_constant=_reject_non_finite,
        parse_float=_parse_finite_float,
        object_pairs_hook=_strict_json_object_pairs,
    )
    return _reject_surrogates(data)


def _check_trailing_comment(trailing: str, context: str) -> None:
    if not trailing.strip():
        return
    if not trailing[0].isspace() or not trailing.lstrip(" \t").startswith("#"):
        raise ValueError(f"unexpected content after {context}: {trailing.strip()}")


def _decode_double_quoted(inner: str) -> str:
    out: list[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        if i + 1 >= n:
            raise ValueError("unterminated escape sequence in double-quoted string")
        esc = inner[i + 1]
        if esc in _SIMPLE_ESCAPES:
            out.append(_SIMPLE_ESCAPES[esc])
            i += 2
        elif esc == "x":
            hex_part = inner[i + 2 : i + 4]
            if len(hex_part) != 2 or not re.fullmatch(r"[0-9a-fA-F]{2}", hex_part):
                raise ValueError(f"invalid \\x escape in double-quoted string: \\x{hex_part}")
            out.append(chr(int(hex_part, 16)))
            i += 4
        elif esc == "u":
            hex_part = inner[i + 2 : i + 6]
            if len(hex_part) != 4 or not re.fullmatch(r"[0-9a-fA-F]{4}", hex_part):
                raise ValueError(f"invalid \\u escape in double-quoted string: \\u{hex_part}")
            cp = int(hex_part, 16)
            if 0xD800 <= cp <= 0xDBFF:
                if inner[i + 6 : i + 8] != "\\u":
                    raise ValueError("unpaired high surrogate in double-quoted string")
                low_hex = inner[i + 8 : i + 12]
                if len(low_hex) != 4 or not re.fullmatch(r"[0-9a-fA-F]{4}", low_hex):
                    raise ValueError("invalid low surrogate escape in double-quoted string")
                low = int(low_hex, 16)
                if not (0xDC00 <= low <= 0xDFFF):
                    raise ValueError("unpaired high surrogate in double-quoted string")
                cp = 0x10000 + ((cp - 0xD800) << 10) + (low - 0xDC00)
                i += 12
            elif 0xDC00 <= cp <= 0xDFFF:
                raise ValueError("unpaired low surrogate in double-quoted string")
            else:
                i += 6
            out.append(chr(cp))
        elif esc == "U":
            hex_part = inner[i + 2 : i + 10]
            if len(hex_part) != 8 or not re.fullmatch(r"[0-9a-fA-F]{8}", hex_part):
                raise ValueError(f"invalid \\U escape in double-quoted string: \\U{hex_part}")
            cp = int(hex_part, 16)
            if cp > 0x10FFFF or 0xD800 <= cp <= 0xDFFF:
                raise ValueError(f"invalid unicode codepoint in \\U escape: \\U{hex_part}")
            out.append(chr(cp))
            i += 10
        else:
            raise ValueError(f"unsupported escape sequence in double-quoted string: \\{esc}")
    return "".join(out)


def _read_regular_text(path: Path, limit: int = _MAX_MANIFEST_BYTES) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = -1
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{path.name} must be a regular file")
        if info.st_size > limit:
            raise ValueError(f"{path.name} exceeds size limit")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(limit + 1)
    except OSError as exc:
        raise ValueError(f"unable to read {path.name}: {exc}") from exc
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
    if len(raw) > limit:
        raise ValueError(f"{path.name} exceeds size limit")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{path.name} must be valid UTF-8: {exc}") from exc


def _split_flow(inner: str) -> list[str]:
    parts: list[str] = []
    buf: list[str] = []
    stack: list[str] = []
    sq = dq = esc = False
    token_start = True
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if esc:
            buf.append(ch)
            esc = False
            i += 1
            continue
        if ch == "\\" and dq:
            buf.append(ch)
            esc = True
            i += 1
            continue
        if sq:
            if ch == "'":
                if i + 1 < n and inner[i + 1] == "'":
                    buf.append("''")
                    i += 2
                    continue
                sq = False
            buf.append(ch)
            i += 1
            continue
        if dq:
            if ch == '"':
                dq = False
            buf.append(ch)
            i += 1
            continue
        if ch == "'" and token_start:
            sq = True
            token_start = False
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and token_start:
            dq = True
            token_start = False
            buf.append(ch)
            i += 1
            continue
        if ch == "[":
            stack.append("]")
            token_start = True
        elif ch == "{":
            stack.append("}")
            token_start = True
        elif ch in "]}":
            if not stack or stack[-1] != ch:
                raise ValueError(f"mismatched closing delimiter {ch!r} in flow collection: {inner}")
            stack.pop()
            token_start = False
        elif ch == "," and not stack:
            item = "".join(buf).strip()
            if not item:
                raise ValueError(f"empty element in flow collection: {inner}")
            parts.append(item)
            buf = []
            token_start = True
            i += 1
            continue
        elif ch in ":,":
            token_start = True
        elif not ch.isspace():
            token_start = False
        buf.append(ch)
        i += 1
    if sq or dq or stack:
        raise ValueError(f"unterminated flow collection: {inner}")
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_scalar(raw: str, depth: int = 0) -> Any:
    if depth > _MAX_YAML_DEPTH:
        raise ValueError("YAML nesting depth exceeds limit")
    val = raw.strip()
    if val == "":
        return ""
    if val.startswith('"'):
        if len(val) < 2 or not val.endswith('"') or _find_closing_dquote(val, 1) != len(val) - 1:
            raise ValueError(f"invalid double-quoted scalar: {val}")
        return _decode_double_quoted(val[1:-1])
    if val.startswith("'"):
        if len(val) < 2 or not val.endswith("'") or _find_closing_squote(val, 1) != len(val) - 1:
            raise ValueError(f"invalid single-quoted scalar: {val}")
        return val[1:-1].replace("''", "'")
    if val in ("true", "True", "TRUE"):
        return True
    if val in ("false", "False", "FALSE"):
        return False
    if val in ("null", "Null", "NULL", "None", "~"):
        return None
    if _NON_FINITE_RE.fullmatch(val):
        raise ValueError(f"non-finite YAML scalar is not allowed: {val}")
    if val[0] in ("&", "*", "!"):
        raise ValueError(f"unsupported YAML feature (anchor/alias/tag): {val}")
    if val.startswith("["):
        if len(val) < 2 or not val.endswith("]"):
            raise ValueError(f"invalid flow sequence: {val}")
        _, flow_stack, _, _, _, _, end_pos = _scan_flow_line(val, [], False, False, False, True)
        if flow_stack or end_pos != len(val):
            raise ValueError(f"invalid flow sequence: {val}")
        try:
            return _strict_json_loads(val)
        except json.JSONDecodeError:
            inner = val[1:-1].strip()
            return [_parse_scalar(x, depth + 1) for x in _split_flow(inner)] if inner else []
    if val.startswith("{"):
        if len(val) < 2 or not val.endswith("}"):
            raise ValueError(f"invalid flow mapping: {val}")
        _, flow_stack, _, _, _, _, end_pos = _scan_flow_line(val, [], False, False, False, True)
        if flow_stack or end_pos != len(val):
            raise ValueError(f"invalid flow mapping: {val}")
        try:
            return _strict_json_loads(val)
        except json.JSONDecodeError:
            inner = val[1:-1].strip()
            out: dict[str, Any] = {}
            if inner:
                for pair in _split_flow(inner):
                    split = _split_mapping_key(pair)
                    if split is None:
                        raise ValueError(f"invalid flow mapping entry: {pair}")
                    k, v = split
                    if k in out:
                        raise ValueError(f"duplicate YAML mapping key: {k!r}")
                    out[k] = _parse_scalar(v, depth + 1) if v != "" else None
            return out
    if re.fullmatch(r"[+-]?0[0-9]+", val):
        raise ValueError(f"ambiguous leading-zero integer literal is not allowed: {val}")
    if re.fullmatch(r"[+-]?[0-9]+", val):
        return int(val)
    if re.fullmatch(r"[+-]?(?:(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?|[0-9]+[eE][+-]?[0-9]+)", val):
        num = float(val)
        if not math.isfinite(num):
            raise ValueError(f"non-finite YAML float: {val}")
        return num
    return val


def _strip_comment(line: str) -> str:
    sq = dq = esc = False
    for idx, ch in enumerate(line):
        if esc:
            esc = False
            continue
        if ch == "\\" and dq:
            esc = True
            continue
        if ch == "'" and not dq:
            sq = not sq
        elif ch == '"' and not sq:
            dq = not dq
        elif ch == "#" and not sq and not dq and (idx == 0 or line[idx - 1].isspace()):
            return line[:idx].rstrip()
    return line.rstrip()


def _strip_plain_comment(line: str) -> tuple[str, bool]:
    for idx, ch in enumerate(line):
        if ch == "#" and (idx == 0 or line[idx - 1].isspace()):
            return line[:idx].rstrip(), True
    return line.rstrip(), False


def _find_closing_dquote(text: str, start: int) -> int:
    esc = False
    for idx in range(start, len(text)):
        ch = text[idx]
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
        elif ch == '"':
            return idx
    return -1


def _find_closing_squote(text: str, start: int) -> int:
    idx = start
    n = len(text)
    while idx < n:
        if text[idx] == "'":
            if idx + 1 < n and text[idx + 1] == "'":
                idx += 2
                continue
            return idx
        idx += 1
    return -1


def _is_trivia(text: str) -> bool:
    return not text or text.startswith("#")


def _skip_trivia(lines: list[tuple[int, str]], idx: int) -> int:
    while idx < len(lines) and _is_trivia(lines[idx][1]):
        idx += 1
    return idx


def _is_doc_start(indent: int, text: str) -> bool:
    return indent == 0 and _strip_plain_comment(text)[0] == "---"


def _is_doc_end(indent: int, text: str) -> bool:
    return indent == 0 and _strip_plain_comment(text)[0] == "..."


def _is_doc_marker(indent: int, text: str) -> bool:
    return _is_doc_start(indent, text) or _is_doc_end(indent, text)


def _is_seq_line(text: str) -> bool:
    return text == "-" or text.startswith(("- ", "-\t"))


def _split_mapping_key(text: str) -> tuple[str, str] | None:
    if not text:
        return None
    if text[0] == '"':
        close = _find_closing_dquote(text, 1)
        if close == -1:
            return None
        j = close + 1
        while j < len(text) and text[j] in (" ", "\t"):
            j += 1
        if j < len(text) and text[j] == ":":
            return _decode_double_quoted(text[1:close]), text[j + 1 :].lstrip(" \t")
        return None
    if text[0] == "'":
        close = _find_closing_squote(text, 1)
        if close == -1:
            return None
        j = close + 1
        while j < len(text) and text[j] in (" ", "\t"):
            j += 1
        if j < len(text) and text[j] == ":":
            return text[1:close].replace("''", "'"), text[j + 1 :].lstrip(" \t")
        return None
    if text[0] in "[{":
        return None
    for idx, ch in enumerate(text):
        if ch == "#" and (idx == 0 or text[idx - 1].isspace()):
            return None
        if ch == ":" and (idx + 1 == len(text) or text[idx + 1] in (" ", "\t")):
            key = text[:idx].strip(" \t")
            if not key:
                return None
            if _NON_ASCII_WS_RE.search(key):
                raise ValueError(f"non-ASCII whitespace is not allowed in plain YAML key: {key!r}")
            if _INVISIBLE_KEY_RE.search(key):
                raise ValueError(f"invisible or bidi characters are not allowed in plain YAML key: {key!r}")
            if key == "<<":
                raise ValueError("YAML merge keys ('<<') are not supported")
            if key[0] in ("&", "*", "!"):
                raise ValueError(f"unsupported YAML feature in mapping key: {key!r}")
            return key, text[idx + 1 :].lstrip(" \t")
    return None


def _split_trailing_escape(segment: str) -> tuple[str, bool]:
    bs_count = 0
    pos = len(segment) - 1
    while pos >= 0 and segment[pos] == "\\":
        bs_count += 1
        pos -= 1
    if bs_count % 2 == 1:
        return segment[:-1], True
    end = len(segment)
    while end > 0 and segment[end - 1] in (" ", "\t"):
        j = end - 1
        bs = 0
        while j > 0 and segment[j - 1] == "\\":
            bs += 1
            j -= 1
        if bs % 2 == 1:
            break
        end -= 1
    return segment[:end], False


def _parse_block_scalar(lines: list[tuple[int, str]], idx: int, parent_indent: int, header: str) -> tuple[str, int]:
    match = _BLOCK_SCALAR_HEADER_RE.fullmatch(header)
    if match is None:
        raise ValueError(f"invalid block scalar header: {header}")
    style = match.group(1)
    chomp = match.group(2) or match.group(5) or "clip"
    explicit_str = match.group(3) or match.group(4)
    block_indent = (max(parent_indent, 0) + int(explicit_str)) if explicit_str else None

    entries: list[tuple[bool, int, str]] = []
    while idx < len(lines):
        line_indent, line_text = lines[idx]
        if line_text == "":
            entries.append((True, line_indent, ""))
            idx += 1
            continue
        if _is_doc_marker(line_indent, line_text):
            break
        if block_indent is None:
            if line_indent <= parent_indent:
                break
            block_indent = line_indent
        elif line_indent < block_indent:
            break
        entries.append((False, line_indent, line_text))
        idx += 1

    last_content = -1
    for pos, (is_blank, _, _) in enumerate(entries):
        if not is_blank:
            last_content = pos
    if last_content == -1:
        return ("\n" * len(entries) if chomp == "+" else ""), idx

    trailing_blanks = len(entries) - (last_content + 1)
    assert block_indent is not None
    content_lines = [
        "" if is_blank else (" " * (li - block_indent) + lt)
        for is_blank, li, lt in entries[: last_content + 1]
    ]

    if style == "|":
        body = "\n".join(content_lines)
    else:
        chunks: list[str] = []
        i = 0
        n = len(content_lines)
        while i < n:
            line = content_lines[i]
            if line == "":
                chunks.append("\n")
                i += 1
                continue
            more_indented = line[0] in (" ", "\t")
            chunks.append(line)
            blanks = 0
            j = i + 1
            while j < n and content_lines[j] == "":
                blanks += 1
                j += 1
            if j < n:
                next_more_indented = content_lines[j][0] in (" ", "\t")
                if more_indented or next_more_indented:
                    chunks.append("\n" * (1 + blanks))
                elif blanks == 0:
                    chunks.append(" ")
                else:
                    chunks.append("\n" * blanks)
            i = j
        body = "".join(chunks)

    if chomp == "-":
        return body, idx
    if chomp == "+":
        return body + "\n" * (1 + trailing_blanks), idx
    return body + "\n", idx


def _parse_double_quoted(lines: list[tuple[int, str]], idx: int, parent_indent: int, first_rest: str) -> tuple[str, int]:
    close = _find_closing_dquote(first_rest, 1)
    if close != -1:
        _check_trailing_comment(first_rest[close + 1 :], "double-quoted string")
        return _decode_double_quoted(first_rest[1:close]), idx

    parts: list[str] = []
    frag, escaped_nl = _split_trailing_escape(first_rest[1:])
    parts.append(frag)
    while True:
        blanks = 0
        while idx < len(lines) and lines[idx][1] == "":
            blanks += 1
            idx += 1
        if idx >= len(lines):
            raise ValueError("unterminated double-quoted string")
        line_indent, line_text = lines[idx]
        if _is_doc_marker(line_indent, line_text):
            raise ValueError("unterminated double-quoted string before document marker")
        if line_indent <= parent_indent:
            raise ValueError("unterminated double-quoted string")
        idx += 1
        if blanks > 0:
            parts.append("\\n" * blanks)
        elif not escaped_nl:
            parts.append(" ")
        close = _find_closing_dquote(line_text, 0)
        if close != -1:
            _check_trailing_comment(line_text[close + 1 :], "double-quoted string")
            parts.append(line_text[:close])
            return _decode_double_quoted("".join(parts)), idx
        frag, escaped_nl = _split_trailing_escape(line_text)
        parts.append(frag)


def _parse_single_quoted(lines: list[tuple[int, str]], idx: int, parent_indent: int, first_rest: str) -> tuple[str, int]:
    close = _find_closing_squote(first_rest, 1)
    if close != -1:
        _check_trailing_comment(first_rest[close + 1 :], "single-quoted string")
        return first_rest[1:close].replace("''", "'"), idx

    parts: list[str] = [first_rest[1:].rstrip(" \t")]
    while True:
        blanks = 0
        while idx < len(lines) and lines[idx][1] == "":
            blanks += 1
            idx += 1
        if idx >= len(lines):
            raise ValueError("unterminated single-quoted string")
        line_indent, line_text = lines[idx]
        if _is_doc_marker(line_indent, line_text):
            raise ValueError("unterminated single-quoted string before document marker")
        if line_indent <= parent_indent:
            raise ValueError("unterminated single-quoted string")
        idx += 1
        if blanks > 0:
            parts.append("\n" * blanks)
        else:
            parts.append(" ")
        close = _find_closing_squote(line_text, 0)
        if close != -1:
            _check_trailing_comment(line_text[close + 1 :], "single-quoted string")
            parts.append(line_text[:close])
            return "".join(parts).replace("''", "'"), idx
        parts.append(line_text.rstrip(" \t"))


def _scan_flow_line(
    text: str,
    stack: list[str],
    sq: bool,
    dq: bool,
    esc: bool,
    token_start: bool,
) -> tuple[str, list[str], bool, bool, bool, bool, int]:
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if esc:
            esc = False
            i += 1
            continue
        if ch == "\\" and dq:
            esc = True
            i += 1
            continue
        if sq:
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                sq = False
            i += 1
            continue
        if dq:
            if ch == '"':
                dq = False
            i += 1
            continue
        if ch == "#" and (i == 0 or text[i - 1].isspace()):
            return text[:i].rstrip(), stack, sq, dq, esc, token_start, -1
        if ch == "'" and token_start:
            sq = True
            token_start = False
        elif ch == '"' and token_start:
            dq = True
            token_start = False
        elif ch == "[":
            stack.append("]")
            token_start = True
        elif ch == "{":
            stack.append("}")
            token_start = True
        elif ch in "]}":
            if not stack or stack[-1] != ch:
                raise ValueError(f"mismatched closing delimiter {ch!r} in flow collection: {text}")
            stack.pop()
            token_start = False
            if not stack:
                return text[: i + 1], stack, sq, dq, esc, token_start, i + 1
        elif ch in ",:":
            token_start = True
        elif not ch.isspace():
            token_start = False
        i += 1
    return (text if dq else text.rstrip()), stack, sq, dq, esc, token_start, -1


def _parse_flow_collection(lines: list[tuple[int, str]], idx: int, parent_indent: int, first_rest: str) -> tuple[Any, int]:
    stack: list[str] = []
    chunk, stack, sq, dq, esc, token_start, end_pos = _scan_flow_line(first_rest, stack, False, False, False, True)
    if not stack and end_pos != -1:
        _check_trailing_comment(first_rest[end_pos:], "flow collection")
        return _parse_scalar(chunk), idx

    escaped_nl = False
    if dq:
        chunk, escaped_nl = _split_trailing_escape(chunk)
        esc = False
    chunks = [chunk]
    while stack:
        idx = _skip_trivia(lines, idx)
        if idx >= len(lines):
            raise ValueError("unterminated flow collection")
        line_indent, line_text = lines[idx]
        if _is_doc_marker(line_indent, line_text):
            raise ValueError("unterminated flow collection before document marker")
        if line_indent < parent_indent:
            raise ValueError("unterminated flow collection")
        idx += 1
        chunk, stack, sq, dq, esc, token_start, end_pos = _scan_flow_line(
            line_text, stack, sq, dq, esc, token_start
        )
        next_escaped_nl = False
        if dq and end_pos == -1:
            chunk, next_escaped_nl = _split_trailing_escape(chunk)
            esc = False
        if not escaped_nl:
            chunks.append(" ")
        chunks.append(chunk)
        escaped_nl = next_escaped_nl
        if not stack and end_pos != -1:
            _check_trailing_comment(line_text[end_pos:], "flow collection")
            break
    return _parse_scalar("".join(chunks)), idx


def _parse_plain_scalar(lines: list[tuple[int, str]], idx: int, parent_indent: int, first_rest: str) -> tuple[Any, int]:
    first_clean, had_comment = _strip_plain_comment(first_rest)
    parts = [first_clean]
    if not had_comment:
        while True:
            look = idx
            blanks = 0
            while look < len(lines) and lines[look][1] == "":
                blanks += 1
                look += 1
            if look >= len(lines):
                break
            line_indent, line_text = lines[look]
            if line_text.startswith("#") or _is_doc_marker(line_indent, line_text):
                break
            if line_indent <= parent_indent:
                break
            if (
                _is_seq_line(line_text)
                or line_text == ":"
                or line_text.startswith((": ", ":\t"))
                or _split_mapping_key(line_text) is not None
            ):
                raise ValueError(f"invalid continuation in plain scalar: {line_text}")
            clean, line_had_comment = _strip_plain_comment(line_text)
            if blanks > 0:
                parts.append("\n" * blanks + clean)
            else:
                parts.append(" " + clean)
            idx = look + 1
            if line_had_comment:
                break
    combined = "".join(parts)
    if len(parts) > 1:
        return combined, idx
    return _parse_scalar(combined), idx


def _parse_value(lines: list[tuple[int, str]], idx: int, parent_indent: int, raw_rest: str) -> tuple[Any, int]:
    if raw_rest[0] in "|>":
        head, _ = _strip_plain_comment(raw_rest)
        return _parse_block_scalar(lines, idx, parent_indent, head)
    if raw_rest.startswith('"'):
        return _parse_double_quoted(lines, idx, parent_indent, raw_rest)
    if raw_rest.startswith("'"):
        return _parse_single_quoted(lines, idx, parent_indent, raw_rest)
    if raw_rest[0] in "[{":
        return _parse_flow_collection(lines, idx, parent_indent, raw_rest)
    return _parse_plain_scalar(lines, idx, parent_indent, raw_rest)


def _parse_mapping_value(
    lines: list[tuple[int, str]], idx: int, key_col: int, raw_rest: str, depth: int = 0
) -> tuple[Any, int]:
    if depth > _MAX_YAML_DEPTH:
        raise ValueError("YAML nesting depth exceeds limit")
    if raw_rest and not raw_rest.startswith("#"):
        return _parse_value(lines, idx, key_col, raw_rest)
    next_idx = _skip_trivia(lines, idx)
    if next_idx >= len(lines):
        return None, next_idx
    next_indent, next_text = lines[next_idx]
    if _is_doc_marker(next_indent, next_text):
        return None, next_idx
    if next_indent >= key_col and _is_seq_line(next_text):
        return _parse_sequence(lines, next_idx, next_indent, depth=depth + 1)
    if next_indent > key_col:
        return _parse_yaml(lines, next_idx, next_indent, parent_indent=key_col, depth=depth + 1)
    return None, next_idx


def _parse_mapping(
    lines: list[tuple[int, str]],
    start: int,
    base: int,
    target: dict[str, Any] | None = None,
    depth: int = 0,
) -> tuple[dict[str, Any], int]:
    if depth > _MAX_YAML_DEPTH:
        raise ValueError("YAML nesting depth exceeds limit")
    mapping: dict[str, Any] = target if target is not None else {}
    idx = _skip_trivia(lines, start)
    while idx < len(lines):
        indent, text = lines[idx]
        if _is_doc_marker(indent, text):
            break
        if indent < base:
            break
        if indent > base:
            raise ValueError(f"unexpected indentation ({indent} > {base}) at: {text}")
        if _is_seq_line(text):
            raise ValueError(f"unexpected sequence item in mapping at: {text}")
        split = _split_mapping_key(text)
        if split is None:
            raise ValueError(f"expected key: value at {text}")
        key, raw_rest = split
        if key in mapping:
            raise ValueError(f"duplicate YAML mapping key: {key!r}")
        idx += 1
        val, idx = _parse_mapping_value(lines, idx, base, raw_rest, depth=depth + 1)
        mapping[key] = val
        idx = _skip_trivia(lines, idx)
    return mapping, idx


def _parse_seq_item(
    lines: list[tuple[int, str]], idx: int, item_indent: int, item_text: str, depth: int = 0
) -> tuple[Any, int]:
    if depth > _MAX_YAML_DEPTH:
        raise ValueError("YAML nesting depth exceeds limit")
    after_dash = item_text[1:]
    stripped = after_dash.lstrip(" \t")
    content_col = item_indent + 1 + (len(after_dash) - len(stripped))
    if not stripped or stripped.startswith("#"):
        next_idx = _skip_trivia(lines, idx)
        if next_idx >= len(lines):
            return None, next_idx
        next_indent, next_text = lines[next_idx]
        if _is_doc_marker(next_indent, next_text) or next_indent <= item_indent:
            return None, next_idx
        return _parse_yaml(lines, next_idx, next_indent, parent_indent=item_indent, depth=depth + 1)
    if _is_seq_line(stripped):
        first_inner, idx = _parse_seq_item(lines, idx, content_col, stripped, depth=depth + 1)
        inner_items: list[Any] = [first_inner]
        idx = _skip_trivia(lines, idx)
        while idx < len(lines):
            ni, nt = lines[idx]
            if _is_doc_marker(ni, nt) or ni < content_col:
                break
            if ni > content_col:
                raise ValueError(f"unexpected indentation ({ni} > {content_col}) in nested sequence at: {nt}")
            if not _is_seq_line(nt):
                break
            idx += 1
            sub_item, idx = _parse_seq_item(lines, idx, ni, nt, depth=depth + 1)
            inner_items.append(sub_item)
            idx = _skip_trivia(lines, idx)
        return inner_items, idx
    split = _split_mapping_key(stripped)
    if split is not None:
        k, raw_rest = split
        item: dict[str, Any] = {}
        val, idx = _parse_mapping_value(lines, idx, content_col, raw_rest, depth=depth + 1)
        item[k] = val
        idx = _skip_trivia(lines, idx)
        if idx < len(lines):
            ni, nt = lines[idx]
            if not _is_doc_marker(ni, nt):
                if ni == content_col and not _is_seq_line(nt):
                    item, idx = _parse_mapping(lines, idx, content_col, target=item, depth=depth + 1)
                elif ni > item_indent:
                    raise ValueError(f"unexpected indentation ({ni}) in sequence mapping at: {nt}")
        return item, idx
    return _parse_value(lines, idx, item_indent, stripped)


def _parse_sequence(
    lines: list[tuple[int, str]], start: int, base: int, depth: int = 0
) -> tuple[list[Any], int]:
    if depth > _MAX_YAML_DEPTH:
        raise ValueError("YAML nesting depth exceeds limit")
    items: list[Any] = []
    idx = _skip_trivia(lines, start)
    while idx < len(lines):
        indent, text = lines[idx]
        if _is_doc_marker(indent, text):
            break
        if indent < base:
            break
        if indent > base:
            raise ValueError(f"unexpected indentation ({indent} > {base}) in sequence at: {text}")
        if not _is_seq_line(text):
            break
        idx += 1
        item, idx = _parse_seq_item(lines, idx, indent, text, depth=depth + 1)
        items.append(item)
        idx = _skip_trivia(lines, idx)
    return items, idx


def _parse_yaml(
    lines: list[tuple[int, str]],
    start: int,
    base: int,
    parent_indent: int | None = None,
    depth: int = 0,
) -> tuple[Any, int]:
    if depth > _MAX_YAML_DEPTH:
        raise ValueError("YAML nesting depth exceeds limit")
    idx = _skip_trivia(lines, start)
    if idx >= len(lines):
        return {}, idx
    indent, text = lines[idx]
    if _is_doc_marker(indent, text):
        return {}, idx
    if _is_seq_line(text):
        return _parse_sequence(lines, idx, indent, depth=depth + 1)
    if _split_mapping_key(text) is not None:
        return _parse_mapping(lines, idx, indent, depth=depth + 1)
    eff_parent = parent_indent if parent_indent is not None else (base - 1)
    return _parse_value(lines, idx + 1, eff_parent, text)


def _parse_yaml_document(raw: str) -> Any:
    if raw.startswith("\ufeff"):
        raw = raw[1:]
    if "\ufeff" in raw:
        raise ValueError("embedded BOM (U+FEFF) is not allowed in YAML")
    if _CTRL_CHAR_RE.search(raw):
        raise ValueError("control characters (including NUL, C1, and line/paragraph separators) are not allowed in YAML")
    parsed: list[tuple[int, str]] = []
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    if normalized.endswith("\n"):
        normalized = normalized[:-1]
    raw_lines = normalized.split("\n") if normalized else []
    for lineno, raw_line in enumerate(raw_lines, start=1):
        stripped = raw_line.lstrip(" ")
        indent = len(raw_line) - len(stripped)
        if stripped.startswith("\t"):
            raise ValueError(f"tab indentation is not allowed in YAML (line {lineno})")
        if not stripped:
            parsed.append((0, ""))
        else:
            parsed.append((indent, stripped))
    idx = _skip_trivia(parsed, 0)
    if idx < len(parsed) and _is_doc_start(*parsed[idx]):
        idx = _skip_trivia(parsed, idx + 1)
    if idx >= len(parsed):
        return {}
    data, idx = _parse_yaml(parsed, idx, parsed[idx][0], parent_indent=-1, depth=0)
    idx = _skip_trivia(parsed, idx)
    if idx < len(parsed) and _is_doc_end(*parsed[idx]):
        idx = _skip_trivia(parsed, idx + 1)
    if idx < len(parsed):
        raise ValueError(f"unexpected trailing YAML content: {parsed[idx][1]}")
    return data


def load_ship_manifest(pkg_dir: Path) -> tuple[dict[str, Any], Path]:
    for name in ("ship.yaml", "ship.yml", "ship.json"):
        candidate = pkg_dir / name
        if candidate.is_symlink():
            raise ValueError(f"{name} must be a regular file")
        if candidate.exists():
            raw = _read_regular_text(candidate)
            if candidate.suffix == ".json":
                data = _strict_json_loads(raw)
            else:
                data = _parse_yaml_document(raw)
            if not isinstance(data, dict):
                raise ValueError(f"{name} must decode to an object")
            return data, candidate
    raise FileNotFoundError(f"no ship.yaml or ship.json found in {pkg_dir}")


def validate_offline_workload(value: Any) -> None:
    """Validate a local image ID and an offline argv, never a shell string."""
    if not isinstance(value, dict) or set(value) != {"image", "command", "network"}:
        raise ValueError("offline_workload requires only image, command and network")
    image, command = value["image"], value["command"]
    if not isinstance(image, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("offline_workload requires a full local image digest")
    if value["network"] != "none":
        raise ValueError("offline_workload requires network none")
    if not isinstance(command, list) or not 1 <= len(command) <= 32 or any(
        not isinstance(arg, str) or not re.fullmatch(r"[ -~]{1,256}", arg) for arg in command
    ):
        raise ValueError("offline_workload requires a bounded printable argv")


def _validate_ship_id(raw_id: Any) -> str:
    if not isinstance(raw_id, str) or not _VALID_SHIP_ID_RE.fullmatch(raw_id) or ".." in raw_id:
        raise ValueError(f"invalid hull.id (must be a safe single slug): {raw_id!r}")
    return raw_id


def compile_ship_to_pack(
    ship: dict[str, Any],
    package_dir: str | Path | None = None,
    tags: list[str] | None = None,
    *,
    resolved_tags: list[str] | None = None,
) -> dict[str, Any]:
    if ship.get("schema") != SHIP_SCHEMA_ID:
        raise ValueError(f"unsupported ship schema: {ship.get('schema')}")
    missing = [k for k in REQUIRED_SECTIONS if not isinstance(ship.get(k), dict)]
    if missing:
        raise ValueError(f"ship manifest missing sections: {', '.join(missing)}")
    hull = ship["hull"]
    rigging = ship["rigging"]
    ship_id = _validate_ship_id(hull.get("id"))
    limits = hull.get("limits")
    if not isinstance(limits, dict):
        raise ValueError("hull.limits must be an object")
    for lim_key in ("max_run_seconds", "max_tokens_per_run"):
        if lim_key in limits:
            v = limits[lim_key]
            if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
                raise ValueError(f"hull.limits.{lim_key} must be a positive integer")
    raw_slots = rigging.get("secret_slots", [])
    if not isinstance(raw_slots, list):
        raise ValueError("rigging.secret_slots must be a list")
    accounts: list[dict[str, str]] = []
    for slot in raw_slots:
        if not isinstance(slot, dict) or not isinstance(slot.get("name"), str) or not slot["name"].strip():
            raise ValueError("each rigging.secret_slots entry must be an object with a non-empty string 'name'")
        scope = slot.get("scope", "")
        if not isinstance(scope, str):
            raise ValueError("rigging.secret_slots.scope must be a string")
        if "required" in slot and not isinstance(slot["required"], bool):
            raise ValueError("rigging.secret_slots.required must be a boolean")
        accounts.append({"slot": slot["name"], "scope": scope})
    if "offline_workload" in ship:
        validate_offline_workload(ship["offline_workload"])
    if resolved_tags is not None:
        compatibility_tags = validate_tags(resolved_tags)
    else:
        compatibility_tags = derive_tags(ship, package_dir, explicit_tags=tags)
    pack: dict[str, Any] = {
        "id": ship_id,
        "version": hull["version"],
        "node_kind": hull["node_kind"],
        "required_capabilities": list(rigging.get("mcp_servers", [])) + list(rigging.get("skills", [])),
        "domain_assets": {
            "brand_kits": [],
            "styles": [],
            "templates": [{"chart": c} for c in ship["logbook"].get("seed_charts", [])],
            "accounts": accounts,
        },
        "formulas": [f"{ship_id}.sea-trial"],
        "runtime_profile": {
            **({"offline_workload": ship["offline_workload"]} if "offline_workload" in ship else {}),
            "vessel_class": hull["vessel_class"],
            "containment": hull["containment"],
            "limits": limits,
            "engine_room": ship["engine_room"],
            "rudder": ship["rudder"],
            "logbook": ship["logbook"],
        },
    }
    if compatibility_tags:
        pack["compatibility_tags"] = compatibility_tags
    return pack


def run_sea_trials(ship: dict[str, Any], work_dir: Path) -> list[dict[str, Any]]:
    sea_trials = ship.get("sea_trials")
    if not isinstance(sea_trials, dict):
        raise ValueError("sea_trials must be an object")
    commands = sea_trials.get("commands")
    if not isinstance(commands, list) or not commands:
        raise ValueError("sea_trials.commands must be a non-empty list")
    require_zero_secrets = bool(sea_trials.get("require_zero_secrets_in_output", False))
    trial_env = scrubbed_env()
    results: list[dict[str, Any]] = []
    for argv in commands:
        if not isinstance(argv, list) or not argv or any(not isinstance(arg, str) or not arg for arg in argv):
            raise ValueError("each sea_trials command must be a non-empty list of non-empty strings")
        proc = subprocess.run(argv, cwd=work_dir, env=trial_env, capture_output=True, text=True, timeout=60)
        results.append({"command": argv, "exit_code": proc.returncode})
        if proc.returncode != 0:
            raise ValueError(f"sea trial failed ({proc.returncode}): {' '.join(argv)}: {proc.stderr.strip()}")
        if require_zero_secrets and _SECRET_OUTPUT_RE.search((proc.stdout or "") + "\n" + (proc.stderr or "")):
            raise ValueError(f"sea trial output violated require_zero_secrets_in_output: {' '.join(argv)}")
    return results


def commission_ship(
    package_dir: str | Path,
    dest: str | Path | None = None,
    force: bool = False,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    src = Path(package_dir).resolve()
    ship, manifest_path = load_ship_manifest(src)
    compat_tags, compat_sources, compat_warnings = derive_tags_with_metadata(
        ship, src, explicit_tags=tags
    )
    pack = compile_ship_to_pack(ship, resolved_tags=compat_tags)
    for forbidden_name in ("shipyard.toml", "harbor-binding.json", ".shipyard"):
        candidate = src / forbidden_name
        if candidate.exists() or candidate.is_symlink():
            raise ValueError(
                f"ship package must not bundle {forbidden_name} (operator owns runtime configuration)"
            )
    trials = run_sea_trials(ship, src)

    ship_id = _validate_ship_id(pack["id"])
    if dest is not None:
        target = Path(dest).resolve()
        if target == src or target in src.parents:
            raise ValueError(f"refusing to commission into source package or ancestor directory: {target}")
        if src in target.parents:
            raise ValueError(f"refusing to commission into a subdirectory of source package: {target}")
    else:
        harbor_root = (Path.cwd() / ".harbor").resolve()
        target = (harbor_root / ship_id).resolve()
        if harbor_root not in target.parents:
            raise ValueError(f"refusing to commission outside .harbor root: {target}")
        if target == src or target in src.parents or src in target.parents:
            raise ValueError(f"refusing to commission overlapping source package: {target}")
    if target.exists() and not force:
        raise ValueError(f"refusing to overwrite existing harbor directory: {target}")
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(src, target)

    (target / "pack.v1.json").write_text(json.dumps(pack, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (target / "shipyard.toml").write_text(render_default_config(), encoding="utf-8")

    digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    book = Logbook(target / ".shipyard")
    try:
        book.commit_memory(
            ship["logbook"]["scope"],
            "receipt",
            f"commission:{ship_id}:{pack['version']}:{digest[:12]}",
            json.dumps(
                {
                    "event": "ship_commissioned",
                    "ship_id": ship_id,
                    "version": pack["version"],
                    "digest": digest,
                    "compatibility_tags": compat_tags,
                    "compatibility_tags_source": compat_sources,
                    "compatibility_warnings": compat_warnings,
                }
            ),
        )
    finally:
        book.close()

    return {
        "ok": True,
        "ship_id": ship_id,
        "vessel_class": ship["hull"]["vessel_class"],
        "harbor_dir": str(target),
        "pack_file": str(target / "pack.v1.json"),
        "compatibility_tags": compat_tags,
        "compatibility_tags_source": compat_sources,
        "compatibility_warnings": compat_warnings,
        "sea_trials": trials,
        "digest": digest,
    }


def _normalize_rel_path(raw: str) -> str:
    s = raw.replace("\\", "/").strip()
    while s.startswith("./"):
        s = s[2:]
    s = s.lstrip("/")
    if not s:
        return ""
    norm = posixpath.normpath(s)
    return "" if norm == "." else norm


def _validate_deny_paths(raw_deny_paths: Any) -> list[str]:
    if not isinstance(raw_deny_paths, list):
        raise ValueError("rudder.deny_paths must be a list")
    validated: list[str] = []
    for entry in raw_deny_paths:
        if not isinstance(entry, str):
            raise ValueError(f"rudder.deny_paths entries must be strings, got {type(entry).__name__}")
        norm = _normalize_rel_path(entry).rstrip("/")
        if not norm:
            raise ValueError(f"rudder.deny_paths entry is empty or degenerate: {entry!r}")
        validated.append(entry)
    return validated


def _path_matches_deny(target_file: str, deny_entry: str) -> bool:
    tf = _normalize_rel_path(target_file)
    dp = _normalize_rel_path(deny_entry).rstrip("/")
    if not tf or not dp:
        return False
    if tf == dp or tf.startswith(dp + "/") or posixpath.basename(tf) == dp:
        return True
    if any(ch in dp for ch in "*?["):
        candidates = [dp]
        sub = dp
        while sub.startswith("**/"):
            sub = sub[3:]
            if sub:
                candidates.append(sub)
        collapsed = dp
        while "/**/" in collapsed:
            collapsed = collapsed.replace("/**/", "/")
            candidates.append(collapsed)
        for pat in candidates:
            if (
                tf == pat
                or tf.startswith(pat + "/")
                or fnmatch.fnmatchcase(tf, pat)
                or fnmatch.fnmatchcase(posixpath.basename(tf), pat)
            ):
                return True
    return False


def _enforce_ship_execution_policies(
    ship: dict[str, Any],
    *,
    effective_dock: str,
    dry_run: bool,
    loaded_packet: dict[str, Any],
    loaded_config: dict[str, Any],
    binding: dict[str, Any] | None,
) -> list[str]:
    # 1. bridge.approval_gates
    bridge = ship.get("bridge") if isinstance(ship.get("bridge"), dict) else {}
    gates = bridge.get("approval_gates", [])
    if not isinstance(gates, list):
        raise ValueError("bridge.approval_gates must be a list")
    required_actions: tuple[str, ...] = (
        ("pr.create", "pr.merge")
        if effective_dock == "merge"
        else (("pr.create",) if effective_dock == "pr" else ())
    )
    if required_actions and not dry_run:
        for gate in gates:
            if not isinstance(gate, dict):
                raise ValueError("bridge.approval_gates entries must be objects")
            raw_action = gate.get("action")
            if not isinstance(raw_action, str) or not raw_action.strip():
                raise ValueError("bridge.approval_gates action must be a non-empty string")
            norm_action = raw_action.strip().lower()
            for req in required_actions:
                matched = norm_action == req or (
                    any(ch in norm_action for ch in "*?[") and fnmatch.fnmatchcase(req, norm_action)
                )
                if matched:
                    mode = str(gate.get("mode", "")).strip().lower()
                    if mode != "auto":
                        raise ValueError(
                            f"bridge.approval_gates requires {mode or 'approval'} for {req}; refusing --dock {effective_dock}"
                        )

    # 2. rudder.deny_paths
    rudder = ship.get("rudder") if isinstance(ship.get("rudder"), dict) else {}
    deny_paths = _validate_deny_paths(rudder.get("deny_paths", []))
    target_files = loaded_packet.get("target_files") or []
    for tf in target_files:
        if not isinstance(tf, str):
            continue
        for dp in deny_paths:
            if _path_matches_deny(tf, dp):
                raise ValueError(f"packet target_files entry {tf!r} violates rudder.deny_paths ({dp!r})")

    # 3. rigging.secret_slots (required slots must be explicitly bound when executing live)
    rigging = ship.get("rigging") if isinstance(ship.get("rigging"), dict) else {}
    secret_slots = rigging.get("secret_slots", [])
    if not isinstance(secret_slots, list):
        raise ValueError("rigging.secret_slots must be a list")
    for s in secret_slots:
        if isinstance(s, dict) and "required" in s and not isinstance(s["required"], bool):
            raise ValueError("rigging.secret_slots.required must be a boolean")
    if not dry_run:
        required_slots = [
            s["name"] for s in secret_slots
            if isinstance(s, dict) and s.get("required") is True and isinstance(s.get("name"), str)
        ]
        if required_slots:
            secret_bindings = binding.get("secret_bindings", {}) if isinstance(binding, dict) else {}
            if not isinstance(secret_bindings, dict):
                raise ValueError("harbor-binding.json secret_bindings must be an object")
            cfg_allow: set[str] = set()
            adapters = loaded_config.get("adapters") if isinstance(loaded_config, dict) else {}
            if isinstance(adapters, dict):
                for acfg in adapters.values():
                    if isinstance(acfg, dict) and isinstance(acfg.get("env_allow"), list):
                        cfg_allow.update(str(x) for x in acfg["env_allow"])
            missing_slots: list[str] = []
            for slot_name in required_slots:
                sb = secret_bindings.get(slot_name)
                bound_ok = (
                    isinstance(sb, dict)
                    and bool(str(sb.get("source") or sb.get("provider") or "").strip())
                    and str(sb.get("source") or sb.get("provider") or "").strip().upper() != "UNBOUND"
                )
                if not bound_ok and slot_name not in cfg_allow:
                    missing_slots.append(slot_name)
            if missing_slots:
                raise ValueError(f"unbound required secret_slots: {', '.join(missing_slots)}")
    return deny_paths


def launch_ship(
    harbor_dir: str | Path,
    dry_run: bool = False,
    *,
    execute: bool = False,
    packet: str | Path | None = None,
    config_path: str | Path | None = None,
    dock: str | None = None,
    force: bool = False,
    force_reason: str = "",
    keep_worktree: bool = False,
) -> dict[str, Any]:
    if not str(harbor_dir).strip():
        raise ValueError("harbor_dir must not be empty")
    if not execute:
        if packet is not None:
            raise ValueError("--packet requires --execute")
        if config_path is not None:
            raise ValueError("--config requires --execute")
        if dock is not None:
            raise ValueError("--dock requires --execute")
        if force:
            raise ValueError("--force requires --execute")
        if force_reason.strip():
            raise ValueError("--force-reason requires --execute")
        if keep_worktree:
            raise ValueError("--keep-worktree requires --execute")
    else:
        if packet is None or not str(packet).strip():
            raise ValueError("--execute requires --packet")
        if config_path is not None and not str(config_path).strip():
            raise ValueError("config path must not be empty")
        effective_dock = "local" if dock is None else dock
        if effective_dock not in {"local", "pr", "merge"}:
            raise ValueError("dock must be local, pr, or merge")
        if force and not force_reason.strip():
            from .engine import RunError
            raise RunError("--force requires --force-reason")

    target = Path(harbor_dir).resolve()
    ship, _ = load_ship_manifest(target)
    pack = compile_ship_to_pack(ship)

    engine_room = ship.get("engine_room") if isinstance(ship.get("engine_room"), dict) else {}
    declared_roles = engine_room.get("roles", {})
    if not isinstance(declared_roles, dict):
        raise ValueError("engine_room.roles must be an object")

    binding_path = target / "harbor-binding.json"
    if binding_path.is_symlink():
        raise ValueError("harbor-binding.json must be a regular file")
    binding: dict[str, Any] | None = None
    if binding_path.exists():
        loaded_binding = _strict_json_loads(_read_regular_text(binding_path))
        if not isinstance(loaded_binding, dict):
            raise ValueError("harbor-binding.json must decode to an object")
        binding = loaded_binding
        if "engine_bindings" not in binding or not isinstance(binding["engine_bindings"], dict):
            raise ValueError("harbor-binding.json engine_bindings must be an object")
        engine_bindings = binding["engine_bindings"]
        unbound: list[str] = []
        for role, cfg in engine_bindings.items():
            if not isinstance(cfg, dict):
                raise ValueError(f"harbor-binding.json engine_bindings.{role} must be an object")
            prov = cfg.get("provider")
            if not isinstance(prov, str) or not prov.strip() or prov.strip().upper() == "UNBOUND":
                unbound.append(role)
        for role in declared_roles:
            if role not in engine_bindings and role not in unbound:
                unbound.append(role)
        if not engine_bindings and declared_roles and not unbound:
            unbound.extend(declared_roles.keys())
        if unbound and not dry_run:
            raise ValueError(f"unbound engine_room roles: {', '.join(unbound)}")
    elif execute and not dry_run and declared_roles:
        raise ValueError(
            f"harbor-binding.json is required for --execute (unbound engine_room roles: {', '.join(declared_roles)})"
        )

    effective_config: Path | None = None
    deny_paths: list[str] = []
    if execute:
        from .config import load_config
        from .packet import load_packet

        assert packet is not None
        effective_config = Path(config_path) if config_path is not None else (target / "shipyard.toml")
        loaded_config = load_config(effective_config, allow_default=False)
        loaded_packet_raw = load_packet(packet)
        loaded_packet = loaded_packet_raw[0] if isinstance(loaded_packet_raw, tuple) else loaded_packet_raw
        deny_paths = _enforce_ship_execution_policies(
            ship,
            effective_dock=effective_dock,
            dry_run=dry_run,
            loaded_packet=loaded_packet,
            loaded_config=loaded_config,
            binding=binding,
        )

    trials = run_sea_trials(ship, target)

    base_result: dict[str, Any] = {
        "ok": True,
        "mode": "dry_run" if dry_run else "ready",
        "ship_id": pack["id"],
        "vessel_class": ship["hull"]["vessel_class"],
        "harbor_dir": str(target),
        "sea_trials": trials,
    }
    if not execute:
        return base_result

    from .engine import run_formula

    assert effective_config is not None
    assert packet is not None
    sling_result = run_formula(
        packet,
        effective_config,
        dock=effective_dock,
        dry_run=dry_run,
        force=force,
        force_reason=force_reason,
        keep_worktree=keep_worktree,
        config_allow_default=False,
        deny_paths=deny_paths,
    )
    return {
        **base_result,
        "mode": "execute_dry_run" if dry_run else "executed",
        "config_file": str(effective_config.resolve()),
        "packet_file": str(Path(packet).resolve()),
        "dock": effective_dock,
        "sling": sling_result,
    }
