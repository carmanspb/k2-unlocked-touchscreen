# Contributing

Contributions are welcome through pull requests. Please discuss substantial
changes in an issue before implementing them.

## Pull requests

- Create a branch or fork and open a pull request targeting `develop`.
- Every change to `develop` and `main`, including maintainer changes, must go through a PR. Promote `develop` to `main` through a separate owner-reviewed PR.
  Direct pushes, force pushes and deletion of both branches are blocked.
- Resolve review conversations before merging. The owner reviews pull requests.
- GitHub does not allow authors to approve their own PRs. Only @carmanspb has a
  PR-only bypass to merge maintainer-authored changes; it does not allow direct
  pushes to `main`.
- Keep the description concise: explain the problem, resulting behavior and
  validation. Include screenshots for visible UI changes.

## Development and validation

Read the [developer guide](docs/README.md) for the architecture,
build instructions, simulator and tests. Run developer commands from this
repository root.

- Keep printer models, temperature limits and travel limits configuration-driven.
- Preserve homing, temperature and operation safety checks.
- Add regression tests for state handling and backend behavior changes.
- Run the relevant tests and formatting checks. Build and validate the generated
  ARM package when changing build or runtime inputs; the PR package workflow
  also builds and validates it before merging.
- Describe simulator/automated checks separately from live printer testing.
  Do not run new motion, heater, cutter or CFS behavior unattended.
- Do not include credentials, personal printer configuration, identifying logs
  or proprietary firmware binaries.

Follow the [shared K2 Unlocked release pipeline](https://github.com/carmanspb/k2-unlocked/blob/develop/docs/development/package-releases.md) for automated validation and release preparation.

New builds target K2 Unlocked. See [integration profiles](docs/INTEGRATIONS.md)
for native API boundaries and the [action mapping](docs/ACTION-MAPPING.md)
for the packaged command profile.
