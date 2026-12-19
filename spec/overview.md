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

### Ship compatibility tags

Shipbroker `ship.yaml` and Formula documents may carry a `tags` array containing
at most one provider and one runtime tag. The vocabulary is deliberately closed:
`provider:cloudflare|hetzner|aws|gcp|azure|fly|vercel|local|byob` and
`runtime:workers|container|vm|lambda|cloud-run|node|python`. `sy commission`
derives missing tags from `wrangler.toml` (Cloudflare Workers), `Dockerfile`
(containers), and deployment/berth descriptors. A declared tag for a category
overrides that inferred category. `sy compatibility` compares those tags with a
berth descriptor and returns `compatible`, `needs-connector` (including the
named `universal:provider:A<->provider:B` connector), or `incompatible`.

All contracts are Draft 2020-12 JSON Schemas. Implementations may use other
representations internally, but interchange uses these durable shapes. Unknown
input remains data until a gate and an independent verifier turn it into an
authorized action.
