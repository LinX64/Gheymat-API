#!/usr/bin/env bash
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
MODE="${1:-test}"
W_PORT="${WORKER_PORT:-8787}"
STRIPE_PORT="${MOCK_STRIPE_PORT:-8791}"
FEED_PORT="${FEED_PORT:-8792}"
SITE_PORT="${SITE_PORT:-8793}"
WORKER="http://127.0.0.1:$W_PORT"
STRIPE="http://127.0.0.1:$STRIPE_PORT"
SITE="http://127.0.0.1:$SITE_PORT"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/gheymat-e2e.XXXXXX")"
WEBHOOK_SECRET="whsec_e2e_fake"
SK="sk_test_fake"
PIDS=()
FAILS=0

cleanup() {
  for pid in "${PIDS[@]:-}"; do [ -n "$pid" ] && kill "$pid" 2>/dev/null; done
  sleep 1
  for pid in "${PIDS[@]:-}"; do [ -n "$pid" ] && kill -9 "$pid" 2>/dev/null; done
  rm -rf "$TMP"
}
trap cleanup EXIT INT TERM

start() { "$@" >>"$TMP/server.log" 2>&1 & PIDS+=("$!"); }

wait_for() {
  for _ in $(seq 1 90); do curl -s -o /dev/null "$1" && return 0; sleep 1; done
  echo "timeout waiting for $1"; tail -20 "$TMP/server.log"; exit 2
}

check() {
  if [ "$2" = "$3" ]; then printf 'PASS %-52s %s\n' "$1" "$3"; else printf 'FAIL %-52s expected %s got %s\n' "$1" "$2" "$3"; FAILS=$((FAILS+1)); fi
}

cd "$ROOT"
STRIPE_SECRET_KEY="$SK" MOCK_STRIPE_PORT="$STRIPE_PORT" start node "$HERE/mock-stripe.mjs"
FEED_PORT="$FEED_PORT" start node "$HERE/feed-server.mjs" "$TMP/feed.json"
for _ in $(seq 1 20); do [ -s "$TMP/feed.json" ] && break; sleep 0.5; done
PAYLOAD_KEY="$(node -e 'console.log(JSON.parse(require("fs").readFileSync(process.argv[1])).payloadKey)' "$TMP/feed.json")"
PUBKEYS="$(node -e 'console.log(JSON.stringify(JSON.parse(require("fs").readFileSync(process.argv[1])).signingPublicKeys))' "$TMP/feed.json")"

start npx wrangler dev test/e2e/entry.ts --local --ip 127.0.0.1 --port "$W_PORT" --persist-to "$TMP/state" \
  --var "FEED_BASE:http://127.0.0.1:$FEED_PORT" \
  --var "SIGNING_PUBLIC_KEYS:$PUBKEYS" \
  --var "GHEYMAT_PAYLOAD_KEY:$PAYLOAD_KEY" \
  --define "E2E_STRIPE_BASE:\"$STRIPE\"" \
  --var "STRIPE_SECRET_KEY:$SK" \
  --var "STRIPE_WEBHOOK_SECRET:$WEBHOOK_SECRET" \
  --var "SITE_URL:$SITE" \
  --var "ALLOWED_ORIGINS:$SITE" \
  --var "PRICE_STARTER:price_e2e_starter" \
  --var "PRICE_PRO:price_e2e_pro" \
  --var "PRICE_BUSINESS:price_e2e_business" \
  --var "LIMIT_STARTER:3"
wait_for "$WORKER/v1/nothing"

if [ "$MODE" = "--up" ]; then
  : "${E2E_SITE_SRC:?set E2E_SITE_SRC to a built site directory}"
  cp -R "$E2E_SITE_SRC" "$TMP/site"
  sed -i.bak -e "s#var API = 'https://data.gheymatapp.com'#var API = '$WORKER'#" \
    -e "s#u.protocol === 'https:' ? u.hostname : ''#u.hostname#" \
    -e "s#host === 'stripe.com'#host === '127.0.0.1' || host === 'stripe.com'#" "$TMP/site/api.js"
  rm -f "$TMP/site/api.js.bak"
  SITE_PORT="$SITE_PORT" start node "$HERE/site-server.mjs" "$TMP/site" "$WORKER"
  wait_for "$SITE/api"
  [ "$(curl -s -o /dev/null -w %{http_code} "$SITE/api")" = 200 ] || { echo "site /api not served"; exit 2; }
  echo "UP site=$SITE worker=$WORKER stripe=$STRIPE (send SIGTERM to stop)"
  while true; do sleep 5; done
fi

ORIGIN_H="Origin: $SITE"
code() { curl -s -o "$TMP/body" -w '%{http_code}' "$@"; }
field() { node -e 'const v=JSON.parse(require("fs").readFileSync(process.argv[1],"utf8"));console.log(process.argv[2].split(".").reduce((a,k)=>a?.[k],v)??"")' "$TMP/body" "$1"; }

buy() {
  local tier="$1"
  NONCE="$(node -e 'console.log(require("crypto").randomBytes(32).toString("base64url"))')"
  curl -s -H "$ORIGIN_H" -H 'content-type: application/json' -d "{\"email\":\"e2e@example.test\",\"tier\":\"$tier\",\"nonce\":\"$NONCE\"}" "$WORKER/v1/checkout" >"$TMP/body"
  local url; url="$(field url)"
  SESSION="${url##*/pay/}"
  curl -s -o /dev/null "$url/complete"
}

SESSION=""
NONCE=""
check "checkout origin rejected" 403 "$(code -X POST -H 'content-type: application/json' -d '{"email":"e2e@example.test","tier":"pro"}' "$WORKER/v1/checkout")"
check "checkout needs a nonce" 400 "$(code -X POST -H "$ORIGIN_H" -H 'content-type: application/json' -d '{"email":"e2e@example.test","tier":"pro"}' "$WORKER/v1/checkout")"
claim() { code -X POST -H "$ORIGIN_H" -H 'content-type: application/json' -d "{\"session_id\":\"$1\",\"nonce\":\"${2:-$NONCE}\"}" "$WORKER/v1/checkout/claim"; }
buy pro
PRO_SESSION="$SESSION"
PRO_NONCE="$NONCE"
check "mock session paid" paid "$(curl -s "$STRIPE/__session/$PRO_SESSION" | node -e 'console.log(JSON.parse(require("fs").readFileSync(0)).payment_status)')"
check "claim wrong nonce" 403 "$(claim "$PRO_SESSION" "$(printf 'W%.0s' $(seq 1 43))")"
check "claim pro" 200 "$(claim "$PRO_SESSION")"
PRO_KEY="$(field key)"
check "claim returns plan" pro "$(field plan)"
check "claim retry returns the same key" "$PRO_KEY" "$(claim "$PRO_SESSION" >/dev/null; field key)"
check "claim wrong nonce after issue" 403 "$(claim "$PRO_SESSION" "$(printf 'W%.0s' $(seq 1 43))")"
check "claim GET not allowed" 405 "$(code -H "$ORIGIN_H" "$WORKER/v1/checkout/claim?session_id=$PRO_SESSION")"
check "claim bad session id" 400 "$(claim nope)"
check "claim unknown session" 403 "$(claim cs_test_doesnotexist00)"

NONCE="$(node -e 'console.log(require("crypto").randomBytes(32).toString("base64url"))')"
curl -s -H "$ORIGIN_H" -H 'content-type: application/json' -d "{\"email\":\"e2e@example.test\",\"tier\":\"pro\",\"nonce\":\"$NONCE\"}" "$WORKER/v1/checkout" >"$TMP/body"
UNPAID="$(field url)"; UNPAID="${UNPAID##*/pay/}"
check "claim before payment" 402 "$(claim "$UNPAID" "$NONCE")"

AUTH=(-H "Authorization: Bearer $PRO_KEY")
check "openapi without key" 200 "$(code -D "$TMP/hdr" "$WORKER/v1/openapi.json")"
check "openapi version" 3.1.0 "$(field openapi)"
check "openapi CORS *" yes "$(grep -qi '^access-control-allow-origin: \*' "$TMP/hdr" && echo yes || echo no)"
check "rates preflight" 204 "$(code -X OPTIONS -D "$TMP/hdr" -H "$ORIGIN_H" -H 'Access-Control-Request-Method: GET' "$WORKER/v1/rates")"
check "rates preflight allow-origin" yes "$(grep -qi "^access-control-allow-origin: $SITE" "$TMP/hdr" && echo yes || echo no)"
check "rates preflight other origin" 403 "$(code -X OPTIONS -H 'Origin: https://evil.example' "$WORKER/v1/rates")"
check "rates without key" 401 "$(code "$WORKER/v1/rates")"
check "rates missing_key code" missing_key "$(field error)"
check "rates bad key" 401 "$(code -H 'Authorization: Bearer gdk_bad' "$WORKER/v1/rates")"
check "rates bad key code" invalid_key "$(field error)"
check "rates" 200 "$(code "${AUTH[@]}" "$WORKER/v1/rates")"
check "rates allowlist (no source/flag/fetchedAt)" "" "$(node -e 'const b=JSON.parse(require("fs").readFileSync(process.argv[1]));const bad=["source","flag","fetchedAt"].filter(k=>b.rates.some(r=>k in r));console.log(bad.join(","))' "$TMP/body")"
check "rates count" 2 "$(node -e 'console.log(JSON.parse(require("fs").readFileSync(process.argv[1])).rates.length)' "$TMP/body")"
check "rates/usd" 200 "$(code "${AUTH[@]}" "$WORKER/v1/rates/usd")"
check "rates/usd code" usd "$(field rate.code)"
check "rates/zzz" 404 "$(code "${AUTH[@]}" "$WORKER/v1/rates/zzz")"
check "history/usd?days=7" 200 "$(code "${AUTH[@]}" "$WORKER/v1/history/usd?days=7")"
check "history days" 7 "$(field days)"
check "history point allowlist" "" "$(node -e 'const b=JSON.parse(require("fs").readFileSync(process.argv[1]));console.log(b.points.some(p=>"source" in p)?"source":"")' "$TMP/body")"
check "forecast/usd" 200 "$(code "${AUTH[@]}" "$WORKER/v1/forecast/usd")"
check "forecast allowlist (no signals/method)" "" "$(node -e 'const b=JSON.parse(require("fs").readFileSync(process.argv[1]));console.log(["signals","method","headline"].filter(k=>k in b).join(","))' "$TMP/body")"
check "forecast likely" 110 "$(field likely)"

buy starter
STARTER_SESSION="$SESSION"
check "claim starter" 200 "$(claim "$STARTER_SESSION")"
STARTER_KEY="$(field key)"
SA=(-H "Authorization: Bearer $STARTER_KEY")
check "starter request 1/3" 200 "$(code "${SA[@]}" "$WORKER/v1/rates/usd")"
check "starter request 2/3" 200 "$(code "${SA[@]}" "$WORKER/v1/rates/usd")"
check "starter request 3/3" 200 "$(code "${SA[@]}" "$WORKER/v1/rates/usd")"
check "starter request 4 over limit" 429 "$(code -D "$TMP/hdr" "${SA[@]}" "$WORKER/v1/rates/usd")"
check "429 code" daily_limit "$(field error)"
check "429 Retry-After present" yes "$(grep -qi '^retry-after: [0-9]' "$TMP/hdr" && echo yes || echo no)"
check "429 X-RateLimit-Remaining" 0 "$(grep -i '^x-ratelimit-remaining:' "$TMP/hdr" | tr -d '\r' | awk '{print $2}')"

SUB="$(curl -s "$STRIPE/__session/$STARTER_SESSION" | node -e 'console.log(JSON.parse(require("fs").readFileSync(0)).subscription_id)')"
curl -s -o /dev/null "$STRIPE/__cancel/$SUB"
EVENT="{\"id\":\"evt_e2e_1\",\"type\":\"customer.subscription.deleted\",\"data\":{\"object\":{\"id\":\"$SUB\"}}}"
TS="$(date +%s)"
SIG="$(printf '%s' "$TS.$EVENT" | openssl dgst -sha256 -hmac "$WEBHOOK_SECRET" | awk '{print $NF}')"
check "webhook bad signature" 400 "$(code -X POST -H "stripe-signature: t=$TS,v1=$(printf '0%.0s' $(seq 1 64))" -d "$EVENT" "$WORKER/v1/stripe/webhook")"
check "webhook subscription.deleted" 200 "$(code -X POST -H "stripe-signature: t=$TS,v1=$SIG" -d "$EVENT" "$WORKER/v1/stripe/webhook")"
check "webhook replay is duplicate" duplicate "$(code -X POST -H "stripe-signature: t=$TS,v1=$SIG" -d "$EVENT" "$WORKER/v1/stripe/webhook" >/dev/null; field result)"
sleep 1
check "starter key after cancel" 403 "$(code "${SA[@]}" "$WORKER/v1/rates/usd")"
check "disabled_key code" disabled_key "$(field error)"
check "pro key unaffected" 200 "$(code "${AUTH[@]}" "$WORKER/v1/rates/usd")"

echo
if [ "$FAILS" -eq 0 ]; then echo "e2e: all checks passed"; else echo "e2e: $FAILS check(s) failed"; fi
exit "$FAILS"
