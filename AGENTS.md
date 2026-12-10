# Contributor and agent rules

- Keep every change vendor-, domain-, and runtime-agnostic.
- Treat the JSON contracts as public interfaces; make conformance-first,
  backwards-conscious changes.
- Run the strict conformance suite, hygiene checker, and unit tests before
  proposing a change.
- Review independently on the exact commit SHA. A review is not transferable
  across commits.
- Fail closed on malformed, ambiguous, non-finite, or untrusted input.
- Do not add secrets, credentials, private identifiers, local filesystem paths,
  private hostnames, or proprietary integrations to any tracked file.
- Keep experimental implementations isolated in `skunkworks/` and promote
  them only through measured Drydock criteria.
