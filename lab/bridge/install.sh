#!/bin/bash
# Installs or updates the lab Claude CLI bridge on the host.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
DEST=/opt/lab-bridge

mkdir -p "$DEST/workspace"
chmod 700 "$DEST"
install -m 0700 "$HERE/bridge.py" "$DEST/bridge.py"
if [ ! -f "$DEST/bridge.env" ]; then
    umask 077
    {
        echo "# lab lab bridge. Local secret, never commit."
        echo "BRIDGE_TOKEN=$(openssl rand -hex 32)"
        echo "BRIDGE_PORT=4025"
        echo "BRIDGE_BINDS=127.0.0.1,172.19.0.1"
        echo "BRIDGE_MODEL=sonnet"
    } > "$DEST/bridge.env"
    echo "new token written to $DEST/bridge.env; copy it to LAB_BRIDGE_TOKEN in the lab services' env"
fi
install -m 0644 "$HERE/lab-bridge.service" /etc/systemd/system/lab-bridge.service
systemctl daemon-reload
systemctl enable lab-bridge >/dev/null 2>&1
systemctl restart lab-bridge
sleep 2
systemctl --no-pager --lines=5 status lab-bridge
