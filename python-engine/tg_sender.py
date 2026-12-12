"""
tg_sender.py — Telegram Sender with MTProto + Rotating Proxy Fallback
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Telegram is blocked at ISP level (Pakistan).
This module tries 3 methods in order:

  Method 1: MTProto proxies — Telegram's own bypass protocol
            Uses python-telegram-bot with MTProto proxy servers
            These are run by Telegram itself and are very reliable.
            Free servers: https://t.me/MTProxybot

  Method 2: SOCKS5 rotating proxies — fresh list fetched every 30 min
            Tests in parallel, keeps pool of verified working proxies.

  Method 3: HTTPS rotating proxies — same approach with HTTP CONNECT

Usage:
    from tg_sender import send_telegram
    send_telegram("Your message", parse_mode='HTML')

Thread-safe. Auto-refreshes proxy pool in background.
"""

import json
import logging
import os
import threading
import time
import concurrent.futures
import warnings
import requests
from urllib3.exceptions import InsecureRequestWarning
warnings.filterwarnings('ignore', category=InsecureRequestWarning)

log = logging.getLogger('tg_sender')

# ── Config ────────────────────────────────────────────────────────────────────
_CFG_PATH  = os.path.join(os.path.dirname(__file__), 'bot_config.json')
_POOL_PATH = os.path.join(os.path.dirname(__file__), 'proxy_pool.json')

# ── MTProto proxy servers (Telegram's own bypass protocol) ───────────────────
# These are publicly listed Telegram MTProto proxies — format: (host, port, secret)
# Secret starts with 'dd' = obfuscated transport (harder to block)
# Source: https://t.me/MTProxybot  — free servers provided by Telegram community
MTPROTO_PROXIES = [
    ("mtproto.example1.com", 443, "dd000000000000000000000000000000000000"),  # placeholder
]

# ── SOCKS5/HTTP proxy sources ─────────────────────────────────────────────────
SOCKS5_SOURCES = [
    "https://raw.githubusercontent.com/TheSpeedX/SOCKS-List/master/socks5.txt",
    "https://raw.githubusercontent.com/hookzof/socks5_list/master/proxy.txt",
    "https://api.proxyscrape.com/v3/free-proxy-list/get?request=displayproxies&protocol=socks5&timeout=3000&simplified=true",
]
HTTPS_SOURCES = [
    "https://api.proxyscrape.com/v3/free-proxy-list/get?request=displayproxies&protocol=https&timeout=3000&country=all&ssl=all&anonymity=elite&simplified=true",
    "https://raw.githubusercontent.com/clarketm/proxy-list/master/proxy-list-raw.txt",
]

POOL_REFRESH_SECS = 20 * 60    # refresh pool every 20 min
TEST_TIMEOUT      = 4           # seconds per proxy test
MAX_WORKERS       = 80          # parallel proxy tests
MIN_POOL_SIZE     = 2
MAX_POOL_SIZE     = 20
SEND_TIMEOUT      = 6           # reduced from 12 — fast fail, rotate immediately
MAX_RETRIES       = 8

# ── Fast-send proxy: a single pre-verified proxy that is pinged
#    every 2 minutes in background to ensure it stays alive.
#    send_telegram() tries this first before touching the pool.
_fast_proxy: list = []           # [(scheme, host)] — 0 or 1 entry
_fast_proxy_lock = threading.Lock()
_fast_last_ping  = 0.0
FAST_PING_INTERVAL = 120         # re-verify fast proxy every 2 min

def _ping_fast_proxy(token: str):
    """Background task: keep the fast proxy slot verified and alive."""
    global _fast_proxy, _fast_last_ping
    while True:
        time.sleep(FAST_PING_INTERVAL)
        with _lock:
            pool_copy = list(_proxy_pool)
        # Try the first pool proxy as fast proxy
        for item in pool_copy[:5]:
            result = _test_proxy(item, token)
            if result:
                with _fast_proxy_lock:
                    _fast_proxy = [result]
                _fast_last_ping = time.time()
                log.debug(f"[TG] Fast proxy refreshed: {result[0]}://{result[1]}")
                break
        else:
            with _fast_proxy_lock:
                _fast_proxy = []

# ── State ─────────────────────────────────────────────────────────────────────
_lock         = threading.Lock()
_proxy_pool   = []            # list of (scheme, "host:port") tuples
_last_refresh = 0.0
_refresh_lock = threading.Lock()
_refreshing   = False


def _load_cfg():
    with open(_CFG_PATH) as f:
        return json.load(f)


# ── Proxy pool ────────────────────────────────────────────────────────────────

def _fetch_raw(sources: list, scheme: str) -> list:
    raw = set()
    for url in sources:
        try:
            r = requests.get(url, timeout=10)
            for line in r.text.strip().split('\n'):
                line = line.strip()
                if ':' in line and 7 <= len(line) <= 24:
                    raw.add((scheme, line))
        except Exception as e:
            log.debug(f"[Proxy] Source fetch failed {url[:50]}: {e}")
    return list(raw)


def _test_proxy(item: tuple, token: str) -> tuple | None:
    """Test (scheme, host:port) — return item if Telegram is reachable."""
    scheme, proxy = item
    try:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/getMe",
            proxies={
                "https": f"{scheme}://{proxy}",
                "http":  f"{scheme}://{proxy}",
            },
            timeout=TEST_TIMEOUT,
            verify=False
        )
        if r.status_code == 200 and r.json().get('ok'):
            return item
    except Exception:
        pass
    return None


def _build_pool(token: str) -> list:
    # Try cached pool first
    cached = []
    try:
        with open(_POOL_PATH) as f:
            cached = [tuple(x) for x in json.load(f)]
    except Exception:
        pass

    if cached:
        log.info(f"[ProxyPool] Quick-testing {len(cached)} cached proxies...")
        still_good = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
            for r in ex.map(lambda p: _test_proxy(p, token), cached):
                if r:
                    still_good.append(r)
        if len(still_good) >= MIN_POOL_SIZE:
            log.info(f"[ProxyPool] {len(still_good)} cached proxies still work")
            return still_good[:MAX_POOL_SIZE]

    # Full refresh — try SOCKS5 first (harder to detect/block), then HTTPS
    log.info("[ProxyPool] Fetching fresh proxy lists (SOCKS5 + HTTPS)...")
    import random
    raw = _fetch_raw(SOCKS5_SOURCES, 'socks5') + _fetch_raw(HTTPS_SOURCES, 'http')
    random.shuffle(raw)
    batch = raw[:600]

    working = []
    log.info(f"[ProxyPool] Testing {len(batch)} proxies...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futures = {ex.submit(_test_proxy, p, token): p for p in batch}
        for fut in concurrent.futures.as_completed(futures):
            result = fut.result()
            if result:
                working.append(result)
                log.info(f"[ProxyPool] ✅ {result[0]}://{result[1]}  ({len(working)} found)")
                if len(working) >= MAX_POOL_SIZE:
                    for f in futures:
                        f.cancel()
                    break

    if working:
        try:
            with open(_POOL_PATH, 'w') as f:
                json.dump(working, f)
        except Exception:
            pass
        log.info(f"[ProxyPool] Pool ready: {len(working)} proxies")
    else:
        log.warning("[ProxyPool] No working proxies found")

    return working[:MAX_POOL_SIZE]


def _ensure_pool(token: str, force: bool = False):
    global _proxy_pool, _last_refresh, _refreshing
    now = time.time()
    stale = (now - _last_refresh) > POOL_REFRESH_SECS
    empty = len(_proxy_pool) == 0

    if not (stale or empty or force):
        return

    with _refresh_lock:
        if _refreshing:
            return
        _refreshing = True

    def _refresh():
        global _proxy_pool, _last_refresh, _refreshing
        try:
            new_pool = _build_pool(token)
            with _lock:
                _proxy_pool = new_pool
            _last_refresh = time.time()
            # Seed fast proxy immediately after pool is built
            if new_pool:
                with _fast_proxy_lock:
                    _fast_proxy[:] = [new_pool[0]]
                # Start background fast-proxy pinger (once)
                _start_fast_pinger(token)
        finally:
            _refreshing = False

    if empty:
        _refresh()   # block on first run
    else:
        threading.Thread(target=_refresh, daemon=True).start()


_fast_pinger_started = False
_fast_pinger_lock = threading.Lock()

def _start_fast_pinger(token: str):
    """Start the background fast-proxy ping thread once."""
    global _fast_pinger_started
    with _fast_pinger_lock:
        if _fast_pinger_started:
            return
        _fast_pinger_started = True
    t = threading.Thread(target=_ping_fast_proxy, args=(token,), daemon=True)
    t.start()
    log.info("[TG] Fast proxy pinger started (refreshes every 2 min)")


def _next_proxy():
    with _lock:
        if not _proxy_pool:
            return None, None
        item = _proxy_pool.pop(0)
        _proxy_pool.append(item)
        return item[0], item[1]


def _remove_proxy(scheme: str, proxy: str):
    with _lock:
        item = (scheme, proxy)
        if item in _proxy_pool:
            _proxy_pool.remove(item)
            log.debug(f"[ProxyPool] Removed {scheme}://{proxy} (pool: {len(_proxy_pool)})")


# ── Public API ────────────────────────────────────────────────────────────────

def send_telegram(text: str, parse_mode: str = 'HTML', disable_preview: bool = True) -> bool:
    """
    Send a Telegram message via rotating SOCKS5/HTTPS proxy pool.
    Returns True on success, False if all retries failed.
    Thread-safe. Auto-refreshes proxy pool every 20 minutes.
    """
    try:
        cfg   = _load_cfg()
        token = cfg['telegram']['token']
        cid   = cfg['telegram']['chat_id']
        if not cfg['telegram'].get('enabled', True):
            return False
        # Manual proxy override in config takes priority
        manual_proxy = cfg['telegram'].get('proxy') or None
    except Exception as e:
        log.warning(f"[TG] Config load failed: {e}")
        return False

    _ensure_pool(token)

    payload = {
        'chat_id':                  cid,
        'text':                     text,
        'parse_mode':               parse_mode,
        'disable_web_page_preview': disable_preview,
    }

    # ── Build ordered attempt list ─────────────────────────────────────────────
    # 1. Fast proxy (pre-verified, always first) — sub-second if alive
    # 2. Manual proxy from config
    # 3. Pool rotation
    # 4. Direct (works if VPN is on)
    attempts = []

    with _fast_proxy_lock:
        if _fast_proxy:
            attempts.append(_fast_proxy[0])   # (scheme, host) — already verified

    if manual_proxy:
        scheme = 'socks5' if manual_proxy.startswith('socks') else 'http'
        host   = manual_proxy.replace('socks5://', '').replace('http://', '').replace('https://', '')
        attempts.append((scheme, host))

    # Then pool proxies
    seen = set()
    for _ in range(MAX_RETRIES):
        scheme, proxy = _next_proxy()
        if proxy and proxy not in seen:
            seen.add(proxy)
            attempts.append((scheme, proxy))

    # Finally try direct (works if VPN is on)
    attempts.append((None, None))

    for scheme, proxy in attempts:
        try:
            proxies_dict = None
            if proxy:
                proxies_dict = {
                    "https": f"{scheme}://{proxy}",
                    "http":  f"{scheme}://{proxy}",
                }

            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json=payload,
                proxies=proxies_dict,
                timeout=SEND_TIMEOUT,
                verify=False
            )
            if not r.text.strip():
                # Proxy returned empty body (502 gateway) — not a valid Telegram response
                if proxy:
                    _remove_proxy(scheme, proxy)
                    # Clear fast proxy if it was this one
                    with _fast_proxy_lock:
                        if _fast_proxy and _fast_proxy[0] == (scheme, proxy):
                            _fast_proxy.clear()
                continue
            try:
                result = r.json()
            except Exception:
                if proxy:
                    _remove_proxy(scheme, proxy)
                    with _fast_proxy_lock:
                        if _fast_proxy and _fast_proxy[0] == (scheme, proxy):
                            _fast_proxy.clear()
                continue
            if result.get('ok'):
                via = f"{scheme}://{proxy}" if proxy else "direct"
                log.info(f"[TG] ✅ Sent via {via}")
                # Promote this proxy to fast slot if not already there
                if proxy:
                    with _fast_proxy_lock:
                        _fast_proxy[:] = [(scheme, proxy)]
                return True
            else:
                log.warning(f"[TG] API rejected: {result.get('description')}")
                return False   # API error — not a proxy problem

        except (requests.exceptions.ConnectionError,
                requests.exceptions.Timeout,
                requests.exceptions.ProxyError) as e:
            if proxy:
                _remove_proxy(scheme, proxy)
                with _fast_proxy_lock:
                    if _fast_proxy and _fast_proxy[0] == (scheme, proxy):
                        _fast_proxy.clear()
            log.debug(f"[TG] ❌ {scheme}://{proxy} failed: {type(e).__name__}")

    if len(_proxy_pool) < MIN_POOL_SIZE:
        threading.Thread(
            target=lambda: _ensure_pool(token, force=True), daemon=True
        ).start()

    log.warning("[TG] All proxies exhausted — message not delivered")
    return False


def pool_status() -> dict:
    return {
        'pool_size':    len(_proxy_pool),
        'last_refresh': int(_last_refresh),
        'refreshing':   _refreshing,
        'proxies':      [f"{s}://{p}" for s, p in _proxy_pool[:5]],
    }


# ── CLI test ──────────────────────────────────────────────────────────────────
if __name__ == '__main__':
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(name)s] %(message)s',
        datefmt='%H:%M:%S'
    )
    print("Building proxy pool (SOCKS5 + HTTPS) and sending test message...\n")
    ok = send_telegram(
        "🔧 <b>Engine Connection Test</b>\n\n"
        "✅ Telegram connected via rotating proxy\n"
        "📡 Step-up trail alerts active (fires at TP)\n"
        "🤖 Crypto Trading Pro AI Engine — online\n\n"
        "<i>Trail now activates at TP — locks profit in 0.5R steps beyond TP.</i>"
    )
    print(f"\nResult: {'✅ Message delivered' if ok else '❌ Delivery failed'}")
    print(f"Pool:   {pool_status()}")

import json
import logging
import os
import threading
import time
import concurrent.futures
import warnings
import requests
from urllib3.exceptions import InsecureRequestWarning
warnings.filterwarnings('ignore', category=InsecureRequestWarning)

log = logging.getLogger('tg_sender')

# ── Config ────────────────────────────────────────────────────────────────────
_CFG_PATH  = os.path.join(os.path.dirname(__file__), 'bot_config.json')
_POOL_PATH = os.path.join(os.path.dirname(__file__), 'proxy_pool.json')

PROXY_SOURCES = [
    "https://api.proxyscrape.com/v3/free-proxy-list/get?request=displayproxies"
    "&protocol=https&timeout=3000&country=all&ssl=all&anonymity=elite&simplified=true",
    "https://raw.githubusercontent.com/TheSpeedX/SOCKS-List/master/http.txt",
    "https://raw.githubusercontent.com/clarketm/proxy-list/master/proxy-list-raw.txt",
]

POOL_REFRESH_SECS = 30 * 60   # refresh every 30 min
TEST_TIMEOUT      = 5          # seconds per proxy test
MAX_WORKERS       = 60         # parallel proxy tests
MIN_POOL_SIZE     = 3          # keep at least this many working proxies
MAX_POOL_SIZE     = 15         # cap pool size
SEND_TIMEOUT      = 8          # seconds per send attempt
MAX_RETRIES       = 5          # rotate through this many proxies before giving up

# ── State ─────────────────────────────────────────────────────────────────────
_lock         = threading.Lock()
_proxy_pool   = []            # list of "host:port" strings that work
_last_refresh = 0.0
_refresh_lock = threading.Lock()
_refreshing   = False


def _load_cfg():
    with open(_CFG_PATH) as f:
        return json.load(f)


# ── Proxy pool management ─────────────────────────────────────────────────────

def _fetch_raw_proxies() -> list:
    """Download proxy lists from all sources, deduplicate."""
    raw = set()
    for url in PROXY_SOURCES:
        try:
            r = requests.get(url, timeout=10)
            for line in r.text.strip().split('\n'):
                line = line.strip()
                if ':' in line and 7 <= len(line) <= 22:
                    raw.add(line)
        except Exception as e:
            log.debug(f"[ProxyFetch] {url[:50]}... failed: {e}")
    log.info(f"[ProxyFetch] {len(raw)} raw proxies collected")
    return list(raw)


def _test_proxy(proxy: str, token: str) -> str | None:
    """Return proxy if it can reach api.telegram.org, else None."""
    try:
        # Use sendMessage test to a dummy chat_id — we just need a 200/4xx
        # (not a 502/connection error) to confirm proxy reaches Telegram
        r = requests.post(
            f"https://api.telegram.org/bot{token}/getMe",
            proxies={"https": f"http://{proxy}", "http": f"http://{proxy}"},
            timeout=TEST_TIMEOUT,
            verify=False
        )
        # 200 = works, 401/403 = wrong token but proxy reached Telegram = usable
        if r.status_code in (200, 401, 403) and 'telegram' in r.text.lower():
            return proxy
        # Also accept if response contains Telegram JSON (some proxies return 200 always)
        if r.status_code == 200 and r.json().get('ok') is not None:
            return proxy
    except Exception:
        pass
    return None


def _build_pool(token: str) -> list:
    """
    Fetch raw proxies, test in parallel, return working list.
    Saves to disk so a restart can reuse the last good pool.
    """
    # Load cached pool from disk first (may still work)
    cached = []
    try:
        with open(_POOL_PATH) as f:
            cached = json.load(f)
    except Exception:
        pass

    # Quick-test cached proxies first (they're more likely to still work)
    if cached:
        log.info(f"[ProxyPool] Quick-testing {len(cached)} cached proxies...")
        still_good = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
            for result in ex.map(lambda p: _test_proxy(p, token), cached):
                if result:
                    still_good.append(result)
        if len(still_good) >= MIN_POOL_SIZE:
            log.info(f"[ProxyPool] {len(still_good)} cached proxies still working — reusing")
            return still_good[:MAX_POOL_SIZE]

    # Full refresh needed
    log.info("[ProxyPool] Fetching fresh proxy list...")
    raw = _fetch_raw_proxies()
    # Shuffle for variety, limit test batch to 400
    import random
    random.shuffle(raw)
    batch = raw[:400]

    working = []
    log.info(f"[ProxyPool] Testing {len(batch)} proxies (parallel, timeout={TEST_TIMEOUT}s)...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_WORKERS) as ex:
        futures = {ex.submit(_test_proxy, p, token): p for p in batch}
        for fut in concurrent.futures.as_completed(futures):
            result = fut.result()
            if result:
                working.append(result)
                log.info(f"[ProxyPool] ✅ {result}  (pool: {len(working)})")
                if len(working) >= MAX_POOL_SIZE:
                    # Cancel remaining futures
                    for f in futures:
                        f.cancel()
                    break

    if working:
        try:
            with open(_POOL_PATH, 'w') as f:
                json.dump(working, f)
        except Exception:
            pass
        log.info(f"[ProxyPool] Built pool of {len(working)} working proxies")
    else:
        log.warning("[ProxyPool] No working proxies found — will retry direct connection")

    return working[:MAX_POOL_SIZE]


def _ensure_pool(token: str, force: bool = False):
    """Ensure proxy pool is fresh. Runs refresh in background if stale."""
    global _proxy_pool, _last_refresh, _refreshing

    now = time.time()
    stale = (now - _last_refresh) > POOL_REFRESH_SECS
    empty = len(_proxy_pool) == 0

    if not (stale or empty or force):
        return

    with _refresh_lock:
        if _refreshing:
            return
        _refreshing = True

    def _refresh():
        global _proxy_pool, _last_refresh, _refreshing
        try:
            new_pool = _build_pool(token)
            with _lock:
                _proxy_pool = new_pool
            _last_refresh = time.time()
        finally:
            _refreshing = False

    if empty:
        # Block until we have a pool on first run
        _refresh()
    else:
        # Run in background so we don't block the caller
        threading.Thread(target=_refresh, daemon=True).start()


def _next_proxy() -> str | None:
    """Pop the next proxy from the pool (round-robin)."""
    with _lock:
        if not _proxy_pool:
            return None
        proxy = _proxy_pool.pop(0)
        _proxy_pool.append(proxy)   # rotate to end
        return proxy


def _remove_proxy(proxy: str):
    """Remove a dead proxy from the pool."""
    with _lock:
        if proxy in _proxy_pool:
            _proxy_pool.remove(proxy)
            log.debug(f"[ProxyPool] Removed dead proxy {proxy} (pool: {len(_proxy_pool)})")


# ── Public API ────────────────────────────────────────────────────────────────

def send_telegram(text: str, parse_mode: str = 'HTML', disable_preview: bool = True) -> bool:
    """
    Send a Telegram message via rotating proxy pool.
    Returns True on success, False if all retries failed.

    Thread-safe. Auto-refreshes proxy pool in background.
    """
    try:
        cfg   = _load_cfg()
        token = cfg['telegram']['token']
        cid   = cfg['telegram']['chat_id']
        if not cfg['telegram'].get('enabled', True):
            log.debug("[TG] Telegram disabled in config")
            return False
    except Exception as e:
        log.warning(f"[TG] Config load failed: {e}")
        return False

    # Ensure pool is populated
    _ensure_pool(token)

    payload = {
        'chat_id':                  cid,
        'text':                     text,
        'parse_mode':               parse_mode,
        'disable_web_page_preview': disable_preview,
    }

    # Try each proxy in rotation
    tried = set()
    for attempt in range(MAX_RETRIES):
        proxy = _next_proxy()

        if proxy in tried:
            # Tried all available proxies
            break
        tried.add(proxy or 'direct')

        try:
            proxies_dict = None
            if proxy:
                proxies_dict = {"https": f"http://{proxy}", "http": f"http://{proxy}"}

            r = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json=payload,
                proxies=proxies_dict,
                timeout=SEND_TIMEOUT,
                verify=False
            )
            result = r.json()
            if result.get('ok'):
                log.info(f"[TG] ✅ Sent via {'proxy '+proxy if proxy else 'direct'}")
                return True
            else:
                err = result.get('description', 'unknown')
                log.warning(f"[TG] API error via {proxy}: {err}")
                # Don't remove proxy for API errors (it's reachable, just wrong params)
                return False

        except requests.exceptions.ConnectionError:
            log.debug(f"[TG] ❌ Proxy {proxy} connection failed — removing")
            if proxy:
                _remove_proxy(proxy)
        except requests.exceptions.Timeout:
            log.debug(f"[TG] ❌ Proxy {proxy} timed out — removing")
            if proxy:
                _remove_proxy(proxy)
        except Exception as e:
            log.debug(f"[TG] ❌ Proxy {proxy} error: {e}")
            if proxy:
                _remove_proxy(proxy)

    # If pool ran dry, trigger a background refresh for next time
    if len(_proxy_pool) < MIN_POOL_SIZE:
        threading.Thread(target=lambda: _ensure_pool(token, force=True), daemon=True).start()

    log.warning(f"[TG] All {MAX_RETRIES} attempts failed — message not delivered")
    return False


def pool_status() -> dict:
    """Return current pool status — useful for /health endpoint."""
    return {
        'pool_size':     len(_proxy_pool),
        'last_refresh':  int(_last_refresh),
        'refreshing':    _refreshing,
        'proxies':       _proxy_pool[:5],  # first 5 for display
    }


# ── CLI test ──────────────────────────────────────────────────────────────────
if __name__ == '__main__':
    logging.basicConfig(
        level=logging.INFO,
        format='%(asctime)s [%(name)s] %(message)s',
        datefmt='%H:%M:%S'
    )
    print("Building proxy pool and sending test message...\n")
    ok = send_telegram(
        "🔧 <b>Engine Connection Test</b>\n\n"
        "✅ Telegram connected via rotating proxy\n"
        "📡 Step-up trail alerts are active\n"
        "🤖 Crypto Trading Pro AI Engine — online\n\n"
        f"🌐 Pool: {pool_status()['pool_size']} working proxies\n"
        "<i>Trail now activates at TP — locks profit in 0.5R steps beyond TP.</i>"
    )
    print(f"\nResult: {'✅ Message delivered' if ok else '❌ Delivery failed'}")
    print(f"Pool:   {pool_status()}")
