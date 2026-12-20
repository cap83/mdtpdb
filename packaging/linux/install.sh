#!/usr/bin/env bash
# Install MDTPDB from the Linux tarball as a systemd service.
#
# Requirements: Linux, systemd 254+ for full cgroup delegation, Python 3.12,
# root privileges. The wheelhouse is installed offline.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="${MDTPDB_PREFIX:-/opt/mdtpdb}"
CONFIG_DIR="${MDTPDB_CONFIG_DIR:-/etc/mdtpdb}"
DATA_DIR="${MDTPDB_DATA_DIR:-/var/lib/mdtpdb}"
WORKING_DIR="${MDTPDB_WORKING_DIR:-$DATA_DIR}"
SERVICE_USER="${MDTPDB_SERVICE_USER:-mdtpdb}"
SERVICE_GROUP="${MDTPDB_SERVICE_GROUP:-$SERVICE_USER}"
SERVICE_NAME="${MDTPDB_SERVICE_NAME:-mdtpdb}"
PYTHON_BIN="${MDTPDB_PYTHON:-python3.12}"
NO_START=0

usage() {
    cat <<EOF
Usage: sudo ./install.sh [--no-start]

Installs MDTPDB from this tarball into a Python virtual environment and
registers a systemd service.

Environment overrides:
  MDTPDB_PREFIX          installation prefix       (default: /opt/mdtpdb)
  MDTPDB_CONFIG_DIR      configuration directory   (default: /etc/mdtpdb)
  MDTPDB_DATA_DIR        catalog/data directory    (default: /var/lib/mdtpdb)
  MDTPDB_WORKING_DIR     service working directory (default: data directory)
  MDTPDB_SERVICE_USER    service account            (default: mdtpdb)
  MDTPDB_SERVICE_GROUP   service group              (default: account name)
  MDTPDB_SERVICE_NAME    systemd unit name          (default: mdtpdb)
  MDTPDB_PYTHON          Python 3.12 executable     (default: python3.12)

--no-start installs and enables the service but does not start/restart it.
EOF
}

for arg in "$@"; do
    case "$arg" in
        --no-start) NO_START=1 ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown argument: $arg" >&2; usage >&2; exit 2 ;;
    esac
done

if [ "$(id -u)" -ne 0 ]; then
    echo "install.sh must be run as root" >&2
    exit 1
fi

if [ ! -d "$HERE/wheels" ]; then
    echo "Missing wheels directory next to install.sh" >&2
    exit 1
fi
if ! command -v systemctl >/dev/null 2>&1; then
    echo "systemd is required (systemctl not found)" >&2
    exit 1
fi
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
    echo "$PYTHON_BIN not found; MDTPDB requires Python 3.12" >&2
    exit 1
fi
if ! "$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] == (3, 12) else 1)'; then
    echo "$PYTHON_BIN is not Python 3.12" >&2
    exit 1
fi

if ! getent group "$SERVICE_GROUP" >/dev/null 2>&1; then
    groupadd --system "$SERVICE_GROUP"
fi
if ! id -u "$SERVICE_USER" >/dev/null 2>&1; then
    useradd --system --gid "$SERVICE_GROUP" --home-dir "$PREFIX" \
        --shell /usr/sbin/nologin --no-create-home "$SERVICE_USER"
fi

SERVICE_UNIT="$SERVICE_NAME.service"
UNIT_PATH="/etc/systemd/system/$SERVICE_UNIT"

install -d -m 0755 "$PREFIX"
install -d -m 0750 -o root -g "$SERVICE_GROUP" "$CONFIG_DIR"
install -d -m 0750 -o "$SERVICE_USER" -g "$SERVICE_GROUP" "$DATA_DIR"

# Always refresh the catalog template; keep an existing server.yaml on upgrade.
install -m 0640 -o root -g "$SERVICE_GROUP" \
    "$HERE/config/catalog_template.duckdb" "$CONFIG_DIR/catalog_template.duckdb"

if [ -f "$CONFIG_DIR/server.yaml" ]; then
    echo "Keeping existing $CONFIG_DIR/server.yaml"
else
    install -m 0640 -o root -g "$SERVICE_GROUP" \
        "$HERE/config/server.yaml" "$CONFIG_DIR/server.yaml"
    sed -i \
        -e "s|^metadata_db:.*|metadata_db: $DATA_DIR/system.db|" \
        -e "s|^metadata_template:.*|metadata_template: $CONFIG_DIR/catalog_template.duckdb|" \
        -e "s|^default_db_path:.*|default_db_path: $DATA_DIR/main|" \
        -e "s|^  storage_dir:.*|  storage_dir: $DATA_DIR/sessions|" \
        -e "s|^  cgroup_root:.*|  cgroup_root: /sys/fs/cgroup/system.slice/$SERVICE_UNIT|" \
        "$CONFIG_DIR/server.yaml"
fi

if [ ! -f "$CONFIG_DIR/mdtpdb.env" ]; then
    cat > "$CONFIG_DIR/mdtpdb.env" <<'EOF'
# Set bootstrap credentials before the first start if the catalog has no users:
# MDTPDB_USER=admin
# MDTPDB_PASSWORD=change-me
# MDTPDB_BOOTSTRAP_PASSWORD_MUST_CHANGE=0
EOF
    chmod 0600 "$CONFIG_DIR/mdtpdb.env"
fi

if [ ! -x "$PREFIX/.venv/bin/python" ]; then
    "$PYTHON_BIN" -m venv "$PREFIX/.venv"
fi
"$PREFIX/.venv/bin/python" -m pip install --no-index --find-links "$HERE/wheels" \
    --force-reinstall mdtpdb

# Verify that the patched riffq wheel was installed, not the upstream wheel.
"$PREFIX/.venv/bin/python" - <<'PY'
import riffq
if not hasattr(riffq.RiffqServer, "set_query_passthrough"):
    raise SystemExit("installed riffq does not contain the MDTPDB passthrough patch")
PY

install -d -m 0755 "$PREFIX/doc" "$PREFIX/tools"
cp -a "$HERE/doc/." "$PREFIX/doc/"
cp -a "$HERE/tools/." "$PREFIX/tools/"
if [ -f "$HERE/README-INSTALL.md" ]; then
    install -m 0644 "$HERE/README-INSTALL.md" "$PREFIX/README-INSTALL.md"
fi
if [ -f "$HERE/LICENSE" ]; then
    install -m 0644 "$HERE/LICENSE" "$PREFIX/LICENSE"
fi
if [ -f "$HERE/NOTICE" ]; then
    install -m 0644 "$HERE/NOTICE" "$PREFIX/NOTICE"
fi
if [ -f "$HERE/THIRD_PARTY_NOTICES.md" ]; then
    install -m 0644 "$HERE/THIRD_PARTY_NOTICES.md" "$PREFIX/THIRD_PARTY_NOTICES.md"
fi
if [ -d "$HERE/licenses" ]; then
    rm -rf "$PREFIX/licenses"
    cp -a "$HERE/licenses" "$PREFIX/licenses"
fi
chown -R "$SERVICE_USER:$SERVICE_GROUP" "$PREFIX" "$DATA_DIR"

sed \
    -e "s|@PREFIX@|$PREFIX|g" \
    -e "s|@CONFIG_DIR@|$CONFIG_DIR|g" \
    -e "s|@DATA_DIR@|$DATA_DIR|g" \
    -e "s|@WORKING_DIR@|$WORKING_DIR|g" \
    -e "s|@SERVICE_USER@|$SERVICE_USER|g" \
    -e "s|@SERVICE_GROUP@|$SERVICE_GROUP|g" \
    "$HERE/systemd/mdtpdb.service" > "$UNIT_PATH"
chmod 0644 "$UNIT_PATH"

systemctl daemon-reload
systemctl enable "$SERVICE_UNIT" >/dev/null
if [ "$NO_START" -eq 0 ]; then
    systemctl restart "$SERVICE_UNIT"
fi

echo
echo "MDTPDB installed."
echo "  service:  $SERVICE_UNIT"
echo "  config:   $CONFIG_DIR/server.yaml"
echo "  data:     $DATA_DIR"
echo "  workdir:  $WORKING_DIR"
echo "  cgroup:   /sys/fs/cgroup/system.slice/$SERVICE_UNIT"
echo "  logs:     journalctl -u $SERVICE_UNIT -f"
echo
echo "Set MDTPDB_USER and MDTPDB_PASSWORD in $CONFIG_DIR/mdtpdb.env before"
echo "the first start if the catalog has no users, then restart the service."
