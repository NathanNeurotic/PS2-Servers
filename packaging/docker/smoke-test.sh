#!/usr/bin/env bash
# Qualify a loaded Edge image using its default entrypoint and real UDPFS clients.
set -euo pipefail

image=${1:?usage: smoke-test.sh IMAGE PLATFORM [VERSION]}
platform=${2:?specify linux/amd64 or linux/arm64}
cd "$(dirname "${BASH_SOURCE[0]}")/../.."

# Older Docker CLIs can inspect single-platform images but cannot select a
# manifest from a multi-platform image. Keep the architecture check explicit.
inspect_flags=()
if [[ $(docker image inspect --help) == *--platform* ]]; then
  inspect_flags=(--platform "$platform")
fi
image_platform=$(docker image inspect "${inspect_flags[@]}" --format '{{.Os}}/{{.Architecture}}' "$image")
if [[ "$image_platform" != "$platform" ]]; then
  echo "Image inspect selected $image_platform, expected $platform" >&2
  exit 1
fi
version=${3:-$(docker image inspect "${inspect_flags[@]}" --format \
  '{{index .Config.Labels "org.opencontainers.image.version"}}' "$image")}
host=${UDPFS_TEST_HOST:-127.0.0.1}

# Keep the bind source in the checkout so a Docker daemon sharing the workspace
# can see it even when it runs in a separate environment from the probe.
work=$(mktemp -d "$PWD/.edge-smoke.XXXXXXXX")
container=
cleanup() {
  local status=$?
  if [[ -n "$container" ]]; then
    if (( status != 0 )); then
      docker logs --tail 80 "$container" || true
    fi
    docker rm -f "$container" >/dev/null || true
  fi
  rm -rf "$work"
}
trap cleanup EXIT
chmod 755 "$work"
mkdir "$work/games" "$work/expected"
games="$work/games"
expected="$work/expected"

cp tests/fixtures/ra_hash/synthetic-identity.chd "$games/dvd.chd"
cp native/ps2servers-edge/internal/compression/testdata/test_cd.chd "$games/legacy.chd"
cp native/ps2servers-edge/internal/compression/testdata/test.iso "$expected/legacy.iso"
cp tests/fixtures/cd_chd/mode2.chd tests/fixtures/cd_chd/mixed.chd "$games/"
python3 tests/fixtures/cd_chd/make_mode2.py "$expected"
python3 - "$games/probe.iso" "$expected/dvd.iso" <<'PY'
import sys
from pathlib import Path
from tests.test_disc_identity import iso_fixture

Path(sys.argv[1]).write_bytes(bytes((i ^ (i >> 8)) & 255 for i in range(65536)))
Path(sys.argv[2]).write_bytes(iso_fixture(nested=True))
PY
chmod 666 "$games/probe.iso"

[[ "$(docker run --rm --platform "$platform" "$image" --version)" == "ps2servers-edge $version" ]]
container=$(docker run --detach --platform "$platform" --network host --read-only \
  --mount "type=bind,src=$games,dst=/games,readonly" "$image")

for attempt in {1..100}; do
  logs=$(docker logs "$container" 2>&1)
  if [[ "$logs" == *"UDPFS listening"* ]]; then
    break
  fi
  [[ "$(docker inspect --format '{{.State.Running}}' "$container")" == true ]]
  sleep 0.2
done
if [[ "$logs" != *"UDPFS listening"* ]]; then
  echo "UDPFS failed to start on $platform" >&2
  exit 1
fi
[[ "$logs" == *"discovery=0.0.0.0:62966"* && "$logs" == *"data=0.0.0.0:62967"* ]]
[[ "$logs" == *"read_only=true"* ]]

[[ "$(docker inspect --format '{{.Config.User}}' "$container")" == "65532:65532" ]]
docker top "$container" -o pid,user,group \
  | grep -Ex '[[:space:]]*[0-9]+[[:space:]]+65532[[:space:]]+65532[[:space:]]*'
docker cp "$container:/usr/local/bin/ps2servers-edge" "$work/edge"
case "$platform" in
  linux/amd64) machine='Advanced Micro Devices X86-64' ;;
  linux/arm64) machine='AArch64' ;;
esac
readelf -hW "$work/edge" | grep -E "Machine:[[:space:]]+${machine}$"
headers=$(readelf -lW "$work/edge")
dynamic=$(readelf -dW "$work/edge")
if [[ "$headers" =~ [[:space:]](INTERP|DYNAMIC)[[:space:]] || "$dynamic" == *NEEDED* ]]; then
  echo "$platform Edge requires a dynamic loader or shared libraries" >&2
  exit 1
fi
size=$(docker image inspect "${inspect_flags[@]}" --format '{{.Size}}' "$image")
echo "$platform $version: static ELF ($(stat -c %s "$work/edge") bytes), image $size bytes"

timeout 5m python3 - "$host" "$games" "$expected" <<'PY'
import sys
from contextlib import ExitStack
from pathlib import Path

from conformance.integration.udpfs_probe import check_fixture

host = sys.argv[1]
games, expected = map(Path, sys.argv[2:])
fixtures = [
    ("probe.iso", games / "probe.iso", True, True),
    ("dvd.chd.iso", expected / "dvd.iso", False, True),
    ("legacy.chd.iso", expected / "legacy.iso", False, True),
    ("mode2.chd.iso", expected / "mode2.iso", False, True),
    ("mixed.cue", expected / "mixed.cue", False, False),
    ("mixed.bin", expected / "mixed.bin", False, False),
]
with ExitStack() as sockets:
    for path, reference, read_only, boot_read in fixtures:
        check_fixture(sockets, host, 62966, path, reference.read_bytes(),
                      read_only=read_only, listed=True, boot_read=boot_read)
PY
