# Ready-built printer touchscreen

`armv7/` contains the native executable, raster icons, license notices, build
identity and checksum manifest used by K2 Unlocked firmware assembly.

Developers must update this directory when runtime or build inputs change:

1. Commit the source changes.
2. Run `sh developer-tools/build.sh arm` from the repository root.
3. Commit the updated files in `precompiled/armv7/`.

Validate the source fingerprint and file checksums with
`python3 installation/validate_package.py --source . --package precompiled/armv7`. See the
[developer guide](../docs/README.md) for build and release details.
