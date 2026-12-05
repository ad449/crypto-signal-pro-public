# Crypto Signal Pro — Installation Guide

Complete step-by-step instructions for setting up Crypto Signal Pro on a new machine using Kiro IDE.

---

## Prerequisites

### System requirements
- Linux (Ubuntu/Debian/Kali recommended) or macOS
- Firefox ESR or Firefox stable
- 4 GB RAM minimum, 8 GB recommended
- Internet connection (Binance WebSocket feed)

### Software dependencies

```bash
# Python 3.10+
sudo apt install python3 python3-pip python3-venv

# TA-Lib C library (required before pip install)
sudo apt install libta-lib-dev
# If not available via apt, build from source:
wget http://prdownloads.sourceforge.net/ta-lib/ta-lib-0.4.0-src.tar.gz
tar -xzf ta-lib-0.4.0-src.tar.gz && cd ta-lib
./configure --prefix=/usr && make && sudo make install
cd ..

# Node.js 18+
curl -fsSL https://deb.nodesource.com/setup_18.x | sudo -E bash -
sudo apt install nodejs

# Verify versions
python3 --version    # 3.10+
node --version       # v18+
npm --version        # 9+
```

---

## Step 1 — Clone the repository

```bash
git clone https://github.com/ad449/crypto-signal-pro.git
cd crypto-signal-pro
```

---

## Step 2 — Open in Kiro

1. Launch Kiro IDE
2. **File → Open Folder** → select the `crypto-signal-pro` directory
3. Kiro will detect the project structure automatically

> Kiro reads `.kiro/steering/` files to understand the project. All agents and workflows launched from Kiro are pre-configured for this repo.

---

## Step 3 — Install dependencies

### Python engine

```bash
cd python-engine
pip3 install -r requirements.txt
cd ..
```

### Extension (Node)

```bash
npm install
```

---

## Step 4 — Configure API keys

Edit `python-engine/bot_config.json`:

```json
{
  "telegram": {
    "token": "YOUR_TELEGRAM_BOT_TOKEN",
    "chat_id": "YOUR_CHAT_ID",
    "enabled": true
  },
  "binance": {
    "api_key": "YOUR_BINANCE_API_KEY",
    "api_secret": "YOUR_BINANCE_API_SECRET",
    "testnet": false
  },
  "plan": {
    "capital": 65.0,
    "risk_pct": 0.02,
    "leverage": 5
  },
  "paper_mode": true
}
```

> `paper_mode: true` means the engine tracks signals and demo trades only — no real orders are placed. Set to `false` only when you are ready for live trading.

**To get your Telegram bot token:**
1. Open Telegram → search `@BotFather`
2. Send `/newbot` and follow the prompts
3. Copy the token into `bot_config.json`
4. Get your chat ID: send a message to your bot, then visit `https://api.telegram.org/bot<TOKEN>/getUpdates`

---

## Step 5 — Start the signal engine

### Option A — Run directly (development)

```bash
cd python-engine
python3 main.py
```

### Option B — systemd service (recommended for always-on)

```bash
sudo cp python-engine/crypto-signal-engine.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now crypto-signal-engine

# Check status
sudo systemctl status crypto-signal-engine

# View live logs
sudo journalctl -u crypto-signal-engine -f
```

The engine starts on **http://localhost:8732**. First run fetches ~683K candles from Binance (~2 min). Every subsequent restart loads from the local SQLite cache (~2 seconds).

Verify it's running:

```bash
curl http://localhost:8732/health
```

---

## Step 6 — Build the extension

```bash
npm run build
```

This compiles TypeScript + React into `dist/`.

---

## Step 7 — Package the XPI

```bash
npx web-ext build --source-dir dist --artifacts-dir artifacts --overwrite-dest
```

Output: `artifacts/crypto_signal_pro-1.3.20.zip`

---

## Step 8 — Install the extension in Firefox

### Method A — Permanent install (recommended)

1. Open Firefox
2. Go to `about:addons`
3. Click the ⚙️ gear icon → **Install Add-on From File**
4. Select `artifacts/crypto_signal_pro-1.3.20.zip`
5. Click **Add** when prompted

### Method B — Temporary install (dev/testing)

1. Open Firefox
2. Go to `about:debugging#/runtime/this-firefox`
3. Click **Load Temporary Add-on**
4. Select `dist/manifest.json`

> Temporary installs are removed when Firefox closes. Use Method A for permanent installation.

### Method C — Install via script (automated)

```bash
# Copy XPI to Firefox profile directories
XPI="artifacts/crypto_signal_pro-1.3.20.zip"

# Find your profile directory
PROFILE=$(ls ~/.mozilla/firefox/ | grep default-esr | head -1)
echo "Profile: $PROFILE"

cp "$XPI" ~/.mozilla/extensions/crypto-signal-pro@extension.xpi
cp "$XPI" ~/.mozilla/firefox/$PROFILE/extensions/crypto-signal-pro@extension.xpi
```

Then restart Firefox.

---

## Step 9 — Verify everything works

1. Click the **Crypto Signal Pro** icon in the Firefox toolbar
2. The popup should show live signals (or "Engine offline" if the engine isn't running)
3. Open the **Performance** tab to see signal history and progress bars
4. Click **📈 TradingView** on any open signal — it should open TradingView with Entry/SL/TP lines drawn on the chart

```bash
# Quick health check from terminal
curl http://localhost:8732/health | python3 -m json.tool
curl http://localhost:8732/signals | python3 -m json.tool
```

---

## Using Kiro to make changes

Kiro is pre-configured for this project. You can ask it to:

- **Fix bugs** — describe the issue, Kiro investigates and fixes it
- **Add features** — describe what you want, Kiro implements and reviews
- **Run workflows** — Kiro delegates complex tasks to specialized agents

### Example prompts

```
"The progress bar for SHORT trades is moving in the wrong direction"
"Add a new strategy for RSI divergence on the 15m timeframe"
"Show me the current win rate and explain why it changed"
```

Kiro reads the steering files in `.kiro/steering/` automatically — these contain project-specific rules and architecture decisions that guide every agent.

---

## Daily operation

```bash
# Check engine health
curl http://localhost:8732/health

# View active signals
curl http://localhost:8732/signals | python3 -m json.tool

# View pairs near a signal trigger
curl http://localhost:8732/near-signals | python3 -m json.tool

# View performance stats
curl http://localhost:8732/performance | python3 -m json.tool

# Restart engine
sudo systemctl restart crypto-signal-engine
```

---

## Troubleshooting

### "Engine offline" in the popup
- Check the engine is running: `curl http://localhost:8732/health`
- Check logs: `sudo journalctl -u crypto-signal-engine -f`
- Make sure port 8732 is not blocked by a firewall

### Extension not updating after a code change
Firefox caches the old XPI. After rebuilding:
1. Rebuild: `npm run build`
2. Repackage: `npx web-ext build --source-dir dist --artifacts-dir artifacts --overwrite-dest`
3. Replace all XPI copies in `~/.mozilla/` (see Step 8 Method C)
4. Restart Firefox

### TA-Lib install fails
```bash
# Build from source
wget http://prdownloads.sourceforge.net/ta-lib/ta-lib-0.4.0-src.tar.gz
tar -xzf ta-lib-0.4.0-src.tar.gz
cd ta-lib && ./configure --prefix=/usr && make && sudo make install
pip3 install TA-Lib
```

### Candle data takes too long on first run
Normal — first run fetches ~683K candles from Binance. Wait 2–3 minutes. All subsequent restarts load from local cache in ~2 seconds.

### TradingView button opens wrong chart
Make sure you are using the latest XPI (v1.3.20+). The TradingView button now automatically draws Entry/SL/TP lines on the chart using URL params passed to the content script.

---

## Project structure

```
crypto-signal-pro/
├── python-engine/        # FastAPI signal engine (port 8732)
├── src/                  # Firefox extension source (TypeScript + React)
├── dist/                 # Built extension (generated by npm run build)
├── artifacts/            # Packaged XPI files
├── vercel-site/          # Public landing page
├── scripts/              # release.sh, go_live.sh
├── .kiro/                # Kiro steering files and workflow configs
├── INSTALL.md            # This file
└── README.md             # Project overview and API reference
```

---

## Author

**AD Veeha** · Pakistan  
GitHub: https://github.com/ad449/crypto-signal-pro  
Live site: https://crypto-trading-signals-eta.vercel.app
