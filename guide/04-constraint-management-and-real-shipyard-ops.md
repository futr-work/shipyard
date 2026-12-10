# Constraint Management and Real Shipyard Ops

Agentic engineering fails where shipyards fail. The hard part is rarely raw
code generation—the welding. The hard part is integrating blocks, verifying
that they fit, and preventing half-finished blocks from piling up in the
dock. A Ship Yard treats those constraints as operating rules, not as hopeful
instructions in a prompt.

The naval shipyard is a useful model because it is an operating system for
physical dependencies. It assigns work to zones, checks material before work
starts, measures dimensions, limits work in progress, and pulls the next
block only when verification has room. Ship Yard translates those mechanics
into Ships, Packs, Orders, Formulas, Drydock, Logbook, Bridge, and Skunkworks.
The metaphor stops where steel and software differ; the controls remain useful
because they make uncertainty visible and bounded.

## Five mechanics that translate directly

### 1. Build by Zone, not Layer

A naval block is owned by a zone: a bounded slice with clear interfaces to
neighboring blocks. A Ship Yard Order should do the same. Its target zone is a
small set of files and contracts, with one owner, one acceptance boundary, and
one reviewable outcome. Vertical slices reduce merge collisions because a
builder completes a useful path through the system instead of scattering
unfinished changes across every layer.

The zone is a contract boundary, not a license to hide coupling. A Pack can
stamp out the same shape repeatedly, while the Order names the exact target
zone and the Formula records its steps. The Bridge can then show which zones
are active without pretending that a larger task is more progress.

### 2. Pre-Outfit Before the Dock

A shipyard outfits a block with the equipment and checks it needs before the
block reaches the main dock. Ship Yard does this in an isolated worktree. The
builder makes a committed change there; the pre-outfit commands run there;
only a clean, verified result proceeds toward the release dock.

Pre-outfit commands are executable acceptance evidence: unit tests, lint,
conformance, or another bounded check declared by the Order. This keeps a
broken block from consuming integration capacity and gives the Logbook an
honest failure to learn from.

### 3. Material Readiness Gates

Steel cannot be scheduled from a vague requisition. Neither can an Order be
dispatched from a vague brief. Material Readiness requires a durable Order,
an objective with enough substance to act on, safe branch references, a
non-empty target zone, and acceptance commands. The gate also checks the
adapter families and current work-in-progress capacity before work is
reserved.

Missing target zones, ambiguous paths, empty acceptance commands, unsafe refs,
or a saturated WIP cap fail closed. The Bridge may report the reason, but it
cannot grant authority. A human can make an explicit, recorded override only
where the contract permits one.

### 4. Dimensional Control

Shipyards scan steel against drawings. Ship Yard scans data against JSON
Schemas, typed contracts, golden fixtures, and conformance suites. A schema
checks shape; typed boundaries check meaning; golden fixtures preserve known
good examples; the Conformance Suite checks that each implementation still
fits the public dimensions.

Dimensional control is especially important at recursive boundaries. Packs,
Ships, and Domain Shipyards may have different implementations, but their
receipts and contracts must remain interchangeable. Non-finite numbers,
ambiguous booleans, unknown properties, and out-of-range values are defects,
not unusual operating conditions.

### 5. Pull from Verification, Do Not Push Prompts

A naval yard pulls a block into the next stage when inspection has capacity.
It does not push more work into a queue merely because a builder is available.
Ship Yard therefore caps WIP and paces Orders to verification bandwidth. A
Formula advances through its gates only after evidence arrives: a clean
commit, pre-outfit results, zone compliance, an independent review, and a
receipt.

This is the difference between a busy yard and a productive one. Half-finished
blocks parked in the dock are inventory, not throughput. The Bridge should
make that inventory and its exact state legible.

## Operating and management controls

| Yard control | Ship Yard translation |
| --- | --- |
| Work packaging | A Pack defines reusable structure; an Order names one bounded zone; a Formula makes the route and handoffs explicit. |
| Earned physical progress | Count merged, verified commits and passing evaluations—not tokens burned, prompts issued, or lines generated. |
| Separate change orders | Lock the Order to a spec digest. If the brief changes, record a new change order instead of silently moving the goalposts. |
| Bundled class inspections | Inspect a class of Ships against shared schemas, fixtures, and conformance evidence so repeated defects are found once and fixed at the boundary. |
| Make-vs-buy discipline | Keep the public contract stable while implementations compete in Skunkworks; promote through Drydock only when evidence beats the current option. |

The Logbook gives these controls memory. Receipts say what happened, Lessons
say what should change, and quarantine keeps uncertain material from becoming
authority. The Bridge exposes current evidence and `Needs You` gates without
becoming a second command system.

## How scaling breaks

Four familiar traps appear when a yard grows faster than its controls.

1. **Sister ships that are not.** Two Ships may share a Pack name while
   drifting contracts, fixtures, or gate behavior. Treat the Pack and its
   conformance evidence as the class definition; compare exact digests.
2. **Offsite modules without tolerances.** A remote block is not integration
   just because it has an interface. Without typed contracts, golden
   fixtures, and acceptance evidence, its tolerances are guesses.
3. **The second-shift illusion.** Adding builders can increase parked work
   while verification remains fixed. WIP caps and pull-based scheduling expose
   the real bottleneck.
4. **Automating one-offs.** A clever one-off procedure is not a Formula. If it
   cannot be repeated, measured, and bounded, keep it in Skunkworks until the
   evidence earns promotion.

## Where the metaphor stops: Scrap-and-Rebrief

Steel is heavy and difficult to reverse. Code is cheap to branch, diff, and
discard. Ship Yard should use that difference deliberately. When a messy
attempt has consumed its revision allowance or lost its contract boundary,
the Scrap-and-Rebrief cap discards the attempt rather than preserving sunk
cost as more inventory.

The discarded attempt is not erased as a Lesson. The Logbook records a
`lesson` describing the failure, the evidence, and the brief change that would
prevent a repeat. The next Order starts from a tighter brief, a clean zone,
and fresh acceptance evidence. Scrap is a control on complexity, not a denial
that work happened.

## The five gates in practice

`bin/sy` turns the mechanics into an executable route. The five gates are
visible in the command path:

1. `sy check --packet ...` is the Material Readiness gate: it loads and
   digests the Order, normalizes its durable identity, checks the target zone,
   acceptance commands, adapter-family separation, and WIP capacity.
2. `sy sling --packet ... --dock local` is the Zone and Pre-Outfit gate: it
   reserves bounded work and creates an isolated worktree for the Formula run.
3. The builder must leave a descended commit; declared tests, lint, and
   conformance commands run before changed paths can pass the target-zone gate.
4. The verifier is the Dimensional Control gate: it inspects that exact commit
   independently, and fails closed when the verdict, reviewed commit, schema
   shape, or cost receipt is missing or malformed.
5. Drydock is the Pull gate: promotion consumes verified evidence, updates the
   Logbook and Bridge projection, and leaves capacity for the next Order. A
   forced WIP decision carries an explicit reason rather than silently
   bypassing the gate.

The command is small because the discipline is explicit. Ship Yard does not
try to make prompts magical. It makes dispatch, integration, verification,
and learning observable enough that autonomous Ships can keep sailing.
