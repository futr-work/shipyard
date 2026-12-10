# The Ship Yard Manifesto

## The three-step arc

1. An interactive session is a faster pair of hands.
2. A software factory turns intent into production code at machine speed —
   but stops at `git merge`.
3. Ship Yard builds autonomous systems that launch, operate, measure, heal,
   and compound. It is a shipyard that builds shipyards, and the systems that
   sail.

That is the jump. A merged change is an event, not an operating system.

## The new shape of software

The interface is clean API and MCP backends. The UI is thin check-in glass:
read-only, honest, and useful when a human needs to see what is happening.
The connective tissue is one governed cross-system agent that can work across
all of your projects and apps without becoming the authority over them.

This shape makes the loop visible. It also makes the boundaries enforceable.
The agent can sense a signal, request work, spend against a gate, publish a
receipt, and ask for a human decision. It cannot turn an untrusted message into
authority by accident.

## Six convictions

### 1. A shipyard never sails with what it builds

Builders and live runtimes have different jobs. Heavy multi-model builders
compile, test, compare, and inspect. Lightweight live runtimes operate at $0
idle and carry only the authority they need. The builder does not quietly
become the production captain.

### 2. A shipyard is itself just a Pack

Recursion is the scale strategy. Start with one live runtime. Package the
contracts, formulas, gates, memory, and receipts into a Domain Shipyard.
Federate Domain Shipyards when the organization grows. Keep each boundary
privacy-fenced. Scale the shape, not the ops sprawl.

### 3. Hardware is disposable; contracts are durable

The captain desk is stateless. Bring your keys. Pay 0% markup. Move hardware,
languages, regions, and runtimes without rewriting the system’s identity.
Durable contracts beat vendor lock-in because a receipt should outlive a
machine.

### 4. Truth beats optimism

Fail closed. Verify across families on the exact commit digest. Treat untrusted
input as data, never authority. Record real per-run unit economics down to the
cent. A green dashboard without a receipt is not green; it is missing evidence.

### 5. Every incident makes the whole fleet smarter

Sense the signal. Heal the system. Learn from the evidence. Publish first-class
Lessons: **Sense -> Heal -> Learn -> Lessons**. Shrink bootstrap markdown.
Automate recall. Benchmark retrieval with weak models so a clever frontier
model cannot hide a broken memory layer.

### 6. Skunkworks is a first-class discipline

Freeze interfaces, not implementations. Let Python and TypeScript prototypes
compete with Rust and Go static binaries on the Conformance Suite and real
benchmarks. Promote only through Drydock, with a canary, an atomic cutover,
and a tested rollback.

## Build the fleet

Ship Yard is deliberately vendor-, domain-, and runtime-agnostic. It gives
builders a small public kernel: eight contracts, portable Packs, formulas,
gates, memory, receipts, Drydock promotion, and a conformance suite.

The point is not another dashboard or another agent wrapper. The point is a
system that can prove what it did, explain what it costs, recover when it
fails, and make the next run better.

We refuse invisible authority, unbounded spend, and memory that cannot explain
where it came from. We refuse a dashboard that reports health without receipts.
We refuse a “self-improving” runtime with no rollback. We refuse to confuse a
larger model with a stronger system. The standard should make those failures
obvious before they become fleet behavior.

If you are building only a better coding session, make it fast. If you are
building a factory, make it reliable through merge. If you are building what
comes after, give it contracts, memory, gates, receipts, and a way to learn.

Build a Domain Shipyard. Let it build the next one. Let the fleet compound.
