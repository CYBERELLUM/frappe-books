#!/usr/bin/env bash
# Burn Books -> Cyberellum Finance (burn.axiom-x.us) signed snapshot, run on app-dev1 by the
# burn-books-finance-sync systemd timer every 6 hours. Replaces the cyberellum-finance-books-sync
# Lambda, which read Books over its public hostname and is blocked by the Cloudflare Access lock.
#
# 1. snapshot.py builds the snapshot inside the backend container (no network hop, no Access bypass)
# 2. the host signs sha256("<ts>.<body>") with the finance-sync KMS key (ECDSA P-256), as the Lambda did,
#    using its instance role (inline policy burn-books-finance-sync-sign: kms:Sign on that key only)
# 3. POST to the ingest endpoint with x-ctl-timestamp / x-ctl-signature, as before
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
INGEST_URL="${INGEST_URL:-https://burn.axiom-x.us/api/ingest/books}"
KEY_ARN="${KEY_ARN:-arn:aws:kms:us-east-1:962795992372:key/01ee2e68-7150-462a-9b2c-916bbbb00bc9}"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"; docker exec burn-books-backend-1 rm -f /home/frappe/frappe-bench/sites/finance_snapshot.py >/dev/null 2>&1 || true' EXIT

docker cp "$HERE/snapshot.py" burn-books-backend-1:/home/frappe/frappe-bench/sites/finance_snapshot.py
docker exec -w /home/frappe/frappe-bench/sites burn-books-backend-1 ../env/bin/python finance_snapshot.py > "$WORK/body.json"
[ -s "$WORK/body.json" ] || { echo "empty snapshot" >&2; exit 1; }

TS="$(date +%s)"
{ printf '%s.' "$TS"; cat "$WORK/body.json"; } | openssl dgst -sha256 -binary > "$WORK/digest.bin"
SIG="$(aws kms sign --region us-east-1 --key-id "$KEY_ARN" --message "fileb://$WORK/digest.bin" \
  --message-type DIGEST --signing-algorithm ECDSA_SHA_256 --query Signature --output text)"

# ML-DSA-65 alongside P-256 once PQ_KEY_ARN is set (the ingest checks both when its public key is pinned)
PQ=()
if [ -n "${PQ_KEY_ARN:-}" ]; then
  printf 'ctl-finance-v2\n%s\n%s' "$TS" "$(openssl dgst -sha384 -r "$WORK/body.json" | cut -d' ' -f1)" > "$WORK/pq.msg"
  PQ=(-H "x-ctl-signature-pq: $(aws kms sign --region us-east-1 --key-id "$PQ_KEY_ARN" --message "fileb://$WORK/pq.msg" \
    --message-type RAW --signing-algorithm ML_DSA_SHAKE_256 --query Signature --output text)")
fi

CODE="$(curl -sS -o "$WORK/resp.txt" -w '%{http_code}' -X POST "$INGEST_URL" \
  -H 'content-type: application/json' -H "x-ctl-timestamp: $TS" -H "x-ctl-signature: $SIG" "${PQ[@]}" \
  --data-binary "@$WORK/body.json")"
echo "ingest $CODE $(head -c 200 "$WORK/resp.txt")"
[ "${CODE:0:1}" = "2" ] || exit 1
