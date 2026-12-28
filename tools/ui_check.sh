#!/bin/sh
# Run tools/ui_check.py against a throwaway instance of IMAGE (hmbi#18).
# Usage: tools/ui_check.sh localhost/hmbi:vXYZ [SHOTS_DIR]
# Needs root podman (the image lives in root's store) and the Playwright image.
# hmbi runs only under HMC (hmbi#109): the instance pulls its state from the kit's mock-hmc (its
# MOCK ONLY app key) and trusts tools/shot_auth.py's throwaway key, so the browser signs in with
# the `hm_access` cookie. Both are scratch-only: never point this at a real instance.
set -eu
IMAGE=${1:?usage: ui_check.sh IMAGE [SHOTS_DIR]}
SHOTS=${2:-}
PW=mcr.microsoft.com/playwright/python:v1.49.0-jammy
HERE=$(cd "$(dirname "$0")" && pwd)
KIT="$HERE/../vendor/hmkit/tools"
PORT=18199
MOCK=18198
NAME=hmbi-uicheck
DATA=$(mktemp -d)
mkdir -p "$DATA/data" "$DATA/in"; chmod -R 755 "$DATA"; chown -R 10143:10143 "$DATA"
MOCK_PID=
cleanup() { podman rm -f "$NAME" >/dev/null 2>&1 || true; [ -n "$MOCK_PID" ] && kill "$MOCK_PID" 2>/dev/null || true; rm -rf "$DATA"; }
trap cleanup EXIT

# The container reaches the host's mock through the host gateway, so it listens on every address.
python3 "$KIT/mock-hmc" --host 0.0.0.0 --port $MOCK >/dev/null 2>&1 &
MOCK_PID=$!
i=0; until curl -sf 127.0.0.1:$MOCK/_hmc/healthz >/dev/null; do
  i=$((i+1)); [ $i -gt 30 ] && { echo "mock-hmc never came up"; exit 2; }; sleep 1
done
eval "$(python3 "$HERE/shot_auth.py" env)"

podman run -d --name "$NAME" --user 10143 -p 127.0.0.1:$PORT:8000 \
  --add-host host.containers.internal:host-gateway \
  -e HMBI_HMC_JWKS="$HMBI_HMC_JWKS" -e HMBI_HMC_AUD="$HMBI_HMC_AUD" \
  -e HMBI_HMC_URL=http://host.containers.internal:$MOCK -e HMBI_HMC_APP_KEY="hma_$(printf 'm%.0s' $(seq 43))" \
  -v "$DATA/data":/data/hmbi/data -v "$DATA/in":/data/hmbi/incoming -e SECRET_KEY="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')" \
  "$IMAGE" >/dev/null
i=0; until curl -sf 127.0.0.1:$PORT/api/health >/dev/null; do
  i=$((i+1)); [ $i -gt 60 ] && { podman logs "$NAME" | tail -20; exit 2; }; sleep 1
done

MOUNT_SHOTS=""
[ -n "$SHOTS" ] && { mkdir -p "$SHOTS"; MOUNT_SHOTS="-v $SHOTS:/shots"; }
# shellcheck disable=SC2086
podman run --rm --network host --ipc host -v "$HERE":/t:ro -v "$KIT":/hmtoken:ro $MOUNT_SHOTS "$PW" \
  sh -c "pip install -q playwright==1.49.0 >/dev/null 2>&1; python3 /t/ui_check.py http://127.0.0.1:$PORT ${SHOTS:+/shots}"
