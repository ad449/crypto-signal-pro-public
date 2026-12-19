# Crypto Signal Pro — Installation Guide
# Tell Kiro: "install crypto signal pro" and it will do everything

This file is a Kiro instruction file. When you open this project in Kiro and say
"install crypto signal pro" Kiro reads this file and runs every step automatically.

---

## What gets installed
- Python engine (FastAPI signal scanner, 300+ Binance pairs)
- ML v5 model (trained fresh on your machine)
- Firefox extension (auto-installed on all Firefox profiles)
- Two systemd services (engine + AI watchdog)
- Telegram bot configuration

---

## Prerequisites (Kiro will check and install these)

Operating system: Ubuntu 22.04+ / Debian 12+ / Kali Linux
Required packages: python3.11+, pip, nodejs 18+, npm, git, firefox

---

## Step 1 — System packages

```bash
sudo apt update
sudo apt install -y python3 python3-pip python3-venv nodejs npm git firefox-esr \
  libta-lib-dev build-essential curl wget
```

TA-Lib system library is required before pip install. If libta-lib-dev is not in apt:
```bash
wget http://prdownloads.sourceforge.net/ta-lib/ta-lib-0.4.0-src.tar.gz
tar -xzf ta-lib-0.4.0-src.tar.gz
cd ta-lib && ./configure --prefix=/usr && make && sudo make install && cd ..
```

---

## Step 2 — Clone the repository

```bash
cd ~
git clone https://github.com/ad449/crypto-signal-pro.git
cd crypto-signal-pro
```

---

## Step 3 — Python dependencies

```bash
cd python-engine
pip3 install -r requirements.txt
```

If TA-Lib pip install fails on first try:
```bash
pip3 install --global-option=build_ext --global-option="-I/usr/include" TA-Lib==0.4.28
```

---

## Step 4 — Configuration

Copy the example config and fill in your keys:
```bash
cp bot_config.example.json bot_config.json
```

Edit bot_config.json and set:
- `telegram.token` — your Telegram bot token (from @BotFather)
- `telegram.chat_id` — your Telegram chat/channel ID
- `telegram.enabled` — true or false

For AI watchdog (optional):
```bash
cp ai_config.example.json ai_config.json
```
Set `gemini_api_key` — get free key from https://aistudio.google.com

---

## Step 5 — Train the ML model

This runs the full ML v5 training pipeline on your machine.
It fetches candle data from Binance (~30-60 minutes first run, instant on reruns).

```bash
cd ~/crypto-signal-pro/python-engine

# Step 5a: Backfill outcome labels on historical candle data
python3 backfill_candidate_outcomes.py

# Step 5b: Train ML v5 walk-forward model (68 features)
python3 train_ml_v5.py
```

Expected output from train_ml_v5.py:
```
Pool: 1099 rows (661W/453L)
Walk-forward AUC: 0.58
Chosen band: [0.65, 0.70]
Model saved: ml_model_v5.pkl
```

The trained model is saved as `ml_model.pkl` and loaded automatically by the engine.

---

## Step 6 — Install systemd services

Update the service files with your actual username and install path:

```bash
# Replace 'adveeha' with your Linux username
# Replace '/home/adveeha/crypto-signal-pro' with your actual path
USERNAME=$(whoami)
INSTALL_PATH="$HOME/crypto-signal-pro"

sed -i "s|adveeha|$USERNAME|g" python-engine/crypto-signal-engine.service
sed -i "s|/media/adveeha/ad2/extention|$INSTALL_PATH|g" python-engine/crypto-signal-engine.service

sudo cp python-engine/crypto-signal-engine.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable crypto-signal-engine.service
sudo systemctl start crypto-signal-engine.service

# Verify it started
sudo systemctl status crypto-signal-engine.service
```

Check it is running:
```bash
curl -s http://localhost:8732/health
# Should return: {"status":"ok","pairs_monitored":318,...}
```

---

## Step 7 — Build the Firefox extension

```bash
cd ~/crypto-signal-pro
npm install
npm run build
```

---

## Step 8 — Install extension on all Firefox profiles

```bash
# Package the extension
npx web-ext build --source-dir dist --artifacts-dir dist/web-ext-artifacts --overwrite-dest

# Find all Firefox profiles
PROFILES=$(find ~/.mozilla/firefox -name "*.default*" -o -name "*.esr" 2>/dev/null | xargs -I{} dirname {} 2>/dev/null | sort -u)

# Install to each profile
for profile in ~/.mozilla/firefox/*/; do
  if [ -d "${profile}extensions" ] || ls "${profile}"extensions/*.xpi 2>/dev/null; then
    cp dist/web-ext-artifacts/*.xpi "${profile}extensions/crypto-signal-pro@extension.xpi"
    echo "Installed to: $profile"
  fi
done

# If profiles/extensions dir doesn't exist yet, create it
mkdir -p ~/.mozilla/firefox/*.default*/extensions/ 2>/dev/null
cp dist/web-ext-artifacts/*.xpi ~/.mozilla/firefox/*.default*/extensions/crypto-signal-pro@extension.xpi 2>/dev/null || true
cp dist/web-ext-artifacts/*.xpi ~/.mozilla/firefox/*.esr*/extensions/crypto-signal-pro@extension.xpi 2>/dev/null || true

echo "Extension installed. Restart Firefox to activate."
```

---

## Step 9 — Verify everything works

```bash
# Engine health
curl -s http://localhost:8732/health | python3 -c "import sys,json; d=json.load(sys.stdin); print('Engine:', d['status'], '| Pairs:', d['pairs_monitored'])"

# Performance board
curl -s http://localhost:8732/performance | python3 -c "import sys,json; d=json.load(sys.stdin); print('WR:', d['win_rate'], '% | Signals:', d['wins'], 'W/', d['losses'], 'L')"

# Open chart
echo "Open Firefox and go to: http://localhost:8732/chart"
echo "Open performance board: http://localhost:8732/performance (or click the extension)"
```

---

## Kiro automation prompt

If you are using Kiro IDE, say exactly:

> "Install Crypto Signal Pro using INSTALL.md"

Kiro will:
1. Read this file
2. Run every step in order
3. Ask for your Telegram token and Gemini API key
4. Train the ML model (~45 minutes)
5. Install the Firefox extension on all profiles
6. Start the engine service
7. Report the health check result

---

## Troubleshooting

**Engine won't start:**
```bash
journalctl -u crypto-signal-engine.service -n 50 --no-pager
```

**TA-Lib import error:**
```bash
sudo ldconfig
pip3 uninstall TA-Lib && pip3 install TA-Lib==0.4.28
```

**Extension not showing in Firefox:**
- Go to about:addons in Firefox
- Look for "Crypto Signal Pro"
- If not there: about:debugging → Load Temporary Add-on → select dist/manifest.json

**ML model not training (too few samples):**
- The backfill script needs Binance candle data
- If Binance is blocked in your region, use a VPN then run step 5 again
- Minimum 300 labeled rows needed; with fresh install it may take 1-2 weeks of live signals

**Port 8732 already in use:**
```bash
sudo fuser -k 8732/tcp
sudo systemctl restart crypto-signal-engine.service
```

---

## File structure after install

```
crypto-signal-pro/
├── python-engine/
│   ├── main.py                  # Core engine (FastAPI)
│   ├── ml_scorer.py             # ML v5 scorer (68 features)
│   ├── ml_model.pkl             # Trained model (created by train_ml_v5.py)
│   ├── signals.db               # SQLite database (created on first run)
│   ├── strategy_*.py            # All strategy modules
│   ├── train_ml_v5.py           # ML trainer
│   ├── backfill_candidate_outcomes.py  # Labels training data
│   ├── bot_config.json          # Your config (Telegram keys)
│   └── ai_config.json           # Gemini AI key (optional)
├── src/                         # Extension source (TypeScript/React)
├── dist/                        # Built extension (created by npm run build)
├── scripts/                     # Utility scripts
└── mt5/                         # MetaTrader 5 Expert Advisor
    ├── CSP_Engine.mq5
    └── CSP_Engine.set
```

---

## Active strategies after install

| Strategy | Timeframe | Type | WR (backtest) |
|---|---|---|---|
| VOLUME_SPIKE_PUMP | 15m | LONG | 79% |
| FVG_FILL | 1h | SHORT | 58% (95% at ML band) |
| EMA_BEAR_EMA50 | 4h/6h | SHORT | 67% |
| PEAK_REVERSAL_SHORT | 4h | SHORT | 72% |
| TREND_RIDER | 15m/1h | LONG | 59% |
| GOLD_EMA | 4h | LONG/SHORT | XAUUSDT only |

---

## Support

Telegram signals channel: configure in bot_config.json
Performance board: http://localhost:8732/performance
Live chart: http://localhost:8732/chart
Engine health: http://localhost:8732/health
