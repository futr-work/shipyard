# Contract architecture

The contracts form a small composition rather than a monolith. `node` gives
the recursive topology; `pack` describes what a node can instantiate. `radar`
turns observations into untrusted signals, and `task-packet` carries a bounded
piece of work with a capture receipt. `formula` executes that work as a DAG.

`memory` stores scoped facts, receipts, lessons, and quarantine records.
`gates` defines the fail-closed policy around input, independent verification,
human decisions, spend, and Drydock promotion. `projection` is a read-only
atlas assembled from those records; it grants no authority. `wake` and `course`
project finished and in-flight voyages, while `comms` records Bridge VHF radio
channels, orders, hails, captain gate decisions, and emergency all-stop events.
`node` and `projection` support a canonical dual-coordinate `datum` (`geo` +
`chart`) binding physical placement to logical chart hierarchy.

All contracts are Draft 2020-12 JSON Schemas. Implementations may use other
representations internally, but interchange uses these durable shapes. Unknown
input remains data until a gate and an independent verifier turn it into an
authorized action.

## Provider & Runtime Compatibility Tags

`pack.v1` and `formula.v1` support an optional `compatibility_tags` array using a
closed vocabulary of at most one `provider:<cloudflare|hetzner|aws|gcp|azure|fly|vercel|local|byob>`
tag and at most one `runtime:<workers|container|vm|lambda|cloud-run|node|python>` tag.
Both JSON Schemas enforce uniqueness and per-category cardinality via Draft 2020-12
`uniqueItems` and `allOf` (`contains` + `minContains: 0` + `maxContains: 1`).

`ship.v1` is owned exclusively by `futr-work/shipbroker` (currently `additionalProperties: false`);
Shipyard never redefines `ship.v1` or reads undeclared `ship.v1` fields. Instead, `sy commission`
derives tags from an optional Shipyard-owned `.shipyard-tags.json` sidecar (for deterministic
re-commissioning across `--force` runs) or top-level regular non-symlink build-marker files
(`wrangler.toml`/`wrangler.json`/`wrangler.jsonc` → coupled bundle `provider:cloudflare` +
`runtime:workers`; `Dockerfile`/`Containerfile` → `runtime:container`; if both marker sets exist
together, inference is non-fatal and emits `[]` with a warning until disambiguated via `--tag` or
`.shipyard-tags.json`). `sy commission` accepts explicit `--tag` overrides (or `--no-tags` to clear
tags), records per-category provenance (`compatibility_tags_source`) and `compatibility_warnings` in
both the commission result and Logbook receipt, and omits `compatibility_tags` from `pack.v1.json`
when empty.

**Verified consumer compatibility:** Checked against `futr-work/shipbroker@fcfbbe1db9b7bfdbaa80282f6923ad94d5b7ae38`
and `futr-work/harbor-app@9e9fa95fab14f6d457267d62c5266736bca641e3` — neither repository vendors
`pack.v1.schema.json` or rejects unknown top-level `pack.v1.json` fields.

`sy compatibility` evaluates a symmetric four-state truth table (`compatible`, `needs-connector`,
`incompatible`, `unknown`) so missing metadata never produces a false-negative `incompatible`
verdict. When `needs-connector` is returned, `connector` carries a symbolic connector identifier
(`universal:provider:<ship><->provider:<berth>`). See `examples/compatibility-tags.json`.
