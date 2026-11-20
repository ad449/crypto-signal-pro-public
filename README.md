# Crypto Signal Pro

AI-powered crypto futures signal engine + Firefox browser extension.
Scans 350+ USDT pairs on Binance across 4 timeframes, scores signals with a
Random Forest ML model, and delivers them in a real-time popup and a live
Vercel landing page.

**Live site:** https://crypto-trading-signals-eta.vercel.app  
**Extension:** Firefox only (self-hosted XPI)

---

## What's Inside

```
crypto-signal-pro/
├── python-engine/        # Signal engine — FastAPI server on port 8732
│   ├── main.py           # Entry point, WebSocket, all strategy dispatch
│   ├── db.py             # SQLite helpers (signals.db created at runtime)
│   ├── ml_scorer.py      # Random Forest ML scorer (trains from signals.db)
│   ├── pattern_engine.py # Chart pattern detection (H&S, flags, triangles …)
│   ├── trail_engine.py   # Trailing stop manager
│   ├── demo_trader.py    # $200 paper account with real prices
│   ├── guard.py          # Position guard (SL/TP watcher)
│   ├── trader.py         # Binance live trading stubs (disabled)
│   ├── strategy_rsi_confluence.py      # RSI Confluence (4h/6h)
│   ├── strategy_ema_pullback.py        # EMA Bull Pullback (4h/6h)
│   ├── strategy_ema_pullback_bear.py   # EMA Bear Pullback (4h/6h)
│   ├── strategy_candle_reversal.py     # Candle Reversal LONG (4h/6h)
│   ├── strategy_30m.py                 # 30m EMA Pullback (both directions)
│   ├── requirements.txt
│   ├── install.sh                      # One-command Linux setup
│   ├── crypto-signal-engine.service    # systemd unit
│   └── bot_config.json                 # Pair/timeframe config
│
├── src/                  # Firefox extension (TypeScript + React)
│   ├── popup/            # Main popup UI
│   │   ├── App.tsx
│   │   ├── components/
│   │   │   ├── SignalList.tsx
│   │   │   ├── SignalCard.tsx
│   │   │   ├── PerformancePage.tsx  # Full-tab performance dashboard
│   │   │   ├── TradingPanel.tsx     # Demo account panel
│   │   │   ├── ChartView.tsx        # lightweight-charts per-signal chart
│   │   │   └── SettingsPanel.tsx
│   │   └── performance.tsx
│   ├── background/       # Service worker
│   ├── workers/          # Signal web worker
│   ├── shared/types.ts   # Shared TypeScript types
│   └── manifest.json
│
├── vercel-site/          # Static landing page (deployed to Vercel)
│   ├── index.html        # TradingView chart + live signals + news feed
│   ├── about.html        # Developer portfolio page
│   ├── build.js          # Injects ENGINE_URL env var at deploy time
│   ├── vercel.json
│   ├── sitemap.xml
│   └── robots.txt
│
├── update-server/        # Self-hosted XPI update server (Node.js)
│   ├── server.js
│   └── updates.json
│
├── scripts/
│   ├── release.sh        # Build + package XPI
│   └── launch-firefox.sh
│
├── reconnect.sh          # Run after reboot to reconnect tunnel + redeploy
├── RECONNECT.md          # Manual reconnect steps
├── webpack.config.js
├── tsconfig.json
├── babel.config.js
└── package.json
```

---

## How It Works

### Signal Flow
```
Binance WebSocket (350+ pairs × 4 TFs)
        ↓
  Candle closes → run_analysis()
        ↓
  6 Strategies run in parallel:
    • RSI Confluence (4h/6h)
    • EMA Bear Pullback (4h/6h)
    • EMA Bull Pullback (4h/6h — bull mode only)
    • Candle Reversal LONG (4h/6h)
    • 30m EMA Pullback (both directions)
    • Chart Pattern Engine (all TFs)
        ↓
  ML Scorer (Random Forest, trained on live outcomes)
  → Blocks signals with score < 0.60
        ↓
  Saved to signals.db → served via REST API
        ↓
  Extension polls /signals every 5s → popup alert
  Vercel site polls via ngrok tunnel → live web feed
```

### Strategies & Live Results
| Strategy | WR | Net R | TF |
|---|---|---|---|
| EMA Bear Pullback | 65.5% | +12R | 4h/6h |
| EMA Bull Pullback | 66.7% | +8R | 4h/6h |
| Candle Reversal | 63.6% | +6R | 4h/6h |
| 30m EMA Pullback | 69.6% (backtest) | +8.5R | 30m |
| Pattern Engine | varies | — | all TFs |

### BTC Regime Detection
The engine fetches BTC daily + 4h candles every 2 hours and checks 5 gates:
1. BTC > Daily EMA20 × 1.015
2. BTC > Daily EMA50
3. BTC > 4H EMA20 × 1.015
4. BTC > 4H EMA50
5. Daily EMA200 slope ≥ −0.3%

All 5 → **BULL mode** (LONG signals enabled)  
Any fail → **BEAR mode** (SHORT signals only)

---

## Quick Start — Single Command

### Prerequisites
- Linux (Debian/Ubuntu/Kali)
- Python 3.10+
- Node.js 18+
- Firefox

### 1. Clone
```bash
git clone https://github.com/ad449/crypto-signal-pro.git
cd crypto-signal-pro
```

### 2. Install Everything (single command)
```bash
bash python-engine/install.sh
```

This script:
- Installs Python deps (`pip install -r requirements.txt`)
- Installs TA-Lib (builds from source if needed)
- Installs Node deps (`npm install`)
- Builds the extension (`npm run build`)
- Installs the engine as a systemd service
- Starts the engine

If you prefer manual steps, see below.

### 3. Manual Setup

**Python engine:**
```bash
cd python-engine

# Install TA-Lib (required)
sudo apt-get install -y libta-lib-dev || (
    wget http://prdownloads.sourceforge.net/ta-lib/ta-lib-0.4.0-src.tar.gz
    tar -xzf ta-lib-0.4.0-src.tar.gz && cd ta-lib
    ./configure --prefix=/usr && make && sudo make install
)

pip install -r requirements.txt
python3 main.py          # starts on port 8732
```

**Firefox extension:**
```bash
npm install
npm run build            # outputs to dist/
cd dist && zip -r ../crypto-signal-pro.xpi .
```

Install in Firefox:
- Go to `about:addons` → ⚙️ → **Install Add-on From File**
- Select `crypto-signal-pro.xpi`

Or load temporarily (dev mode):
- Go to `about:debugging#/runtime/this-firefox`
- Click **Load Temporary Add-on** → select `dist/manifest.json`

### 4. Verify Engine is Running
```bash
curl http://localhost:8732/health
# → {"status":"ok","pairs_monitored":350,"bootstrapping":false,...}
```

---

## Auto-Start on Boot (systemd)

```bash
# Install engine service
sudo cp python-engine/crypto-signal-engine.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable crypto-signal-engine.service
sudo systemctl start crypto-signal-engine.service

# Check status
sudo systemctl status crypto-signal-engine.service
```

---

## Vercel Landing Page

The landing page at `vercel-site/` connects to the engine via an ngrok tunnel.

### Deploy your own:
```bash
# Install Vercel CLI
npm install -g vercel

# Set your ngrok tunnel URL as an environment variable
cd vercel-site
vercel env add ENGINE_URL production
# paste: https://your-tunnel.ngrok-free.app

# Deploy
vercel --prod --yes
```

### Connect engine to Vercel (after every reboot):
```bash
# Start ngrok tunnel (requires free ngrok account + auth token)
~/.local/bin/ngrok config add-authtoken YOUR_TOKEN
nohup ~/.local/bin/ngrok http 8732 --log stdout > /tmp/ngrok.log 2>&1 &

# Get new URL and redeploy
NEW_URL=$(curl -s http://localhost:4040/api/tunnels | \
  python3 -c "import sys,json; print(json.load(sys.stdin)['tunnels'][0]['public_url'])")

cd vercel-site
vercel env rm ENGINE_URL production --yes
printf "%s" "$NEW_URL" | vercel env add ENGINE_URL production
vercel --prod --yes
```

Or just run the included helper script:
```bash
bash reconnect.sh
```

---

## Engine API Endpoints

| Endpoint | Method | Description |
|---|---|---|
| `/health` | GET | Engine status, pairs count, BTC regime |
| `/signals` | GET | Active signals (pending/recent) |
| `/performance` | GET | Win rate, profit factor, net R |
| `/live-account` | GET | Demo account snapshot |
| `/auto-trade` | POST | Open a demo position |
| `/close-position` | POST | Close a demo position |
| `/reset-demo` | POST | Reset demo account to $200 |
| `/ml-stats` | GET | ML model stats |
| `/guard-status` | GET | Open positions status |

---

## Configuration

**`python-engine/bot_config.json`** — main config:
```json
{
  "min_confidence": 70,
  "ml_threshold": 0.60,
  "trail_activate_r": 1.8,
  "trail_distance_r": 0.5
}
```

**BTC regime margin** — in `main.py` line ~215:
```python
_BTC_MARGIN = 0.015   # 1.5% above EMA = bullish gate
```

**ML thresholds per TF** — in `main.py`:
```python
ML_THRESH = {'4h': 0.60, '6h': 0.60, '30m': 0.57}
```

---

## Project Structure Notes

- **No Binance API keys needed** — the engine uses public WebSocket/REST only. All signals are based on public OHLCV data.
- **Demo trading** — the `demo_trader.py` paper account uses real Binance prices for P&L but never places real orders.
- **Live trading** — `trader.py` exists as a stub for future Binance integration but is commented out everywhere.
- **ML model** — `ml_model.pkl` is generated at runtime from `signals.db` after enough live signals accumulate (minimum ~50). It is not committed to git.
- **signals.db** — SQLite database created at runtime. Not committed to git.

---

## Requirements

**Python:**
```
fastapi>=0.110
uvicorn>=0.29
aiohttp>=3.9
numpy>=1.26
pandas>=2.2
ta-lib (system library + Python wrapper)
scikit-learn>=1.4
websockets>=12
```

**Node:**
```
node >= 18
webpack 5
typescript 5
react 18
lightweight-charts 4
webextension-polyfill
```

---

## After a System Reboot

The engine auto-starts via systemd. The ngrok tunnel URL changes on every reboot.
Run the reconnect script to update Vercel with the new tunnel URL:

```bash
bash reconnect.sh
```

This does everything automatically:
1. Checks engine is running (starts if not)
2. Starts fresh ngrok tunnel
3. Updates `ENGINE_URL` on Vercel
4. Redeploys the site
5. Verifies connection

---

## Credits

Built by **AD Veeha** (Allah Ditta) — Pakistan  
GitHub: https://github.com/adveeha  
Email: adiita448@gmail.com  

---

## Disclaimer

Not financial advice. This tool is for educational and research purposes only.
Past performance does not guarantee future results. Trade responsibly.
