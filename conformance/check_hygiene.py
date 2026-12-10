#!/usr/bin/env python3
"""Reject generic secrets and local-user paths from repository files."""

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".shipyard"}
MAX_BYTES = 2 * 1024 * 1024
EXTRA_MAX_BYTES = 256 * 1024
_slash = chr(47)
_backslash = chr(92)
PATH_PATTERNS = [
    re.compile(_slash + r"(?:(?:Users|home)/[^/\s]+/|var/lib/[^/\s]+/)", re.I),
    re.compile(re.escape("C:" + _backslash + "Users" + _backslash), re.I),
]
SECRET_PATTERNS = [
    re.compile(
        r"(?i)\b(?:api[_-]?key|secret|password|token)\b[\"']?\s*[:=]\s*"
        r"[\"']?[A-Za-z0-9_./+\-=]{12,}[\"']?"
    ),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?:sk_live_|sk-|ghp_|github_pat_|AIza|xox[baprs]-)[A-Za-z0-9_\-/]{8,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]
BINARY_EXTENSIONS = {".png", ".jpg", ".jpeg", ".ico", ".pdf", ".woff", ".zip"}


def _read_bounded(path: Path, limit: int) -> bytes:
    fd = None
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not a regular file")
        if info.st_size > limit:
            raise ValueError("file exceeds size limit")
        with os.fdopen(fd, "rb") as handle:
            fd = None
            raw = handle.read(limit + 1)
        if len(raw) > limit:
            raise ValueError("file exceeds size limit")
        return raw
    except Exception:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        raise


def check_file(path: Path, extra_literals: tuple[str, ...] = ()) -> list[str]:
    """Return hygiene pattern descriptions found in one file."""
    try:
        raw = _read_bounded(path, MAX_BYTES)
        if path.suffix.lower() in BINARY_EXTENSIONS:
            return []
        text = raw.decode("utf-8")
    except Exception as exc:
        return [f"file unreadable: {exc}"]
    patterns = PATH_PATTERNS + SECRET_PATTERNS + [
        re.compile(re.escape(item), re.I) for item in extra_literals
    ]
    return [pattern.pattern for pattern in patterns if pattern.search(text)]


def _load_extra(path: Path) -> list[str]:
    raw = _read_bounded(path, EXTRA_MAX_BYTES)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"extra banned file is not UTF-8: {exc}") from exc
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


def _repo_files():
    for path in ROOT.rglob("*"):
        parts = path.relative_to(ROOT).parts
        if (
            ".git" not in parts
            and "__pycache__" not in parts
            and not any(part in SKIP_DIRS for part in parts)
            and (path.is_symlink() or not path.is_dir())
        ):
            yield path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--extra-banned-file", action="append", default=[])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    violations = []
    extras: list[str] = []
    for name in args.extra_banned_file:
        path = Path(name)
        if not path.is_absolute():
            path = ROOT / path
        try:
            extras.extend(_load_extra(path))
        except Exception as exc:
            violations.append(
                {"file": str(path), "pattern": f"extra banned file: {exc}"}
            )
    for path in _repo_files():
        for hit in check_file(path, tuple(extras)):
            violations.append(
                {"file": str(path.relative_to(ROOT)), "pattern": hit}
            )
    if args.json:
        print(json.dumps({"ok": not violations, "violations": violations}))
    else:
        for item in violations:
            print(
                f"{item['file']}: hygiene violation ({item['pattern']})",
                file=sys.stderr,
            )
        if not violations:
            print("hygiene: no violations")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
