#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
# release.sh — One-command release for local Firefox extension updates.
# Usage: ./scripts/release.sh [patch|minor|major]
#
# What it does:
#   1. Bumps version in package.json + manifest.json
#   2. Builds production dist/
#   3. Packages .xpi
#   4. Copies to update-server/releases/
#   5. Updates updates.json with new version + hash
#   6. Copies .xpi to Firefox profile for immediate install
#   7. Prompts Firefox to check for updates
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail
cd "$(dirname "$0")/.."   # always run from project root

BUMP="${1:-patch}"
EXT_ID="crypto-signal-pro@extension"
UPDATE_PORT=8731
PROFILE_DIR="$HOME/.mozilla/firefox/3mm53ips.default-esr"
RELEASES_DIR="update-server/releases"

echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  Crypto Signal Pro — Release Script"
echo "  Bump type: $BUMP"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

# ── Step 1: Bump version ──────────────────────────────────────────────────────
echo ""
echo "1️⃣  Bumping version ($BUMP)..."
npm version "$BUMP" --no-git-tag-version --silent
NEW_VERSION=$(node -p "require('./package.json').version")
echo "    New version: $NEW_VERSION"

# Sync version into manifest
NEW_VERSION="$NEW_VERSION" node -e "
  const fs = require('fs');
  const m = JSON.parse(fs.readFileSync('src/manifest.json', 'utf8'));
  m.version = process.env.NEW_VERSION;
  fs.writeFileSync('src/manifest.json', JSON.stringify(m, null, 2));
"

# ── Step 2: Build ─────────────────────────────────────────────────────────────
echo "2️⃣  Building production dist/..."
rm -rf dist/
NODE_ENV=production node -e "
const webpack = require('webpack');
const [bgCfg, popupCfg, workerCfg] = require('./webpack.config.js');
webpack(bgCfg, (e1, s1) => {
  if (e1||s1.hasErrors()) { console.error('bg failed'); process.exit(1); }
  webpack(popupCfg, (e2, s2) => {
    if (e2||s2.hasErrors()) { console.error('popup failed'); process.exit(1); }
    webpack(workerCfg, (e3, s3) => {
      if (e3||s3.hasErrors()) { console.error('worker failed'); process.exit(1); }
      console.log('build ok');
    });
  });
});
" 2>&1 | grep -E "ok|failed|ERROR|error" | head -5
echo "    Build complete"

# ── Step 3: Package XPI ───────────────────────────────────────────────────────
echo "3️⃣  Packaging .xpi..."
mkdir -p "$RELEASES_DIR"
XPI_NAME="crypto-signal-pro-${NEW_VERSION}.xpi"
XPI_PATH="${RELEASES_DIR}/${XPI_NAME}"

node node_modules/web-ext/bin/web-ext build \
  --source-dir dist \
  --artifacts-dir "$RELEASES_DIR" \
  --filename "$XPI_NAME" \
  --overwrite-dest \
  2>&1 | grep -E "Your web extension|Packaged" | head -3

# Rename if web-ext added its own name
find "$RELEASES_DIR" -name "*.zip" -newer dist/manifest.json 2>/dev/null | while read f; do
  mv "$f" "$XPI_PATH" 2>/dev/null || true
done

# Make sure we have the xpi
if [ ! -f "$XPI_PATH" ]; then
  # Try the default name
  DEFAULT=$(ls "$RELEASES_DIR"/*.xpi "$RELEASES_DIR"/*.zip 2>/dev/null | head -1)
  [ -n "$DEFAULT" ] && cp "$DEFAULT" "$XPI_PATH"
fi

echo "    XPI: $XPI_PATH ($(du -sh "$XPI_PATH" 2>/dev/null | cut -f1))"



# ── Step 3a: Strip update_url (AMO rejects it) ────────────────────────────────
echo "🧹 Removing update_url from manifest (AMO requirement)..."
python3 -c "
import json
path='dist/manifest.json'
with open(path) as f: m=json.load(f)
m.get('browser_specific_settings',{}).get('gecko',{}).pop('update_url',None)
with open(path,'w') as f: json.dump(m,f,indent=2)
print('    update_url removed from dist/manifest.json')
"

# ── Step 3b: Sign with Mozilla AMO ────────────────────────────────────────────
echo "✍️  Signing with Mozilla AMO (unlisted channel)..."
node node_modules/web-ext/bin/web-ext sign \
  --source-dir dist \
  --api-key="${AMO_API_KEY:-user:20167468:286}" \
  --api-secret="${AMO_API_SECRET:-ad3856de0007681c12fa2a1b4a930f77e78ce77ad94fbf3f43396d595cf588d9}" \
  --channel=unlisted \
  --artifacts-dir="$RELEASES_DIR" \
  2>&1 | grep -E "SUCCESS|ERROR|signed|xpi|Your web"

# Use the signed XPI (AMO gives it a hash-based name)
SIGNED=$(ls -t "$RELEASES_DIR"/*.xpi 2>/dev/null | head -1)
if [ -n "$SIGNED" ]; then
  XPI_PATH="$SIGNED"
  XPI_NAME=$(basename "$SIGNED")
  echo "    Signed XPI: $XPI_NAME"
fi
# ── Step 4: Compute SHA256 hash ───────────────────────────────────────────────
HASH=$(sha256sum "$XPI_PATH" | cut -d' ' -f1)
echo "    SHA256: $HASH"

# ── Step 5: Update updates.json ───────────────────────────────────────────────
echo "4️⃣  Updating updates.json..."
EXT_ID="$EXT_ID" NEW_VERSION="$NEW_VERSION" HASH="$HASH" UPDATE_PORT="$UPDATE_PORT" XPI_NAME="$XPI_NAME" node -e "
const fs = require('fs');
const id = process.env.EXT_ID;
const ver = process.env.NEW_VERSION;
const hash = process.env.HASH;
const port = process.env.UPDATE_PORT;
const xpiName = process.env.XPI_NAME;

const updates = {
  addons: {
    [id]: {
      updates: [{
        version: ver,
        update_link: \`http://localhost:\${port}/releases/\${xpiName}\`,
        update_hash: \`sha256:\${hash}\`,
        applications: { gecko: { strict_min_version: '109.0' } }
      }]
    }
  }
};

fs.writeFileSync('update-server/updates.json', JSON.stringify(updates, null, 2));
console.log('    update-server/updates.json written for v' + ver);
"

# ── Step 6: Copy XPI to Firefox profile ──────────────────────────────────────
echo "5️⃣  Installing to Firefox profile..."
if [ -d "$PROFILE_DIR/extensions" ]; then
  cp "$XPI_PATH" "$PROFILE_DIR/extensions/${EXT_ID}.xpi"
  echo "    Copied to: $PROFILE_DIR/extensions/${EXT_ID}.xpi"
else
  echo "    Profile extensions dir not found — skipping direct install"
fi

# Also update the global extensions dir
cp "$XPI_PATH" "$HOME/.mozilla/extensions/${EXT_ID}.xpi"
echo "    Copied to: $HOME/.mozilla/extensions/${EXT_ID}.xpi"

# Also copy to ALL Firefox profiles to ensure update reaches every window
for PROF_DIR in "$HOME"/.mozilla/firefox/*.default-esr "$HOME"/.mozilla/firefox/*.default; do
  if [ -d "$PROF_DIR/extensions" ]; then
    cp "$XPI_PATH" "$PROF_DIR/extensions/${EXT_ID}.xpi"
    echo "    Copied to profile: $(basename $PROF_DIR)"
  fi
done

# ── Done ──────────────────────────────────────────────────────────────────────
echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  ✅ Release v${NEW_VERSION} ready!"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""
echo "  Next steps:"
echo "  1. Make sure update server is running:"
echo "     node update-server/server.js &"
echo ""
echo "  2. Restart Firefox — it will pick up the new XPI"
echo "     from the profile extensions folder automatically."
echo ""
echo "  3. Or if Firefox is already open, it checks for"
echo "     updates every 24h. Force check via:"
echo "     about:addons → gear icon → Check for Updates"
echo ""
