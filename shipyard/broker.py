"""Bridge for commissioning and launching Shipbroker (ship.v1) packages in Shipyard."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import render_default_config
from .logbook import Logbook

SHIP_SCHEMA_ID = "https://futr.work/shipbroker/spec/schemas/ship.v1.schema.json"
REQUIRED_SECTIONS = ("hull", "bridge", "engine_room", "rudder", "rigging", "cargo", "logbook", "sea_trials")


def _split_flow(inner: str) -> list[str]:
    parts, buf, depth, sq, dq, esc = [], [], 0, False, False, False
    for ch in inner:
        if esc:
            buf.append(ch)
            esc = False
            continue
        if ch == "\\" and dq:
            buf.append(ch)
            esc = True
            continue
        if ch == "'" and not dq:
            sq = not sq
        elif ch == '"' and not sq:
            dq = not dq
        elif not sq and not dq:
            if ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
            elif ch == "," and depth == 0:
                parts.append("".join(buf).strip())
                buf = []
                continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_scalar(raw: str) -> Any:
    val = raw.strip()
    if val == "":
        return ""
    if val.startswith('"') and val.endswith('"'):
        return json.loads(val)
    if val.startswith("'") and val.endswith("'"):
        return val[1:-1]
    if val in ("true", "True"):
        return True
    if val in ("false", "False"):
        return False
    if val in ("null", "None", "~"):
        return None
    if val.startswith("[") and val.endswith("]"):
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            inner = val[1:-1].strip()
            return [_parse_scalar(x) for x in _split_flow(inner)] if inner else []
    if val.startswith("{") and val.endswith("}"):
        try:
            return json.loads(val)
        except json.JSONDecodeError:
            inner = val[1:-1].strip()
            out: dict[str, Any] = {}
            if inner:
                for pair in _split_flow(inner):
                    k, sep, v = pair.partition(":")
                    if not sep:
                        raise ValueError(f"invalid flow mapping entry: {pair}")
                    out[str(_parse_scalar(k))] = _parse_scalar(v)
            return out
    if re.fullmatch(r"-?[0-9]+", val):
        return int(val)
    if re.fullmatch(r"-?[0-9]+\.[0-9]+", val):
        return float(val)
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


def _parse_yaml(lines: list[tuple[int, str]], start: int, base: int) -> tuple[Any, int]:
    if start >= len(lines):
        return {}, start
    if lines[start][1].startswith("- ") or lines[start][1] == "-":
        items: list[Any] = []
        idx = start
        while idx < len(lines) and lines[idx][0] == base and (lines[idx][1].startswith("- ") or lines[idx][1] == "-"):
            indent, text = lines[idx]
            rest = text[2:].strip() if text.startswith("- ") else ""
            idx += 1
            if not rest:
                child, idx = _parse_yaml(lines, idx, lines[idx][0]) if idx < len(lines) else (None, idx)
                items.append(child)
            elif ":" in rest and not rest.startswith(("[", "{", '"', "'")):
                k, _, v = rest.partition(":")
                item: dict[str, Any] = {}
                v = v.strip()
                if v:
                    item[k.strip()] = _parse_scalar(v)
                else:
                    child, idx = _parse_yaml(lines, idx, lines[idx][0]) if idx < len(lines) else ({}, idx)
                    item[k.strip()] = child
                if idx < len(lines) and lines[idx][0] > indent:
                    more, idx = _parse_yaml(lines, idx, lines[idx][0])
                    if isinstance(more, dict):
                        item.update(more)
                items.append(item)
            else:
                items.append(_parse_scalar(rest))
        return items, idx
    mapping: dict[str, Any] = {}
    idx = start
    while idx < len(lines) and lines[idx][0] == base:
        indent, text = lines[idx]
        if ":" not in text:
            raise ValueError(f"expected key: value at {text}")
        key, _, rest = text.partition(":")
        key, rest = key.strip(), rest.strip()
        idx += 1
        if rest:
            mapping[key] = _parse_scalar(rest)
        elif idx < len(lines) and lines[idx][0] > indent:
            child, idx = _parse_yaml(lines, idx, lines[idx][0])
            mapping[key] = child
        else:
            mapping[key] = {}
    return mapping, idx


def load_ship_manifest(pkg_dir: Path) -> tuple[dict[str, Any], Path]:
    for name in ("ship.yaml", "ship.yml", "ship.json"):
        candidate = pkg_dir / name
        if candidate.is_file():
            raw = candidate.read_text(encoding="utf-8")
            if candidate.suffix == ".json":
                data = json.loads(raw)
            else:
                parsed = [
                    (len(c) - len(c.lstrip(" ")), c.lstrip(" "))
                    for line in raw.splitlines()
                    if (c := _strip_comment(line)).strip()
                ]
                data, _ = _parse_yaml(parsed, 0, parsed[0][0] if parsed else 0)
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


def compile_ship_to_pack(ship: dict[str, Any]) -> dict[str, Any]:
    if ship.get("schema") != SHIP_SCHEMA_ID:
        raise ValueError(f"unsupported ship schema: {ship.get('schema')}")
    missing = [k for k in REQUIRED_SECTIONS if not isinstance(ship.get(k), dict)]
    if missing:
        raise ValueError(f"ship manifest missing sections: {', '.join(missing)}")
    hull = ship["hull"]
    rigging = ship["rigging"]
    if "offline_workload" in ship:
        validate_offline_workload(ship["offline_workload"])
    return {
        "id": hull["id"],
        "version": hull["version"],
        "node_kind": hull["node_kind"],
        "required_capabilities": list(rigging.get("mcp_servers", [])) + list(rigging.get("skills", [])),
        "domain_assets": {
            "brand_kits": [],
            "styles": [],
            "templates": [{"chart": c} for c in ship["logbook"].get("seed_charts", [])],
            "accounts": [{"slot": s["name"], "scope": s["scope"]} for s in rigging.get("secret_slots", [])],
        },
        "formulas": [f"{hull['id']}.sea-trial"],
        "runtime_profile": {
            **({"offline_workload": ship["offline_workload"]} if "offline_workload" in ship else {}),
            "vessel_class": hull["vessel_class"],
            "containment": hull["containment"],
            "limits": hull["limits"],
            "engine_room": ship["engine_room"],
            "rudder": ship["rudder"],
            "logbook": ship["logbook"],
        },
    }


def run_sea_trials(ship: dict[str, Any], work_dir: Path) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for argv in ship["sea_trials"]["commands"]:
        proc = subprocess.run(argv, cwd=work_dir, capture_output=True, text=True, timeout=60)
        results.append({"command": argv, "exit_code": proc.returncode})
        if proc.returncode != 0:
            raise ValueError(f"sea trial failed ({proc.returncode}): {' '.join(argv)}: {proc.stderr.strip()}")
    return results


def commission_ship(package_dir: str | Path, dest: str | Path | None = None, force: bool = False) -> dict[str, Any]:
    src = Path(package_dir).resolve()
    ship, manifest_path = load_ship_manifest(src)
    pack = compile_ship_to_pack(ship)
    trials = run_sea_trials(ship, src)

    ship_id = pack["id"]
    target = Path(dest).resolve() if dest else (Path.cwd() / ".harbor" / ship_id)
    if target.exists() and not force:
        raise ValueError(f"refusing to overwrite existing harbor directory: {target}")
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(src, target)

    (target / "pack.v1.json").write_text(json.dumps(pack, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if not (target / "shipyard.toml").exists():
        (target / "shipyard.toml").write_text(render_default_config(), encoding="utf-8")

    digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    book = Logbook(target / ".shipyard")
    try:
        book.commit_memory(
            ship["logbook"]["scope"],
            "receipt",
            f"commission:{ship_id}:{pack['version']}:{digest[:12]}",
            json.dumps({"event": "ship_commissioned", "ship_id": ship_id, "version": pack["version"], "digest": digest}),
        )
    finally:
        book.close()

    return {
        "ok": True,
        "ship_id": ship_id,
        "vessel_class": ship["hull"]["vessel_class"],
        "harbor_dir": str(target),
        "pack_file": str(target / "pack.v1.json"),
        "sea_trials": trials,
        "digest": digest,
    }


def launch_ship(harbor_dir: str | Path, dry_run: bool = False) -> dict[str, Any]:
    target = Path(harbor_dir).resolve()
    ship, _ = load_ship_manifest(target)
    pack = compile_ship_to_pack(ship)
    trials = run_sea_trials(ship, target)

    binding_path = target / "harbor-binding.json"
    if binding_path.is_file():
        binding = json.loads(binding_path.read_text(encoding="utf-8"))
        unbound = [r for r, c in binding.get("engine_bindings", {}).items() if c.get("provider") == "UNBOUND"]
        if unbound and not dry_run:
            raise ValueError(f"unbound engine_room roles: {', '.join(unbound)}")

    return {
        "ok": True,
        "mode": "dry_run" if dry_run else "ready",
        "ship_id": pack["id"],
        "vessel_class": ship["hull"]["vessel_class"],
        "harbor_dir": str(target),
        "sea_trials": trials,
    }
