# Skunkworks

Skunkworks is the evidence-gated R&D lab for Ship Yard implementations. It is
where Python and TypeScript velocity compete with Rust and Go static binaries,
without changing the public contracts.

Candidate directions include a Rust single-binary CLI, a `memory.v1` sidecar,
and a radar crawler. Each candidate must pass the Conformance Suite, preserve
privacy fences and fail-closed gates, and publish measurements for startup,
memory, throughput, failure behavior, and exact unit cost.

## Ablation and weak-LLM retrieval benchmark protocol

1. Freeze one variable. Record the candidate, baseline, commit digest, corpus,
   metric, and expected change.
2. Run the fast pinned regression corpus first. Do not start a full LoCoMo,
   LongMemEval, or FRAMES sweep until the fast corpus is clean.
3. Judge retrieval with a weak or small LLM plus deterministic checks. Frontier
   models can mask poor recall by inventing the missing context.
4. Write an experiment log with a plain `keep` or `revert` verdict and the
   evidence that supports it.
5. Send a kept candidate to Drydock for canary, atomic cutover, promotion
   receipt, and tested rollback.

The benchmark must expose retrieval quality, admission-control behavior,
latency, memory use, and cost. A better score that cannot be reproduced is not
promotion evidence.

Drydock promotion requires conformance, no unexplained regression, a witnessed
canary, and a rollback path. A failed experiment is a Lesson, not a reason to
bypass a gate.
