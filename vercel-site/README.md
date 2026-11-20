# Crypto Signal Pro — Vercel Site

Modern landing page showing live TradingView chart, crypto news,
performance stats and signals fetched from your local engine.

## Deploy to Vercel

```bash
cd vercel-site
npx vercel --prod
```

## Connect to Local Engine

The site works in **Demo Mode** by default (static data, no engine needed).

To connect your live engine:

**Step 1 — Expose local engine via ngrok:**
```bash
ngrok http 8732
# → gives you: https://abc123.ngrok.io
```

**Step 2 — Set the ENGINE URL in index.html (1 line):**
```js
// Line ~200 in index.html
const ENGINE = 'https://abc123.ngrok.io';  // ← paste your ngrok URL
```

**Step 3 — Redeploy:**
```bash
npx vercel --prod
```

## Disconnect Engine (1 line)

```js
const ENGINE = null;  // ← change back to null
```

Redeploy and the site returns to demo mode instantly. Your local
engine is completely unaffected — zero changes required there.

## What It Shows

| Section | Source | Updates |
|---------|--------|---------|
| Live Ticker | Binance public API | Every 30s |
| TradingView Chart | TradingView | Real-time |
| Performance Stats | Local engine `/performance` | Every 60s |
| Live Signals | Local engine `/signals` | Every 15s |
| Crypto News | CryptoCompare free API | Every 5 min |
| Market Regime | Local engine `/health` | Every 15s |

## File Structure

```
vercel-site/
  index.html   ← Full page (HTML + CSS + JS in one file)
  vercel.json  ← Vercel deployment config
  README.md    ← This file
```

No dependencies. No build step. Pure HTML/CSS/JS — deploys in seconds.
