# The Ship Yard Manifesto

## The three-step arc

1. An interactive session is a faster pair of hands.
2. A software factory turns intent into production code at machine speed —
   but stops at `git merge`.
3. Ship Yard builds autonomous systems that launch, operate, measure, heal,
   and learn. It is a shipyard that builds shipyards — and the ships.

That is the jump. A merged change is an event, not an operating system.

## The new shape of software

Ships are deployed, lightweight, $0-idle autonomous units: clean API/MCP
backends that sail without dragging the Ship Yard behind them. The Bridge is
thin check-in glass — read-only, honest, and useful when a human needs to see
what is happening. The connective tissue is governed by contracts, Orders &
Formulas, receipts, and scoped keys.

This shape makes the loop visible and the boundaries enforceable. Radar senses
a signal. An Order starts bounded work. A Formula carries it through its DAG.
The Logbook records evidence and Lessons. Drydock gates change. The Bridge
shows the truth and pauses at a `Needs You` gate. An untrusted message never
becomes authority by accident.

## Six convictions

### 1. Ships sail light

Builders and Ships have different jobs. The Ship Yard can compile, test,
compare, and inspect; a Ship carries only the authority it needs, operates at
$0 idle, and sails on its own. The builder does not quietly become the Ship.

### 2. A Ship Yard can stamp the next Ship Yard

Recursion is the scale strategy. A Pack carries the contracts, Orders &
Formulas, gates, Logbook policy, and receipts needed to stamp out a Ship or an
entire Domain Shipyard. Federate Domain Shipyards when the organization grows.
Keep each boundary privacy-fenced. Scale the shape, not the sprawl.

### 3. Hardware is disposable; contracts are durable

The Ship is stateless where it can be. Bring your keys. Pay 0% markup. Move
hardware, languages, regions, and implementations without rewriting the
system's identity. Durable contracts beat lock-in because a receipt should
outlive a machine.

### 4. Truth beats optimism

Fail closed. Verify across implementations on the exact commit digest. Treat
untrusted input as data, never authority. Record exact `$` unit economics for
every run. A green Bridge without a receipt is not green; it is missing
evidence.

### 5. Every incident makes the Logbook wiser

Radar senses the signal. The Ship heals. The Logbook learns. Publish first-
class Lessons: **Sense -> Heal -> Learn -> Lessons**. Keep the bootstrap tiny.
Automate recall. Benchmark with weak models so a clever frontier model cannot
hide a broken Logbook.

### 6. Skunkworks is a first-class discipline

Freeze interfaces, not implementations. Let Python and TypeScript prototypes
compete with Rust and Go static binaries on conformance and real benchmarks.
Promote only through Drydock, with a canary, an atomic cutover, and a tested
rollback.

## Build the Ship Yard

Ship Yard is deliberately vendor-, domain-, and runtime-agnostic. It gives
builders a small public kernel: eight contracts, portable Packs, Radar,
Orders & Formulas, Logbook memory, Drydock gates, receipts, and conformance.

The point is not another dashboard or another agent wrapper. The point is a
system that can prove what it did, explain what it costs, recover when it
fails, and make the next voyage better.

We refuse invisible authority, unbounded spend, and memory that cannot explain
where it came from. We refuse a Bridge that reports health without receipts.
We refuse a “self-improving” Ship with no rollback. We refuse to confuse a
larger model with a stronger system. The standard should make those failures
obvious before they become behavior.

If you are building only a better coding session, make it fast. If you are
building a factory, make it reliable through merge. If you are building what
comes after, give it contracts, Radar, Orders & Formulas, a Logbook, a Bridge,
and Drydock.

Build a Domain Shipyard. Let it stamp the next one. Let the Ships sail.
