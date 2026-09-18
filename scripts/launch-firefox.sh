#!/usr/bin/env bash
# launch-firefox.sh
# Launch Firefox with Crypto Signal Pro (permanently signed — no patching needed)
MOZ_DISABLE_CONTENT_SANDBOX=1 \
MOZ_DISABLE_GMP_SANDBOX=1 \
MOZ_DISABLE_GPU_SANDBOX=1 \
MOZ_DISABLE_RDD_SANDBOX=1 \
exec firefox-esr --profile ~/.mozilla/firefox/3mm53ips.default-esr 2>/dev/null
