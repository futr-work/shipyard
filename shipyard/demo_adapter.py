"""Deterministic demo Builder and Verifier adapters for the quickstart (`sy init --demo`).

These adapters call no model. The Builder appends one marker line to the Order's first
target file and commits it itself (Shipyard rejects builders that leave uncommitted
changes). The Verifier independently re-checks the exact commit under review: HEAD must
equal ``SY_HEAD_SHA``, the worktree must be clean, and every changed file must be a
target file. They exist to prove the loop end to end; replace them with real adapters
(see ``examples/adapters/``) before doing real work.

Usage: ``python3 -m shipyard.demo_adapter builder|verifier``. Standard library only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

IDENTITY = ("-c", "user.name=Shipyard Demo", "-c", "user.email=demo@shipyard.invalid")


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout.strip()


def _packet() -> dict:
    with open(os.environ["SY_PROMPT_FILE"], encoding="utf-8") as handle:
        return json.load(handle)["packet"]


def build() -> int:
    packet = _packet()
    target = Path(packet["target_files"][0])
    target.parent.mkdir(parents=True, exist_ok=True)
    line = f"<!-- shipyard demo: {packet['packet_id']} round {os.environ.get('SY_ROUND', '0')} -->\n"
    with target.open("a", encoding="utf-8") as handle:
        handle.write(line)
    _git("add", "--", str(target))
    _git(*IDENTITY, "commit", "--no-verify", "-q", "-m", f"shipyard demo: {packet['packet_id']}")
    print(f"BUILDER_COMMIT: {_git('rev-parse', 'HEAD')}")
    print("PAID_COST_USD: 0")
    return 0


def verify() -> int:
    packet = _packet()
    head = os.environ.get("SY_HEAD_SHA", "")
    problems = []
    if _git("rev-parse", "HEAD") != head:
        problems.append("HEAD does not match SY_HEAD_SHA")
    if _git("status", "--porcelain"):
        problems.append("worktree is not clean")
    changed = _git("diff", "--name-only", f"{os.environ['SY_BASE_SHA']}..{head}").splitlines()
    outside = sorted(set(changed) - set(packet["target_files"]))
    if not changed:
        problems.append("no changes to review")
    if outside:
        problems.append("changes outside target_files: " + ", ".join(outside))
    print("OPERATOR_VERDICT: " + ("REVISE" if problems else "ACCEPT"))
    print(f"REVIEWED_COMMIT: {head}")
    print("PAID_COST_USD: 0")
    for problem in problems:
        print(f"reason: {problem}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    roles = {"builder": build, "verifier": verify}
    if len(args) != 1 or args[0] not in roles:
        print("usage: python3 -m shipyard.demo_adapter builder|verifier", file=sys.stderr)
        return 2
    return roles[args[0]]()


if __name__ == "__main__":
    raise SystemExit(main())
