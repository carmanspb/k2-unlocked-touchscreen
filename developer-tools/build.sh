#!/bin/sh
set -eu
SRC=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
TARGET=${1:-host}
[ "$#" -eq 0 ] || shift
EXPERIMENTAL=OFF
while [ "$#" -gt 0 ]; do
    case "$1" in
        --experimental-bed-screws) EXPERIMENTAL=ON; shift ;;
        *) echo "Unknown build option: $1" >&2; exit 2 ;;
    esac
done
case "$TARGET" in host|arm) ;; *) echo "Target must be host or arm" >&2; exit 2 ;; esac
DIR=$SRC/out/$TARGET
[ "$EXPERIMENTAL" = OFF ] || DIR=$DIR-experimental
npm ci --ignore-scripts --prefix "$SRC/developer-tools"
python3 "$SRC/developer-tools/build_assets.py" --dependencies "$SRC/developer-tools"
PREVIEW=OFF
[ "$TARGET" != host ] || PREVIEW=$EXPERIMENTAL
if [ "$TARGET" = arm ]; then
    cmake -S "$SRC/build" -B "$DIR" -DCMAKE_BUILD_TYPE=Release -DCMAKE_TOOLCHAIN_FILE="$SRC/build/arm-linux.cmake" -DSCREEN_BED_SCREW_ADJUST="$EXPERIMENTAL" -DBED_SCREW_PREVIEW=OFF
else
    cmake -S "$SRC/build" -B "$DIR" -DCMAKE_BUILD_TYPE=Release -DSCREEN_BED_SCREW_ADJUST="$EXPERIMENTAL" -DBED_SCREW_PREVIEW="$PREVIEW"
fi
cmake --build "$DIR" --parallel "${JOBS:-4}"
if [ "$TARGET" = arm ]; then
    python3 "$SRC/developer-tools/package_arm.py" --build "$DIR"
fi
