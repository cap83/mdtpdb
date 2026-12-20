#!/usr/bin/env bash
# Build mdtpdb-<version>-linux-x86_64.tar.gz from a clean source tree.
#
# The wheelhouse is built in Docker so the artifact always contains the
# MDTPDB-patched riffq wheel for CPython 3.12 on Linux x86_64. This script is
# intended for the Linux build host (or CI); it does not require Python 3.12
# on the host itself.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VERSION="${MDTPDB_VERSION:-$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/pyproject.toml" | head -n 1 | tr -d '\r')}"
ARCH="$(uname -m)"
if [ "$ARCH" != "x86_64" ]; then
    echo "This builder currently produces only linux-x86_64 (host is $ARCH)" >&2
    exit 1
fi
if [ -z "$VERSION" ]; then
    echo "Could not determine MDTPDB version from pyproject.toml" >&2
    exit 1
fi

OUT_DIR="${MDTPDB_LINUX_OUT:-$ROOT/dist/linux}"
BUILD_ROOT="$ROOT/.build/linux"
STAGE_PARENT="$BUILD_ROOT"
STAGE="$STAGE_PARENT/mdtpdb-$VERSION"
ARTIFACT="$OUT_DIR/mdtpdb-$VERSION-linux-$ARCH.tar.gz"
WHEEL_IMAGE="mdtpdb-linux-wheels:$VERSION"

rm -rf "$STAGE"
mkdir -p "$OUT_DIR" "$STAGE"/{config,systemd,doc,tools,wheels}

echo "==> Building Linux wheelhouse ($WHEEL_IMAGE)"
# This build host uses the legacy builder; override with DOCKER_BUILDKIT=1
# where BuildKit/buildx is installed.
DOCKER_BUILDKIT="${DOCKER_BUILDKIT:-0}" docker build \
    --target linux-wheels \
    -t "$WHEEL_IMAGE" \
    "$ROOT"

CONTAINER="mdtpdb-linux-wheelhouse-copy-$$"
cleanup() {
    docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
}
trap cleanup EXIT
docker create --name "$CONTAINER" "$WHEEL_IMAGE" >/dev/null
docker cp "$CONTAINER:/out/wheels/." "$STAGE/wheels/"

echo "==> Assembling tarball"
install -m 0755 "$ROOT/packaging/linux/install.sh" "$STAGE/install.sh"
install -m 0644 "$ROOT/packaging/linux/README-INSTALL.md" "$STAGE/README-INSTALL.md"
install -m 0644 "$ROOT/config/server.yaml" "$STAGE/config/server.yaml"
install -m 0644 "$ROOT/config/catalog_template.duckdb" "$STAGE/config/catalog_template.duckdb"
install -m 0644 "$ROOT/packaging/linux/systemd/mdtpdb.service" "$STAGE/systemd/mdtpdb.service"
cp -a "$ROOT/doc/." "$STAGE/doc/"
cp -a "$ROOT/tools/." "$STAGE/tools/"
for file in LICENSE NOTICE THIRD_PARTY_NOTICES.md; do
    if [ -f "$ROOT/$file" ]; then
        install -m 0644 "$ROOT/$file" "$STAGE/$file"
    fi
done
if [ -d "$ROOT/licenses" ]; then
    cp -a "$ROOT/licenses" "$STAGE/licenses"
fi

tar -czf "$ARTIFACT" -C "$STAGE_PARENT" "mdtpdb-$VERSION"
(cd "$OUT_DIR" && sha256sum "$(basename "$ARTIFACT")" > "$(basename "$ARTIFACT").sha256")
echo "Built: $ARTIFACT"
cat "$ARTIFACT.sha256"
