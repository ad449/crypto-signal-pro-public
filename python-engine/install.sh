#!/usr/bin/env bash
set -e
echo "=== Crypto Signal Pro Python Engine — Install ==="

# Install missing packages
pip3 install websockets --break-system-packages -q 2>/dev/null || pip3 install websockets -q

# Install systemd service
sudo cp crypto-signal-engine.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable crypto-signal-engine
sudo systemctl start crypto-signal-engine

echo ""
echo "Service installed and started"
echo "   Check status: systemctl status crypto-signal-engine"
echo "   View logs:    journalctl -u crypto-signal-engine -f"
echo "   API:          http://localhost:8732"
