# Crypto Signal Pro — Fresh Machine Install Guide

This guide sets up the complete system on a new Linux machine via SSH.
No API keys from the original machine are transferred — you configure your own.

---

## 1. System Requirements

- Linux (Debian/Ubuntu/Kali) with sudo access
- 2+ GB RAM
- Stable internet connection
- Python 3.11+
- Node.js 18+

---

## 2. Install System Dependencies

```bash
sudo apt update && sudo apt upgrade -y

# Python
sudo apt install -y python3 python3-pip python3-venv

# Node.js 18 (if not installed)
curl -fsSL https://deb.nodesource.com/setup_18.x | sudo -E bash -
sudo apt install -y nodejs

# TA-Lib C library (required for technical indicators)
sudo apt install -y build-essential wget
cd /tmp
wget http://prdownloads.sourceforge.net/ta-lib/ta-lib-0.4.0-src.tar.gz
tar xzf ta-lib-0.4.0-src.tar.gz
cd ta-lib && ./configure --prefix=/usr && make && sudo make install
sudo ldconfig
cd ~

# Git
sudo apt install -y git
```

---

## 3. Clone the Repository

```bash
git clone https://github.com/ad449/crypto-signal-pro-public.git crypto-signal-pro
cd crypto-signal-pro
```

---

## 4. Install Python Dependencies

```bash
cd python-engine
pip3 install -r requirements.txt
```

Verify TA-Lib works:
```bash
python3 -c "import talib; print('TA-Lib OK')"
```

---

## 5. Configure API Keys

Create each config file (never commit these — they are gitignored):

### Binance API (`python-engine/bot_config.json`)
```bash
cat > python-engine/bot_config.json << 'EOF'
{
  "api_key": "YOUR_BINANCE_API_KEY",
  "api_secret": "YOUR_BINANCE_API_SECRET",
  "telegram": {
    "enabled": true,
    "token": "YOUR_TELEGRAM_BOT_TOKEN",
    "chat_id": "YOUR_TELEGRAM_CHAT_ID"
  },
  "paper_mode": true,
  "leverage": 10,
  "margin_usdt": 10
}
EOF
```

> **Binance API key requirements:**
> - Futures trading enabled
> - IP restriction: add this machine's IP (`curl ifconfig.me`)
> - Permissions: Futures Read + Trade (NOT Withdrawals)

### Gemini AI Key (`python-engine/ai_config.json`)
```bash
cat > python-engine/ai_config.json << 'EOF'
{
  "gemini_api_key": "YOUR_GEMINI_API_KEY",
  "model": "gemini-3.5-flash"
}
EOF
chmod 600 python-engine/ai_config.json
```

> Get a free Gemini key (no credit card): https://aistudio.google.com/apikey

---

## 6. Install systemd Services

```bash
# Copy service files
sudo cp python-engine/crypto-signal-engine.service    /etc/systemd/system/
sudo cp python-engine/crypto-signal-guard.service     /etc/systemd/system/

# Create the AI watchdog service
sudo tee /etc/systemd/system/crypto-signal-ai-watch.service << 'EOF'
[Unit]
Description=Crypto Signal Pro — AI Watchdog (Gemini)
After=network.target crypto-signal-engine.service
Wants=crypto-signal-engine.service

[Service]
Type=simple
User=YOUR_USERNAME
WorkingDirectory=/PATH/TO/crypto-signal-pro/python-engine
ExecStart=/usr/bin/python3 /PATH/TO/crypto-signal-pro/python-engine/ai_watchdog.py
Restart=on-failure
RestartSec=60
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

# Edit paths in service files to match this machine
# Replace /media/adveeha/ad2/extention with your actual path
sudo sed -i 's|/media/adveeha/ad2/extention|/PATH/TO/crypto-signal-pro|g' \
  /etc/systemd/system/crypto-signal-engine.service \
  /etc/systemd/system/crypto-signal-guard.service

sudo systemctl daemon-reload
sudo systemctl enable crypto-signal-engine
sudo systemctl enable crypto-signal-ai-watch
```

---

## 7. Build the Firefox Extension

```bash
# Back in the project root
npm install
npm run build
```

The built extension is in `dist/`. Load it in Firefox:
1. Open `about:debugging`
2. Click "This Firefox"
3. Click "Load Temporary Add-on"
4. Select `dist/manifest.json`

---

## 8. Start the Engine

```bash
sudo systemctl start crypto-signal-engine
sudo systemctl start crypto-signal-ai-watch

# Check status
systemctl status crypto-signal-engine
curl http://localhost:8732/health
```

---

## 9. Verify Everything Works

```bash
# Engine health
curl -s http://localhost:8732/health | python3 -c "import sys,json; d=json.load(sys.stdin); print(f'Engine: {d[\"status\"]} | Pairs: {d[\"pairs_monitored\"]} | Mode: {d[\"active_mode\"]}')"

# Performance board
curl -s http://localhost:8732/performance | python3 -c "import sys,json; d=json.load(sys.stdin); print(f'WR: {d[\"win_rate\"]}% | Signals: {d[\"total\"]}')"

# AI watchdog
curl -s http://localhost:8732/ai-status | python3 -c "import sys,json; d=json.load(sys.stdin); print(f'AI: {d[\"regime\"]} — {d[\"summary\"]}')"

# Signal chart (open in browser)
echo "Open: http://localhost:8732/chart"
echo "Open: http://localhost:8732/plan"
```

---

## 10. Set Paper Mode → Live (when ready)

Edit `python-engine/bot_config.json`:
```json
{
  "paper_mode": false
}
```
Then restart: `sudo systemctl restart crypto-signal-engine`

---

## File Structure

```
crypto-signal-pro/
├── python-engine/          # Signal engine (FastAPI + strategies)
│   ├── main.py             # Core engine
│   ├── ml_scorer.py        # ML signal filter
│   ├── strategy_*.py       # Individual strategies
│   ├── db.py               # Database layer
│   ├── ai_watchdog.py      # Gemini AI monitor
│   ├── chart.html          # Live chart page
│   ├── plan.html           # Trading plan page
│   ├── requirements.txt    # Python deps
│   ├── bot_config.json     # ← YOU CREATE THIS (gitignored)
│   └── ai_config.json      # ← YOU CREATE THIS (gitignored)
├── src/                    # Firefox extension source
│   └── popup/              # React popup UI
├── dist/                   # Built extension (load in Firefox)
└── INSTALL.md              # This file
```

---

## Active Strategies

| Strategy | WR | Timeframe | Notes |
|---|---|---|---|
| FVG_FILL | 88.9% | 1h | conf≥77, fill≥50%, RSI<55, BTC gate |
| VOLUME_SPIKE_PUMP | 83.3% | 15m | bull mode only |
| BREAKOUT_LONG | 100% | 15m | bull mode only |
| EMA_BEAR_PB | 100% | 4h/6h | bear mode only |
| PEAK_REVERSAL_SHORT | 75% | 4h | 24h cooldown |
| RSI_CONFLUENCE | 75% | 4h/6h | bear mode |

## Disabled Strategies

| Strategy | Reason |
|---|---|
| MTF_SHORT 1h | 1.3% WR (157 losses) |
| VOLUME_SPIKE_DUMP | 0% WR |
| PUMP_EXHAUSTION_SHORT | 0W/6L lifetime |

---

## Troubleshooting

**TA-Lib install fails:**
```bash
sudo apt install -y libta-lib-dev
pip3 install ta-lib
```

**Engine won't start — check logs:**
```bash
journalctl -u crypto-signal-engine -n 30 --no-pager
```

**BTC trend shows OFFLINE FALLBACK:**
- Engine can't reach Binance REST API
- Check network: `curl https://api.binance.com/api/v3/ping`
- May need a proxy if Binance is blocked in your region

**Extension not updating:**
- Reload via `about:debugging` → find extension → Reload
- Or reinstall from `dist/manifest.json`
