# Beyond Software Factories

Software factories solved a valuable problem: turn a request into reviewed,
production code quickly. But shipping a pull request is only half the loop.
After merge, something still has to launch the work, watch it, pay for it,
notice failure, heal it, and remember what happened.

That is the boundary between Act II and Act III. A factory ends at `git merge`.
Ship Yard keeps sailing.

## The Ship Yard shape

Ships are clean API/MCP backends: deployed, lightweight, and $0-idle. They
sail without dragging the Ship Yard behind them. Radar continuously senses
waves, outliers, drift, and opportunities. Orders (`tsk_`) make work durable;
Formulas make multi-step work repeatable and show live progress such as `12 of
13`.

The Bridge is thin check-in glass. It shows Radar, active Formula strips,
exact `$` unit cost, Logbook Lessons, and `Needs You` gates. It exists purely
to check things, not to become a wall of admin forms. Every action still
travels through contracts, Drydock gates, receipts, and scoped keys. A message
is not a permission slip.

## Scale by Packs

Start with one Ship. Keep it small, stateless where possible, and cheap when
idle. A Pack carries its contracts, Orders & Formulas, gates, Logbook policy,
and receipts. The Pack can stamp out another Ship or an entire Domain
Shipyard. That Domain Shipyard can stamp more Ships and compose another
boundary when the organization needs one.

The recursive move matters because teams otherwise collect dashboards,
bespoke runbooks, and exceptions. A Domain Shipyard gives each boundary a
clear owner, a durable contract, and a privacy fence. Lessons and aggregate
receipts can move outward; private records stay inside.

Ship Yard builds on lessons learned from Rendition 1 edge pods and spatial
atlases in `futr.work`'s first-generation factory work. The Ship Yard now
stands on its own unified vocabulary and open contracts.

## What survives the voyage

Hardware can change. A Ship can be rewritten. A language can be replaced. The
durable layer is the contract: identity, Radar, Orders, Formulas, Logbook,
gates, receipts, and Bridge projections. Cross-implementation verification on
an exact digest keeps upgrades honest. Drydock keeps them reversible.

The goal is not to automate every decision. The goal is to make the operating
loop legible, bounded, and repeatable enough that more autonomy increases
leverage instead of increasing fear.
