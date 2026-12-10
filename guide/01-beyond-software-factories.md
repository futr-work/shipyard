# Beyond Software Factories

Software factories solved a valuable problem: turn a request into reviewed,
production code quickly. But shipping a pull request is only half the loop.
After merge, something still has to launch the work, watch it, pay for it,
notice failure, heal it, and remember what happened.

That is the boundary between Act II and Act III. A factory ends at `git merge`.
A Ship Yard keeps going.

## The three-piece shape

Keep the backend clean. Expose capabilities through APIs and MCP. Put a thin,
read-only check-in glass over the system so a person can inspect runs, exact
unit cost, health, Lessons, and `Needs You` gates without accidentally gaining
authority through a button.

Then govern one cross-system agent across projects and apps. It can carry work
between systems, but every action still travels through contracts, gates,
receipts, and scoped keys. A message is not a permission slip.

## Scale by recursion

Begin with one live runtime. Keep it small, stateless at the captain desk, and
cheap when idle. Package its formulas, Packs, gates, memory policy, and
receipts into a Domain Shipyard. That Domain Shipyard can launch more live
runtimes and compose another boundary when the company needs one.

The recursive move matters because teams otherwise scale by collecting
dashboards, bespoke runbooks, and exceptions. That is ops sprawl. A Domain
Shipyard gives each boundary a clear owner, a durable contract, and a privacy
fence. Lessons and aggregate receipts can move outward; private records stay
inside.

## What survives the move

Hardware can change. A runtime can be rewritten. A language can be replaced.
The durable layer is the contract: identity, work claims, formulas, memory,
gates, receipts, and projections. Cross-family verification on an exact digest
keeps upgrades honest. Drydock keeps them reversible.

The goal is not to automate every decision. The goal is to make the operating
loop legible, bounded, and repeatable enough that more autonomy increases
leverage instead of increasing fear.
