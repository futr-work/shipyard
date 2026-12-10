#!/usr/bin/env python3
"""Reject generic secrets and local-user paths without naming private fixtures."""
import argparse, json, os, re, stat, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 2 * 1024 * 1024
_slash = chr(47); _colon = chr(58); _backslash = chr(92)
PATH_PATTERNS = [re.compile(_slash + r"(?:" + "|".join(("Users", "home")) + r")/[^/\s]+/"), re.compile(_slash + "var" + _slash + "lib" + _slash + r"[^/\s]+/"), re.compile(re.escape("C:" + _backslash + "Users" + _backslash))]
SECRET_PATTERNS = [re.compile(r"(?i)\b(?:api[_-]?key|secret|password|token)\s*[:=]\s*[A-Za-z0-9_./+\-=]{12,}"), re.compile(r"\bAKIA[0-9A-Z]{16}\b")]

def check_file(path):
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES: return []
            raw = os.read(fd, MAX_BYTES + 1)
        finally: os.close(fd)
        if b"\0" in raw: return []
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError): return []
    hits = []
    for pattern in PATH_PATTERNS + SECRET_PATTERNS:
        if pattern.search(text): hits.append(pattern.pattern)
    return hits

def main(argv=None):
    parser = argparse.ArgumentParser(); parser.add_argument("--extra-banned-file", action="append", default=[]); parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv); roots = [ROOT / p for p in args.extra_banned_file]; files = []
    for path in ROOT.rglob("*"):
        if path.is_file() and ".git" not in path.relative_to(ROOT).parts: files.append(path)
    files.extend(roots); violations = []
    for path in files:
        for hit in check_file(path): violations.append({"file": str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else "extra", "pattern": hit})
    if args.json: print(json.dumps({"ok": not violations, "violations": violations}))
    else:
        for item in violations: print(f"{item['file']}: hygiene violation", file=sys.stderr)
        if not violations: print("hygiene: no violations")
    return 1 if violations else 0

if __name__ == "__main__": sys.exit(main())
