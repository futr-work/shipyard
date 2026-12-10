# Drydock and Skunkworks

Ship Yard must improve without turning sailing Ships into a science project.
Drydock is the fail-closed control loop. Skunkworks is the proving ground.

## The safe upgrade path

Build a candidate in Skunkworks. Run the exact Conformance Suite against the
same public contracts and negative cases. Pin a fast regression corpus. Then
send the candidate to Drydock for a canary on representative Orders.

The canary has one job: expose real behavior while the incumbent remains the
known-good course. If receipts, privacy fences, exact `$` cost, or reliability
regress, keep the incumbent. If the evidence is clean, perform an atomic
cutover. Keep the old course ready for rollback and record a promotion
receipt.

Rollback is part of the feature. A Ship that can upgrade but cannot return to
the last known-good digest is not self-improving; it is gambling.

## Compete behind one contract

Python and TypeScript prototypes are valuable because they move quickly. Rust
and Go static binaries are valuable because they can be small, portable, and
easy to operate. Ship Yard does not choose winners by taste. The contract is
the same; the Conformance Suite and real benchmarks decide.

That is why Skunkworks is first-class. Freeze the contract, then let
implementations compete on conformance, startup, memory, throughput, failure
behavior, and exact `$` unit economics. Promote evidence, not a language
brand.

## One-variable ablation

Change one meaningful variable at a time. Log the candidate, the pinned
corpus, the metric, the baseline, and a plain `keep` or `revert` verdict. Run
the fast regression corpus first. Only then spend on full sweeps such as
LoCoMo, LongMemEval, or FRAMES.

This discipline makes a Lesson reusable. It also makes failure cheap: a bad
idea becomes a measured revert instead of a mystery buried in a long voyage.
