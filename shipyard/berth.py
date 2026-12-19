"""Lane Runtime (Berth): where a voyage's isolated checkout lives (RFC #9).

Backends: ``worktree`` (local git worktree) and ``container`` (clean local clone; builder,
pre_outfit, and verifier run in an ephemeral rootless-by-default container with explicit
limits; optional advisor and dock hooks remain host-side). Kubernetes is intentionally
not a backend.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from .adapters import RUNTIME_ENV_ALLOW

BACKENDS = ("worktree", "container")


def image_pull_flags(image: str) -> list[str]:
    """A local image ID must never trigger a host-side registry lookup."""
    return ["--pull=never"] if image.startswith("sha256:") else []


class BerthError(RuntimeError):
    """Raised for Berth provisioning or teardown failures."""


@dataclass(frozen=True)
class LaneHandle:
    run_id: str
    path: Path
    branch: str
    base_sha: str


class LaneBerth(Protocol):
    def provision(self, run_id: str, base_branch: str, branch: str) -> LaneHandle: ...
    def teardown(self, handle: LaneHandle, *, keep: bool = False, failed: bool = False) -> None: ...


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], cwd=root, check=check, capture_output=True, text=True)


def missing_base_branch(root: Path, base_branch: str) -> str | None:
    """Return an actionable error when ``root`` is a git repo without ``base_branch``.

    Returns ``None`` when the branch resolves to a commit or ``root`` is not a git work tree.
    """
    if _git(root, "rev-parse", "--is-inside-work-tree", check=False).returncode != 0:
        return None
    if _git(root, "rev-parse", "--verify", "--quiet", f"{base_branch}^{{commit}}", check=False).returncode == 0:
        return None
    current = _git(root, "symbolic-ref", "-q", "--short", "HEAD", check=False).stdout.strip()
    hint = f"; the current branch is '{current}'" if current else ""
    return (
        f"base branch '{base_branch}' not found in {root}{hint}. "
        "Set base_branch in the Order (or yard.base_branch in shipyard.toml) to an existing branch"
        + (f", or rename it with `git branch -m {current} {base_branch}`" if current else "")
        + "."
    )


class WorktreeBerth:
    """Local git worktree lane under ``<root>/.shipyard/worktrees/<run_id>``."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def path_for(self, run_id: str) -> Path:
        return self.root / ".shipyard" / "worktrees" / run_id

    def provision(self, run_id: str, base_branch: str, branch: str) -> LaneHandle:
        path = self.path_for(run_id)
        missing = missing_base_branch(self.root, base_branch)
        if missing:
            raise BerthError(missing)
        path.parent.mkdir(parents=True, exist_ok=True)
        if _git(self.root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0:
            raise BerthError(f"branch already exists: {branch} (left by an earlier run; delete it with `git branch -D {branch}` or use a new branch)")
        _git(self.root, "worktree", "add", "-b", branch, str(path), base_branch)
        base_sha = _git(path, "rev-parse", "HEAD").stdout.strip()
        return LaneHandle(run_id, path, branch, base_sha)

    def teardown(self, handle: LaneHandle, *, keep: bool = False, failed: bool = False) -> None:
        if keep:
            return
        if handle.path.exists():
            _git(self.root, "worktree", "remove", "--force", str(handle.path), check=False)
        if failed:
            # Drop an empty task branch so the same packet can be retried; branches with commits are kept.
            tip = _git(self.root, "rev-parse", handle.branch, check=False).stdout.strip()
            if tip and tip == handle.base_sha:
                _git(self.root, "branch", "-D", handle.branch, check=False)


DEFAULT_CONTAINER = {"runtime": "docker", "image": "", "cpus": "2", "memory": "4g", "pids": 512, "network": "none"}
HOST_ONLY_ENV = frozenset({"PATH", "HOME", "TMPDIR", "PYTHONPATH", "VIRTUAL_ENV", "SYSTEMROOT"})


class ContainerBerth(WorktreeBerth):
    """Clean ``git clone`` lane; builder, pre_outfit, and verifier run in an ephemeral container.

    The lane and run dir are bind-mounted at the same absolute paths, so SY_* paths stay valid.
    Network is off unless ``network`` is set explicitly. Only variables already scrubbed by
    ``scrubbed_env`` (plus ``env_allow``, excluding runtime connection variables and host-only
    path variables unless explicitly allowed) are forwarded by name. Optional advisor
    (read-only verified) and dock hooks remain host-side by design.
    """

    def __init__(self, root: Path, options: dict | None = None):
        super().__init__(root)
        self.options = {**DEFAULT_CONTAINER, **(options or {})}
        if not self.options["image"]:
            raise BerthError("lanes.container.image is required for the container backend")
        if shutil.which(self.options["runtime"]) is None:
            raise BerthError(f"container runtime not found: {self.options['runtime']}")

    def provision(self, run_id: str, base_branch: str, branch: str) -> LaneHandle:
        path = self.path_for(run_id)
        missing = missing_base_branch(self.root, base_branch)
        if missing:
            raise BerthError(missing)
        path.parent.mkdir(parents=True, exist_ok=True)
        if _git(self.root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False).returncode == 0:
            raise BerthError(f"branch already exists: {branch} (left by an earlier run; delete it with `git branch -D {branch}` or use a new branch)")
        try:
            _git(self.root, "clone", "--quiet", "--no-hardlinks", "--branch", base_branch, str(self.root), str(path))
            origin = _git(self.root, "remote", "get-url", "origin", check=False)
            if origin.returncode == 0 and origin.stdout.strip():
                origin_url = origin.stdout.strip()
                if not origin_url.startswith(("/", "~")) and "://" not in origin_url and ":" not in origin_url.split("/", 1)[0]:
                    candidate = (self.root / origin_url).resolve()
                    if candidate.exists():
                        origin_url = str(candidate)
                _git(path, "remote", "set-url", "origin", origin_url)
            else:
                _git(path, "remote", "remove", "origin")
            _git(path, "checkout", "-q", "-b", branch)
            base_sha = _git(path, "rev-parse", "HEAD").stdout.strip()
        except Exception:
            shutil.rmtree(path, ignore_errors=True)
            raise
        return LaneHandle(run_id, path, branch, base_sha)

    def wrapper(self, handle: LaneHandle, run_dir: Path, env_allow: tuple[str, ...] | list[str] = ()):
        o = self.options
        explicit = frozenset(env_allow)
        def wrap(argv: list[str], env: dict[str, str]) -> list[str]:
            cmd = [o["runtime"], "run", "--rm", "--init", "--network", str(o["network"]), "--cpus", str(o["cpus"]),
                   "--memory", str(o["memory"]), "--pids-limit", str(o["pids"]), "--cap-drop", "ALL",
                   "--security-opt", "no-new-privileges", "--user", f"{os.getuid()}:{os.getgid()}",
                   "-v", f"{handle.path}:{handle.path}", "-v", f"{run_dir}:{run_dir}:ro", "-w", str(handle.path)]
            if "HOME" not in explicit:
                cmd += ["-e", "HOME=/tmp"]
            for name in sorted(env):
                if name in RUNTIME_ENV_ALLOW:
                    continue
                if name in HOST_ONLY_ENV and name not in explicit:
                    continue
                cmd += ["-e", name]
            return cmd + image_pull_flags(o["image"]) + [o["image"], *argv]
        return wrap

    def teardown(self, handle: LaneHandle, *, keep: bool = False, failed: bool = False) -> None:
        if keep:
            return
        tip = _git(handle.path, "rev-parse", "HEAD", check=False).stdout.strip() if handle.path.exists() else ""
        if tip and tip != handle.base_sha:
            # Preserve the lane's commits in the main repo before removing the clone.
            fetched = _git(self.root, "fetch", str(handle.path), f"HEAD:refs/heads/{handle.branch}", check=False)
            preserved = _git(self.root, "rev-parse", "--verify", "--quiet", f"refs/heads/{handle.branch}", check=False).stdout.strip()
            if fetched.returncode != 0 or preserved != tip:
                detail = (fetched.stderr or fetched.stdout).strip() or f"expected {tip}, got {preserved or 'missing'}"
                raise BerthError(f"failed to preserve lane branch {handle.branch} (lane kept at {handle.path}): {detail}")
        shutil.rmtree(handle.path, ignore_errors=True)


def get_berth(backend: str, root: Path, options: dict | None = None) -> LaneBerth:
    if backend == "worktree":
        return WorktreeBerth(root)
    if backend == "container":
        return ContainerBerth(root, options)
    raise BerthError(f"unknown lanes.backend: {backend}")
