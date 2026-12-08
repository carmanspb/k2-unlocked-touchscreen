# K2 Unlocked Touchscreen agent instructions

Follow the [main K2 Unlocked AGENTS.md](https://github.com/carmanspb/k2-unlocked/blob/main/AGENTS.md). Prefer the sibling checkout at `../k2-unlocked/AGENTS.md` after verifying its remote identifies `carmanspb/k2-unlocked`. Use GitHub if the local file is unavailable. Report when neither source is accessible.

## Touchscreen-specific rules

- Keep native UI, its local backend, assets, and touchscreen packaging here. Use the shared printer-control APIs. Keep model, temperature, and travel limits configuration-driven. Preserve homing, temperature, and operation safety checks.
- Target `develop` for standalone PRs. Follow the [contribution guide](CONTRIBUTING.md) for review and the `touchscreen/package` gate.
- For code changes, use the [developer guide](docs/README.md) to build the host preview, run formatting and backend and native UI tests, and check visible changes in the simulator. Build the host target before running native tests so they exercise the UI.
- For build or runtime input changes, follow the documented ARM package workflow. Check the target-specific `touchscreen/package` status on the published head.
- Report simulator and live printer checks separately. Get task-specific authorization before live printer checks.

- Follow the [shared K2 Unlocked release pipeline](https://github.com/carmanspb/k2-unlocked/blob/develop/docs/development/package-releases.md) for release preparation and publication.
