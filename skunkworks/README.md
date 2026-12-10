# Skunkworks Charter

Skunkworks is the isolated R&D lane for implementations that may become
interchangeable with the standard. Experiments may include a Rust single-binary
CLI or formula runner, a `memory.v1` sidecar, or a radar crawler. The lane is
allowed to move quickly, but it does not weaken the public contracts.

Every candidate must:

1. pass the complete Conformance Suite against the same examples and negative
   cases;
2. publish a measured benchmark table covering workload, runtime, memory,
   throughput, and failure behavior;
3. show that privacy fences, fail-closed gates, and receipts remain intact; and
4. enter Drydock as a canary before any atomic cutover.

Drydock promotion requires a reproducible conformance result, no unexplained
   regressions against the incumbent, an observed canary, a tested rollback
   path, and an explicit promotion receipt. A failed canary is data for the
   next experiment, not permission to bypass the gate.
