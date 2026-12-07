"""Create the release payload from the validated native touchscreen package."""

import argparse
from pathlib import Path
import tarfile

from validate_package import OPENRC_SERVICES, validate


def package_release(source, output):
    source = Path(source)
    package = source / "precompiled/armv7"
    validate(source, package)
    with tarfile.open(output, "x:gz") as archive:
        for path in sorted(package.iterdir()):
            if path.name != "openrc":
                archive.add(path, arcname=f"runtime/{path.name}")
        for service in OPENRC_SERVICES:
            archive.add(package / "openrc" / service, arcname=f"{service}.init")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("."))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    package_release(args.source, args.output)
