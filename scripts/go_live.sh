#!/bin/bash
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
#  go_live.sh — Stream screen to YouTube via ffmpeg
#  Usage: bash go_live.sh YOUR_STREAM_KEY
#
#  Get stream key from:
#  YouTube Studio → Go Live → Stream → Stream Key (copy it)
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

STREAM_KEY="$1"

if [ -z "$STREAM_KEY" ]; then
  echo ""
  echo "Usage: bash go_live.sh YOUR_STREAM_KEY"
  echo ""
  echo "Get your key from:"
  echo "  YouTube Studio → Go Live → Stream → Stream Key"
  echo ""
  exit 1
fi

DISPLAY_ID=":1"
RESOLUTION="1366x768"
FPS=30
VIDEO_BITRATE="2500k"   # good for 720p on average connection
AUDIO_BITRATE="128k"
YOUTUBE_RTMP="rtmp://a.rtmp.youtube.com/live2/$STREAM_KEY"

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  🔴 GOING LIVE — Crypto Trading Pro"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  Display    : $DISPLAY_ID ($RESOLUTION)"
echo "  FPS        : $FPS"
echo "  Video      : $VIDEO_BITRATE"
echo "  Audio      : $AUDIO_BITRATE"
echo "  Destination: YouTube Live"
echo ""
echo "  Press Ctrl+C to stop streaming"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""

# Stream screen + system audio to YouTube
# -f x11grab    = capture X11 display
# -f pulse      = capture PulseAudio (system audio)
# -preset fast  = balance quality vs CPU
# -tune zerolatency = reduce stream delay
ffmpeg \
  -f x11grab \
    -display_id "$DISPLAY_ID" \
    -s "$RESOLUTION" \
    -r "$FPS" \
    -i "$DISPLAY_ID" \
  -f pulse \
    -i default \
  -vcodec libx264 \
    -preset fast \
    -tune zerolatency \
    -b:v "$VIDEO_BITRATE" \
    -maxrate "$VIDEO_BITRATE" \
    -bufsize "5000k" \
    -pix_fmt yuv420p \
    -g 60 \
  -acodec aac \
    -b:a "$AUDIO_BITRATE" \
    -ar 44100 \
  -f flv \
  "$YOUTUBE_RTMP"
