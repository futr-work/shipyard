"""Command-line interface for the runnable Formula engine."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .config import render_default_config
from .engine import RunError, run_formula
from .logbook import Logbook


def output(value: object, as_json: bool) -> None:
    print(json.dumps(value, indent=2, sort_keys=True) if as_json else value if isinstance(value, str) else json.dumps(value, indent=2, sort_keys=True))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="sy")
    sub = root.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init")
    init.add_argument("--config", default="shipyard.toml")
    init.add_argument("--force", action="store_true")
    check = sub.add_parser("check")
    check.add_argument("--packet", required=True)
    check.add_argument("--config", default="shipyard.toml")
    check.add_argument("--json", action="store_true")
    for name in ("sling", "run"):
        command = sub.add_parser(name)
        command.add_argument("--packet", required=True)
        command.add_argument("--config", default="shipyard.toml")
        command.add_argument("--dock", choices=("local", "pr", "merge"), default="pr")
        command.add_argument("--dry-run", action="store_true")
        command.add_argument("--force", action="store_true")
        command.add_argument("--force-reason", default="")
        command.add_argument("--keep-worktree", action="store_true")
        command.add_argument("--json", action="store_true")
    status = sub.add_parser("status")
    status.add_argument("--config", default="shipyard.toml")
    status.add_argument("--json", action="store_true")
    status.add_argument("--limit", type=int, default=10)
    logbook = sub.add_parser("logbook")
    log_sub = logbook.add_subparsers(dest="log_command", required=True)
    for name in ("list", "search", "stats", "commit"):
        command = log_sub.add_parser(name)
        command.add_argument("--json", action="store_true")
    log_sub.choices["list"].add_argument("--scope")
    log_sub.choices["list"].add_argument("--kind")
    log_sub.choices["list"].add_argument("--limit", type=int, default=20)
    log_sub.choices["search"].add_argument("query")
    log_sub.choices["search"].add_argument("--scope")
    log_sub.choices["search"].add_argument("--limit", type=int, default=10)
    commit = log_sub.choices["commit"]
    commit.add_argument("--scope", required=True)
    commit.add_argument("--kind", required=True, choices=("fact", "receipt", "lesson", "quarantine"))
    commit.add_argument("--idempotency-key", required=True)
    commit.add_argument("--content", required=True)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "init":
            target = Path(args.config)
            if target.exists() and not args.force:
                raise RunError(f"refusing to overwrite {target}")
            target.write_text(render_default_config(), encoding="utf-8")
            book = Logbook(Path(".shipyard"))
            book.close()
            output({"config": str(target), "logbook": ".shipyard/logbook.db"}, False)
            return 0
        if args.command == "check":
            from .packet import load_packet, normalize_task_id, validate_material_readiness
            data, digest = load_packet(args.packet)
            normalize_task_id(data)
            result = {"ok": not validate_material_readiness(data), "digest": digest, "task_id": data["task_id"], "errors": validate_material_readiness(data)}
            output(result, args.json)
            return 0 if result["ok"] else 1
        if args.command in {"sling", "run"}:
            result = run_formula(args.packet, args.config, args.dock, args.dry_run, args.force, args.force_reason, args.keep_worktree)
            output(result, args.json)
            return 0
        book = Logbook(Path(".shipyard"))
        try:
            if args.command == "status":
                result = book.list_runs(args.limit)
            elif args.log_command == "list":
                result = book.list_memory(args.scope, args.kind, args.limit)
            elif args.log_command == "search":
                result = book.search(args.query, args.scope, args.limit)
            elif args.log_command == "stats":
                result = book.stats()
            else:
                result = book.commit_memory(args.scope, args.kind, args.idempotency_key, args.content)
            output(result, args.json)
            return 0
        finally:
            book.close()
    except (OSError, ValueError, RunError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(f"sy: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
