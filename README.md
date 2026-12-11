# Ship Yard

> Software factories stop at `git merge`. Ship Yard is the open standard for
> building, launching, and compounding autonomous Ships — a shipyard that
> builds shipyards — and the ships.

Ship Yard is a small, public contract layer for recursive autonomous systems.
It freezes interfaces and trust boundaries while implementations, languages,
and domains compete behind them.

## Three acts

1. **Coding agents** make an interactive session a faster pair of hands.
2. **Software factories** make production code at machine speed, then stop at
   `git merge`.
3. **Ship Yard** launches Ships, measures their economics, heals failures, and
   compounds Lessons across privacy-fenced Domain Shipyards.

Ship Yard builds on lessons learned from Rendition 1 edge pods and spatial
atlases in `futr.work`'s first-generation factory work. It now stands cleanly
on one unified Ship Yard vocabulary: Ships, Packs, Radar, Orders & Formulas,
Logbook, Bridge, Drydock, and Skunkworks.

## The eight primitives

The standard stays small. Each primitive maps directly to one schema in
[`spec/schemas/`](spec/schemas/).

1. `node.v1` — Ship Yard identity and hierarchy.
2. `pack.v1` — portable blueprint for a Ship or Domain Shipyard.
3. `radar.v1` — continuous sensing of untrusted signals, outliers, drift, and opportunities.
4. `task-packet.v1` — durable Order identity and single-writer claim.
5. `formula.v1` — repeatable multi-step DAG with live step progress and telemetry.
6. `memory.v1` — the four-layer Logbook, Lessons, recall, and admission.
7. `gates.v1` — fail-closed Drydock review, spend, and promotion policy.
8. `projection.v1` — the read-only Bridge projection with no authority.

Orders are durable `tsk_` work orders. Formulas are repeatable DAGs that show
live progress such as `12 of 13` and exact `$` unit economics. Packs stamp out
Ships or entire Domain Shipyards. The Logbook uses `lite`, `hybrid`, or `full`
profiles. The Bridge exists to check Radar, active Formula strips, exact `$`
unit cost, Logbook Lessons, and `Needs You` gates — not to become 50 bloated
admin forms. Drydock governs canaries and promotion; Skunkworks is where
implementations prove themselves before launch.

```mermaid
flowchart TB
  K[Ship Yard Open Standard]
  K <--> A[Domain Shipyard A]
  K <--> B[Domain Shipyard B]
  K <--> C[Domain Shipyard C]
  A <--> PA[Ships A]
  B <--> PB[Ships B]
  C <--> PC[Ships C]
  PA -. privacy-fenced Radar and receipts .-> A
  A -. privacy-fenced Lessons .-> PA
  PB -. privacy-fenced Radar and receipts .-> B
  B -. privacy-fenced Lessons .-> PB
  PC -. privacy-fenced Radar and receipts .-> C
  C -. privacy-fenced Lessons .-> PC
  K <--> S[Skunkworks]
  S -->|Conformance + benchmarks| D[Drydock]
  D --> K
```

## 60-second quickstart

Initialize and inspect a runnable Formula CLI:

```sh
bin/sy init
bin/sy check --packet examples/packets/sample-order.toml
bin/sy sling --packet examples/packets/sample-order.toml --dock local
bin/sy status --json
```

Run the three checks from the repository root:

```sh
python3 conformance/run_conformance.py --strict
python3 conformance/check_hygiene.py
python3 -m unittest discover -s tests -p "test_*.py" -v
```

Radar matches bounded local feeds to an inventory and treats every signal as
untrusted input:

```sh
sy radar scan --feed examples/feeds/sample-advisories.json \
  --inventory examples/inventory.json --emit-orders-dir .shipyard/orders --json
```

HTTP(S) feeds must be loopback unless `--allow-remote` is explicitly supplied;
redirects and other URL schemes are rejected. An optional `[adapters.advisor]`
runs only before a revision-round Builder, never on a successful Round 0, and
is fail-closed if it changes the worktree.

The schemas and contract composition live in [`spec/`](spec/). Start with the
founding argument in [`MANIFESTO.md`](MANIFESTO.md), then use the
[Ship Yard Guide](guide/README.md). Agents can use [`llms.txt`](llms.txt) as
the compact index. CI is templated in
[`conformance/ci.workflow.yml`](conformance/ci.workflow.yml).

To understand a contract, read its schema beside its example. To launch a new
Ship, make it pass the Conformance Suite, measure it in Skunkworks, and
promote it through Drydock.
