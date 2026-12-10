# The Logbook: Four-Layer Memory and Honest Benchmarks

Memory is not a giant prompt. The Logbook is a stack with different jobs and
different failure modes. It carries the 4-layer memory system and its
first-class Lessons layer.

## The four layers

1. **Tiny curated bootstrap markdown.** Put only durable orientation here:
   names, boundaries, and a few non-negotiable rules. If it keeps growing, the
   Ship is hiding a missing Logbook operation.
2. **Short-lived hot context.** Keep the current Order, recent tool results,
   and active decisions close to the voyage. Let them expire instead of
   polluting the durable Logbook.
3. **Automatic recall.** At check-in and on every turn, retrieve the narrowest
   useful context. Recall is automatic, scoped, and visible in receipts; no one
   should have to remember to ask the Ship to remember.
4. **Canonical `memory.v1` store.** Use `lite`, `hybrid`, or `full` profiles
   according to the Ship's cost and retention needs. Facts, receipts, Lessons,
   and quarantine records need provenance and a privacy fence.

The Logbook MCP surface stays four operations: `commit`, `search`, `proactive`,
and `stats`. `commit` has admission control. A candidate can be rejected with
a reason before it contaminates recall. `search` retrieves scoped records.
`proactive` supplies relevant context at the right boundary. `stats` makes
quality, latency, and cost inspectable.

## Benchmark the hard part

Frontier models can compensate for bad retrieval. They infer the missing fact,
guess the likely Lesson, and make a weak Logbook look brilliant. That is not a
memory benchmark.

Use a pinned regression corpus and a weak or small LLM judge. Measure recall,
precision, latency, admission behavior, and exact `$` cost. Run the fast corpus
before large LoCoMo, LongMemEval, or FRAMES sweeps. If a candidate cannot
retrieve a known Lesson for a small judge, it has not earned a bigger
benchmark.

The result should tell an engineer what changed and why. It should not merely
produce a flattering score. A Lesson is earned by evidence, admitted by the
Logbook, and made reusable across Ships only within its privacy boundary.
