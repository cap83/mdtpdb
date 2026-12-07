#!/usr/bin/env bash
#
# Build a fresh MDTPDB image, start it on a temporary port and run the SQL
# regression suite against it. The container is removed afterwards unless
# KEEP=1 is set.
#
# Usage:
#   tests/integration_sql/run_sql_tests.sh
#   IMAGE=mdtpdb:local SKIP_BUILD=1 tests/integration_sql/run_sql_tests.sh
#   KEEP=1 tests/integration_sql/run_sql_tests.sh
#
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
IMAGE="${IMAGE:-mdtpdb:sql-regression}"
CONTAINER="${CONTAINER:-mdtpdb-sql-regression}"
PG_PORT="${PG_PORT:-55460}"
FLIGHT_PORT="${FLIGHT_PORT:-58840}"
METRICS_PORT="${METRICS_PORT:-9092}"
ADMIN_INITIAL="${MDTPDB_TEST_ADMIN_INITIAL_PASSWORD:-secret}"
ADMIN_PASSWORD="${MDTPDB_TEST_ADMIN_PASSWORD:-secret123}"
SKIP_BUILD="${SKIP_BUILD:-0}"
KEEP="${KEEP:-0}"

cleanup() {
  if [[ "$KEEP" == "1" ]]; then
    echo "KEEP=1: container $CONTAINER left running"
    return
  fi
  docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
}
trap cleanup EXIT

if ! command -v docker >/dev/null 2>&1; then
  echo "docker is required" >&2
  exit 1
fi

if [[ "$SKIP_BUILD" != "1" ]]; then
  echo "==> Building $IMAGE"
  docker build -t "$IMAGE" "$ROOT"
fi

docker rm -f "$CONTAINER" >/dev/null 2>&1 || true

echo "==> Starting $IMAGE on PostgreSQL port $PG_PORT"
docker run -d --name "$CONTAINER" \
  --shm-size=1g \
  -p "${PG_PORT}:5432" \
  -p "${FLIGHT_PORT}:8815" \
  -p "${METRICS_PORT}:9090" \
  -e MDTPDB_USER=admin \
  -e MDTPDB_PASSWORD="$ADMIN_INITIAL" \
  -e MDTPDB_SUPERUSER=1 \
  "$IMAGE" >/dev/null

echo "==> Waiting for the server"
for _ in $(seq 1 60); do
  if docker exec "$CONTAINER" python -c \
    "import socket; socket.create_connection(('127.0.0.1', 5432), 1).close()" \
    >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

if ! docker exec "$CONTAINER" python -c \
  "import socket; socket.create_connection(('127.0.0.1', 5432), 1).close()" \
  >/dev/null 2>&1; then
  echo "server did not start" >&2
  docker logs "$CONTAINER" >&2 || true
  exit 1
fi

if ! python -c "import psycopg" >/dev/null 2>&1; then
  echo "psycopg is required on the test host: python -m pip install 'psycopg[binary]'" >&2
  exit 1
fi

echo "==> Running SQL regression suite"
export MDTPDB_TEST_RUN=1
export MDTPDB_TEST_HOST=127.0.0.1
export MDTPDB_TEST_PORT="$PG_PORT"
export MDTPDB_TEST_ADMIN_INITIAL_PASSWORD="$ADMIN_INITIAL"
export MDTPDB_TEST_ADMIN_PASSWORD="$ADMIN_PASSWORD"
python -m pytest "$ROOT/tests/integration_sql" -m integration -q
