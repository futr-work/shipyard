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

## Ship compatibility tags

Formula documents may carry optional `compatibility_tags`, and Shipbroker
`ship.yaml` manifests may carry the same tag list (or
`compatibility: {tags: [...]}`). Tags are canonical, repeatable values from
`provider:cloudflare|hetzner|aws|gcp|azure|fly|vercel|local|byob` and
`runtime:workers|container|vm|lambda|cloud-run|node|python`. `sy` infers
Cloudflare Workers from `wrangler.toml`, containers from `Dockerfile`, and
Hetzner from a berth target; explicit tags replace inference. A berth check is
`compatible`, `needs-connector`, or `incompatible`; the middle result names a
`universal:provider:<ship>-to-<berth>` connector.

All contracts are Draft 2020-12 JSON Schemas. Implementations may use other
representations internally, but interchange uses these durable shapes. Unknown
input remains data until a gate and an independent verifier turn it into an
authorized action.
