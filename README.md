# Crypto Signal Pro

AI-powered crypto futures signal engine + Firefox browser extension.
Scans 340+ USDT pairs on Binance across 4 timeframes, scores signals with a
Random Forest ML model, and delivers them in a real-time popup and a live
Vercel landing page.

**Live site:** https://crypto-trading-signals-eta.vercel.app  
**Extension:** Firefox only (self-hosted XPI, v1.3.20)  
**Engine:** FastAPI Python server on `localhost:8732`  
**Install guide:** See [INSTALL.md](INSTALL.md) for full setup instructions including Kiro IDE setup.

---

## What's Inside

```
crypto-signal-pro/
├── python-engine/                      # Signal engine — FastAPI on port 8732
│   ├── main.py                         # Entry point, WebSocket, strategy dispatch, all API endpoints
│   ├── db.py                           # SQLite helpers — signals.db + candle_cache
│   ├── ml_scorer.py                    # GradientBoosting + RF ensemble (trains from signals.db)
│   ├── market_classifier.py            # 5-regime market classifier (TRENDING_BULL → TRENDING_BEAR)
│   ├── pattern_engine.py               # Chart patterns (H&S, flags, triangles, wedges)
│   ├── trail_engine.py                 # Trailing stop manager
│   ├── demo_trader.py                  # $200 paper account with real Binance prices
│   ├── buffer_poster.py                # Daily social media poster (Facebook + Instagram via Buffer)
│   ├── guard.py                        # Position guard (SL/TP watcher)
│   ├── trader.py                       # Binance live trading (paper_mode=true by default)
│   ├── strategy_rsi_confluence.py      # RSI Confluence (4h/6h)
│   ├── strategy_ema_pullback.py        # EMA Bull Pullback (4h/6h)
│   ├── strategy_ema_pullback_bear.py   # EMA Bear Pullback (4h/6h)
│   ├── strategy_candle_reversal.py     # Candle Reversal LONG (4h/6h)
│   ├── strategy_30m.py                 # 30m EMA Pullback (both directions)
│   ├── bot_config.json                 # Telegram bot token, Binance API keys, risk settings
│   ├── requirements.txt
│   └── signals.db                      # SQLite DB (auto-created, holds signals + candle cache)
│
├── src/                                # Firefox extension source (TypeScript + React)
│   ├── popup/
│   │   ├── App.tsx                     # Main popup (signals view, chart view, settings)
│   │   └── components/
│   │       ├── SignalCard.tsx           # Individual signal card with live price tracking
│   │       ├── SignalList.tsx           # Signal list + NearSignals "pairs to watch" widget
│   │       ├── PerformancePage.tsx      # Full performance dashboard + Market Intelligence widget
│   │       ├── ChartView.tsx            # TradingView chart with signal overlay
│   │       ├── TradingPanel.tsx         # Demo trading panel
│   │       └── SettingsPanel.tsx        # Settings (API keys, timeframes, confidence threshold)
│   ├── background/
│   │   ├── index.ts                    # Background service worker
│   │   └── binanceApi.ts               # Binance REST API helpers
│   ├── shared/types.ts                 # Shared TypeScript types (Signal, MarketPulse, etc.)
│   └── manifest.json                   # Firefox extension manifest v2
│
├── vercel-site/                        # Public landing page (deployed to Vercel)
│   ├── index.html / signals.html / strategy.html / about.html …
│   ├── build.js                        # Build script (injects ENGINE_URL, copies static files)
│   └── vercel.json                     # Vercel deployment config
│
├── scripts/
│   ├── release.sh                      # One-command build + package + install XPI
│   └── go_live.sh                      # YouTube live stream launcher
│
├── update-server/releases/             # XPI release history
├── package.json                        # npm (webpack build)
└── tsconfig.json
```

---

## Engine API Endpoints

| Endpoint | Description |
|---|---|
| `GET /health` | Engine status, pairs, candle count, BTC trend |
| `GET /signals` | Active PENDING signals |
| `GET /performance` | Win rate, profit factor, signal history |
| `GET /market` | Current market regime (5-class classifier) |
| `GET /near-signals` | Top 5 pairs closest to triggering a signal |
| `GET /ml-stats` | ML model training status |
| `GET /live-account` | Demo trading account snapshot |
| `GET /rsi-heatmap` | RSI heatmap across all pairs |
| `GET /dashboard` | Web dashboard HTML |

---

## Fresh Install — New Machine

### 1. Prerequisites

```bash
# Python 3.10+
sudo apt install python3 python3-pip

# TA-Lib C library (required by talib)
sudo apt install libta-lib-dev
# OR build from source:
wget http://prdownloads.sourceforge.net/ta-lib/ta-lib-0.4.0-src.tar.gz
tar -xzf ta-lib-0.4.0-src.tar.gz && cd ta-lib
./configure --prefix=/usr && make && sudo make install

# Node.js 18+
curl -fsSL https://deb.nodesource.com/setup_18.x | sudo -E bash -
sudo apt install nodejs
```

### 2. Clone and install

```bash
git clone https://github.com/ad449/crypto-signal-pro.git
cd crypto-signal-pro

# Python engine dependencies
cd python-engine
pip3 install -r requirements.txt

# Extension dependencies
cd ..
npm install
```

### 3. Configure

Edit `python-engine/bot_config.json`:

```json
{
  "telegram": {
    "token": "YOUR_TELEGRAM_BOT_TOKEN",
    "chat_id": "YOUR_CHAT_ID",
    "enabled": true
  },
  "binance": {
    "api_key": "YOUR_API_KEY",
    "api_secret": "YOUR_API_SECRET",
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

### 4. Start the engine

```bash
# Option A — run directly
cd python-engine
python3 main.py

# Option B — systemd service (auto-start on boot)
sudo cp python-engine/crypto-signal-engine.service /etc/systemd/system/
sudo systemctl enable --now crypto-signal-engine
```

Engine starts on `http://localhost:8732`. Bootstraps candle data from Binance (~1-2 min on first run, instant on restart thanks to `candle_cache` in SQLite).

### 5. Build and install the Firefox extension

```bash
npm run build
cd dist
zip -r ../crypto-signal-pro.xpi . -x "*.map"
```

Then in Firefox:
- Go to `about:debugging` → **This Firefox** → **Load Temporary Add-on**
- Select `dist/manifest.json`

OR install the XPI permanently:
- `about:addons` → ⚙️ gear icon → **Install Add-on From File** → select the `.xpi`

### 6. Deploy the website (optional)

```bash
npm install -g vercel
cd vercel-site
vercel --prod
```

Set `ENGINE_URL` environment variable in Vercel dashboard to your ngrok tunnel URL.

---

## Daily Operation

```bash
# Check engine status
curl http://localhost:8732/health

# View near-signal pairs
curl http://localhost:8732/near-signals | python3 -m json.tool

# Post to social media manually
cd python-engine && python3 buffer_poster.py

# Reconnect ngrok after reboot
bash reconnect.sh
```

---

## Strategies

| Strategy | Timeframes | Direction | Min Confidence |
|---|---|---|---|
| RSI Confluence | 4h, 6h | LONG + SHORT | 70% |
| EMA Bull Pullback | 4h, 6h | LONG only | 70% |
| EMA Bear Pullback | 4h, 6h | SHORT only | 70% |
| Candle Reversal | 4h, 6h | LONG | 70% |
| 30m EMA Pullback | 30m | LONG + SHORT | 70% |
| Pattern Engine | 4h, 6h | LONG + SHORT | 65% |

All signals pass through an ML scorer (GradientBoosting + Random Forest ensemble) before firing. ML threshold: 0.60.

---

## Smart Candle Cache

On first run the engine fetches ~683K candles from Binance REST API (takes ~2 min).
On every subsequent restart it loads from SQLite `candle_cache` table (takes ~2 seconds), then gap-fills only the missing candles. Works correctly after any offline period — even 10+ days.

---

## Market Intelligence

The `/market` endpoint returns a 5-class regime:

| Regime | Signal Bias | Meaning |
|---|---|---|
| `TRENDING_BULL` | LONG | Strong uptrend — EMA Pullback LONGs active |
| `RECOVERING` | LONG | Rising from downtrend — cautious longs |
| `RANGING` | NEUTRAL | No clear trend — reduce size |
| `WEAKENING` | NEUTRAL | Bull losing structure — tighten stops |
| `TRENDING_BEAR` | SHORT | Strong downtrend — fade bounces to EMA |

---

## Stack

- **Engine:** Python 3, FastAPI, TA-Lib, NumPy, scikit-learn, aiohttp, websockets
- **Extension:** TypeScript, React, Webpack, webextension-polyfill
- **Website:** Vanilla HTML/CSS/JS, deployed on Vercel
- **DB:** SQLite (via Python `sqlite3`)
- **Social:** Buffer API (GraphQL) — posts to Facebook + Instagram daily at 9AM PKT
- **Charts:** TradingView embedded widget

---

## Author

**AD Veeha** · Pakistan  
Site: https://crypto-trading-signals-eta.vercel.app
