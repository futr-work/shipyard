"""Read-only, air-gapped Radar feed and inventory matching."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import math
import os
import re
import stat
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .logbook import Logbook

FEED_LIMIT = 2_097_152
INVENTORY_LIMIT = 1_048_576


def _read_regular(path: str | Path, limit: int) -> bytes:
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("input is not a regular file")
        if info.st_size > limit:
            raise ValueError("input exceeds size limit")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(limit + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > limit:
        raise ValueError("input exceeds size limit")
    return data


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Reject redirects so a feed cannot change its trust boundary."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str,
                         headers: Any, newurl: str) -> None:
        raise ValueError("feed redirects are not allowed")


def _remote_allowed(hostname: str | None) -> bool:
    if not hostname:
        return False
    lowered = hostname.lower().rstrip(".")
    if lowered == "localhost":
        return True
    try:
        return ipaddress.ip_address(lowered).is_loopback
    except ValueError:
        return False


def _json_load(raw: bytes) -> Any:
    return json.loads(raw.decode("utf-8"), parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))


def _feed_items(data: Any) -> list[dict[str, Any]]:
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("items", data.get("advisories"))
    else:
        items = None
    if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
        raise ValueError("feed must contain a list of advisory objects")
    return items


def _xml_feed(raw: bytes) -> list[dict[str, Any]]:
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise ValueError(f"invalid XML feed: {exc}") from exc
    result: list[dict[str, Any]] = []
    for item in root.iter():
        if item.tag.rsplit("}", 1)[-1].lower() not in {"entry", "item"}:
            continue
        fields: dict[str, Any] = {}
        for child in item:
            name = child.tag.rsplit("}", 1)[-1].lower()
            value = (child.text or "").strip()
            if name in {"title", "summary", "description", "id", "severity", "cve_id"}:
                fields[name] = value
            elif name in {"product", "package", "component"} and value:
                fields.setdefault("affected_components", []).append(value)
        if fields:
            result.append(fields)
    return result


def _load_feed(source: str | Path, *, allow_remote: bool = False) -> tuple[list[dict[str, Any]], bytes]:
    """Load a bounded local or explicitly permitted loopback feed and bytes."""
    text = str(source)
    parsed = urllib.parse.urlparse(text)
    if parsed.scheme:
        if parsed.scheme not in {"http", "https"}:
            raise ValueError("feed URL scheme must be http or https")
        if not allow_remote and not _remote_allowed(parsed.hostname):
            raise ValueError("remote feed requires --allow-remote")
        request = urllib.request.Request(text, headers={"Accept": "application/json, application/xml, text/xml"})
        try:
            opener = urllib.request.build_opener(NoRedirectHandler())
            with opener.open(request, timeout=15) as response:
                raw = response.read(FEED_LIMIT + 1)
        except (OSError, urllib.error.URLError, ValueError) as exc:
            raise ValueError(f"unable to load feed: {exc}") from exc
        if len(raw) > FEED_LIMIT:
            raise ValueError("feed exceeds size limit")
    else:
        raw = _read_regular(text, FEED_LIMIT)
    try:
        return _feed_items(_json_load(raw)), raw
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return _xml_feed(raw), raw


def load_feed(source: str | Path, *, allow_remote: bool = False) -> list[dict[str, Any]]:
    """Load advisory objects from a bounded local or permitted remote feed."""
    return _load_feed(source, allow_remote=allow_remote)[0]


def load_inventory(path: str | Path) -> dict[str, Any]:
    """Load and validate a bounded JSON or TOML inventory."""
    target = Path(path)
    raw = _read_regular(target, INVENTORY_LIMIT)
    try:
        if target.suffix.lower() == ".json":
            data = _json_load(raw)
        elif target.suffix.lower() == ".toml":
            data = tomllib.loads(raw.decode("utf-8"))
        else:
            raise ValueError("inventory must use .json or .toml")
    except (UnicodeDecodeError, json.JSONDecodeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError(f"invalid inventory: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("nodes"), list):
        raise ValueError("inventory must contain nodes")
    for node in data["nodes"]:
        if not isinstance(node, dict) or not isinstance(node.get("node_id"), str):
            raise ValueError("inventory nodes require node_id")
        if node.get("tier") not in {1, 2, 3}:
            raise ValueError("inventory node tier must be 1, 2, or 3")
        components = node.get("packages", node.get("components"))
        if not isinstance(components, list):
            raise ValueError("inventory nodes require packages or components")
        if any(not isinstance(item, dict) or not isinstance(item.get("name"), str) or not isinstance(item.get("version"), str) for item in components):
            raise ValueError("inventory components require string name and version")
    return data


def _components(advisory: dict[str, Any]) -> list[str]:
    values = advisory.get("affected_components", advisory.get("products", advisory.get("packages", [])))
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list):
        return []
    return [value if isinstance(value, str) else value.get("name", "") for value in values if isinstance(value, (str, dict))]


def _safe_branch(node_id: str, signal_id: str, prefix: str = "radar") -> str:
    value = f"{prefix}/{node_id}/{signal_id}".lower()
    return re.sub(r"[^a-z0-9._/-]+", "-", value).strip(".-/")[:180]


def _toml_array(values: list[str]) -> str:
    return "[" + ", ".join(json.dumps(value) for value in values) + "]"


def _emit_order(directory: Path, advisory: dict[str, Any], node: dict[str, Any], signal_id: str) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    target_files = node.get("repo_target_files") or ["README.md"]
    outfit = node.get("pre_outfit") or ["true"]
    if any(not isinstance(value, str) or not value or value.startswith("/") or ".." in Path(value).parts for value in target_files):
        raise ValueError("inventory contains an unsafe target file")
    if any(not isinstance(value, str) or not value.strip() for value in outfit):
        raise ValueError("inventory contains an unsafe pre-outfit command")
    branch = _safe_branch(node["node_id"], signal_id, node.get("branch_prefix", "radar"))
    summary = str(advisory.get("summary", "untrusted advisory signal")).replace("\n", " ")
    path = directory / f"{branch.replace('/', '-')}.toml"
    path.write_text("\n".join([
        f'packet_id = "radar-{signal_id}-{node["node_id"]}"',
        f'objective = {json.dumps("UNTRUSTED SIGNAL ONLY: " + summary)}',
        f'branch = {json.dumps(branch)}',
        f'target_files = {_toml_array([str(value) for value in target_files])}',
        f'pre_outfit = {_toml_array([str(value) for value in outfit])}',
        "advisory_only = true",
        ""]), encoding="utf-8")
    return str(path)


def _emit_brief(directory: Path, record: dict[str, Any], node: dict[str, Any]) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{record['signal_id']}-{node['node_id']}.drydock-brief.json"
    path.write_text(json.dumps({"approval_required": True, "read_only": True, "record": record, "node_id": node["node_id"]}, indent=2) + "\n", encoding="utf-8")
    return str(path)


def scan(feed: str | Path, inventory: str | Path, *, allow_remote: bool = False, orders_dir: str | Path | None = None, shipyard_root: str | Path = ".shipyard") -> list[dict[str, Any]]:
    """Match advisory components, persist facts, and update the Bridge projection."""
    advisories, raw = _load_feed(feed, allow_remote=allow_remote)
    inventory_data = load_inventory(inventory)
    provenance = hashlib.sha256(raw).hexdigest()
    observed = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    records: list[dict[str, Any]] = []
    book = Logbook(shipyard_root)
    try:
        for index, advisory in enumerate(advisories):
            names = {name.casefold() for name in _components(advisory) if name}
            if not names:
                continue
            signal_id = str(advisory.get("signal_id") or advisory.get("id") or f"signal-{index + 1}")
            severity = str(advisory.get("severity", "notice")).casefold()
            if severity not in {"info", "notice", "warning", "critical"}:
                severity = "notice"
            for node in inventory_data["nodes"]:
                installed = {item["name"].casefold() for item in node.get("packages", node.get("components", []))}
                if not names.intersection(installed):
                    continue
                edge_tags = {str(value).casefold() for value in node.get("edge_mitigated_tags", [])}
                advisory_tags = {str(value).casefold() for value in advisory.get("tags", [])}
                if advisory.get("mitigated_at_edge") is True and edge_tags.intersection(advisory_tags):
                    continue
                route = "drydock_human_brief" if node["tier"] == 3 else "order_pr"
                score = float(advisory.get("score", {"info": .25, "notice": .5, "warning": .75, "critical": 1.0}[severity]))
                multiplier = float(advisory.get("multiplier", 1.0))
                if not math.isfinite(score) or not math.isfinite(multiplier):
                    raise ValueError("advisory score and multiplier must be finite")
                record = {"signal_id": signal_id, "source_kind": str(advisory.get("source_kind", "advisory")) or "advisory", "observed_at": observed, "score": score, "multiplier": multiplier, "severity": severity, "summary": str(advisory.get("summary", "Matched untrusted advisory")) or "Matched untrusted advisory", "target_node_id": node["node_id"], "suggested_formula": route, "untrusted_data": True}
                book.commit_memory(f"radar:{node['node_id']}", "fact", f"radar-{signal_id}-{node['node_id']}", record, provenance)
                if orders_dir:
                    if node["tier"] == 3:
                        _emit_brief(Path(orders_dir), record, node)
                    else:
                        _emit_order(Path(orders_dir), advisory, node, signal_id)
                records.append(record)
    finally:
        book.close()
    _update_projection(Path(shipyard_root), records)
    return records


def _update_projection(root: Path, records: list[dict[str, Any]]) -> None:
    """Merge Radar entities and pulses into an existing valid projection."""
    target = root / "projections" / "latest.json"
    try:
        projection = json.loads(target.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        projection = {"schema_version": "projection.v1", "observed_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "spaces": [], "entities": [], "conduits": [], "pulses": [], "coverage": {"status": "complete", "record_count": 0, "error_count": 0, "gaps": []}}
    projection["observed_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    existing = {item.get("id") for item in projection.get("entities", []) if isinstance(item, dict)}
    for record in records:
        entity_id = f"radar:{record['signal_id']}:{record['target_node_id']}"
        if entity_id not in existing:
            projection["entities"].append({"id": entity_id, "kind": "radar_hazard", "severity": record["severity"], "target_node_id": record["target_node_id"]})
            projection["pulses"].append({"id": entity_id, "kind": "radar", "status": "matched", "signal_id": record["signal_id"]})
            existing.add(entity_id)
    projection["coverage"]["record_count"] = len(projection["entities"])
    root.joinpath("projections").mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".latest.{os.getpid()}.tmp")
    temp.write_text(json.dumps(projection, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, target)
