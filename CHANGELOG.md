# Changelog

All notable changes to Shipyard are recorded here. Versions follow [Semantic Versioning](https://semver.org/); each release is a `vX.Y.Z` git tag, installable with `pip install "git+https://github.com/futr-work/shipyard@vX.Y.Z"`.

## [Unreleased]

### Added
- Voyage gateway `POST /v1/fetch`: read-only, allowlisted web fetch for ships that declare `voyage.fetch` (`allow_domains`, `max_fetches`, `max_bytes`). Default deny; https/GET/port 443 only; no cookies or credentials; every hostname and redirect hop must match the allowlist and resolve only to public addresses, and the connection is pinned to the vetted address; per-run fetch and byte budgets; HTML stripped to size-capped text. Receipts list every fetch attempt (`fetches`: url, status, bytes, error) next to `model_bindings_used`, and the run summary names them. An `airgapped` hull may not declare fetch, and fetch requires `rudder.money_airgap: true` (futr-work/shipbroker#12).
- `POST /v1/fetch` accepts an optional `focus` (research question or keywords). HTML→text now keeps headings (`## …`) and table rows (`| a | b |`). Pages longer than the 24k-char cap keep the headings and the passages that best match `focus` (keyword overlap; a table row brings its header row and section heading), in page order, with `[... N chars elided ...]` markers. Without `focus` the head is kept, as before. `focus` cannot change the allowlist or budgets (futr-work/shipbroker#14).

### Fixed
- `sy berth join` fails a run when it can't find the Ship's files (`ship.yaml`, `ship.yml` or `ship.json` in `--ship-dir`, or in `<state-dir>/ships/<slug>` when `--ship-dir` is not set; committed, if the folder is a git repository). Before, it ran the queued command in an empty folder and could report `accepted`. Berths started without either now report every run as `failed` until the Ship's files are added (#61).
- `sy berth join` fails a run when the Ship has no job: no `voyage` or offline workload in its manifest, and a queue command that is missing or marked `execution_spec.placeholder: true`. Before, the placeholder or the Ship's sea trials ran and could be reported as `accepted` (#63).
- The voyage gateway defaults base URLs for known providers (`gemini`, `openai`, `anthropic`, `openrouter`); `<PROVIDER>_BASE_URL` still overrides (#53).

## [0.6.0] - 2026-12-19

The package version now matches the release tag. Before this release `pyproject.toml`, `shipyard.__version__` and the README badge all said `0.3.0`, even on the `v0.3.1` through `v0.5.0` tags.

### Added
- `sy commission` and `sy launch` bridge for Shipbroker `ship.v1` packages, including `sy launch --execute --packet` dispatch through `sy sling` (#26, #37).
- `sy berth join`: a Bring-Your-Own-Berth runner with multi-port Logbook sync (#29), an explicit `Shipyard-Berth` User-Agent (#31), and offline jobs bound to local images and commissioned packages (#34).
- Dual-coordinate datum, the `comms.v1` schema, and berth geo flags (#32).
- `sy init --demo` writes a working quickstart config with offline demo adapters, so the README done-check passes on a fresh clone; `sy check`/`sy sling` explain a missing base branch instead of a raw git error, and the builder-must-commit rule is documented (#45, #48).
- A Factory verify manifest (`.factory/verify.json`) that mirrors CI (#47).
- A pinned-install section in the README and this changelog.

### Changed
- The broker YAML subset parser was hardened, and the agy builder and verifier reference adapters now cover different model families (#37).

### Fixed
- Berths no longer pull from a registry on the host for local image IDs. They reject local secret slots and unreadable offline listings.

### Docs
- Shipbroker, Managed Harbor and Shipmate responsibilities and command authority (#27, #28, #30, #36).

## [0.5.0] - 2026-12-14

- `LaneBerth` protocol with the `WorktreeBerth` backend and `lanes.backend` config (RFC #9, #23).
- Container `LaneBerth` backend (#24).
- Berths fail closed on teardown or branch drift, and the container config is hardened (#25).

## [0.4.0]

- `wake.v1` and `course.v1` schemas, an empty-branch retry fix, `env_allow`, and projection exports.

## [0.3.2]

- Advisor env scrub fix, `env_allow`, and radar/wake/course exports.

## [0.3.1]

- Adapter env scrubbing, live CI, and `sy projection export`.
