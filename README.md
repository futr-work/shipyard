<div align="center">

<img src="docs/assets/shipyard-hero-banner.svg" alt="Shipyard — Build Shipyards. Launch Autonomous Ships. Chart Courses to Revenue." width="100%">

<br/>

**The open standard and runnable Formula CLI for building shipyards — and launching, verifying, healing, and compounding autonomous Ships.**

<sub>Software factories stop at <code>git merge</code>. Shipyard freezes the contracts, fail-closed gates, cross-family verification, airgapped Radar, and Logbook memory so any coding agent crew can build and scale recursive autonomous systems.</sub>

<p>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/version-v0.6.0-38bdf8?style=flat-square" alt="Version v0.6.0"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-34d399?style=flat-square" alt="MIT License"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/python-3.12%2B-60a5fa?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/dependencies-0-fbbf24?style=flat-square" alt="Zero External Dependencies"></a>
  <a href="spec/schemas/"><img src="https://img.shields.io/badge/contracts-11%20JSON%20schemas-818cf8?style=flat-square" alt="11 JSON Schemas"></a>
  <a href="https://futr.work"><img src="https://img.shields.io/badge/by-futr.work-111827?style=flat-square" alt="By futr.work"></a>
</p>

<p>
  <a href="#get-it-running">Quickstart</a> ·
  <a href="#shipbroker--managed-harbor-integration">Shipbroker &amp; Harbor</a> ·
  <a href="#why-shipyard">Why Shipyard</a> ·
  <a href="#30000ft-architecture">Architecture</a> ·
  <a href="#closed-loop-voyage">Closed-Loop Voyage</a> ·
  <a href="#the-five-hard-fail-closed-gates">Five Hard Gates</a> ·
  <a href="#pluggable-crew--advisor">Crew &amp; Advisor</a> ·
  <a href="#airgapped-radar">Radar</a> ·
  <a href="#public-contract-primitives">11 Primitives</a> ·
  <a href="#cli-reference">CLI</a> ·
  <a href="#conformance-drydock--skunkworks">Conformance</a>
</p>

</div>

---

> **Agents:** if you were asked to get Shipyard running or inspect this repository, start with [`llms.txt`](llms.txt) and follow [Get it running](#get-it-running) step by step. You do not need to install third-party Python dependencies (`python3 >= 3.12` stdlib + SQLite3 is everything). After `bin/sy init --demo`, you are done when `python3 conformance/run_conformance.py --strict`, `python3 conformance/check_hygiene.py`, and `bin/sy check --packet examples/packets/sample-order.toml --json` all exit `0`.

---

## Get it running

This takes under a minute on macOS or Linux with **Python 3.12+** and **Git** — zero external packages required.

**1. Clone the repository** (and optionally install `sy` on your `PATH`):

```bash
git clone https://github.com/futr-work/shipyard.git
cd shipyard

# Optional: expose `sy` globally in your environment, or invoke `./bin/sy` directly
pip install -e .
```

**Pinned install (no clone).** Install a tagged release straight from GitHub so every machine runs the same `sy`:

```bash
pip install "git+https://github.com/futr-work/shipyard@v0.6.0"

# uv equivalents
uv tool install "git+https://github.com/futr-work/shipyard@v0.6.0"   # isolated `sy` on PATH
uv pip install "git+https://github.com/futr-work/shipyard@v0.6.0"    # into the active environment
```

Pin a tag (`@vX.Y.Z`), not `@main`. Release notes are in [`CHANGELOG.md`](CHANGELOG.md).

**2. Initialize a Shipyard configuration** in your repository:

```bash
bin/sy init --demo
```

This creates a starter `shipyard.toml` and prepares `.shipyard/` for isolated worktree berths, SQLite Logbook receipts, and read-only Bridge projections. `--demo` wires two deterministic, model-free adapters (`python3 -m shipyard.demo_adapter builder|verifier`, families `demo-builder` / `demo-verifier`) so the quickstart runs end to end; plain `bin/sy init` leaves the builder and verifier commands empty for you to fill in (see [`examples/shipyard.toml`](examples/shipyard.toml) and [`examples/adapters/`](examples/adapters/README.md)). Replace the demo adapters before doing real work.

> **Base branch:** Orders default to `base_branch = "main"`. If your repository uses another default branch (for example `master`), set `base_branch` in the Order or `yard.base_branch` in `shipyard.toml`; `sy check` and `sy sling` report a missing base branch instead of failing inside `git worktree add`.

**3. Validate an Order before dispatching any agent** (Material Readiness + WIP + family checks):

```bash
bin/sy check --packet examples/packets/sample-order.toml --json
```

**4. Send an Order through the closed-loop Formula:**

```bash
# Preview gate checks and the execution plan without running adapters
bin/sy sling --packet examples/packets/sample-order.toml --dock local --dry-run --json
```

With `[adapters.builder]` and `[adapters.verifier]` configured in `shipyard.toml` (two distinct `family` values — see [Pluggable Crew & Advisor](#pluggable-crew--advisor)), run the full Builder &rarr; Pre-Outfit &rarr; Cross-Family Verifier &rarr; Dock voyage:

```bash
bin/sy sling --packet examples/packets/sample-order.toml --dock local
```

> **Builders must commit their own changes.** The Builder runs inside the isolated Berth worktree on the Order's task branch and must `git commit` its work before exiting. Shipyard then requires a clean worktree and an advanced `HEAD`; uncommitted changes fail the run with `unclean_worktree`. The reference [`agy_builder.py`](examples/adapters/agy_builder.py) does this with `--auto-commit`.

## Shipbroker & Managed Harbor Integration (`sy commission`, `sy launch`, `sy berth join`)

Shipyard is the open runtime underneath the **futr.work** three-layer stack:

1. **[Shipbroker](https://github.com/futr-work/shipbroker) (`https://ships.futr.work`)** — Portable `ship.v1` / `listing.v1` blueprints, automated Classification Society, and [Interactive Ship Maker](https://ships.futr.work/maker.html) (with the [Magic Shipbuilder Master Prompt](https://github.com/futr-work/shipbroker/blob/main/docs/MAGIC-SHIPBUILDER-PROMPT.md)).
2. **Shipyard (`bin/sy`, this repo)** — Zero-dependency runtime, isolated Berths (`WorktreeBerth` / `ContainerBerth`), 5 fail-closed Gates, and SQLite Logbook.
3. **Managed Harbor (`https://app.futr.work`)** — Hosted control plane for commissioning Ships, hot-swapping AI models, managing charters, and attaching your own VPS or workstation as a Bring-Your-Own-Berth (BYOB) runner.

- **Browse Verified Free & Commercial Ships:** [Shipbroker Directory (`ships.futr.work`)](https://ships.futr.work/)
- **Draft a New Ship in Plain English:** [Ship Maker (`ships.futr.work/maker.html`)](https://ships.futr.work/maker.html)
- **Open Managed Harbor:** [futr.work Harbor (`app.futr.work`)](https://app.futr.work)

**Commission & launch any Shipbroker package locally:**

```bash
bin/sy commission /path/to/shipbroker/examples/tugboat-pr-babysitter --dest .harbor/tugboat --json
# Readiness check + Sea Trials (fails closed on UNBOUND roles unless --dry-run is set)
bin/sy launch .harbor/tugboat --dry-run --json
# Dispatch an Order through sy sling using .harbor/tugboat/shipyard.toml (default --dock local)
bin/sy launch .harbor/tugboat --execute --packet examples/packets/sample-order.toml --json
```

`sy commission` parses `ship.yaml` / `ship.yml` with Shipyard's strict zero-dependency YAML subset parser (supporting wrapped multi-line scalars, block scalars, flow collections, and zero-indented block sequences while failing closed on duplicate keys, anchors/aliases/tags, merge keys, control characters, ambiguous leading-zero ints, and malformed or non-finite input), compiles it into `pack.v1.json`, initializes `.shipyard/logbook.db` with a commissioning receipt, and runs scrubbed offline Sea Trials. By default `sy launch` verifies bindings and Sea Trials (`mode: "ready"`, or `"dry_run"` with `--dry-run`); pass `--execute --packet <ORDER>` to execute through `sy sling` (with `--dock local` by default, or `--dock pr` / `--dock merge` when allowed by `bridge.approval_gates` and configured in `[dock]`).

**Attach your own VPS or Mac as a BYOB Berth to `app.futr.work` (secrets never leave your machine):**

```bash
bin/sy berth join \
  --harbor-url https://app.futr.work \
  --berth-id <BERTH_ID_FROM_HARBOR> \
  --berth-name my-berth-01 \
  --token <ONE_TIME_BERTH_TOKEN> \
  --ship-dir /path/to/ship-package
```

The berth needs the Ship's own files. It reads them from `--ship-dir`, or from `ships/<slug>` in the berth state directory (`--state-dir`) when one berth serves several Ships. When `--ship-dir` is set, it is the only place checked. If there is no `ship.yaml`, `ship.yml` or `ship.json` there, the berth runs nothing and reports the run as `failed`. If the folder is a git repository, the manifest file must be committed; the berth does not detect uncommitted edits to it.

The Ship also needs a job: a `voyage` in its manifest, an offline workload, or a real command from the queue. A queue marks a stand-in command with `execution_spec.placeholder: true`. If there is no `voyage` or offline workload and the queue's command is missing or marked that way, the berth runs nothing and reports the run as `failed`. Sea trials alone don't count as a job.

`sy berth join` pulls queued runs over HTTPS, executes them inside local isolated Berths with your local credentials, scrubs secret material before reporting, and syncs multi-port Logbook receipts back to your Harbor.

**5. Inspect live Yard status, Radar signals, and the Logbook:**

```bash
# Read-only Yard & recent voyage projection
bin/sy status --json

# Run airgapped Radar against a bounded advisory feed + fleet inventory
bin/sy radar scan \
  --feed examples/feeds/sample-advisories.json \
  --inventory examples/inventory.json \
  --emit-orders-dir .shipyard/orders \
  --json

# Inspect committed receipts and Lessons in the SQLite Logbook
bin/sy logbook list --json
bin/sy logbook stats --json
```

---

## Why Shipyard

### Three Acts

1. **Coding agents** turn an interactive terminal into a faster pair of hands.
2. **Software factories** parallelize coding agents to produce code at machine speed — and then stop at `git merge`.
3. **Shipyard** builds the shipyard itself as a portable Pack, launches autonomous **Ships**, enforces naval constraint management across isolated Berths, senses drift via airgapped **Radar**, and compounds **Lessons** upward across privacy-fenced Domain Shipyards.

Shipyard stands cleanly on one unified maritime vocabulary: **Shipyard**, **Ships**, **Packs**, **Harbor Intake**, **Radar**, **Orders & Formulas**, **Governor & Crew**, **Advisor**, **Berths**, **Class Survey**, **Logbook**, **Bridge**, **Drydock**, and **Skunkworks**.

### The Six Founding Principles

<table>
  <tr>
    <td width="50%" valign="top">
      <h4>1. A Shipyard Never Sails With Its Ships</h4>
      Builders keep an independent vantage point, separate authority, and a clean trust boundary between production work and inspection.
    </td>
    <td width="50%" valign="top">
      <h4>2. A Shipyard Is Itself Just a Pack</h4>
      Recursion is a feature: the same declarative <code>pack.v1</code> blueprint describes an edge Ship, a Domain Shipyard, or the Meta-Shipyard.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h4>3. Hardware &amp; Crew Are Disposable</h4>
      Machines, desks, agent harnesses, and models change constantly. Schemas, receipts, Logbook Lessons, and fail-closed gates are the durable keel.
    </td>
    <td width="50%" valign="top">
      <h4>4. Truth Beats Optimism</h4>
      Fail closed. Verify independently across model families on exact commit SHAs. Treat untrusted input as data, never authority.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <h4>5. Sense &rarr; Heal &rarr; Learn &rarr; Lessons</h4>
      Every incident, failed pre-outfit check, or scrapped attempt compounds upward into Logbook Lessons that prevent repeat failures fleet-wide.
    </td>
    <td width="50%" valign="top">
      <h4>6. Skunkworks Is First-Class</h4>
      Freeze interfaces, not implementations. Rival harnesses and alternative engines compete openly through the Conformance Suite and Drydock.
    </td>
  </tr>
</table>

### Real-World Shipyard Constraint Management

Agentic engineering rarely stalls because agents cannot write code fast enough — it stalls on integration, verification bandwidth, and half-finished work piling up. Shipyard translates proven naval shipbuilding discipline directly into code (see [`guide/04-constraint-management-and-real-shipyard-ops.md`](guide/04-constraint-management-and-real-shipyard-ops.md)):

| Shipyard Habit | Shipyard Equivalent | What It Prevents |
|---|---|---|
| **Work packaging** | Scoped `task-packet.v1` Order (objective, target files, acceptance checks) | Scope sprawl and unrequested refactors |
| **Build by zone, not layer** | Vertical-slice Berths with optional `enforce_zone_scope = true` | Merge collisions and ambiguous ownership |
| **Material readiness gates** | `sy check` validates spec, branch, target files, and clean base before launch | Agents inventing assumptions on vague specs |
| **Pre-outfitting before dock** | Tests, conformance, and hygiene run inside the isolated Berth | Blocking `main` or discovering broken builds at merge |
| **Pull from verification** | Hard `max_wip` cap + optional external `wip_check_command` | Launching 20 parallel agents into a parked review backlog |
| **Independent class survey** | `verifier.family != builder.family` pinned to the exact 40-char commit SHA | Self-grading drift and stale approvals |
| **Where steel stops** | **Scrap-and-Rebrief Cap** (`max_revise`) discards messy berths and logs a Lesson | Nursing a drifting diff instead of tightening the brief |

---

## 30,000ft Architecture

Every layer speaks one unified vocabulary. Your own environment plugs its concrete tools, models, and runtime backends into these agnostic slots:

<p align="center">
  <img src="docs/assets/shipyard-architecture.svg" alt="Shipyard 30,000ft Recursive Architecture: Harbor Intake, Bridge, Radar, Meta-Shipyard, Domain Shipyards, Autonomous Ships, and Hardened Waterfront" width="100%">
</p>

- **Layer 3 — Meta-Shipyard (`bin/sy`)**: Runs Formulas through the 5 hard gates, routes Crew & Advisor adapters, commits receipts/Lessons to the Logbook, and graduates new engines through Drydock & Skunkworks.
- **Layer 2 — Domain Shipyards**: Composed `pack.v1` blueprints (software engineering, growth/SEO, media/content, operations, or customer-deployed shipyards) with privacy-fenced Logbook banks.
- **Layer 1 — Autonomous Ships**: Deployed edge units sailing on the Open Ocean, reporting telemetry upward to Radar and writing receipts to their Logbook.
- **Hardened Waterfront**: Separates the trusted control plane from untrusted Crew sandboxes, with pluggable Berth backends (`git worktree` today; container and cluster job backends pluggable behind the same contract).

---

## Closed-Loop Voyage

Every `sy sling` run executes the exact same fail-closed voyage — including self-bootstrapped voyages against this repository itself:

<p align="center">
  <img src="docs/assets/shipyard-voyage.svg" alt="Shipyard v0.3 Closed-Loop Voyage: Sense/Intake, Gate Check, Zone Berth, Pre-Outfit, Class Survey, The Dock, Closeout, Repair Loop with Advisor, and Scrap-and-Rebrief Cap" width="100%">
</p>

---

## The Five Hard Fail-Closed Gates

All five gates are enforced deterministically in [`shipyard/gates.py`](shipyard/gates.py) and [`shipyard/engine.py`](shipyard/engine.py):

| Gate | Default Enforcement | Fail-Closed Behavior |
|---|---|---|
| **1. Material Readiness** | Required on `check` and `sling` | Blocks launch if packet fields, objective, target files, or pre-outfit commands are missing or malformed. |
| **2. Pull-from-Verification WIP Cap** | `max_wip = 2` (+ optional `wip_check_command`) | Blocks new dispatches when open work exceeds verification capacity. |
| **3. Spec-Digest Lock** | SHA-256 of packet frozen at launch | Aborts immediately if the Order mutates mid-voyage (separate change orders from execution runs). |
| **4. Pre-Outfit & Zone Scope** | Runs all `pre_outfit` commands in isolated Berth | Rejects unclean worktrees, failing checks, or edits outside `zone_paths` / `target_files` before Verifier wakes. |
| **5. Cross-Family Class Survey + Scrap Cap** | `verifier.family != builder.family`, `max_revise = 2` | Requires unambiguous `OPERATOR_VERDICT: ACCEPT` + exact 40-char `REVIEWED_COMMIT == HEAD`; scraps the berth and logs a Lesson if rounds exceed `max_revise`. |

Overrides (`--force --force-reason "..."`) are audited into `forced_overrides` inside the run receipt and Logbook — silent bypasses are never permitted.

---

## Pluggable Crew & Advisor

### Who owns the work?

A **Shipmate** is the crew member responsible for a specific outcome. A **station** describes the work they own, the decisions they can make and the evidence they owe the next person. The responsibility survives a change of model or Berth.

The operator sets the mission and decides what to delegate. A Captain can direct work within those limits. A First Officer can coordinate handoffs between station leads. Neither title grants credentials or overrides a gate. The [comms.v1 example](examples/comms.json) shows a Captain recording a gate decision and issuing an all-stop.

| Station in a build voyage | Responsibility | Handoff |
|---|---|---|
| First Officer | Turn a signal into a bounded Order with acceptance criteria | Objective, allowed zone and checks for the Builder |
| Builder | Implement the Order in an isolated Berth | Exact commit and diff for the Verifier after checks pass |
| Verifier | Review that commit independently using a different model family | Verdict tied to the commit, with reasons for any revision |
| Advisor | When configured, advise after a Pre-Outfit failure or a `REVISE` verdict | Read-only guidance for the next attempt |

**What runs today.** The First Officer is an example of how to organize work. The [Formula engine](shipyard/engine.py) runs the configured Builder, Verifier and optional Advisor adapters. A Ship can group responsibilities under department leads without running a model for each title. The engine and its [gates](shipyard/gates.py) enforce policy, and the Logbook preserves the evidence.

For a commissioned Ship, describe the crew in the [Shipbroker package](https://github.com/futr-work/shipbroker#shipmates-and-stations). The buyer binds the required capabilities in their Harbor. A role in a package does not automatically become a Formula step.

### Configure the adapters

Shipyard is completely harness- and vendor-agnostic. Point `[adapters.builder]`, `[adapters.verifier]`, and optional `[adapters.advisor]` at **any** CLI coding agent, custom wrapper script, or local model runner that reads `SY_*` environment variables. Always use **absolute paths** because adapters execute with `cwd` set to `.shipyard/worktrees/<run_id>`.

Ready-to-use, zero-dependency reference CLI adapter templates live in [`examples/adapters/`](examples/adapters/README.md) ([`agy_builder.py`](examples/adapters/agy_builder.py), [`agy_verifier.py`](examples/adapters/agy_verifier.py), and the generic CLI adapter guide):

```toml
[yard]
name = "my-shipyard"
base_branch = "main"

[gates]
max_wip = 2
max_revise = 2
enforce_zone_scope = true

[adapters.builder]
# Any coding agent CLI or wrapper script (Family A)
command = ["python3", "/path/to/shipyard/examples/adapters/agy_builder.py", "--auto-commit"]
family = "family-a"

[adapters.verifier]
# Independent read-only surveyor from a different model family (Family B != A)
command = ["python3", "/path/to/shipyard/examples/adapters/agy_verifier.py"]
family = "family-b"

[adapters.advisor]
# Optional frontier strategist: silent on Round 0, wakes read-only on Round >= 1.
# Runs outside the worktree (cwd = run_dir) and fails closed if the worktree changes.
name = "strategist"
family = "family-c"
command = ["python3", "/path/to/adapters/advisor_agent.py"]
timeout_s = 300

[dock]
pr_command = ["python3", "/path/to/adapters/open_pr.py"]
merge_command = []
```

**Why the Advisor pattern matters:** On clean first-pass tasks (Round 0), `[adapters.advisor]` never runs — zero extra latency or token burn. If Pre-Outfit fails or the Verifier returns `REVISE`, the Advisor wakes once with the failing diff and feedback, emits bounded tactical guidance for the Builder, and is strictly verified not to have mutated a single byte of the worktree.

---

## Airgapped Radar

`sy radar scan` ([`shipyard/radar.py`](shipyard/radar.py)) continuously matches external CVE, security, drift, or opportunity feeds (JSON, Atom, or RSS) against your fleet [`examples/inventory.json`](examples/inventory.json) — while treating every incoming byte as **untrusted input**:

```bash
bin/sy radar scan \
  --feed examples/feeds/sample-advisories.json \
  --inventory examples/inventory.json \
  --emit-orders-dir .shipyard/orders \
  --json
```

- **Strict transport & filesystem guards:** Local files opened with `O_NOFOLLOW`; HTTP(S) feeds restricted to loopback unless `--allow-remote` is explicitly passed; redirects and non-HTTP(S) schemes rejected; hostile signal IDs sanitized against path traversal and TOML injection.
- **Tiered emission:** Low/medium-risk matches (`Tier 1–2`) emit ready-to-validate Order TOMLs; high-risk infrastructure matches (`Tier 3`) emit **read-only `.drydock-brief.json` briefs** for human approval — Radar never deploys, spends money, or touches production credentials.

---

## Public Contract Primitives

The standard stays intentionally small. Every primitive maps directly to one JSON Schema in [`spec/schemas/`](spec/schemas/) beside a validated example in [`examples/`](examples/):

| # | Contract | Role | Schema | Example |
|---|---|---|---|---|
| 1 | `node.v1` | Shipyard identity, tier, and recursive hierarchy | [`node.v1.schema.json`](spec/schemas/node.v1.schema.json) | [`node.json`](examples/node.json) |
| 2 | `pack.v1` | Portable blueprint for a Ship or Domain Shipyard | [`pack.v1.schema.json`](spec/schemas/pack.v1.schema.json) | [`pack.json`](examples/pack.json) |
| 3 | `radar.v1` | Untrusted signal sensing, severity, and fleet match | [`radar.v1.schema.json`](spec/schemas/radar.v1.schema.json) | [`radar.json`](examples/radar.json) |
| 4 | `task-packet.v1` | Durable `tsk_` Order identity, zone, and claim | [`task-packet.v1.schema.json`](spec/schemas/task-packet.v1.schema.json) | [`task-packet.json`](examples/task-packet.json) |
| 5 | `formula.v1` | Repeatable multi-step DAG with progress & `$` economics | [`formula.v1.schema.json`](spec/schemas/formula.v1.schema.json) | [`formula.json`](examples/formula.json) |
| 6 | `memory.v1` | 4-layer Logbook (`lite`/`hybrid`/`full`), admission & Lessons | [`memory.v1.schema.json`](spec/schemas/memory.v1.schema.json) | [`memory.json`](examples/memory.json) |
| 7 | `gates.v1` | Fail-closed Drydock review, spend, and promotion policy | [`gates.v1.schema.json`](spec/schemas/gates.v1.schema.json) | [`gates.json`](examples/gates.json) |
| 8 | `projection.v1` | Read-only Bridge snapshot with zero mutation authority | [`projection.v1.schema.json`](spec/schemas/projection.v1.schema.json) | [`projection.json`](examples/projection.json) |
| 9 | `wake.v1` | Finished voyages envelope for the Bridge (`sy projection wake`) | [`wake.v1.schema.json`](spec/schemas/wake.v1.schema.json) | [`wake.json`](examples/wake.json) |
| 10 | `course.v1` | In-flight voyages envelope for the Bridge (`sy projection course`) | [`course.v1.schema.json`](spec/schemas/course.v1.schema.json) | [`course.json`](examples/course.json) |
| 11 | `comms.v1` | Structured crew communication, gate decisions, and all-stop records | [`comms.v1.schema.json`](spec/schemas/comms.v1.schema.json) | [`comms.json`](examples/comms.json) |

---

## CLI Reference

Run via `./bin/sy` (zero install) or `sy` (after `pip install -e .`):

| Command | Description |
|---|---|
| `sy init [--config PATH] [--force]` | Scaffold `shipyard.toml` and initialize `.shipyard/` state. |
| `sy check --packet FILE [--config PATH] [--json]` | Run Material Readiness, WIP cap, and family checks without executing adapters. |
| `sy sling --packet FILE [--config PATH] [--dock local\|pr\|merge] [--dry-run] [--force --force-reason TEXT] [--keep-worktree] [--json]` | Execute the closed-loop Formula (alias: `sy run`) with fail-closed gates and audited `--force` overrides. |
| `sy status [--limit N] [--config PATH] [--json]` | Emit current Yard status and latest `projection.v1` Bridge snapshot. |
| `sy projection export\|radar\|wake\|course [--limit N] [--json]` | Export read-only Bridge projection, Radar, Wake, or Course documents. |
| `sy radar scan --feed URI_OR_PATH --inventory FILE [--emit-orders-dir DIR] [--allow-remote] [--json]` | Match bounded JSON/Atom/RSS feeds against inventory; emit Tier 1–2 Orders or Tier 3 Drydock briefs. |
| `sy commission PACKAGE [--dest DIR] [--force] [--tag TAG ... \| --no-tags] [--json]` | Validate a Shipbroker `ship.v1` package (`ship.yaml`/`ship.yml`/`ship.json`), rerun Sea Trials, compile `pack.v1.json`, and record a Logbook receipt (including tag provenance). |
| `sy compatibility TARGET (--berth-json JSON \| --berth-file FILE) [--tag TAG ... \| --no-tags] [--json]` | Compare a commissioned Harbor (`pack.v1.json`) or Ship package's provider/runtime tags against a berth (`compatible`, `needs-connector`, `incompatible`, `unknown`). |
| `sy launch HARBOR_DIR [--dry-run] [--execute --packet FILE [--config PATH] [--dock local\|pr\|merge] [--force --force-reason TEXT] [--keep-worktree]] [--json]` | Verify a commissioned Harbor (`ready` / `--dry-run`), or pass `--execute --packet FILE` to dispatch the Order through `sy sling` (defaults to `<HARBOR_DIR>/shipyard.toml` and `--dock local`). |
| `sy berth join --harbor-url URL --berth-id ID --berth-name NAME --token TOKEN [--ship-dir DIR] [--state-dir DIR] [--once]` | Attach a local VPS or workstation to Managed Harbor (`app.futr.work`) as a BYOB Berth with local-only secrets and multi-port Logbook sync. |
| `sy logbook list [--scope S] [--kind K] [--limit N] [--json]` | List admitted Logbook entries (`fact`, `receipt`, `lesson`, `quarantine`). |
| `sy logbook search QUERY [--scope S] [--limit N] [--json]` | Search Logbook entries using SQLite FTS/token lookup. |
| `sy logbook stats [--json]` | Show Logbook counts by kind and scope. |
| `sy logbook commit --scope S --kind K --idempotency-key KEY --content TEXT [--json]` | Idempotently commit a structured fact, receipt, lesson, or quarantine record. |

---

## Shipbroker: the Packaging Layer

[Shipbroker](https://github.com/futr-work/shipbroker) sits on top of Shipyard. Shipbroker owns how a Ship is described and trusted: the `ship.v1` manifest, the vessel taxonomy, the Classification Society validator, and the signed registry. Shipyard owns how it runs: the `sy` Formula engine, its five gates, Berths, cross-family verification, and the Logbook.

A Ship crosses from one layer to the other with two commands:

```bash
sy commission path/to/ship-package --dest .harbor/my-ship        # check ship.v1, rerun sea trials, compile pack.v1
sy launch .harbor/my-ship                                        # verify readiness, bindings, and sea trials
sy launch .harbor/my-ship --execute --packet order.toml          # dispatch the Order through sy sling (--dock local default)
```

Shipbroker never runs a Ship, and Shipyard never defines one; `pack.v1` is the contract between them.

`pack.v1` and `formula.v1` support optional `compatibility_tags` (at most one `provider:*` and one
`runtime:*` from the closed vocabulary in [`examples/compatibility-tags.json`](examples/compatibility-tags.json)).
`sy commission` derives tags from top-level regular build markers (`wrangler.toml` → Cloudflare Workers,
`Dockerfile` → container; ambiguous combined markers emit `[]` non-fatally until disambiguated with `--tag`)
and accepts explicit `--tag` overrides without altering `futr-work/shipbroker`'s closed `ship.v1` schema. `sy compatibility`
evaluates a symmetric four-state truth table (`compatible`, `needs-connector`, `incompatible`, `unknown`).

---

## Conformance, Drydock & Skunkworks

Any alternative implementation in [`skunkworks/`](skunkworks/README.md) proves compatibility by passing all three repository checks:

```bash
# 1. Strict JSON schema conformance across all examples and live contracts
python3 conformance/run_conformance.py --strict

# 2. Public hygiene gate (zero secrets, credentials, or local filesystem paths)
python3 conformance/check_hygiene.py

# 3. Full unit & end-to-end CLI test suite (stdlib unittest)
python3 -m unittest discover -s tests -p "test_*.py" -v
```

The CI workflow lives in [`.github/workflows/ci.yml`](.github/workflows/ci.yml); adapter subprocesses run with a scrubbed environment (allowlist only, ambient tokens are dropped).

---

## Documentation & Reading Order

| Surface | Path | Purpose |
|---|---|---|
| **Manifesto** | [`MANIFESTO.md`](MANIFESTO.md) | Why Shipyard exists and the six founding principles. |
| **Guide Index** | [`guide/README.md`](guide/README.md) | Structured operator & builder handbook: |
| | [`guide/01-beyond-software-factories.md`](guide/01-beyond-software-factories.md) | From coding agents and software factories to autonomous Ships. |
| | [`guide/02-four-layer-memory-and-honest-benchmarks.md`](guide/02-four-layer-memory-and-honest-benchmarks.md) | Four-layer Logbook design, admission control, and retrieval hygiene. |
| | [`guide/03-drydock-and-skunkworks.md`](guide/03-drydock-and-skunkworks.md) | Canary promotion, shallow forks, and competing engine benchmarks. |
| | [`guide/04-constraint-management-and-real-shipyard-ops.md`](guide/04-constraint-management-and-real-shipyard-ops.md) | Naval constraint management translated to multi-agent engineering. |
| **Contracts** | [`spec/overview.md`](spec/overview.md) | How the eleven JSON schemas compose end-to-end. |
| **Ship packaging** | [`futr-work/shipbroker`](https://github.com/futr-work/shipbroker) | The `ship.v1` standard, vessel taxonomy, classification, and registry that `sy commission` consumes. |
| **Examples** | [`examples/`](examples/) | Validated schema fixtures, `shipyard.toml`, sample Orders, Packs, Radar feeds, and zero-dep CLI adapter templates in [`examples/adapters/`](examples/adapters/README.md). |
| **Agent Index** | [`llms.txt`](llms.txt) & [`AGENTS.md`](AGENTS.md) | Compact entrypoint and contributor rules for coding agents. |
| **Skunkworks** | [`skunkworks/README.md`](skunkworks/README.md) | Experimental engines, pluggable Berths, and Bridge renderers competing against the Conformance Suite. |

---

<p align="center">
  MIT Licensed · Stewarded by <a href="https://futr.work">futr.work</a> · Built for teams and agents that ship past <code>git merge</code>.
</p>

### Offline container workloads

For a trusted local package, include a listing.json with the full package_id and an optional
offline_workload in the ship manifest. Supply image (local sha256 image ID), command
(argv) and network ("none"). Commission locally, then use the container backend with
--ship-dir set to the commissioned directory. Keep credentials and unrelated files outside
that directory. The package owns its command, and the pulled job must agree with it.
A queue can set requires_local_package on the execution spec to require --ship-dir and
a commissioned offline workload. Sea trials remain independent of workload execution.
