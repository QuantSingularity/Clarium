#!/usr/bin/env bash
# End to end check of a running stack, including OCR inside the API container.
set -euo pipefail
cd "$(dirname "$0")/.."

key_of() { grep "^$1=" .env | cut -d= -f2 | cut -d, -f1 | cut -d: -f2; }
ADMIN="$(key_of ADMIN_API_KEYS)"
SERVICE="$(key_of SERVICE_API_KEYS)"
API="${API_URL:-http://localhost:3000/api}" # through nginx, like the dashboard
USER_ID="smoke_$(date +%s)"
image="$(mktemp --suffix=.png)"
trap 'rm -f "$image"' EXIT

call() { curl -fsS -H "X-API-Key: $1" "${@:2}"; }

curl -fsS --retry 30 --retry-delay 2 --retry-all-errors "$API/health" >/dev/null
call "$SERVICE" "$API/kyc/submit" -H 'Content-Type: application/json' -d "{
  \"user_id\":\"$USER_ID\",\"full_name\":\"Alice Johnson\",
  \"date_of_birth\":\"1990-05-15\",\"nationality\":\"US\",
  \"document_type\":\"national_id\",\"document_number\":\"A12345678\"}" >/dev/null

base64 -d scripts/sample_id.png.b64 > "$image"
result="$(call "$SERVICE" "$API/kyc/upload/$USER_ID" -F "file=@$image;type=image/png")"
echo "$result"
# A second run against the same data is sent to review for reusing the document.
grep -qE '"status":"verified"|"document_number_reused"' <<<"$result"

call "$SERVICE" "$API/aml/check" -H 'Content-Type: application/json' \
  -d "{\"transaction_id\":\"$USER_ID\",\"user_id\":\"$USER_ID\",\"amount\":15000}" |
  grep -q '"flagged":true'
call "$ADMIN" "$API/audit/verify" | grep -q '"valid":true'
call "$ADMIN" "$API/kyc/document/$USER_ID" | cmp - "$image"
# With the monitoring profile running, both scrape targets must be up.
if [ -n "${PROMETHEUS_URL:-}" ]; then
  up=0
  for _ in $(seq 30); do
    targets="$(curl -fsS "$PROMETHEUS_URL/api/v1/targets" || true)"
    up="$({ grep -o '"health":"up"' <<<"$targets" || true; } | wc -l)"
    [ "$up" -ge 2 ] && break
    sleep 2
  done
  [ "$up" -ge 2 ]
fi

echo "Smoke test passed"
