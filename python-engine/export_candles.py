#!/usr/bin/env python3
"""
export_candles.py — Daily Candle Data Export to GitHub
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Exports the candle cache as compressed JSON files and pushes
to the 'candle-data' branch of crypto-signal-pro.

Files exported:
  candles_4h_6h_YYYY-MM-DD.json.gz   ~3MB  (4h + 6h, all pairs)
  candles_1h_YYYY-MM-DD.json.gz      ~4MB  (1h, all pairs)
  candles_15m_YYYY-MM-DD.json.gz     ~7MB  (15m, all pairs)
  candle_index.json                        (metadata: dates, pairs, sizes)

Usage:
  python3 export_candles.py           # export today's snapshot
  python3 export_candles.py --all     # export all TFs (default: 4h+6h only)
  python3 export_candles.py --push    # also push to GitHub
"""

import sys
import json
import gzip
import shutil
import sqlite3
import subprocess
from pathlib import Path
from datetime import datetime

DB_PATH      = Path(__file__).parent / 'signals.db'
EXPORT_DIR   = Path(__file__).parent / 'candle_snapshots'
INDEX_FILE   = EXPORT_DIR / 'candle_index.json'
REPO_ROOT    = Path(__file__).parent.parent  # /media/adveeha/ad2/extention

EXPORT_ALL   = '--all'  in sys.argv
PUSH         = '--push' in sys.argv
DATE_STR     = datetime.now().strftime('%Y-%m-%d')

def log(msg):
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)

def load_candles(tfs: list) -> dict:
    """Load candle cache for given timeframes from signals.db."""
    conn = sqlite3.connect(DB_PATH)
    cur  = conn.cursor()
    result = {}
    for tf in tfs:
        cur.execute("SELECT key, data FROM candle_cache WHERE key LIKE ?", (f'%_{tf}',))
        rows = cur.fetchall()
        for key, data in rows:
            try:
                result[key] = json.loads(data)
            except:
                pass
    conn.close()
    return result

def export_group(label: str, tfs: list) -> dict:
    """Export a group of timeframes to a gzip file. Returns file info."""
    log(f"Loading {label} ({', '.join(tfs)}) ...")
    candles = load_candles(tfs)

    if not candles:
        log(f"  No data for {label} — skipping")
        return {}

    fname    = EXPORT_DIR / f"candles_{label}_{DATE_STR}.json.gz"
    raw_json = json.dumps(candles, separators=(',', ':')).encode('utf-8')
    raw_mb   = len(raw_json) / 1024 / 1024

    with gzip.open(fname, 'wb', compresslevel=9) as f:
        f.write(raw_json)

    gz_mb = fname.stat().st_size / 1024 / 1024
    pairs = set(k.rsplit('_', 1)[0] for k in candles)

    log(f"  Exported: {len(candles)} series ({len(pairs)} pairs)  "
        f"raw={raw_mb:.1f}MB → gz={gz_mb:.2f}MB  → {fname.name}")

    return {
        'file':     fname.name,
        'date':     DATE_STR,
        'tfs':      tfs,
        'series':   len(candles),
        'pairs':    len(pairs),
        'raw_mb':   round(raw_mb, 2),
        'gz_mb':    round(gz_mb, 2),
        'exported_at': datetime.now().isoformat(),
    }

def update_index(entries: list):
    """Update candle_index.json with today's exports."""
    index = {}
    if INDEX_FILE.exists():
        try:
            with open(INDEX_FILE) as f:
                index = json.load(f)
        except:
            index = {}

    index[DATE_STR] = {
        'date':    DATE_STR,
        'exports': entries,
        'total_gz_mb': round(sum(e.get('gz_mb', 0) for e in entries), 2),
    }

    # Keep last 90 days only in index
    dates = sorted(index.keys())
    if len(dates) > 90:
        for old_date in dates[:-90]:
            del index[old_date]

    with open(INDEX_FILE, 'w') as f:
        json.dump(index, f, indent=2)

    log(f"Index updated: {INDEX_FILE.name}  ({len(index)} days tracked)")

def push_to_github():
    """Push candle_snapshots/ to candle-data branch."""
    log("Pushing to GitHub (candle-data branch)...")

    repo = REPO_ROOT
    branch = 'candle-data'

    # Check if candle-data branch exists remotely
    result = subprocess.run(
        ['git', 'ls-remote', '--heads', 'origin', branch],
        capture_output=True, text=True, cwd=repo
    )
    branch_exists = bool(result.stdout.strip())

    # Switch to candle-data branch (create if needed)
    if branch_exists:
        subprocess.run(['git', 'fetch', 'origin', branch], cwd=repo, check=True)
        subprocess.run(['git', 'checkout', branch], cwd=repo, check=True)
    else:
        log(f"Creating new branch: {branch}")
        subprocess.run(['git', 'checkout', '--orphan', branch], cwd=repo, check=True)
        subprocess.run(['git', 'rm', '-rf', '.'], cwd=repo,
                      capture_output=True, check=False)

    # Stage and commit candle_snapshots/
    subprocess.run(['git', 'add', 'python-engine/candle_snapshots/'],
                   cwd=repo, check=True)

    commit_msg = (f"candle snapshot {DATE_STR}\n\n"
                  f"Auto-exported by export_candles.py\n"
                  f"TFs: 4h, 6h" + (", 1h, 15m" if EXPORT_ALL else ""))

    result = subprocess.run(
        ['git', 'commit', '-m', commit_msg],
        cwd=repo, capture_output=True, text=True
    )

    if 'nothing to commit' in result.stdout:
        log("Nothing new to commit — data already up to date")
    else:
        subprocess.run(['git', 'push', '-u', 'origin', branch],
                       cwd=repo, check=True)
        log(f"✅ Pushed to origin/{branch}")

    # Switch back to main
    subprocess.run(['git', 'checkout', 'main'], cwd=repo, check=True)

def main():
    log("="*60)
    log(f"CANDLE EXPORT — {DATE_STR}")
    log("="*60)

    EXPORT_DIR.mkdir(exist_ok=True)

    entries = []

    # Always export 4h+6h (smallest, most useful for backtesting)
    info = export_group('4h_6h', ['4h', '6h'])
    if info: entries.append(info)

    # Optional: 1h and 15m
    if EXPORT_ALL:
        info = export_group('1h', ['1h'])
        if info: entries.append(info)

        info = export_group('15m', ['15m'])
        if info: entries.append(info)

    if not entries:
        log("No data exported — nothing to push")
        return

    # Update index
    update_index(entries)

    # Summary
    total_gz = sum(e.get('gz_mb', 0) for e in entries)
    log(f"\nSummary: {len(entries)} files  total={total_gz:.2f}MB compressed")

    # Push if requested
    if PUSH:
        push_to_github()
    else:
        log("\nTo push to GitHub: python3 export_candles.py --push")
        log("To include 1h+15m: python3 export_candles.py --all --push")

if __name__ == '__main__':
    main()
