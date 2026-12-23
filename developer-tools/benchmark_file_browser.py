#!/usr/bin/env python3
"""Compare host file-list rendering, process CPU/RSS and first-viewport pixels.

Requires Linux /usr/bin/time. These are offline host measurements, not printer
latencies. Each pair uses exactly the same fixture, assets and file count.
"""

import argparse
import json
from pathlib import Path
import statistics
import subprocess
import tempfile

from PIL import Image, ImageChops

from demo_snapshot import preview_case

ROOT = Path(__file__).resolve().parents[1]


def render(binary, fixture, directory, name):
    metrics, picture = directory / (name + ".time"), directory / (name + ".ppm")
    subprocess.run([
        "/usr/bin/time", "-f", "%e %U %S %M", "-o", str(metrics), str(binary),
        "--assets", str(ROOT / "assets/generated"), "--fixture", str(fixture),
        "--page", "files", "--snapshot", str(picture),
    ], check=True, stdout=subprocess.DEVNULL, timeout=120)
    wall, user, system, rss = metrics.read_text().split()
    return {"wall_seconds": float(wall), "cpu_seconds": float(user) + float(system),
            "max_rss_kib": int(rss)}, picture


def workload(count, binaries, trials, directory):
    data = preview_case("idle")
    data["files"] = [{"path": f"folder/part-{index:05}.gcode", "modified": 1700000000 + index,
                      "size": 12345} for index in range(count)]
    fixture = directory / "fixture.json"
    fixture.write_text(json.dumps(data))
    samples = {name: [] for name in binaries}
    identical = True
    for trial in range(trials):
        pictures = {}
        for name in list(binaries)[::1 if trial % 2 == 0 else -1]:
            sample, pictures[name] = render(binaries[name], fixture, directory, name)
            samples[name].append(sample)
        with Image.open(pictures["baseline"]) as before, Image.open(pictures["candidate"]) as after:
            identical &= ImageChops.difference(before, after).getbbox() is None
    return {"files": count, "first_viewport_identical": identical, "samples": samples,
            "median": {name: {key: statistics.median(sample[key] for sample in values)
                              for key in values[0]} for name, values in samples.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--candidate", type=Path, default=ROOT / "out/host/k2-unlocked-screen")
    parser.add_argument("--counts", type=int, nargs="+", default=[1000, 5000])
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.trials < 1 or any(count < 1 for count in args.counts):
        parser.error("counts and trials must be positive")
    binaries = {"baseline": args.baseline.resolve(), "candidate": args.candidate.resolve()}
    with tempfile.TemporaryDirectory(prefix="file-browser-benchmark-") as directory:
        report = {"scope": "Offline host Release builds; full process to first snapshot",
                  "workloads": [workload(count, binaries, args.trials, Path(directory))
                                for count in args.counts]}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
