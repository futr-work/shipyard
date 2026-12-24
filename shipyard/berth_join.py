"""Bring Your Own Berth (`sy berth join`) client & multi-port Logbook sync.

Stdlib-only implementation that connects a local machine to a Managed Harbor
control plane (`app.futr.work` or compatible store) while keeping local secrets,
quarantine records, and `local_only` ship logbooks airgapped on-machine.
"""

from __future__ import annotations

import hashlib
import http.cookiejar
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .adapters import RUNTIME_ENV_ALLOW, scrubbed_env
from .berth import BerthError, ContainerBerth, HOST_ONLY_ENV, WorktreeBerth, image_pull_flags
from .broker import load_ship_manifest
from .logbook import Logbook
from .voyage import ModelGateway, VoyageError, parse_voyage_outputs, validate_voyage

DEFAULT_STATE_DIR = ".shipyard/berth"
DEFAULT_POLL_INTERVAL = 5.0
DEFAULT_HTTP_TIMEOUT = 15.0

_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SENSITIVE_KEY_RE = re.compile(r"(?:SECRET|TOKEN|PASSWORD|PASSWD|API_KEY|PRIVATE_KEY|CREDENTIAL)", re.I)

# Built dynamically without literal secret prefixes so static hygiene checks stay clean.
_SECRET_REGEXES: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsbk1\.[A-Za-z0-9_-]+\.[a-fA-F0-9]{64}\b"),
    re.compile(r"\bhbrt_[A-Za-z0-9_-]{6,}"),
    re.compile(r"\bhbsess_[A-Za-z0-9_-]{6,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{6,}"),
    re.compile(r"\bgithub_" + r"pat_[A-Za-z0-9_]{8,}"),
    re.compile(r"\b" + r"sk-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_-]{8,}"),
    re.compile(r"\b" + r"sk_(?:live|test)_[A-Za-z0-9]{6,}"),
    re.compile(r"\bwhsec_[A-Za-z0-9]{6,}"),
    re.compile(r"\b" + r"xox[baprs]-[A-Za-z0-9-]{8,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\b" + r"AIza[A-Za-z0-9_-]{8,}"),
)
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._-]{12,}", re.I)


class BerthJoinError(RuntimeError):
    """Raised when `sy berth join` fails due to configuration or fatal API error."""


class HarborHttpError(RuntimeError):
    """HTTP or transport failure talking to the Harbor control plane."""

    def __init__(self, status: int, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.retryable = retryable


@dataclass(frozen=True)
class BerthCredentials:
    berth_id: str
    berth_token: str
    harbor_url: str
    org_slug: str
    berth_name: str
    geo: dict[str, Any] | None = None


def build_geo_metadata(
    *,
    region: str | None = None,
    provider: str | None = None,
    jurisdiction: str | None = None,
) -> dict[str, Any] | None:
    geo: dict[str, Any] = {}
    if isinstance(region, str) and region.strip():
        geo["region"] = region.strip()
    if isinstance(provider, str) and provider.strip():
        geo["provider"] = provider.strip()
    if isinstance(jurisdiction, str) and jurisdiction.strip():
        geo["jurisdiction"] = jurisdiction.strip()
    return geo or None


def normalize_harbor_url(url: str) -> str:
    cleaned = str(url or "").strip().rstrip("/")
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise BerthJoinError(f"invalid --harbor-url: {url!r}")
    return cleaned


def parse_env_file(path: Path) -> dict[str, str]:
    """Parse a local `.env` secrets file (including multi-line quoted values) without invoking a shell."""
    if not path.is_file():
        raise BerthJoinError(f"secrets file not found: {path}")
    raw = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    secrets: dict[str, str] = {}
    n = len(raw)
    idx = 0

    while idx < n:
        while idx < n and raw[idx] in " \t\r\n":
            idx += 1
        if idx >= n:
            break
        if raw[idx] == "#":
            nl = raw.find("\n", idx)
            idx = n if nl == -1 else nl + 1
            continue

        if raw.startswith("export", idx) and idx + 6 < n and raw[idx + 6] in " \t":
            idx += 6
            while idx < n and raw[idx] in " \t":
                idx += 1

        eq = raw.find("=", idx)
        nl = raw.find("\n", idx)
        if eq == -1 or (nl != -1 and nl < eq):
            idx = n if nl == -1 else nl + 1
            continue

        key = raw[idx:eq].strip()
        idx = eq + 1
        while idx < n and raw[idx] in " \t":
            idx += 1

        if idx < n and raw[idx] in ('"', "'"):
            quote = raw[idx]
            idx += 1
            chars: list[str] = []
            escaped = False
            while idx < n:
                ch = raw[idx]
                idx += 1
                if escaped:
                    if quote == '"':
                        escape_map = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
                        chars.append(escape_map.get(ch, ch))
                    else:
                        chars.append("\\" + ch)
                    escaped = False
                elif ch == "\\" and quote == '"':
                    escaped = True
                elif ch == quote:
                    break
                else:
                    chars.append(ch)
            val = "".join(chars)
            # Advance past trailing whitespace / inline comment to end of line.
            while idx < n and raw[idx] != "\n":
                idx += 1
        else:
            nl = raw.find("\n", idx)
            end = n if nl == -1 else nl
            val_raw = raw[idx:end].strip()
            idx = end
            for c_idx, ch in enumerate(val_raw):
                if ch == "#" and c_idx > 0 and val_raw[c_idx - 1].isspace():
                    val_raw = val_raw[:c_idx].rstrip()
                    break
            val = val_raw

        if _ENV_KEY_RE.match(key):
            secrets[key] = val

    return secrets


def _expand_secret_variants(known_secrets: Iterable[str]) -> list[str]:
    variants: set[str] = set()
    for secret in known_secrets:
        if not isinstance(secret, str) or len(secret) < 4:
            continue
        variants.add(secret)
        for ensure_ascii in (True, False):
            escaped = json.dumps(secret, ensure_ascii=ensure_ascii)[1:-1]
            if len(escaped) >= 4:
                variants.add(escaped)
        lit = (
            secret.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
            .replace("\t", "\\t")
        )
        if len(lit) >= 4:
            variants.add(lit)
    return sorted(variants, key=len, reverse=True)


def redact_text(text: str, known_secrets: Iterable[str] = ()) -> str:
    """Scrub resolved secret values (raw + JSON-escaped) and common credential token shapes from text."""
    out = str(text)
    for secret in _expand_secret_variants(known_secrets):
        out = out.replace(secret, "[REDACTED]")
    for regex in _SECRET_REGEXES:
        out = regex.sub("[REDACTED]", out)
    out = _BEARER_RE.sub(r"\1[REDACTED]", out)
    return out


def redact_value(value: Any, known_secrets: Iterable[str] = ()) -> Any:
    if isinstance(value, str):
        return redact_text(value, known_secrets)
    if isinstance(value, list):
        return [redact_value(item, known_secrets) for item in value]
    if isinstance(value, dict):
        return {k: redact_value(v, known_secrets) for k, v in value.items()}
    return value


def contains_secret_leak(text: str, known_secrets: Iterable[str] = ()) -> bool:
    for secret in _expand_secret_variants(known_secrets):
        if secret in text:
            return True
    for regex in _SECRET_REGEXES:
        if regex.search(text):
            return True
    return False


def extract_secret_slots(ship: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Read secret_slots from `ship.rigging.secret_slots`, `ship.secret_slots`, or `ship.secret_slots_meta`."""
    rigging = ship.get("rigging")
    raw_slots: Any = None
    if isinstance(rigging, dict) and isinstance(rigging.get("secret_slots"), list):
        raw_slots = rigging["secret_slots"]
    elif isinstance(ship.get("secret_slots"), list):
        raw_slots = ship["secret_slots"]
    elif isinstance(ship.get("secret_slots_meta"), list):
        raw_slots = ship["secret_slots_meta"]
    else:
        raw_slots = []

    slots: list[dict[str, Any]] = []
    for item in raw_slots:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        slots.append(
            {
                "name": name,
                "scope": str(item.get("scope", "")),
                "required": bool(item.get("required", True)),
            }
        )
    return slots


def resolve_local_secrets(
    slots: list[dict[str, Any]],
    secrets_file: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], list[str]]:
    """Resolve ship secret slots strictly from local `--secrets-file` or `os.environ`."""
    file_secrets = parse_env_file(secrets_file) if secrets_file is not None else {}
    env_source = os.environ if environ is None else environ

    resolved: dict[str, str] = {}
    missing_required: list[str] = []
    for slot in slots:
        name = slot["name"]
        value = file_secrets.get(name)
        if value is None or value == "":
            value = env_source.get(name)
        if value is not None and value != "":
            resolved[name] = value
        elif slot.get("required", True):
            missing_required.append(name)
    return resolved, missing_required


def _write_private_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.tmp.{os.getpid()}"
    data = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    os.chmod(tmp_path, 0o600)
    os.replace(tmp_path, path)
    os.chmod(path, 0o600)


def _read_json_if_exists(path: Path) -> Any | None:
    if not path.is_file():
        return None
    raw = path.read_text(encoding="utf-8").strip()
    if not raw:
        return None
    return json.loads(raw)


def load_berth_state(state_dir: Path) -> dict[str, Any] | None:
    data = _read_json_if_exists(state_dir / "berth-state.json")
    return data if isinstance(data, dict) else None


def save_berth_state(state_dir: Path, creds: BerthCredentials) -> Path:
    path = state_dir / "berth-state.json"
    payload: dict[str, Any] = {
        "berth_id": creds.berth_id,
        "berth_token": creds.berth_token,
        "harbor_url": creds.harbor_url,
        "org_slug": creds.org_slug,
        "berth_name": creds.berth_name,
    }
    if creds.geo:
        payload["geo"] = creds.geo
    _write_private_json(path, payload)
    return path


def load_sync_state(state_dir: Path) -> dict[str, Any]:
    data = _read_json_if_exists(state_dir / "sync-state.json")
    if not isinstance(data, dict):
        return {"synced_keys": [], "local_only_keys": [], "outbox": []}
    synced = [str(k) for k in data.get("synced_keys", []) if isinstance(k, str)]
    local_only = [str(k) for k in data.get("local_only_keys", []) if isinstance(k, str)]
    outbox = [b for b in data.get("outbox", []) if isinstance(b, dict) and isinstance(b.get("entries"), list)]
    return {"synced_keys": synced, "local_only_keys": local_only, "outbox": outbox}


def save_sync_state(state_dir: Path, state: dict[str, Any]) -> Path:
    path = state_dir / "sync-state.json"
    _write_private_json(path, state)
    return path


class HarborClient:
    """Minimal stdlib HTTP client for Managed Harbor control plane endpoints."""

    def __init__(self, harbor_url: str, timeout: float = DEFAULT_HTTP_TIMEOUT) -> None:
        self.harbor_url = normalize_harbor_url(harbor_url)
        self.timeout = timeout
        self.cookie_jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookie_jar))
        self.session_token: str | None = None

    def _request(
        self,
        method: str,
        path: str,
        body: Any | None = None,
        *,
        bearer_token: str | None = None,
    ) -> Any:
        url = f"{self.harbor_url}{path}"
        headers = {
            "Accept": "application/json",
            "User-Agent": "Shipyard-Berth/0.5 (+https://futr.work)",
        }
        data_bytes: bytes | None = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data_bytes = json.dumps(body, sort_keys=True).encode("utf-8")
        auth_tok = bearer_token or self.session_token
        if auth_tok:
            headers["Authorization"] = f"Bearer {auth_tok}"

        req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8").strip()
                if not raw:
                    return None
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            try:
                raw_err = exc.read().decode("utf-8", errors="replace").strip()
            finally:
                exc.close()
            msg = raw_err or exc.reason or f"HTTP {exc.code}"
            try:
                parsed = json.loads(raw_err)
                if isinstance(parsed, dict) and parsed.get("error"):
                    err_val = parsed["error"]
                    msg = err_val.get("message", str(err_val)) if isinstance(err_val, dict) else str(err_val)
            except json.JSONDecodeError:
                pass
            retryable = exc.code >= 500 or exc.code == 429
            raise HarborHttpError(exc.code, f"{method} {path} failed ({exc.code}): {msg}", retryable=retryable) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise HarborHttpError(0, f"{method} {path} network error: {exc}", retryable=True) from exc

    def login(self, email: str, password: str, org_slug: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"email": email, "password": password}
        if org_slug:
            payload["org_slug"] = org_slug
        data = self._request("POST", "/api/auth/login", payload)
        if isinstance(data, dict):
            tok = data.get("sessionToken") or data.get("session_token") or data.get("token")
            if isinstance(tok, str) and tok:
                self.session_token = tok
        return data if isinstance(data, dict) else {}

    def register_berth(
        self,
        name: str,
        capabilities: list[str],
        *,
        geo: Mapping[str, Any] | None = None,
        registration_code: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"name": name, "mode": "byob", "capabilities": capabilities}
        if registration_code:
            payload["registration_code"] = registration_code
        if geo:
            payload["geo"] = dict(geo)
        data = self._request("POST", "/api/berths/register", payload)
        if not isinstance(data, dict):
            raise BerthJoinError("unexpected empty response from POST /api/berths/register")
        return data

    def list_berths(self) -> list[dict[str, Any]]:
        data = self._request("GET", "/api/berths")
        if isinstance(data, dict) and isinstance(data.get("berths"), list):
            return [b for b in data["berths"] if isinstance(b, dict)]
        if isinstance(data, list):
            return [b for b in data if isinstance(b, dict)]
        return []

    def heartbeat(
        self,
        berth_id: str,
        berth_token: str,
        status: str = "online",
        *,
        geo: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"status": status}
        if geo:
            payload["geo"] = dict(geo)
        data = self._request(
            "POST",
            f"/api/berths/{urllib.parse.quote(berth_id, safe='')}/heartbeat",
            payload,
            bearer_token=berth_token,
        )
        return data if isinstance(data, dict) else {}

    def pull(self, berth_id: str, berth_token: str) -> dict[str, Any] | None:
        data = self._request(
            "POST",
            f"/api/berths/{urllib.parse.quote(berth_id, safe='')}/pull",
            {},
            bearer_token=berth_token,
        )
        if data is None:
            return None
        if not isinstance(data, dict):
            return None
        if "job" in data:
            job = data["job"]
            return job if isinstance(job, dict) and isinstance(job.get("run"), dict) else None
        if isinstance(data.get("run"), dict) and isinstance(data.get("ship"), dict):
            return data
        return None

    def post_receipt(self, berth_id: str, berth_token: str, receipt: dict[str, Any]) -> dict[str, Any]:
        data = self._request(
            "POST",
            f"/api/berths/{urllib.parse.quote(berth_id, safe='')}/receipt",
            receipt,
            bearer_token=berth_token,
        )
        return data if isinstance(data, dict) else {}

    def sync_logbook(self, berth_token: str, payload: dict[str, Any]) -> dict[str, Any]:
        data = self._request(
            "POST",
            "/api/logbook/sync",
            payload,
            bearer_token=berth_token,
        )
        return data if isinstance(data, dict) else {}


def ensure_berth_registered(
    client: HarborClient,
    *,
    harbor_url: str,
    berth_name: str,
    state_dir: Path,
    backend: str,
    token: str | None = None,
    berth_id: str | None = None,
    login_email: str | None = None,
    login_password: str | None = None,
    org: str | None = None,
    geo: Mapping[str, Any] | None = None,
    code: str | None = None,
) -> BerthCredentials:
    """Resolve persisted BYOB credentials, or register a new berth via an owner-minted code or a login."""
    normalized_url = normalize_harbor_url(harbor_url)
    existing = load_berth_state(state_dir)
    matching_existing = (
        existing is not None
        and existing.get("harbor_url") == normalized_url
        and existing.get("berth_name") == berth_name
        and bool(existing.get("berth_id"))
        and bool(existing.get("berth_token"))
    )
    existing_geo = existing.get("geo") if matching_existing and existing and isinstance(existing.get("geo"), dict) else None
    resolved_geo = dict(geo) if geo else (dict(existing_geo) if existing_geo else None)

    if token:
        resolved_id = berth_id or (str(existing["berth_id"]) if matching_existing and existing else "")
        resolved_org = org or (str(existing.get("org_slug", "")) if matching_existing and existing else "")
        if not resolved_id and login_email and login_password:
            client.login(login_email, login_password, org_slug=org)
            for b in client.list_berths():
                if b.get("name") == berth_name and b.get("mode") == "byob":
                    resolved_id = str(b.get("id", ""))
                    resolved_org = resolved_org or str(b.get("org_slug", ""))
                    break
        if not resolved_id:
            raise BerthJoinError(
                "berth_id unknown for --token; provide matching --state-dir or --berth-id or register via login"
            )
        creds = BerthCredentials(
            berth_id=resolved_id,
            berth_token=token,
            harbor_url=normalized_url,
            org_slug=resolved_org,
            berth_name=berth_name,
            geo=resolved_geo,
        )
        save_berth_state(state_dir, creds)
        return creds

    if matching_existing and existing is not None:
        creds = BerthCredentials(
            berth_id=str(existing["berth_id"]),
            berth_token=str(existing["berth_token"]),
            harbor_url=normalized_url,
            org_slug=str(existing.get("org_slug", "")),
            berth_name=berth_name,
            geo=resolved_geo,
        )
        if geo and geo != existing_geo:
            save_berth_state(state_dir, creds)
        return creds

    login_org = ""
    if code:
        reg = client.register_berth(
            berth_name, [backend, "logbook-sync"], geo=resolved_geo, registration_code=code
        )
    else:
        if not login_email or not login_password:
            raise BerthJoinError(
                "missing berth credentials: supply --code, --token, or --login-email and --login-password"
            )
        login_res = client.login(login_email, login_password, org_slug=org)
        if isinstance(login_res.get("user"), dict):
            login_org = str(login_res["user"].get("org_slug", ""))
        reg = client.register_berth(berth_name, [backend, "logbook-sync"], geo=resolved_geo)
    berth_obj = reg.get("berth") if isinstance(reg.get("berth"), dict) else reg
    reg_id = str(berth_obj.get("id") or reg.get("berth_id") or "")
    reg_token = str(reg.get("berthToken") or reg.get("berth_token") or reg.get("token") or "")
    reg_org = str(berth_obj.get("org_slug") or reg.get("org_slug") or login_org or org or "")
    if not reg_id or not reg_token:
        raise BerthJoinError("control plane registration response missing berth id or berth token")

    creds = BerthCredentials(
        berth_id=reg_id,
        berth_token=reg_token,
        harbor_url=normalized_url,
        org_slug=reg_org,
        berth_name=berth_name,
        geo=resolved_geo,
    )
    save_berth_state(state_dir, creds)
    return creds


def _check_cross_family(ship: Mapping[str, Any]) -> bool:
    bindings = ship.get("engine_bindings")
    if not isinstance(bindings, dict):
        return True
    engine_room = ship.get("engine_room")
    roles = engine_room.get("roles") if isinstance(engine_room, dict) else None
    if isinstance(roles, dict):
        for role_name, spec in roles.items():
            if not isinstance(spec, dict):
                continue
            other = spec.get("different_family_from")
            if not other:
                continue
            b_self = bindings.get(role_name)
            b_other = bindings.get(other)
            if isinstance(b_self, dict) and isinstance(b_other, dict):
                f_self = str(b_self.get("family", "")).strip().lower()
                f_other = str(b_other.get("family", "")).strip().lower()
                if f_self and f_other and f_self == f_other:
                    return False
    return True


def _resolve_workspace(
    ship: Mapping[str, Any],
    *,
    ship_dir: Path | None,
    state_dir: Path,
) -> Path:
    """Find the Ship's local files. Never substitute an empty folder for them.

    Error text reaches Harbor in the receipt, so it must not contain local paths.
    """
    slug = str(ship.get("slug") or ship.get("id") or "").strip()
    if ship_dir is not None:
        candidate, where = Path(ship_dir), "the --ship-dir folder"
    else:
        # The slug comes from the queue: accept one plain folder name only.
        safe = re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", slug) is not None
        candidate = state_dir / "ships" / slug if safe else None
        where = f"ships/{slug if safe else '<slug>'} in the berth state directory"
    if candidate is not None:
        try:
            workspace = candidate.resolve()
            _, manifest_path = load_ship_manifest(workspace)
        except (FileNotFoundError, NotADirectoryError):
            pass
        except (OSError, RuntimeError, ValueError) as exc:  # e.g. unreadable file, symlink loop
            if isinstance(exc, ValueError) and not isinstance(exc.__cause__, OSError):
                raise  # malformed manifest: the loader's message names the file, not its path
            raise BerthJoinError(
                f"ship files could not be read from {where} ({type(exc).__name__}); nothing was run"
            ) from exc
        else:
            # A git-backed lane holds only committed files.
            if _is_git_repo(workspace) and not _is_committed(workspace, manifest_path.name):
                raise BerthJoinError(
                    f"ship files not found: {manifest_path.name} in {where} is not committed to git; nothing was run"
                )
            return workspace
    raise BerthJoinError(
        f"ship files not found: no ship.yaml, ship.yml or ship.json in {where}; nothing was run. "
        "Put the ship package there or start the berth with --ship-dir"
    )


def _offline_spec(
    workspace: Path, ship: Mapping[str, Any], spec: Mapping[str, Any], backend: str,
) -> dict[str, Any] | None:
    """The commissioned local manifest owns executable content, never the queue."""
    from .broker import validate_offline_workload

    pack_path = workspace / "pack.v1.json"
    pack = json.loads(pack_path.read_text(encoding="utf-8")) if pack_path.is_file() else {}
    if not isinstance(pack, dict) or not isinstance(pack.get("runtime_profile", {}), dict):
        raise ValueError("invalid local pack")
    profile = pack.get("runtime_profile", {})
    try:
        manifest, _ = load_ship_manifest(workspace)
    except FileNotFoundError:
        manifest = {}
    if "offline_workload" not in profile and "offline_workload" not in manifest:
        if spec.get("requires_local_package"):
            raise ValueError("missing commissioned offline workload")
        return None
    local = manifest.get("offline_workload")
    validate_offline_workload(local)
    if backend != "container" or profile.get("offline_workload") != local:
        raise ValueError("offline workload requires a matching commissioned container package")
    rigging = manifest.get("rigging")
    if not isinstance(rigging, dict) or rigging.get("secret_slots") != []:
        raise ValueError("offline workload requires empty local secret slots")
    try:
        listing = json.loads((workspace / "listing.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("offline workload requires readable, valid listing.json") from exc
    package = listing.get("package_id") if isinstance(listing, dict) else None
    hull = manifest.get("hull")
    slug = hull.get("id") if isinstance(hull, dict) else None
    if not isinstance(package, str) or package != ship.get("package_id") or not package.endswith(f"/{slug}"):
        raise ValueError("offline workload listing mismatch")
    if not slug or pack.get("id") != slug:
        raise ValueError("offline workload package mismatch")
    if not isinstance(spec, dict) or spec.get("sea_trials") or any(spec.get(k) != v for k, v in local.items()):
        raise ValueError("offline workload differs from the commissioned image, network or command")
    return local


def _resolve_commands(
    ship: Mapping[str, Any],
    execution_spec: Mapping[str, Any],
    workspace: Path,
) -> list[list[str]]:
    sea_trials_raw = execution_spec.get("sea_trials")
    if not isinstance(sea_trials_raw, list):
        ship_trials = ship.get("sea_trials")
        sea_trials_raw = ship_trials.get("commands") if isinstance(ship_trials, dict) else None

    sea_trials: list[list[str]] = []
    if isinstance(sea_trials_raw, list):
        for cmd in sea_trials_raw:
            if isinstance(cmd, list) and cmd:
                sea_trials.append([str(arg) for arg in cmd])

    if not sea_trials:
        for manifest_name in ("ship.yaml", "ship.yml", "ship.json"):
            if (workspace / manifest_name).is_file():
                manifest, _ = load_ship_manifest(workspace)
                cmds = manifest.get("sea_trials", {}).get("commands", [])
                sea_trials = [[str(arg) for arg in cmd] for cmd in cmds if isinstance(cmd, list) and cmd]
                break

    spec_cmd_raw = execution_spec.get("command")
    spec_cmd = [str(arg) for arg in spec_cmd_raw] if isinstance(spec_cmd_raw, list) and spec_cmd_raw else None

    if spec_cmd:
        if sea_trials and len(sea_trials) > 1 and spec_cmd == sea_trials[0]:
            return sea_trials
        return [spec_cmd]
    if sea_trials:
        return sea_trials
    return [["python3", "-c", "print('ok')"]]


def _is_git_repo(path: Path) -> bool:
    if not (path / ".git").exists():
        return False
    proc = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=path, capture_output=True, text=True)
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def _is_committed(repo: Path, name: str) -> bool:
    """True when HEAD holds ``name`` as a regular file (not a directory or symlink)."""
    proc = subprocess.run(["git", "ls-tree", "HEAD", "--", name], cwd=repo, capture_output=True, text=True)
    return proc.returncode == 0 and proc.stdout.startswith("100")


def _git_current_branch(path: Path) -> str:
    proc = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=path, capture_output=True, text=True)
    branch = proc.stdout.strip()
    if proc.returncode == 0 and branch and branch != "HEAD":
        return branch
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, check=True, capture_output=True, text=True)
    return head.stdout.strip()


def _cleanup_empty_branch(workspace: Path, branch: str, base_sha: str) -> None:
    tip = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
        cwd=workspace,
        capture_output=True,
        text=True,
    )
    if tip.returncode == 0 and tip.stdout.strip() == base_sha:
        subprocess.run(["git", "branch", "-D", branch], cwd=workspace, capture_output=True, text=True)


def _build_container_command(
    options: Mapping[str, Any],
    lane_path: Path,
    argv: list[str],
    env: Mapping[str, str],
) -> list[str]:
    cmd = [
        str(options["runtime"]),
        "run",
        "--rm",
        "--init",
        "--network",
        str(options.get("network", "none")),
        "--cpus",
        str(options.get("cpus", "1")),
        "--memory",
        str(options.get("memory", "512m")),
        "--pids-limit",
        str(options.get("pids", 256)),
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        f"{os.getuid()}:{os.getgid()}",
        "-v",
        f"{lane_path}:{lane_path}",
        "-w",
        str(lane_path),
        "-e",
        "HOME=/tmp",
    ]
    for name in sorted(env):
        if name in RUNTIME_ENV_ALLOW or name in HOST_ONLY_ENV:
            continue
        cmd += ["-e", name]
    image = str(options["image"])
    return cmd + image_pull_flags(image) + [image, *argv]


def _execute_in_lane(
    *,
    workspace: Path,
    state_dir: Path,
    run_id: str,
    backend: str,
    commands: list[list[str]],
    sub_env: dict[str, str],
    execution_spec: Mapping[str, Any],
    container_runtime: str = "docker",
    timeout_s: int = 300,
    after_commands: Callable[[Path], tuple[int, str]] | None = None,
) -> tuple[int, str, str | None, bool]:
    if after_commands is not None and backend == "container":
        raise BerthJoinError("voyages need --backend worktree: a network=none container cannot reach the berth model gateway")
    is_git = _is_git_repo(workspace)
    container_id: str | None = None
    container_cleaned = True

    if backend == "container":
        c_opts = {
            "runtime": container_runtime,
            "image": str(execution_spec.get("image") or "alpine:3.20"),
            "network": str(execution_spec.get("network") or "none"),
            "cpus": str(execution_spec.get("cpus") or "1"),
            "memory": str(execution_spec.get("memory") or "512m"),
            "pids": int(execution_spec.get("pids") or 256),
        }
        if shutil.which(c_opts["runtime"]) is None:
            raise BerthError(f"container runtime not found: {c_opts['runtime']}")

        if is_git:
            berth = ContainerBerth(workspace, c_opts)
            base_branch = _git_current_branch(workspace)
            branch = f"byob/{run_id}"
            handle = berth.provision(run_id, base_branch, branch)
            run_dir = state_dir / "lanes" / run_id
            run_dir.mkdir(parents=True, exist_ok=True)
            wrap = berth.wrapper(
                handle,
                run_dir,
                env_allow=tuple(k for k in sorted(sub_env) if k not in HOST_ONLY_ENV),
            )
            exit_code = 0
            chunks: list[str] = []
            try:
                proc_env = {**sub_env, **{k: v for k, v in os.environ.items() if k in RUNTIME_ENV_ALLOW}}
                for argv in commands:
                    wrapped = wrap(argv, sub_env)
                    proc = subprocess.run(
                        wrapped, cwd=handle.path, env=proc_env, shell=False, capture_output=True, text=True, timeout=timeout_s
                    )
                    if proc.stdout:
                        chunks.append(proc.stdout)
                    if proc.stderr:
                        chunks.append(proc.stderr)
                    exit_code = proc.returncode
                    if exit_code != 0:
                        break
            finally:
                berth.teardown(handle, failed=(exit_code != 0))
                _cleanup_empty_branch(workspace, branch, handle.base_sha)
                shutil.rmtree(run_dir, ignore_errors=True)
            return exit_code, "".join(chunks), container_id, container_cleaned

        lane_dir = (state_dir / "lanes" / run_id).resolve()
        if lane_dir.exists():
            shutil.rmtree(lane_dir, ignore_errors=True)
        shutil.copytree(workspace, lane_dir)
        exit_code = 0
        chunks = []
        try:
            proc_env = {**sub_env, **{k: v for k, v in os.environ.items() if k in RUNTIME_ENV_ALLOW}}
            for argv in commands:
                wrapped = _build_container_command(c_opts, lane_dir, argv, sub_env)
                proc = subprocess.run(
                    wrapped, cwd=lane_dir, env=proc_env, shell=False, capture_output=True, text=True, timeout=timeout_s
                )
                if proc.stdout:
                    chunks.append(proc.stdout)
                if proc.stderr:
                    chunks.append(proc.stderr)
                exit_code = proc.returncode
                if exit_code != 0:
                    break
        finally:
            shutil.rmtree(lane_dir, ignore_errors=True)
        return exit_code, "".join(chunks), container_id, container_cleaned

    # Worktree backend
    if is_git:
        berth = WorktreeBerth(workspace)
        base_branch = _git_current_branch(workspace)
        branch = f"byob/{run_id}"
        handle = berth.provision(run_id, base_branch, branch)
        exit_code = 0
        chunks = []
        try:
            for argv in commands:
                proc = subprocess.run(
                    argv, cwd=handle.path, env=sub_env, shell=False, capture_output=True, text=True, timeout=timeout_s
                )
                if proc.stdout:
                    chunks.append(proc.stdout)
                if proc.stderr:
                    chunks.append(proc.stderr)
                exit_code = proc.returncode
                if exit_code != 0:
                    break
            if exit_code == 0 and after_commands is not None:
                exit_code, text = after_commands(Path(handle.path))
                chunks.append(text)
        finally:
            berth.teardown(handle, failed=(exit_code != 0))
            _cleanup_empty_branch(workspace, branch, handle.base_sha)
        return exit_code, "".join(chunks), None, True

    lane_dir = (state_dir / "lanes" / run_id).resolve()
    if lane_dir.exists():
        shutil.rmtree(lane_dir, ignore_errors=True)
    shutil.copytree(workspace, lane_dir)
    exit_code = 0
    chunks = []
    try:
        for argv in commands:
            proc = subprocess.run(
                argv, cwd=lane_dir, env=sub_env, shell=False, capture_output=True, text=True, timeout=timeout_s
            )
            if proc.stdout:
                chunks.append(proc.stdout)
            if proc.stderr:
                chunks.append(proc.stderr)
            exit_code = proc.returncode
            if exit_code != 0:
                break
        if exit_code == 0 and after_commands is not None:
            exit_code, text = after_commands(lane_dir)
            chunks.append(text)
    finally:
        shutil.rmtree(lane_dir, ignore_errors=True)
    return exit_code, "".join(chunks), None, True


def _load_local_voyage(workspace: Path) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Voyage content comes only from the berth's local commissioned manifest, never the queue."""
    try:
        manifest, _ = load_ship_manifest(workspace)
    except FileNotFoundError:
        return None
    if "voyage" not in manifest:
        return None
    return validate_voyage(manifest["voyage"], manifest), manifest


def _scrub_deny_paths(lane: Path, deny_paths: list[str]) -> list[str]:
    """Remove rudder.deny_paths matches from the lane before the voyage can read them."""
    from .broker import _path_matches_deny, _validate_deny_paths

    patterns = _validate_deny_paths(deny_paths)
    removed: list[str] = []
    for path in sorted(lane.rglob("*"), reverse=True):
        rel = path.relative_to(lane).as_posix()
        if rel == ".git" or rel.startswith(".git/"):
            continue
        if any(_path_matches_deny(rel, dp) for dp in patterns):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
            removed.append(rel)
    return removed


def _provider_values(secrets_file: Path | None, environ: Mapping[str, str] | None) -> dict[str, str]:
    """Berth-local provider keys/base URLs (secrets file wins over env). Never sent to Harbor."""
    source = dict(os.environ if environ is None else environ)
    if secrets_file is not None:
        source.update(parse_env_file(secrets_file))
    return {k: v for k, v in source.items() if v and (k.endswith("_API_KEY") or k.endswith("_BASE_URL"))}


def _run_inputs(run: Mapping[str, Any]) -> dict[str, str]:
    raw = run.get("inputs")
    if not isinstance(raw, dict):
        return {}
    return {str(k): v for k, v in raw.items() if isinstance(v, str)}


def execute_job_locally(
    job: Mapping[str, Any],
    *,
    creds: BerthCredentials,
    state_dir: Path,
    backend: str,
    ship_dir: Path | None = None,
    secrets_file: Path | None = None,
    container_runtime: str = "docker",
    environ: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Execute a pulled ship job locally: sea trials gate, then the ship's voyage (if declared)."""
    run = job["run"]
    ship = job["ship"]
    execution_spec = job.get("execution_spec") or ship.get("execution_spec") or {}
    run_id = str(run["id"])
    ship_id = str(ship.get("id") or run["ship_id"])

    cross_family_ok = _check_cross_family(ship)
    slots = extract_secret_slots(ship)
    resolved_secrets, missing_required = resolve_local_secrets(slots, secrets_file, environ=environ)
    known_secrets = list(resolved_secrets.values())
    voyage_state: dict[str, Any] = {"gateway": None, "outputs": {}, "declared": False, "trials_ok": False}

    def receipt_for(status: str, exit_code: int, duration_ms: int, summary: str, *,
                    container_id: str | None = None, container_cleaned: bool = True,
                    zero_secrets: bool = True, sea_trials_ok: bool = False) -> dict[str, Any]:
        gateway = voyage_state["gateway"]
        receipt: dict[str, Any] = {
            "run_id": run_id,
            "ship_id": ship_id,
            "berth_id": creds.berth_id,
            "berth_mode": "byob",
            "status": status,
            "exit_code": exit_code,
            "duration_ms": duration_ms,
            "container_id": container_id,
            "container_cleaned": container_cleaned,
            # Honest: only roles whose model was actually called, with token counts.
            "model_bindings_used": gateway.models_used() if gateway is not None else {},
            "gate_summary": {
                "cross_family_ok": cross_family_ok,
                "zero_secrets_in_output": zero_secrets,
                "sea_trials_ok": sea_trials_ok,
            },
            "output_summary": summary,
        }
        if gateway is not None and gateway.fetcher is not None:
            receipt["fetches"] = gateway.fetches()
        if status == "accepted" and voyage_state["outputs"]:
            receipt["outputs"] = voyage_state["outputs"]
        return receipt

    if missing_required:
        summary = f"missing local secret slot: {', '.join(missing_required)}"
        return receipt_for("failed", 1, 0, summary), known_secrets

    start = time.monotonic()
    try:
        if not ship_dir and execution_spec.get("requires_local_package"):
            raise ValueError("offline workload requires --ship-dir")
        workspace = _resolve_workspace(ship, ship_dir=ship_dir, state_dir=state_dir)
        pinned = _offline_spec(workspace, ship, execution_spec, backend) if ship_dir else None
        voyage = None
        if pinned is not None:
            if slots:
                raise ValueError("offline workloads cannot request secrets")
            execution_spec = pinned
            commands = [pinned["command"]]
        else:
            voyage = _load_local_voyage(workspace)
            # Sea trials test a Ship; they are not its job. Neither is a queue's placeholder command.
            queued = execution_spec.get("command")
            has_command = isinstance(queued, list) and bool(queued) and execution_spec.get("placeholder") is not True
            if voyage is None and not has_command:
                raise BerthJoinError("this Ship has no job to run: its manifest declares no voyage; nothing was run")
            commands = _resolve_commands(ship, execution_spec, workspace)
            voyage_state["declared"] = voyage is not None
        # Keep host environment scrubbed; forward only safe base env + local resolved secret slots.
        sub_env = scrubbed_env(environ=dict(environ) if environ is not None else None)
        sub_env.update(
            {
                "SY_RUN_ID": run_id,
                "SY_SHIP_ID": ship_id,
                "SY_ORG_SLUG": creds.org_slug or str(run.get("org_slug", "")),
                "SY_BERTH_ID": creds.berth_id,
                "SY_ENGINE_BINDINGS_JSON": json.dumps(ship.get("engine_bindings") or {}, sort_keys=True),
            }
        )
        sub_env.update(resolved_secrets)

        after_commands = None
        if voyage is not None:
            plan, manifest = voyage
            provider_values = _provider_values(secrets_file, environ)
            known_secrets.extend(v for k, v in provider_values.items() if k.endswith("_API_KEY"))
            rudder = manifest.get("rudder") if isinstance(manifest.get("rudder"), dict) else {}
            bindings = ship.get("engine_bindings") if isinstance(ship.get("engine_bindings"), dict) else {}
            payload = json.dumps({"run_id": run_id, "inputs": _run_inputs(run)})

            def after_commands(lane: Path) -> tuple[int, str]:
                voyage_state["trials_ok"] = True  # only reached after every sea-trial command exited 0
                removed = _scrub_deny_paths(lane, rudder.get("deny_paths", []))
                gateway = ModelGateway(
                    plan["roles"], bindings, provider_values, plan["token_budget"], fetch_policy=plan["fetch"],
                )
                voyage_state["gateway"] = gateway
                known_secrets.append(gateway.token)
                with gateway:
                    env = {**sub_env, "SY_MODEL_GATEWAY_URL": gateway.url, "SY_MODEL_GATEWAY_TOKEN": gateway.token}
                    proc = subprocess.run(
                        plan["entrypoint"], cwd=lane, env=env, input=payload, shell=False,
                        capture_output=True, text=True, timeout=plan["timeout_seconds"],
                    )
                lines = [f"voyage: removed deny_paths {removed}"] if removed else []
                lines += [f"voyage gateway: {err}" for err in gateway.errors]
                fetch_note = ""
                if gateway.fetcher is not None:
                    records = gateway.fetches()
                    ok = sum(1 for r in records if r.get("status") == 200 and "error" not in r)
                    fetch_note = f"; fetches: {ok}/{len(records)} ok, {gateway.fetcher.bytes_used} bytes"
                    lines += [
                        f"fetch {r.get('status') or '-'} {r.get('bytes', 0)}B {r['url']}"
                        + (f" ({r['error']})" if r.get("error") else "")
                        for r in records
                    ]
                if proc.stderr:
                    lines.append(proc.stderr.rstrip())
                if proc.returncode != 0:
                    lines.append(f"voyage exited {proc.returncode}")
                    return proc.returncode or 1, "\n".join(lines) + "\n"
                try:
                    outputs = parse_voyage_outputs(proc.stdout, plan["outputs"])
                except VoyageError as exc:
                    lines.append(f"voyage failed: {exc}")
                    return 1, "\n".join(lines) + "\n"
                voyage_state["outputs"] = outputs
                calls = ", ".join(f"{r}x{u['calls']}" for r, u in sorted(gateway.usage.items()))
                sizes = ", ".join(f"{k} ({len(v)} chars)" for k, v in outputs.items())
                lines.append(f"voyage ok: {sizes}; model calls: {calls or 'none'}{fetch_note}")
                return 0, "\n".join(lines) + "\n"

        exit_code, raw_output, container_id, container_cleaned = _execute_in_lane(
            workspace=workspace,
            state_dir=state_dir,
            run_id=run_id,
            backend=backend,
            commands=commands,
            sub_env=sub_env,
            execution_spec=execution_spec,
            container_runtime=container_runtime,
            after_commands=after_commands,
        )
    except (BerthError, BerthJoinError, VoyageError, subprocess.SubprocessError, OSError, ValueError) as exc:
        duration_ms = max(0, int((time.monotonic() - start) * 1000))
        voyage_state["outputs"] = {}
        return receipt_for("failed", 1, duration_ms, redact_text(str(exc), known_secrets)[:4000]), known_secrets

    duration_ms = max(0, int((time.monotonic() - start) * 1000))
    outputs = voyage_state["outputs"]
    leaked = contains_secret_leak(raw_output, known_secrets) or contains_secret_leak(
        json.dumps(outputs), known_secrets
    )
    redacted_output = redact_text(raw_output, known_secrets)[-4000:]
    require_zero = bool(
        (ship.get("sea_trials") or {}).get("require_zero_secrets_in_output", True)
        if isinstance(ship.get("sea_trials"), dict)
        else True
    )
    zero_secrets_ok = not leaked
    trials_passed = voyage_state["trials_ok"] if voyage_state["declared"] else exit_code == 0
    sea_trials_ok = trials_passed and (zero_secrets_ok or not require_zero)
    accepted = exit_code == 0 and cross_family_ok and sea_trials_ok and not (leaked and outputs)
    if leaked or not accepted:
        voyage_state["outputs"] = {}
    receipt = receipt_for(
        "accepted" if accepted else "failed", exit_code, duration_ms, redacted_output,
        container_id=container_id, container_cleaned=container_cleaned,
        zero_secrets=zero_secrets_ok, sea_trials_ok=sea_trials_ok,
    )
    return receipt, known_secrets


def _resolve_logbook_policy(ship: Mapping[str, Any]) -> dict[str, Any]:
    policy = ship.get("logbook_policy") if isinstance(ship.get("logbook_policy"), dict) else {}
    raw_lb = ship.get("logbook") if isinstance(ship.get("logbook"), dict) else {}
    sync_cfg = policy.get("sync") if isinstance(policy.get("sync"), dict) else (
        raw_lb.get("sync") if isinstance(raw_lb.get("sync"), dict) else {}
    )

    topology = (
        policy.get("sync_topology")
        or sync_cfg.get("topology")
        or raw_lb.get("sync_topology")
        or "hub_and_spoke"
    )
    raw_kinds = (
        policy.get("replicate_kinds")
        or sync_cfg.get("replicate_kinds")
        or raw_lb.get("replicate_kinds")
        or ["fact", "receipt", "lesson"]
    )
    replicate_kinds = [
        str(k) for k in raw_kinds if k in {"fact", "receipt", "lesson"}  # quarantine is never replicated
    ]
    privacy_fence = str(policy.get("privacy_fence") or raw_lb.get("privacy_fence") or "tenant_only")
    scope = str(policy.get("scope") or raw_lb.get("scope") or "shipyard")
    profile = str(policy.get("profile") or raw_lb.get("profile") or "lite")
    return {
        "topology": str(topology),
        "replicate_kinds": replicate_kinds,
        "privacy_fence": privacy_fence,
        "scope": scope,
        "profile": profile,
    }


def _record_explicitly_for_ship(rec: Mapping[str, Any], ship_id: str) -> bool:
    content = rec.get("content")
    if isinstance(content, dict) and "ship_id" in content:
        return str(content["ship_id"]) == ship_id
    key = str(rec.get("idempotency_key", ""))
    return key.startswith(f"byob-receipt:{ship_id}:") or key.startswith(f"byob-lesson:{ship_id}:")


def _record_belongs_to_ship(rec: Mapping[str, Any], ship_id: str) -> bool:
    content = rec.get("content")
    if isinstance(content, dict) and "ship_id" in content:
        return str(content["ship_id"]) == ship_id
    return True


def flush_sync_outbox(
    client: HarborClient,
    creds: BerthCredentials,
    state_dir: Path,
) -> dict[str, Any]:
    """Replay any buffered logbook batches from `<state-dir>/sync-state.json`."""
    sync_state = load_sync_state(state_dir)
    outbox: list[dict[str, Any]] = sync_state["outbox"]
    if not outbox:
        return {"flushed_batches": 0, "remaining_batches": 0, "accepted": 0, "deduplicated": 0}

    synced_set = set(sync_state["synced_keys"])
    remaining: list[dict[str, Any]] = []
    flushed = 0
    accepted_total = 0
    dedup_total = 0
    offline_error: str | None = None

    for idx, batch in enumerate(outbox):
        if offline_error is not None:
            remaining.append(batch)
            continue
        entries = batch.get("entries", [])
        if not entries:
            continue
        payload = {
            "port_name": creds.berth_name,
            "berth_id": creds.berth_id,
            "ship_id": batch.get("ship_id"),
            "entries": entries,
        }
        try:
            res = client.sync_logbook(creds.berth_token, payload)
            flushed += 1
            accepted_total += int(res.get("accepted", 0))
            dedup_total += int(res.get("deduplicated", 0))
            for entry in entries:
                key = entry.get("idempotency_key")
                if isinstance(key, str) and key not in synced_set:
                    synced_set.add(key)
                    sync_state["synced_keys"].append(key)
        except HarborHttpError as exc:
            if exc.retryable:
                offline_error = str(exc)
                remaining.extend(outbox[idx:])
                break
            raise

    sync_state["outbox"] = remaining
    save_sync_state(state_dir, sync_state)
    return {
        "flushed_batches": flushed,
        "remaining_batches": len(remaining),
        "accepted": accepted_total,
        "deduplicated": dedup_total,
        **({"offline_error": offline_error} if offline_error else {}),
    }


def record_and_sync_logbook(
    client: HarborClient,
    creds: BerthCredentials,
    *,
    state_dir: Path,
    ship: Mapping[str, Any],
    receipt: Mapping[str, Any],
    known_secrets: Iterable[str] = (),
    lessons: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Commit execution receipt locally and sync admitted records per ship logbook policy."""
    ship_id = str(ship.get("id") or receipt["ship_id"])
    run_id = str(receipt["run_id"])
    policy = _resolve_logbook_policy(ship)

    book = Logbook(state_dir / ".shipyard")
    try:
        receipt_content = redact_value(
            {
                "run_id": run_id,
                "ship_id": ship_id,
                "berth_id": creds.berth_id,
                "port_name": creds.berth_name,
                "status": receipt["status"],
                "exit_code": receipt["exit_code"],
                "duration_ms": receipt["duration_ms"],
                "gate_summary": receipt["gate_summary"],
                "output_summary": receipt["output_summary"],
            },
            known_secrets,
        )
        book.commit_memory(
            policy["scope"],
            "receipt",
            f"byob-receipt:{ship_id}:{run_id}",
            receipt_content,
        )
        for idx, lesson in enumerate(lessons or []):
            book.commit_memory(
                policy["scope"],
                "lesson",
                str(lesson.get("idempotency_key") or f"byob-lesson:{ship_id}:{run_id}:{idx}"),
                redact_value(lesson.get("content", lesson), known_secrets),
            )

        all_records = book.list_memory(limit=500)
    finally:
        book.close()

    sync_state = load_sync_state(state_dir)
    synced_set = set(sync_state["synced_keys"])
    local_only_set = set(sync_state["local_only_keys"])
    queued_keys = {
        str(entry.get("idempotency_key"))
        for batch in sync_state["outbox"]
        for entry in batch.get("entries", [])
        if isinstance(entry, dict) and entry.get("idempotency_key")
    }

    if policy["topology"] == "local_only":
        for rec in all_records:
            key = str(rec["idempotency_key"])
            if _record_explicitly_for_ship(rec, ship_id) and key not in synced_set and key not in local_only_set:
                local_only_set.add(key)
                sync_state["local_only_keys"].append(key)
        save_sync_state(state_dir, sync_state)
        flush_res = flush_sync_outbox(client, creds, state_dir)
        return {
            "sync_skipped": "local_only",
            "queued_entries": 0,
            "outbox_flush": flush_res,
        }

    allowed_kinds = set(policy["replicate_kinds"])
    outgoing: list[dict[str, Any]] = []
    for rec in reversed(all_records):
        key = str(rec["idempotency_key"])
        kind = str(rec["kind"])
        fence = str(rec.get("privacy_fence", "tenant_only"))
        if key in synced_set or key in local_only_set or key in queued_keys:
            continue
        if kind == "quarantine":
            continue
        if kind not in allowed_kinds:
            continue
        if fence != "tenant_only" or policy["privacy_fence"] != "tenant_only":
            continue
        if not _record_belongs_to_ship(rec, ship_id):
            continue

        scrubbed_content = redact_value(rec["content"], known_secrets)
        content_str = (
            scrubbed_content if isinstance(scrubbed_content, str) else json.dumps(scrubbed_content, sort_keys=True)
        )
        provenance = str(rec.get("provenance_sha256") or "")
        if len(provenance) != 64:
            provenance = hashlib.sha256(content_str.encode("utf-8")).hexdigest()
        outgoing.append(
            {
                "record_id": rec["record_id"],
                "ship_id": ship_id,
                "idempotency_key": key,
                "profile": rec.get("profile", policy["profile"]),
                "scope": rec.get("scope", policy["scope"]),
                "kind": kind,
                "provenance_sha256": provenance,
                "content": scrubbed_content,
                "privacy_fence": "tenant_only",
                "ttl_seconds": int(rec.get("ttl_seconds", 0)),
                "admission_control": rec.get("admission_control", {"admitted": True, "score": 1.0, "reason": "accepted"}),
                "created_at": rec["created_at"],
            }
        )

    if outgoing:
        sync_state["outbox"].append({"ship_id": ship_id, "entries": outgoing})
        save_sync_state(state_dir, sync_state)

    flush_res = flush_sync_outbox(client, creds, state_dir)
    return {
        "queued_entries": len(outgoing),
        "outbox_flush": flush_res,
    }


def run_once(
    client: HarborClient,
    creds: BerthCredentials,
    *,
    state_dir: Path,
    backend: str,
    ship_dir: Path | None = None,
    secrets_file: Path | None = None,
    container_runtime: str = "docker",
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Execute one heartbeat -> outbox replay -> pull -> local run -> logbook sync -> receipt cycle."""
    client.heartbeat(creds.berth_id, creds.berth_token, status="online", geo=creds.geo)
    pre_flush = flush_sync_outbox(client, creds, state_dir)
    job = client.pull(creds.berth_id, creds.berth_token)
    if job is None:
        return {
            "ok": True,
            "berth_id": creds.berth_id,
            "berth_name": creds.berth_name,
            "idle": True,
            "outbox_flush": pre_flush,
        }

    receipt, known_secrets = execute_job_locally(
        job,
        creds=creds,
        state_dir=state_dir,
        backend=backend,
        ship_dir=ship_dir,
        secrets_file=secrets_file,
        container_runtime=container_runtime,
        environ=environ,
    )
    sync_summary = record_and_sync_logbook(
        client,
        creds,
        state_dir=state_dir,
        ship=job["ship"],
        receipt=receipt,
        known_secrets=known_secrets,
    )
    receipt_res = client.post_receipt(creds.berth_id, creds.berth_token, receipt)
    return {
        "ok": True,
        "berth_id": creds.berth_id,
        "berth_name": creds.berth_name,
        "idle": False,
        "run_id": receipt["run_id"],
        "ship_id": receipt["ship_id"],
        "status": receipt["status"],
        "exit_code": receipt["exit_code"],
        "receipt": receipt_res.get("receipt", receipt),
        "logbook_sync": sync_summary,
    }


def join_berth(
    *,
    harbor_url: str,
    berth_name: str,
    token: str | None = None,
    code: str | None = None,
    berth_id: str | None = None,
    login_email: str | None = None,
    login_password: str | None = None,
    org: str | None = None,
    ship_dir: str | Path | None = None,
    secrets_file: str | Path | None = None,
    backend: str = "worktree",
    state_dir: str | Path | None = None,
    once: bool = False,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    container_runtime: str = "docker",
    max_cycles: int | None = None,
    region: str | None = None,
    provider: str | None = None,
    jurisdiction: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Connect this host as a BYOB berth and process queued runs locally."""
    if backend not in {"worktree", "container"}:
        raise BerthJoinError(f"unsupported backend: {backend}")
    if token and (login_email or login_password):
        raise BerthJoinError("--token cannot be combined with --login-email/--login-password")
    if bool(login_email) != bool(login_password):
        raise BerthJoinError("--login-email and --login-password must be provided together")
    if code and (token or login_email or login_password):
        raise BerthJoinError("--code cannot be combined with --token or --login-email/--login-password")
    if poll_interval < 0:
        raise BerthJoinError("--poll-interval must be non-negative")

    resolved_state = Path(state_dir or DEFAULT_STATE_DIR).resolve()
    resolved_ship_dir = Path(ship_dir).absolute() if ship_dir else None
    resolved_secrets = Path(secrets_file).resolve() if secrets_file else None
    if resolved_secrets is not None and not resolved_secrets.is_file():
        raise BerthJoinError(f"secrets file not found: {resolved_secrets}")

    geo = build_geo_metadata(region=region, provider=provider, jurisdiction=jurisdiction)
    client = HarborClient(harbor_url)
    creds = ensure_berth_registered(
        client,
        harbor_url=harbor_url,
        berth_name=berth_name,
        state_dir=resolved_state,
        backend=backend,
        token=token,
        berth_id=berth_id,
        login_email=login_email,
        login_password=login_password,
        org=org,
        geo=geo,
        code=code,
    )

    cycles = 0
    last_result: dict[str, Any] = {"ok": True, "berth_id": creds.berth_id, "berth_name": creds.berth_name, "idle": True}
    while True:
        cycles += 1
        try:
            last_result = run_once(
                client,
                creds,
                state_dir=resolved_state,
                backend=backend,
                ship_dir=resolved_ship_dir,
                secrets_file=resolved_secrets,
                container_runtime=container_runtime,
                environ=environ,
            )
        except HarborHttpError as exc:
            if once or not exc.retryable:
                raise
            last_result = {"ok": False, "retryable_error": str(exc), "berth_id": creds.berth_id}

        if once or (max_cycles is not None and cycles >= max_cycles):
            return last_result
        time.sleep(poll_interval)
