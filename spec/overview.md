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
derives tags from top-level regular build-marker files (`wrangler.toml`/`wrangler.json`/`wrangler.jsonc`
→ `provider:cloudflare` + `runtime:workers`; `Dockerfile`/`Containerfile` → `runtime:container`;
if both marker sets exist together, inference is non-fatal and emits `[]` until disambiguated via
`--tag`), accepts explicit `--tag` overrides, and omits `compatibility_tags` from `pack.v1.json`
when empty (packages with a top-level `wrangler.*` or `Dockerfile`/`Containerfile` will record the
derived `compatibility_tags` in `pack.v1.json` on commission/re-commission).

`sy compatibility` evaluates a symmetric four-state truth table (`compatible`, `needs-connector`,
`incompatible`, `unknown`) so missing metadata never produces a false-negative `incompatible`
verdict. When `needs-connector` is returned, `connector` carries a symbolic connector identifier
(`universal:provider:<ship><->provider:<berth>`). See `examples/compatibility-tags.json`.
