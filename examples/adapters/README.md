# Shipyard CLI Adapters

Shipyard (`sy sling` and `sy launch --execute --packet ...`) delegates building and cross-family verification to external executables configured in `shipyard.toml`. This directory provides two standalone, zero-dependency reference adapters—[`agy_builder.py`](agy_builder.py) and [`agy_verifier.py`](agy_verifier.py)—written solely with the Python 3.12+ standard library.

## 1. Overview

Shipyard's adapter contract is vendor-, domain-, and runtime-agnostic:

- **Zero external dependencies**: Both reference scripts run on Python 3.12+ stdlib only (`argparse`, `json`, `math`, `os`, `pathlib`, `re`, `stat`, `subprocess` with `shell=False`, `sys`).
- **Any coding CLI**: While they default to `--cli agy`, both scripts wrap any non-interactive CLI agent via flags or `SY_ADAPTER_*` environment variables.
- **Process boundary**: Shipyard executes each adapter directly as an `argv` array (`shell=False`) with `cwd` set to the isolated Berth git worktree (or inside a container lane).

---

## 2. Execution Environment & Substitutions

Shipyard executes adapters via `shipyard.adapters.run_adapter` with a **300-second** hard subprocess timeout. Both `agy_builder.py` and `agy_verifier.py` default `--timeout` to `270` seconds so the wrapped agent CLI times out cleanly before Shipyard's outer 300s limit.

### Scrubbed Environment (`BASE_ENV_ALLOW` + `env_allow`)

To prevent ambient credentials from leaking into adapters, Shipyard scrubs `os.environ` down to `BASE_ENV_ALLOW`:

```text
PATH, HOME, LANG, LC_ALL, LC_CTYPE, TERM, TMPDIR, TZ,
PYTHONPATH, PYTHONIOENCODING, VIRTUAL_ENV, SYSTEMROOT
```

Any additional variable required by your CLI (such as an API key or endpoint URL) must be explicitly allowlisted per adapter in `shipyard.toml`:

```toml
env_allow = ["MY_PROVIDER_API_KEY"]
```

> In container lanes (`lanes.backend = "container"`), `RUNTIME_ENV_ALLOW` (`DOCKER_HOST`, `DOCKER_CONFIG`, `DOCKER_CONTEXT`, `CONTAINER_HOST`, `XDG_RUNTIME_DIR`) is passed only to the host container runtime CLI and is never forwarded into the container.

### `SY_*` Environment Variables & `{placeholder}` Substitutions

Shipyard injects the following environment variables and supports literal `{placeholder}` replacements in `command` argv entries (unknown `{tokens}` are left unchanged; no Python format-string evaluation is performed):

| Environment Variable | `{placeholder}` | Description |
| :--- | :--- | :--- |
| `SY_PROMPT_FILE` | `{prompt_file}` | Path to JSON payload `{"packet": {...}, "feedback": "..."}` |
| `SY_WORKTREE` | `{worktree}` | Absolute path to the isolated Berth worktree (`cwd`) |
| `SY_RUN_ID` | `{run_id}` | Unique Shipyard run identifier |
| `SY_PACKET_ID` | `{packet_id}` | Order `packet_id` |
| `SY_BRANCH` | `{branch}` | Target git branch for the run |
| `SY_BASE_BRANCH` | `{base_branch}` | Base git branch (defaults to `"main"`) |
| `SY_BASE_SHA` | `{base_sha}` | Base commit SHA (40-char lowercase hex) |
| `SY_HEAD_SHA` | `{head_sha}` | Commit SHA under review (Verifier / Dock; `""` for Builder) |
| `SY_DIFF_FILE` | `{diff_file}` | Path to `diff-<round>.patch` (Verifier; `""` for Builder) |
| `SY_ROUND` | `{round}` | Zero-based revision round (`"0"`, `"1"`, ...) |
| `SY_TITLE` | `{title}` | PR title (Dock only; `""` for Builder / Verifier) |
| `SY_BODY_FILE` | `{body_file}` | Path to PR body Markdown file (Dock only; `""` otherwise) |
| `SY_PR_URL` | `{pr_url}` | Created PR URL (merge Dock only; `""` otherwise) |

---

## 3. Marker Contract & Fail-Closed Guarantees

Shipyard parses line-oriented `KEY: VALUE` markers from `stdout + "\n" + stderr` using strict fail-closed rules (`shipyard/gates.py`, `shipyard/engine.py`).

### Canonical Markers

| Marker | Emitted By | Requirement & Validation |
| :--- | :--- | :--- |
| `BUILDER_COMMIT` | Builder (optional for engine; always emitted by `agy_builder.py`) | Exact 40-char lowercase hex SHA (`^[0-9a-f]{40}$`). If present, must match `git rev-parse HEAD`. |
| `OPERATOR_VERDICT` | Verifier (required) | Must be exactly `ACCEPT` or `REVISE`. |
| `REVIEWED_COMMIT` | Verifier (required) | Exact 40-char lowercase hex SHA matching `HEAD` (and `SY_HEAD_SHA`). |
| `PAID_COST_USD` | Verifier / Advisor (and emitted by `agy_builder.py` for telemetry consistency) | Finite, non-negative number (`>= 0`, no `NaN`/`Inf`/booleans). Missing marker defaults to `0.0`; malformed or conflicting value fails closed. `shipyard/engine.py` aggregates Verifier and Advisor costs. |
| `PR_URL` | Dock (`pr_command`) | URL of the opened PR (first `PR_URL:` line in stdout, or last non-empty line if omitted). |

### Fail-Closed Guarantees

1. **Exact 40-char lowercase hex SHA**: All commit markers (`BUILDER_COMMIT`, `REVIEWED_COMMIT`) and SHA env vars (`SY_BASE_SHA`, `SY_HEAD_SHA`) must match `^[0-9a-f]{40}$`. Short SHAs, uppercase hex, or branch names are rejected.
2. **Unambiguous single values**: `parse_marker` rejects empty marker values or multiple differing values for the same marker key. Both reference adapters also sanitize agent summary lines matching any reserved marker prefix (`BUILDER_COMMIT`, `OPERATOR_VERDICT`, `REVIEWED_COMMIT`, `PAID_COST_USD`, `PR_URL`) by prefixing them with `| ` so freeform text cannot collide with canonical markers.
3. **Clean Builder git state & advancement (the Builder commits its own work)**: Shipyard never commits on the Builder's behalf. The Builder must `git commit` its changes on `SY_BRANCH` before exiting (with `agy_builder.py`, pass `--auto-commit` if the wrapped CLI does not commit); leftover changes fail the run with `unclean_worktree`. After the Builder exits, the worktree must have a clean `git status --porcelain`, remain on `refs/heads/<SY_BRANCH>` (never detached HEAD), advance `HEAD` beyond `SY_BASE_SHA` (and beyond the previous round's `HEAD`), and descend from `SY_BASE_SHA` (`git merge-base --is-ancestor`).
4. **Read-only Verifier worktree check**: `agy_verifier.py` records `git status --porcelain`, `git rev-parse HEAD`, and `git symbolic-ref -q HEAD` before and after invoking the CLI and fails closed (`verifier mutated worktree`) if any file, commit, or branch ref changed. Diffs and repo contents are framed as untrusted data inside a dynamically sized backtick fence.
5. **Cross-family verification**: `adapters.builder.family` and `adapters.verifier.family` in `shipyard.toml` must both be non-empty and must differ case-insensitively (`builder.family.lower() != verifier.family.lower()`), enforced at config/preflight and run time.

---

## 4. `shipyard.toml` Example

Use **absolute paths** for adapter scripts because Shipyard sets `cwd` to `.shipyard/worktrees/<run_id>`, not the repository root:

```toml
[yard]
name = "my-project"
base_branch = "main"

[gates]
max_wip = 2
max_revise = 2
wip_check_command = []
enforce_zone_scope = false
zone_paths = []

[adapters.builder]
family = "model-family-a"
command = [
  "python3",
  "/path/to/shipyard/examples/adapters/agy_builder.py",
  "--model", "builder-model-id",
  "--auto-commit",
]
env_allow = ["MY_BUILDER_API_KEY"]

[adapters.verifier]
family = "model-family-b"
command = [
  "python3",
  "/path/to/shipyard/examples/adapters/agy_verifier.py",
  "--model", "verifier-model-id",
]
env_allow = ["MY_VERIFIER_API_KEY"]

[adapters.advisor]
name = "local-strategist"
family = "advisor"
command = []
timeout_s = 300

[dock]
pr_command = []
merge_command = []
```

---

## 5. Adapting to Other CLI Agents or Custom Wrappers

### Adapting `agy_builder.py` / `agy_verifier.py` via Flags

Both reference scripts expose flags (and `SY_ADAPTER_CLI`, `SY_ADAPTER_MODEL`, `SY_ADAPTER_EFFORT` env overrides — add any `SY_ADAPTER_*` variable you rely on to `env_allow` in `shipyard.toml` so Shipyard's environment scrubber forwards it) to match arbitrary non-interactive CLI conventions:

| Flag | Default (Builder / Verifier) | Purpose |
| :--- | :--- | :--- |
| `--cli` | `agy` (or `SY_ADAPTER_CLI`) | Target CLI executable name or absolute path |
| `--model` | `""` (or `SY_ADAPTER_MODEL`) | Passed as `--model <val>` when non-empty |
| `--effort` | `""` (or `SY_ADAPTER_EFFORT`) | Passed as `--effort <val>` when non-empty |
| `--mode` | `accept-edits` / `plan` | Passed as `--mode <val>`; pass `--mode ""` to omit |
| `--output-format` | `text` | `text`, `json`, or `""` to omit `--output-format` |
| `--prompt-flag` | `--print` | Prompt flag preceding the prompt; pass `--prompt-flag ""` to omit |
| `--prompt-delivery` | `arg` | `arg` (append prompt to `argv`, bounded to 120 KiB to stay below Linux `MAX_ARG_STRLEN`) or `stdin` (pipe prompt on stdin) |
| `--no-disable-slash-commands` | disabled by default (`--disable-slash-commands` passed) | Omit `--disable-slash-commands` for CLIs that do not support it |
| `--extra-arg` | `[]` | Repeatable literal argument forwarded to the CLI |
| `--auto-commit` | `false` *(Builder only)* | Stage and commit dirty changes after CLI exit (uses `--git-name` `"Shipyard Builder"` / `--git-email` `"builder@example.invalid"` fallback) |
| `--max-diff-bytes` | `98304` *(Verifier only)* | Cap embedded diff size (96 KiB default, leaving headroom for `arg` prompt delivery; pair larger values with `--prompt-delivery stdin`) |
| `--timeout` | `270` | Subprocess timeout in seconds |

Example adapting to a CLI that reads prompts from `stdin`, uses `--quiet`, and rejects `--mode` / `--output-format` / `--disable-slash-commands`:

```toml
[adapters.builder]
family = "custom-builder"
command = [
  "python3",
  "/path/to/shipyard/examples/adapters/agy_builder.py",
  "--cli", "my-agent-cli",
  "--prompt-flag", "",
  "--prompt-delivery", "stdin",
  "--mode", "",
  "--output-format", "",
  "--no-disable-slash-commands",
  "--extra-arg", "--quiet",
  "--auto-commit",
]
```

When `--output-format json` is used, both adapters also extract fields from a top-level JSON object (`result`/`response`/`output`/`text`/`message`/`summary` and `rationale`, `builder_commit`/`commit_sha`, `reviewed_commit`/`reviewed_commit_sha`, `operator_verdict`/`verdict`, and `paid_cost_usd`/`total_cost_usd`/`cost_usd` at top level or inside `usage`), failing closed if JSON fields conflict with text markers.

### Writing a Minimal Custom Wrapper

If you prefer a purpose-built script instead of the reference templates, a minimal Builder only needs to read `SY_PROMPT_FILE`, modify and commit inside `SY_WORKTREE`, and print `BUILDER_COMMIT` and `PAID_COST_USD`:

```python
#!/usr/bin/env python3
import json, os, subprocess
from pathlib import Path

payload = json.loads(Path(os.environ["SY_PROMPT_FILE"]).read_text(encoding="utf-8"))
worktree = Path(os.environ["SY_WORKTREE"])
# ... invoke your tool/agent inside `worktree` and create a clean commit on SY_BRANCH ...
head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=worktree, text=True).strip()
print(f"BUILDER_COMMIT: {head}")
print("PAID_COST_USD: 0.00")
```

A minimal Verifier reads `SY_PROMPT_FILE` and `SY_DIFF_FILE` (without modifying `SY_WORKTREE`), checks `SY_HEAD_SHA`, and prints:

```text
OPERATOR_VERDICT: ACCEPT
REVIEWED_COMMIT: <40-char lowercase hex SHA>
PAID_COST_USD: 0.00
```

---

## 6. Offline Verification with Mock CLIs

You can test the full adapter contract offline—including prompt parsing, CLI argv construction, `--auto-commit`, JSON/text marker parsing, read-only verifier enforcement, and fail-closed error paths—using mock CLI scripts without network access or live agent credentials:

```bash
python3 -m unittest tests/test_example_adapters.py -v
```
