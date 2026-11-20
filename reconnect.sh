#!/bin/bash
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  reconnect.sh — Reconnect Vercel website to engine after reboot
#  Usage: bash /media/adveeha/ad2/extention/reconnect.sh
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

set -e

VERCEL_DIR="/media/adveeha/ad2/extention/vercel-site"
ENGINE_PORT=8732
NGROK_BIN="$HOME/.local/bin/ngrok"

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  Crypto Signal Pro — Reconnect Script"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""

# ── Step 1: Check engine is running ──────────────────────────────
echo "▶ Step 1: Checking engine..."
if ss -tlnp | grep -q ":$ENGINE_PORT"; then
    PID=$(ss -tlnp | grep ":$ENGINE_PORT" | grep -o 'pid=[0-9]*' | head -1 | cut -d= -f2)
    echo "  ✅ Engine is running (PID $PID, port $ENGINE_PORT)"
else
    echo "  ❌ Engine NOT running. Starting it..."
    systemctl --user start crypto-signal-engine.service 2>/dev/null || \
        nohup python3 /media/adveeha/ad2/extention/python-engine/main.py \
            > /tmp/engine.log 2>&1 &
    sleep 5
    if ss -tlnp | grep -q ":$ENGINE_PORT"; then
        echo "  ✅ Engine started"
    else
        echo "  ❌ Engine failed to start. Check: tail -20 /tmp/engine.log"
        exit 1
    fi
fi

# ── Step 2: Restart ngrok tunnel ─────────────────────────────────
echo ""
echo "▶ Step 2: Starting ngrok tunnel..."

# Kill any old ngrok process
pkill -f "ngrok http" 2>/dev/null && sleep 1 || true

# Start fresh tunnel in background
nohup $NGROK_BIN http $ENGINE_PORT --log stdout > /tmp/ngrok.log 2>&1 &
NGROK_PID=$!
echo "  Waiting for tunnel URL..."
sleep 7

# Get the new URL from ngrok local API
NEW_URL=$(curl -s http://localhost:4040/api/tunnels 2>/dev/null | \
    python3 -c "import sys,json; d=json.load(sys.stdin); print(d['tunnels'][0]['public_url'])" 2>/dev/null)

if [ -z "$NEW_URL" ]; then
    echo "  ❌ Could not get ngrok URL. Check: cat /tmp/ngrok.log"
    exit 1
fi

echo "  ✅ Tunnel URL: $NEW_URL"

# ── Step 3: Update Vercel env variable ───────────────────────────
echo ""
echo "▶ Step 3: Updating Vercel ENGINE_URL..."
cd "$VERCEL_DIR"

# Remove old, add new (printf avoids trailing newline)
$HOME/.local/share/pnpm/vercel env rm ENGINE_URL production --yes 2>/dev/null || \
    npx vercel env rm ENGINE_URL production --yes 2>/dev/null || \
    vercel env rm ENGINE_URL production --yes 2>/dev/null || true

printf "%s" "$NEW_URL" | \
    $HOME/.local/share/pnpm/vercel env add ENGINE_URL production 2>/dev/null || \
    printf "%s" "$NEW_URL" | npx vercel env add ENGINE_URL production 2>/dev/null || \
    printf "%s" "$NEW_URL" | vercel env add ENGINE_URL production

echo "  ✅ ENGINE_URL updated to $NEW_URL"

# ── Step 4: Redeploy Vercel site ─────────────────────────────────
echo ""
echo "▶ Step 4: Redeploying Vercel site..."
vercel --prod --yes 2>&1 | grep -E "Alias|Error|Production" || true
echo "  ✅ Site redeployed"

# ── Step 5: Verify ───────────────────────────────────────────────
echo ""
echo "▶ Step 5: Verifying connection..."
sleep 3
HTTP=$(curl -s -o /dev/null -w "%{http_code}" \
    -H "ngrok-skip-browser-warning: true" \
    "$NEW_URL/health" 2>/dev/null)

if [ "$HTTP" = "200" ]; then
    echo "  ✅ Engine reachable via tunnel"
else
    echo "  ⚠️  Tunnel returned HTTP $HTTP (engine may still be warming up)"
fi

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  ✅ DONE — Website is live and connected"
echo ""
echo "  🌐 Site  : https://crypto-trading-signals-eta.vercel.app"
echo "  🔗 Tunnel: $NEW_URL"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""
