"""Command-line interface for the runnable Formula engine."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from .berth import BerthError, missing_base_branch
from .berth_join import BerthJoinError, HarborHttpError, join_berth
from .config import render_default_config
from .engine import RunError, run_formula
from .logbook import Logbook


def output(value: object, as_json: bool) -> None:
    print(json.dumps(value, indent=2, sort_keys=True) if as_json else value if isinstance(value, str) else json.dumps(value, indent=2, sort_keys=True))


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="sy",
        description="Shipyard zero-dependency Formula CLI, Shipbroker bridge, Radar, and Logbook.",
    )
    sub = root.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="Scaffold shipyard.toml and initialize .shipyard/ state.")
    init.add_argument("--config", default=None, help="Target config file path (default: shipyard.toml).")
    init.add_argument("--force", action="store_true", help="Overwrite an existing config file.")
    init.add_argument("--demo", action="store_true", help="Wire deterministic demo builder/verifier adapters (no model calls) so the quickstart runs end to end.")
    check = sub.add_parser("check", help="Validate Order Material Readiness, WIP cap, and cross-family config.")
    check.add_argument("--packet", required=True, help="Path to Order packet (.toml or .json).")
    check.add_argument("--config", default=None, help="Path to shipyard.toml.")
    check.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    for name in ("sling", "run"):
        command = sub.add_parser(
            name,
            help="Execute a bounded closed-loop Formula voyage for an Order." if name == "sling" else "Alias for sling.",
        )
        command.add_argument("--packet", required=True, help="Path to Order packet (.toml or .json).")
        command.add_argument("--config", default=None, help="Path to shipyard.toml.")
        command.add_argument("--dock", choices=("local", "pr", "merge"), default="pr", help="Dock target (default: pr).")
        command.add_argument("--dry-run", action="store_true", help="Validate gates and plan without creating branches or running adapters.")
        command.add_argument("--force", action="store_true", help="Override soft gate blocks (requires --force-reason).")
        command.add_argument("--force-reason", default="", help="Audited justification required with --force.")
        command.add_argument("--keep-worktree", action="store_true", help="Retain the isolated Berth worktree after completion.")
        command.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    status = sub.add_parser("status", help="Show active WIP, recent runs, and latest Bridge projection.")
    status.add_argument("--config", default=None)
    status.add_argument("--json", action="store_true")
    status.add_argument("--limit", type=int, default=10)
    bridge = sub.add_parser("bridge", help="Serve the read-only Shipyard Bridge web UI (projection.v1).")
    bridge.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0).")
    bridge.add_argument("--port", type=int, default=8787, help="Bind port (default: 8787).")
    bridge.add_argument("--root", default=".shipyard", help="Path to .shipyard state directory.")
    bridge.add_argument("--config", default=None, help="Path to shipyard.toml.")
    radar = sub.add_parser("radar", help="Run airgapped Radar feed scans against fleet inventory.")
    radar_sub = radar.add_subparsers(dest="radar_command", required=True)
    scan = radar_sub.add_parser("scan", help="Match a bounded advisory feed against fleet inventory.")
    scan.add_argument("--feed", required=True)
    scan.add_argument("--inventory", required=True)
    scan.add_argument("--config", default=None)
    scan.add_argument("--emit-orders-dir")
    scan.add_argument("--allow-remote", action="store_true")
    scan.add_argument("--json", action="store_true")
    projection = sub.add_parser("projection", help="Export read-only Bridge projection documents.")
    proj_sub = projection.add_subparsers(dest="projection_command", required=True)
    export = proj_sub.add_parser("export")
    export.add_argument("--out")
    export.add_argument("--limit", type=int, default=1000)
    export.add_argument("--observed-at")
    export.add_argument("--json", action="store_true")
    for name in ("radar", "wake", "course"):
        cmd = proj_sub.add_parser(name)
        cmd.add_argument("--limit", type=int, default=1000)
        cmd.add_argument("--json", action="store_true")
    logbook = sub.add_parser("logbook", help="Inspect or commit structured Logbook memory records.")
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
    commission = sub.add_parser(
        "commission",
        help="Validate a Shipbroker ship.v1 package, run Sea Trials, and compile pack.v1.json.",
    )
    commission.add_argument("package", help="Path to Shipbroker package directory containing ship.yaml or ship.json.")
    commission.add_argument("--dest", default=None, help="Destination Harbor directory (default: .harbor/<ship_id>).")
    commission.add_argument("--force", action="store_true", help="Overwrite an existing Harbor directory.")
    commission_tags = commission.add_mutually_exclusive_group()
    commission_tags.add_argument("--tag", action="append", default=None, help="Explicit compatibility tag (repeatable, e.g. --tag provider:hetzner --tag runtime:container).")
    commission_tags.add_argument("--no-tags", action="store_true", help="Explicitly clear/suppress compatibility tags (ignores sidecar and build markers).")
    commission.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    compat = sub.add_parser(
        "compatibility",
        help="Check a Ship package or commissioned Harbor directory against a berth descriptor.",
    )
    compat.add_argument("target", help="Path to a commissioned Harbor directory (with pack.v1.json) or Ship package directory.")
    berth_group = compat.add_mutually_exclusive_group(required=True)
    berth_group.add_argument("--berth-json", default=None, help="Inline JSON berth descriptor (e.g. '{\"provider\":\"hetzner\",\"runtime\":\"container\"}').")
    berth_group.add_argument("--berth-file", default=None, help="Path to a JSON file containing a berth descriptor.")
    compat_tags = compat.add_mutually_exclusive_group()
    compat_tags.add_argument("--tag", action="append", default=None, help="Override Ship compatibility tags (repeatable).")
    compat_tags.add_argument("--no-tags", action="store_true", help="Explicitly clear Ship compatibility tags.")
    compat.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    launch = sub.add_parser(
        "launch",
        help="Verify a commissioned Harbor (default ready/dry-run) or execute an Order via sy sling (--execute).",
        description=(
            "Verify a commissioned Harbor's ship manifest, bindings, and Sea Trials (default mode: ready; "
            "with --dry-run: dry_run). Pass --execute --packet FILE to dispatch the Order through sy sling "
            "using <harbor_dir>/shipyard.toml by default and --dock local by default."
        ),
    )
    launch.add_argument("harbor_dir", help="Path to a commissioned Harbor directory.")
    launch.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate without requiring bound roles; with --execute, validate plan without creating branches or running adapters.",
    )
    launch.add_argument(
        "--execute",
        action="store_true",
        help="Dispatch an Order through sy sling after Sea Trials and binding checks pass (requires --packet).",
    )
    launch.add_argument("--packet", default=None, help="Path to Order packet (.toml or .json); requires --execute.")
    launch.add_argument(
        "--config",
        default=None,
        help="Override shipyard.toml path (default: <harbor_dir>/shipyard.toml); requires --execute.",
    )
    launch.add_argument(
        "--dock",
        choices=("local", "pr", "merge"),
        default=None,
        help="Dock mode for --execute (default: local); requires --execute.",
    )
    launch.add_argument("--force", action="store_true", help="Forward --force to sy sling (requires --execute and --force-reason).")
    launch.add_argument("--force-reason", default="", help="Audited override reason forwarded with --force (requires --execute).")
    launch.add_argument("--keep-worktree", action="store_true", help="Retain the isolated Berth worktree after --execute.")
    launch.add_argument("--json", action="store_true", help="Emit structured JSON output.")
    berth = sub.add_parser("berth", help="Attach a local Berth runner to a Managed Harbor.")
    berth_sub = berth.add_subparsers(dest="berth_command", required=True)
    berth_join = berth_sub.add_parser("join")
    berth_join.add_argument("--harbor-url", required=True)
    berth_join.add_argument("--berth-name", required=True)
    berth_join.add_argument("--token", default=None)
    berth_join.add_argument("--code", default=None, help="Single-use registration code minted by the org owner in Harbor.")
    berth_join.add_argument("--berth-id", default=None)
    berth_join.add_argument("--login-email", default=None)
    berth_join.add_argument("--login-password", default=None)
    berth_join.add_argument("--org", default=None)
    berth_join.add_argument("--ship-dir", default=None)
    berth_join.add_argument("--secrets-file", default=None)
    berth_join.add_argument("--backend", choices=("worktree", "container"), default="worktree")
    berth_join.add_argument("--state-dir", default=None)
    berth_join.add_argument("--once", action="store_true")
    berth_join.add_argument("--poll-interval", type=float, default=5.0)
    berth_join.add_argument("--container-runtime", default="docker")
    berth_join.add_argument("--region", default=None)
    berth_join.add_argument("--provider", default=None)
    berth_join.add_argument("--jurisdiction", default=None)
    berth_join.add_argument("--json", action="store_true")
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    config_explicit = getattr(args, "config", None) is not None
    config_path = args.config if config_explicit else "shipyard.toml"
    try:
        if config_explicit and not str(args.config).strip():
            raise ValueError("config path must not be empty")
        if args.command == "init":
            target = Path(config_path)
            if target.exists() and not args.force:
                raise RunError(f"refusing to overwrite {target}")
            target.write_text(render_default_config(demo=args.demo), encoding="utf-8")
            book = Logbook(Path(".shipyard"))
            book.close()
            output({"config": str(target), "logbook": ".shipyard/logbook.db"}, False)
            return 0
        if args.command == "check":
            from .config import load_config
            from .gates import run_wip_check
            from .packet import load_packet, normalize_task_id, validate_material_readiness
            data, digest = load_packet(args.packet)
            normalize_task_id(data)
            config = load_config(config_path, allow_default=not config_explicit)
            data.setdefault("base_branch", config["yard"]["base_branch"])
            errors = validate_material_readiness(data)
            if config["adapters"]["builder"]["family"].strip().lower() == config["adapters"]["verifier"]["family"].strip().lower():
                errors.append("cross_family: builder and verifier families must differ")
            book = Logbook(Path(".shipyard"))
            try:
                wip = book.active_count() + run_wip_check(config["gates"]["wip_check_command"])
            finally:
                book.close()
            if wip >= config["gates"]["max_wip"]:
                errors.append("wip_cap: active work exceeds configured maximum")
            for role in ("builder", "verifier"):
                if not config["adapters"][role]["command"]:
                    errors.append(
                        f"adapters.{role}.command is empty; configure it in {config_path} "
                        "or run `sy init --demo` for deterministic demo adapters"
                    )
            base_error = missing_base_branch(Path.cwd(), data["base_branch"])
            if base_error:
                errors.append(base_error)
            result = {"ok": not errors, "digest": digest, "task_id": data["task_id"], "base_branch": data["base_branch"], "wip_active": wip, "max_wip": config["gates"]["max_wip"], "errors": errors}
            output(result, args.json)
            return 0 if result["ok"] else 1
        if args.command == "bridge":
            from .bridge import serve_bridge
            serve_bridge(host=args.host, port=args.port, yard_root=args.root, config_path=args.config)
            return 0
        if args.command == "radar":
            from .radar import scan as radar_scan
            from .config import load_config
            load_config(config_path, allow_default=not config_explicit)
            result = radar_scan(args.feed, args.inventory, allow_remote=args.allow_remote, orders_dir=args.emit_orders_dir)
            output(result, args.json)
            return 0
        if args.command == "commission":
            from .broker import commission_ship
            explicit_tags = [] if args.no_tags else args.tag
            result = commission_ship(args.package, args.dest, args.force, tags=explicit_tags)
            output(result, args.json)
            return 0
        if args.command == "compatibility":
            from .compatibility import MAX_JSON_BYTES, check_compatibility, load_ship_tags, strict_json_loads
            if args.berth_file is not None:
                berth_path = Path(args.berth_file)
                if berth_path.is_symlink():
                    raise ValueError(f"refusing symlinked berth file: {berth_path}")
                try:
                    raw_bytes = berth_path.read_bytes()
                except OSError as exc:
                    raise ValueError(f"unable to read berth file {berth_path}: {exc}") from exc
                if len(raw_bytes) > MAX_JSON_BYTES:
                    raise ValueError(f"berth file exceeds maximum size ({MAX_JSON_BYTES} bytes): {berth_path}")
                raw_berth = raw_bytes.decode("utf-8")
            else:
                raw_berth = args.berth_json
            berth = strict_json_loads(raw_berth, "berth JSON")
            explicit_tags = [] if args.no_tags else args.tag
            ship_tags = load_ship_tags(args.target, explicit_tags=explicit_tags)
            report = check_compatibility(ship_tags, berth)
            result = {"ok": True, "ship_tags": ship_tags, **report}
            output(result, args.json)
            return 0
        if args.command == "launch":
            from .broker import launch_ship
            result = launch_ship(
                args.harbor_dir,
                args.dry_run,
                execute=args.execute,
                packet=args.packet,
                config_path=args.config,
                dock=args.dock,
                force=args.force,
                force_reason=args.force_reason,
                keep_worktree=args.keep_worktree,
            )
            output(result, args.json)
            return 0
        if args.command == "berth":
            if args.berth_command == "join":
                result = join_berth(
                    harbor_url=args.harbor_url,
                    berth_name=args.berth_name,
                    token=args.token,
                    code=args.code,
                    berth_id=args.berth_id,
                    login_email=args.login_email,
                    login_password=args.login_password,
                    org=args.org,
                    ship_dir=args.ship_dir,
                    secrets_file=args.secrets_file,
                    backend=args.backend,
                    state_dir=args.state_dir,
                    once=args.once,
                    poll_interval=args.poll_interval,
                    container_runtime=args.container_runtime,
                    region=args.region,
                    provider=args.provider,
                    jurisdiction=args.jurisdiction,
                )
                output(result, args.json)
                return 0
            raise ValueError(f"unknown berth command: {args.berth_command}")
        if args.command in {"sling", "run"}:
            if args.force and not args.force_reason.strip():
                raise RunError("--force requires --force-reason")
            result = run_formula(args.packet, config_path, args.dock, args.dry_run, args.force, args.force_reason, args.keep_worktree, not config_explicit)
            output(result, args.json)
            return 0
        book = Logbook(Path(".shipyard"))
        try:
            if args.command == "projection":
                from .projection import export_projection
                if args.projection_command == "export":
                    result = export_projection(book.list_runs(args.limit), args.out, args.observed_at)
                elif args.projection_command == "radar":
                    from .projection import radar_records
                    result = radar_records(book.list_memory(kind="fact", limit=args.limit))
                else:
                    from .projection import wake_course_document
                    result = wake_course_document(args.projection_command, book.list_runs(args.limit))
            elif args.command == "status":
                from .config import load_config
                config = load_config(config_path, allow_default=not config_explicit)
                projection = Path(".shipyard/projections/latest.json")
                latest = json.loads(projection.read_text(encoding="utf-8")) if projection.exists() else None
                result = {"wip_active": book.active_count(), "max_wip": config["gates"]["max_wip"], "runs": book.list_runs(args.limit), "latest_projection": latest}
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
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        RecursionError,
        subprocess.SubprocessError,
        RunError,
        BerthError,
        BerthJoinError,
        HarborHttpError,
    ) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(f"sy: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
