#!/usr/bin/env python3
"""Dependency-free conformance checks for Ship Yard v1 documents."""
import argparse, json, math, os, re, stat, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
KINDS = ("node", "pack", "radar", "task-packet", "formula", "memory", "gates", "projection")
MAX_BYTES = 2 * 1024 * 1024

def _reject_constant(value):
    raise ValueError("non-finite JSON constant: " + value)

def read_json(path):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_BYTES:
            raise ValueError("not a bounded regular file")
        raw = os.read(fd, MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError("file exceeds size limit")
    finally:
        os.close(fd)
    return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)

def _is_num(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)

def _shape(kind, data):
    errors = []
    schema = ROOT / "spec" / "schemas" / (kind + ".v1.schema.json")
    try: spec = read_json(schema)
    except Exception as exc: return [f"{kind}: schema unreadable: {exc}"]
    for key in ("$schema", "$id", "title", "type", "required", "properties"):
        if key not in spec: errors.append(f"{kind}: schema missing {key}")
    if not isinstance(data, dict): return errors + [f"{kind}: document must be an object"]
    for key in spec.get("required", []):
        if key not in data: errors.append(f"{kind}: missing {key}")
    return errors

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
            return True
        if not any(matches(kind) for kind in types): return [f"{where}: wrong type"]
    if "const" in spec and value != spec["const"]: errors.append(f"{where}: wrong constant")
    if "enum" in spec and value not in spec["enum"]: errors.append(f"{where}: value not allowed")
    if isinstance(value, str):
        if len(value) < spec.get("minLength", 0): errors.append(f"{where}: too short")
        if "pattern" in spec and not re.fullmatch(spec["pattern"], value): errors.append(f"{where}: pattern mismatch")
    if _is_num(value) and "minimum" in spec and value < spec["minimum"]: errors.append(f"{where}: below minimum")
    if isinstance(value, list):
        if len(value) < spec.get("minItems", 0): errors.append(f"{where}: too few items")
        if "items" in spec:
            for index, item in enumerate(value): errors.extend(_schema_errors(item, spec["items"], f"{where}[{index}]"))
    if isinstance(value, dict):
        for key in spec.get("required", []):
            if key not in value: errors.append(f"{where}: missing {key}")
        properties = spec.get("properties", {})
        for key, child in properties.items():
            if key in value: errors.extend(_schema_errors(value[key], child, f"{where}.{key}"))
        if spec.get("additionalProperties") is False:
            errors.extend(f"{where}: unknown property {key}" for key in value if key not in properties)
    return errors

def validate_document(kind, data):
    errors = _shape(kind, data)
    if errors and not isinstance(data, dict): return errors
    if not isinstance(data, dict): return errors
    try:
        spec = read_json(ROOT / "spec" / "schemas" / (kind + ".v1.schema.json"))
        errors.extend(_schema_errors(data, spec))
    except Exception as exc:
        errors.append(f"{kind}: schema validation unavailable: {exc}")
    if kind == "task-packet":
        if not re.fullmatch(r"tsk_[a-z0-9]{8,64}", str(data.get("task_id", ""))): errors.append("task-packet: invalid task_id")
        for field in ("capture_sha256", "artifact_digest"):
            if not re.fullmatch(r"[a-f0-9]{64}", str(data.get(field, ""))): errors.append(f"task-packet: invalid {field}")
        if data.get("classification", {}).get("advisory_only") is not True: errors.append("task-packet: advisory_only must be true")
    elif kind == "gates":
        cost = data.get("max_daily_cost_usd")
        if not _is_num(cost) or cost < 0: errors.append("gates: invalid cost")
        if data.get("require_cross_family_verification") is True:
            producer, verifier = data.get("producer_family"), data.get("verifier_family")
            if producer and verifier and producer.strip().lower() == verifier.strip().lower(): errors.append("gates: same-family review")
            if data.get("untrusted_input_airgap") is not True: errors.append("gates: airgap required")
    elif kind == "formula":
        steps = data.get("steps", []); ids = {s.get("id") for s in steps}
        if len(ids) != len(steps): errors.append("formula: duplicate step id")
        graph = {s.get("id"): s.get("depends_on", []) for s in steps}
        for sid, deps in graph.items():
            if any(dep not in ids for dep in deps): errors.append("formula: unknown dependency")
        visiting, visited = set(), set()
        def visit(node):
            if node in visiting: return True
            if node in visited or node not in graph: return False
            visiting.add(node)
            cycle = any(visit(dep) for dep in graph[node])
            visiting.remove(node); visited.add(node)
            return cycle
        if any(visit(node) for node in graph): errors.append("formula: cyclic DAG")
        telemetry = data.get("run_telemetry")
        if telemetry:
            if telemetry.get("steps_completed", 0) > telemetry.get("steps_total", 0): errors.append("formula: progress exceeds total")
            for field in ("work_duration_s", "paid_cost_usd"):
                if not _is_num(telemetry.get(field)) or telemetry[field] < 0: errors.append(f"formula: invalid {field}")
    elif kind == "memory":
        if not re.fullmatch(r"[a-f0-9]{64}", str(data.get("provenance_sha256", ""))): errors.append("memory: invalid provenance")
        for field in ("idempotency_key", "scope"):
            if not isinstance(data.get(field), str) or not data[field].strip(): errors.append(f"memory: empty {field}")
        if data.get("profile") not in ("lite", "full"): errors.append("memory: invalid profile")
    elif kind == "radar":
        if data.get("untrusted_data") is not True: errors.append("radar: untrusted_data must be true")
        for field in ("score", "multiplier"):
            if not _is_num(data.get(field)): errors.append(f"radar: invalid {field}")
    return errors

def main(argv=None):
    parser = argparse.ArgumentParser(); parser.add_argument("--strict", action="store_true"); parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv); errors = []
    for kind in KINDS:
        schema = ROOT / "spec/schemas" / (kind + ".v1.schema.json")
        try:
            spec = read_json(schema)
            if not all(key in spec for key in ("$schema", "$id", "title", "type", "required", "properties")): errors.append(f"{schema}: malformed schema")
        except Exception as exc: errors.append(f"{schema}: {exc}")
        example = ROOT / "examples" / (kind + ".json")
        try: errors.extend(f"{example}: {e}" for e in validate_document(kind, read_json(example)))
        except Exception as exc: errors.append(f"{example}: {exc}")
    if args.json: print(json.dumps({"ok": not errors, "errors": errors}))
    else:
        for error in errors: print(error, file=sys.stderr)
        if not errors: print("conformance: all contracts and examples passed")
    return 1 if errors else 0

if __name__ == "__main__": sys.exit(main())
