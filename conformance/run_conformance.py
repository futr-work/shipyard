#!/usr/bin/env python3
"""Dependency-free conformance checks for Shipyard v1 documents."""
import argparse, json, math, os, re, stat, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KINDS = ("node", "pack", "radar", "task-packet", "formula", "memory", "gates", "projection", "wake", "course", "comms")
COMMS_CHANNEL_RE = re.compile(r"^(all-hands|needs-captain|ship:[a-zA-Z0-9._-]+|berth:[a-zA-Z0-9._-]+)$")
MAX_BYTES = 2 * 1024 * 1024
SCHEMA_URI = "https://json-schema.org/draft/2020-12/schema"

def _reject_constant(value):
    raise ValueError("non-finite JSON constant: " + value)

def _read_bytes(path, max_bytes=MAX_BYTES):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = None
    try:
        fd = os.open(path, flags)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("not a regular file")
        if info.st_size > max_bytes:
            raise ValueError("file exceeds size limit")
        with os.fdopen(fd, "rb") as fh:
            fd = None
            raw = fh.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise ValueError("file exceeds size limit")
        return raw
    except OSError:
        if fd is not None:
            os.close(fd)
        raise
    except Exception:
        if fd is not None:
            os.close(fd)
        raise

def read_json(path):
    return json.loads(_read_bytes(path).decode("utf-8"), parse_constant=_reject_constant)

def _is_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

def _schema_errors(value, spec, where="document"):
    errors = []
    expected = spec.get("type")
    if expected:
        types = expected if isinstance(expected, list) else [expected]
        def matches(kind):
            if kind == "object": return isinstance(value, dict)
            if kind == "array": return isinstance(value, list)
            if kind == "string": return isinstance(value, str)
            if kind == "boolean": return isinstance(value, bool)
            if kind == "integer": return isinstance(value, int) and not isinstance(value, bool)
            if kind == "number": return _is_num(value)
            if kind == "null": return value is None
            return False
        if not any(matches(kind) for kind in types):
            return [f"{where}: wrong type"]
    if "const" in spec:
        target = spec["const"]
        if not ((type(value) is bool) == (type(target) is bool) and value == target):
            errors.append(f"{where}: wrong constant")
    if "enum" in spec:
        if not any((type(value) is bool) == (type(target) is bool) and value == target for target in spec["enum"]):
            errors.append(f"{where}: value not allowed")
    if isinstance(value, str):
        if len(value) < spec.get("minLength", 0): errors.append(f"{where}: too short")
        if "pattern" in spec and not re.fullmatch(spec["pattern"], value): errors.append(f"{where}: pattern mismatch")
    if not isinstance(value, bool) and _is_num(value) and "minimum" in spec and value < spec["minimum"]: errors.append(f"{where}: below minimum")
    if not isinstance(value, bool) and _is_num(value) and "maximum" in spec and value > spec["maximum"]: errors.append(f"{where}: above maximum")
    if isinstance(value, list):
        if len(value) < spec.get("minItems", 0): errors.append(f"{where}: too few items")
        if spec.get("uniqueItems"):
            def _norm(v):
                if isinstance(v, bool): return ("bool", v)
                if isinstance(v, int): return ("num", v)
                if isinstance(v, float): return ("num", int(v)) if v.is_integer() else ("num", v)
                if isinstance(v, list): return ("list", tuple(_norm(x) for x in v))
                if isinstance(v, dict): return ("dict", tuple(sorted((k, _norm(val)) for k, val in v.items())))
                return (type(v).__name__, v)
            seen = set()
            for item in value:
                key = _norm(item)
                if key in seen:
                    errors.append(f"{where}: duplicate items")
                    break
                seen.add(key)
        if "items" in spec:
            for index, item in enumerate(value): errors.extend(_schema_errors(item, spec["items"], f"{where}[{index}]"))
        if "contains" in spec:
            matches = sum(1 for item in value if not _schema_errors(item, spec["contains"], where))
            min_contains = spec.get("minContains", 1)
            if matches < min_contains: errors.append(f"{where}: too few matching items for contains")
            if "maxContains" in spec and matches > spec["maxContains"]: errors.append(f"{where}: too many matching items for contains")
    if "allOf" in spec:
        for index, sub in enumerate(spec["allOf"]):
            errors.extend(_schema_errors(value, sub, f"{where}.allOf[{index}]"))
    if "not" in spec:
        if not _schema_errors(value, spec["not"], where):
            errors.append(f"{where}: matched disallowed schema")
    if "if" in spec:
        if not _schema_errors(value, spec["if"], where):
            if "then" in spec:
                errors.extend(_schema_errors(value, spec["then"], f"{where}.then"))
        elif "else" in spec:
            errors.extend(_schema_errors(value, spec["else"], f"{where}.else"))
    if isinstance(value, dict):
        for key in spec.get("required", []):
            if key not in value: errors.append(f"{where}: missing {key}")
        properties = spec.get("properties", {})
        for key, child in properties.items():
            if key in value: errors.extend(_schema_errors(value[key], child, f"{where}.{key}"))
        if spec.get("additionalProperties") is False:
            errors.extend(f"{where}: unknown property {key}" for key in value if key not in properties)
    return errors

def _schema_for(kind):
    if kind not in KINDS:
        raise ValueError(f"unknown kind: {kind}")
    return read_json(ROOT / "spec" / "schemas" / (kind + ".v1.schema.json"))

def _shape(kind, data, spec):
    errors = []
    for key in ("$schema", "$id", "title", "type", "required", "properties"):
        if key not in spec: errors.append(f"{kind}: schema missing {key}")
    if not isinstance(data, dict): errors.append(f"{kind}: document must be an object")
    return errors

def validate_document(kind, data, spec=None):
    if kind not in KINDS:
        return [f"unknown kind: {kind}"]
    try:
        spec = _schema_for(kind) if spec is None else spec
    except Exception as exc:
        return [f"{kind}: schema unreadable: {exc}"]
    errors = _shape(kind, data, spec)
    if not isinstance(data, dict): return errors
    errors.extend(_schema_errors(data, spec))
    if kind == "task-packet":
        if not isinstance(data.get("task_id"), str) or not re.fullmatch(r"tsk_[a-z0-9]{8,64}", data["task_id"]): errors.append("task-packet: invalid task_id")
        for field in ("capture_sha256", "artifact_digest"):
            if not isinstance(data.get(field), str) or not re.fullmatch(r"[a-f0-9]{64}", data[field]): errors.append(f"task-packet: invalid {field}")
        classification = data.get("classification")
        if not isinstance(classification, dict) or classification.get("advisory_only") is not True: errors.append("task-packet: advisory_only must be true")
    elif kind == "gates":
        cost = data.get("max_daily_cost_usd")
        if not _is_num(cost) or cost < 0: errors.append("gates: invalid cost")
        if data.get("untrusted_input_airgap") is not True: errors.append("gates: airgap required")
        if data.get("require_cross_family_verification") is True:
            producer, verifier = data.get("producer_family"), data.get("verifier_family")
            if not isinstance(producer, str) or not producer.strip(): errors.append("gates: invalid producer_family")
            if not isinstance(verifier, str) or not verifier.strip(): errors.append("gates: invalid verifier_family")
            if isinstance(producer, str) and isinstance(verifier, str) and producer.strip().lower() == verifier.strip().lower(): errors.append("gates: same-family review")
    elif kind == "formula":
        steps = data.get("steps")
        if not isinstance(steps, list):
            errors.append("formula: steps must be a list")
            steps = []
        if any(not isinstance(step, dict) for step in steps): errors.append("formula: every step must be an object")
        steps = [step for step in steps if isinstance(step, dict)]
        ids = [step.get("id") for step in steps]
        if any(not isinstance(sid, str) for sid in ids): errors.append("formula: step ids must be strings")
        valid_ids = [sid for sid in ids if isinstance(sid, str)]
        if len(set(valid_ids)) != len(valid_ids): errors.append("formula: duplicate step id")
        id_set = set(valid_ids)
        graph = {}
        for step in steps:
            sid, deps = step.get("id"), step.get("depends_on", [])
            if not isinstance(sid, str):
                continue
            if not isinstance(deps, list) or any(not isinstance(dep, str) for dep in deps):
                errors.append("formula: depends_on must be a list of strings")
                continue
            graph[sid] = deps
            if any(dep not in id_set for dep in deps): errors.append("formula: unknown dependency")
        visiting, visited = set(), set()
        def visit(node):
            if node in visiting: return True
            if node in visited or node not in graph: return False
            visiting.add(node); cycle = any(visit(dep) for dep in graph[node]); visiting.remove(node); visited.add(node)
            return cycle
        if any(visit(node) for node in graph): errors.append("formula: cyclic DAG")
        telemetry = data.get("run_telemetry")
        if telemetry is not None:
            if not isinstance(telemetry, dict):
                errors.append("formula: run_telemetry must be an object")
            else:
                completed, total = telemetry.get("steps_completed"), telemetry.get("steps_total")
                if not isinstance(completed, int) or isinstance(completed, bool) or not isinstance(total, int) or isinstance(total, bool): errors.append("formula: invalid progress")
                elif completed > total: errors.append("formula: progress exceeds total")
                for field in ("work_duration_s", "paid_cost_usd"):
                    if not _is_num(telemetry.get(field)) or telemetry[field] < 0: errors.append(f"formula: invalid {field}")
    elif kind == "memory":
        if not isinstance(data.get("provenance_sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", data["provenance_sha256"]): errors.append("memory: invalid provenance")
        for field in ("idempotency_key", "scope"):
            if not isinstance(data.get(field), str) or not data[field].strip(): errors.append(f"memory: empty {field}")
        if data.get("profile") not in ("lite", "hybrid", "full"): errors.append("memory: invalid profile")
        admission = data.get("admission_control")
        if admission is not None:
            if not isinstance(admission, dict):
                errors.append("memory: admission_control must be an object")
            else:
                if not isinstance(admission.get("admitted"), bool): errors.append("memory: admitted must be boolean")
                if "score" in admission and (not _is_num(admission["score"]) or not 0 <= admission["score"] <= 1): errors.append("memory: invalid admission score")
                if "reason" in admission and (not isinstance(admission["reason"], str) or not admission["reason"].strip()): errors.append("memory: invalid admission reason")
        surface = data.get("surface")
        if surface is not None:
            if not isinstance(surface, dict):
                errors.append("memory: surface must be an object")
            elif "operations" in surface:
                operations = surface["operations"]
                valid_operations = ("commit", "search", "proactive", "stats")
                if not isinstance(operations, list) or not operations or any(operation not in valid_operations for operation in operations): errors.append("memory: invalid surface operations")
    elif kind == "pack":
        tool_surface = data.get("tool_surface")
        if tool_surface is not None:
            if not isinstance(tool_surface, dict):
                errors.append("pack: tool_surface must be an object")
            else:
                if tool_surface.get("mode") == "code_mode":
                    tools = tool_surface.get("tools")
                    if not isinstance(tools, list) or len(tools) != 2 or any(not isinstance(t, str) for t in tools) or set(tools) != {"search", "execute"}:
                        errors.append("pack: code_mode requires tools ['search', 'execute']")
                if tool_surface.get("sealed_credentials") is not True:
                    errors.append("pack: tool_surface.sealed_credentials must be true")
                if tool_surface.get("gates_enforced") is not True:
                    errors.append("pack: tool_surface.gates_enforced must be true")
    elif kind == "radar":
        if data.get("untrusted_data") is not True: errors.append("radar: untrusted_data must be true")
        for field in ("score", "multiplier"):
            if not _is_num(data.get(field)): errors.append(f"radar: invalid {field}")
    elif kind == "projection":
        if not isinstance(data.get("schema_version"), str) or data.get("schema_version") != "projection.v1": errors.append("projection: invalid schema_version")
    elif kind in ("wake", "course"):
        if data.get("schema_version") != kind + ".v1": errors.append(f"{kind}: invalid schema_version")
    elif kind == "comms":
        if data.get("schema_version") != "comms.v1":
            errors.append("comms: invalid schema_version")
        channels = data.get("channels")
        if not isinstance(channels, list) or not channels or any(not isinstance(c, str) or not COMMS_CHANNEL_RE.fullmatch(c) for c in channels):
            errors.append("comms: invalid channels")
        events = data.get("events")
        if not isinstance(events, list):
            errors.append("comms: events must be a list")
        else:
            for idx, ev in enumerate(events):
                if not isinstance(ev, dict):
                    errors.append(f"comms: events[{idx}] must be an object")
                    continue
                ch = ev.get("channel")
                if not isinstance(ch, str) or not COMMS_CHANNEL_RE.fullmatch(ch):
                    errors.append(f"comms: events[{idx}] invalid channel")
                ev_type = ev.get("event_type")
                if ev_type not in ("order", "hail", "gate_request", "gate_decision", "all_stop"):
                    errors.append(f"comms: events[{idx}] invalid event_type")
                if ev_type == "gate_decision":
                    gate_id = ev.get("gate_id")
                    decision = ev.get("decision")
                    if not isinstance(gate_id, str) or not gate_id.strip():
                        errors.append(f"comms: events[{idx}] gate_decision requires gate_id")
                    if decision not in ("approve", "hold", "abort"):
                        errors.append(f"comms: events[{idx}] gate_decision requires approve|hold|abort")
    return errors

def _validate_formula_toml(path):
    try:
        import tomllib
        data = tomllib.loads(_read_bytes(path).decode("utf-8"))
        return validate_document("formula", data)
    except Exception as exc:
        return [f"formula TOML unreadable: {exc}"]

def main(argv=None):
    parser = argparse.ArgumentParser(); parser.add_argument("--strict", action="store_true"); parser.add_argument("--json", action="store_true"); parser.add_argument("kind", nargs="?")
    args = parser.parse_args(argv); errors = []
    kinds = [args.kind] if args.kind else list(KINDS)
    for kind in kinds:
        if kind not in KINDS:
            errors.append(f"unknown kind: {kind}"); continue
        schema = ROOT / "spec/schemas" / (kind + ".v1.schema.json")
        try:
            spec = _schema_for(kind)
            if not all(key in spec for key in ("$schema", "$id", "title", "type", "required", "properties")): errors.append(f"{schema}: malformed schema")
            if args.strict and spec.get("$schema") != SCHEMA_URI: errors.append(f"{schema}: wrong $schema")
        except Exception as exc:
            errors.append(f"{schema}: {exc}"); continue
        example = ROOT / "examples" / (kind + ".json")
        try: errors.extend(f"{example}: {e}" for e in validate_document(kind, read_json(example), spec))
        except Exception as exc: errors.append(f"{example}: {exc}")
    if args.strict:
        for formula in sorted((ROOT / "examples" / "formulas").glob("*.toml")):
            errors.extend(f"{formula}: {e}" for e in _validate_formula_toml(formula))
    if args.json: print(json.dumps({"ok": not errors, "errors": errors}))
    else:
        for error in errors: print(error, file=sys.stderr)
        if not errors: print("conformance: all contracts and examples passed")
    return 1 if errors else 0

if __name__ == "__main__": sys.exit(main())
