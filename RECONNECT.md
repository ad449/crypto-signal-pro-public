# 🔁 Reconnect Website After Reboot

After every system restart, the ngrok URL changes.  
Run **one command** to fix everything automatically:

```bash
bash /media/adveeha/ad2/extention/reconnect.sh
```

This script does all 4 steps for you automatically:
1. Checks engine is running (starts it if not)
2. Starts a fresh ngrok tunnel → gets new URL
3. Updates `ENGINE_URL` on Vercel
4. Redeploys the site with the new URL

---

## Manual Steps (if script fails)

### Step 1 — Check engine is running
```bash
ss -tlnp | grep 8732
```
If nothing shows: `systemctl --user start crypto-signal-engine.service`

---

### Step 2 — Start ngrok tunnel
```bash
nohup ~/.local/bin/ngrok http 8732 --log stdout > /tmp/ngrok.log 2>&1 &
sleep 7
```

Get the new URL:
```bash
curl -s http://localhost:4040/api/tunnels | python3 -c \
  "import sys,json; print(json.load(sys.stdin)['tunnels'][0]['public_url'])"
```
Copy that URL (looks like `https://xxxx-xxx.ngrok-free.app`)

---

### Step 3 — Update Vercel env variable
```bash
cd /media/adveeha/ad2/extention/vercel-site
vercel env rm ENGINE_URL production --yes
printf "https://YOUR-NEW-URL.ngrok-free.app" | vercel env add ENGINE_URL production
```

---

### Step 4 — Redeploy
```bash
cd /media/adveeha/ad2/extention/vercel-site
vercel --prod --yes
```

---

### Step 5 — Verify
Open: https://crypto-trading-signals-eta.vercel.app  
Press **F12 → Console** — should show:
```
✅ Engine Connected
   Pairs   : 350
   Mode    : SHORT (bearish)
```

---

## Check Service Status

```bash
# Engine
systemctl --user status crypto-signal-engine.service

# Tunnel (if using systemd for tunnel)
systemctl --user status crypto-tunnel.service

# Engine logs (live)
journalctl --user -u crypto-signal-engine.service -f
```

---

## Permanent Fix (avoid doing this every reboot)

Get a paid ngrok account ($8/mo) for a **static domain** that never changes.  
Then you only need to redeploy once and never touch it again.
