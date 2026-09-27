#!/bin/bash
# Run this on your PC to copy engine files to Android via USB
# Usage: bash copy-to-android.sh
DEST="/sdcard/crypto-engine"
SRC="/media/adveeha/ad2/extention/python-engine"

echo "Copying engine to Android ($DEST)..."
adb shell mkdir -p $DEST
adb push $SRC/main.py             $DEST/
adb push $SRC/strategy_rsi_confluence.py $DEST/
adb push $SRC/trader.py           $DEST/
adb push $SRC/guard.py            $DEST/
adb push $SRC/db.py               $DEST/
adb push $SRC/bot_config.json     $DEST/
echo "✅ Done. Now in Termux run: bash termux-setup.sh"
