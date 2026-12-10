# Ship Yard Manifesto

The Ship Yard Standard is a public contract for systems that can build,
operate, and improve other systems. It is intentionally smaller than any one
product and stricter than any one implementation.

## Six principles

1. **A shipyard never sails with the ships it builds.** Builders need an
   independent vantage point, separate authority, and a clean boundary between
   production and inspection.
2. **A shipyard is itself just a Pack.** Recursion is a feature: a portable
   blueprint can describe a ship, a domain shipyard, or the meta-shipyard that
   composes them.
3. **Hardware is disposable, contracts are durable.** Machines, runtimes, and
   deployment shapes change. Identifiers, receipts, schemas, and guarantees
   are the durable keel.
4. **Truth beats optimism.** Fail closed. Verify independently. Treat
   untrusted input as data, never as authority. A missing receipt is not a
   green light.
5. **Every incident makes the whole fleet smarter.** Sense the signal, Heal the
   system, Learn from the evidence, and publish Lessons that improve the next
   voyage: **Sense -> Heal -> Learn -> Lessons**.
6. **Skunkworks is a first-class discipline.** Standards freeze interfaces,
   not implementations. Rust, Go, and other systems languages can compete on
   safety, speed, and operability through the Conformance Suite and promotion
   through Drydock.

The result is a federation of small, inspectable systems. Privacy fences keep
local details local while receipts and durable contracts let the fleet learn
together. The standard is deliberately agnostic: no vendor, domain, runtime,
or business model is a prerequisite for participation.
