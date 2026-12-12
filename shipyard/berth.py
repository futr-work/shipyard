"""Lane Runtime (Berth): where a voyage's isolated checkout lives (RFC #9).

Only the ``worktree`` backend is implemented. ``container`` is reserved and fails closed
until it exists; ``k8s-job`` is out of scope for this RFC.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

BACKENDS = ("worktree", "container")


class BerthError(RuntimeError):
    """Raised for Berth provisioning failures."""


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


class WorktreeBerth:
    """Local git worktree lane under ``<root>/.shipyard/worktrees/<run_id>``."""

    def __init__(self, root: Path):
        self.root = Path(root)

    def path_for(self, run_id: str) -> Path:
        return self.root / ".shipyard" / "worktrees" / run_id

    def provision(self, run_id: str, base_branch: str, branch: str) -> LaneHandle:
        path = self.path_for(run_id)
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


def get_berth(backend: str, root: Path) -> LaneBerth:
    if backend == "worktree":
        return WorktreeBerth(root)
    if backend == "container":
        raise BerthError("lanes.backend 'container' is not implemented yet (see RFC #9)")
    raise BerthError(f"unknown lanes.backend: {backend}")
