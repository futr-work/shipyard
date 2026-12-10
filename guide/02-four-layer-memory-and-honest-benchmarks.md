# Four-Layer Memory and Honest Benchmarks

Memory is not a giant prompt. It is a stack with different jobs and different
failure modes.

## The four layers

1. **Tiny curated bootstrap markdown.** Put only the durable orientation here:
   names, boundaries, and a few non-negotiable rules. If this file keeps
   growing, the system is hiding a missing memory operation.
2. **Short-lived hot context.** Keep the current task, recent tool results, and
   active decisions close to the run. Let it expire instead of polluting the
   durable record.
3. **Automatic recall.** At session start and on every turn, retrieve the
   narrowest useful context. Recall should be automatic, scoped, and visible in
   receipts; people should not have to remember to ask the system to remember.
4. **Canonical `memory.v1` store.** Use `lite`, `hybrid`, or `full` profiles
   according to the runtime’s cost and retention needs. Facts, receipts,
   Lessons, and quarantine records need provenance and a privacy fence.

The memory MCP surface stays four operations: `commit`, `search`, `proactive`,
and `stats`. `commit` has admission control. A candidate can be rejected with
a reason before it contaminates recall. `search` retrieves scoped records.
`proactive` supplies relevant context at the right boundary. `stats` makes
quality, latency, and cost inspectable.

## Benchmark the hard part

Frontier models can compensate for bad retrieval. They infer the missing fact,
guess the likely Lesson, and make a weak memory layer look brilliant. That is
not a memory benchmark.

Use a pinned regression corpus and a weak or small LLM judge. Measure recall,
precision, latency, admission behavior, and cost. Run the fast corpus before
large LoCoMo, LongMemEval, or FRAMES sweeps. If a candidate cannot retrieve a
known Lesson for a small judge, it has not earned a bigger benchmark.

The result should tell an engineer what changed and why. It should not merely
produce a flattering score.
