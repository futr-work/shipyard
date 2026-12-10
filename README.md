# The Ship Yard Standard

The Ship Yard is **a shipyard that builds shipyards — and the ships**: a small,
open, vendor- and domain-agnostic contract layer for recursive systems.

```mermaid
flowchart TB
  K[Open Standard Kernel]
  K <--> A[Domain Shipyard A]
  K <--> B[Domain Shipyard B]
  K <--> C[Domain Shipyard C]
  A <--> SA[Ships A]
  B <--> SB[Ships B]
  C <--> SC[Ships C]
  A -. privacy-fenced feedback .-> K
  B -. privacy-fenced feedback .-> K
  C -. privacy-fenced feedback .-> K
  K --> R[Skunkworks R&D lane]
  R -->|conformance + Drydock promotion| K
```

## The eight contracts

| Contract | Purpose |
| --- | --- |
| node.v1 | Fractal identity and hierarchy |
| pack.v1 | Portable shipyard blueprint and assets |
| radar.v1 | Signals, outliers, and suggested action |
| task-packet.v1 | Portable work identity and single-writer claim |
| formula.v1 | Declarative workflow DAG and telemetry |
| memory.v1 | Scoped, idempotent memory and lessons |
| gates.v1 | Fail-closed review, spend, and promotion policy |
| projection.v1 | Read-only atlas projection |

Schemas live in `spec/schemas/`; examples are executable reference documents.
The standard freezes interfaces and trust boundaries while leaving runtimes,
languages, and domains free to compete.

## Quickstart

```sh
python3 conformance/run_conformance.py --strict
python3 conformance/check_hygiene.py
python3 -m unittest discover -s tests -p "test_*.py" -v
```

To enable GitHub Actions CI, copy `conformance/ci.workflow.yml` to
`.github/workflows/ci.yml`.

See [MANIFESTO.md](MANIFESTO.md) for the principles and
[spec/overview.md](spec/overview.md) for composition guidance.
