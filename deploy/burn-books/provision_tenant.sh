#!/usr/bin/env bash
# Provision a customer's own, separate books on the burn-books stack (app-dev1).
#
# Each customer company is one Frappe site with its own database, users, roles and 2FA:
#   https://<slug>-books.axiom-x.us   (Cyberellum itself is burn-books.axiom-x.us)
# The edge is per tenant too: a tunnel ingress rule, a proxied DNS record and a Cloudflare Access
# app that admits only the exact emails given (email one-time code), in front of Frappe's own
# authenticator-app 2FA.
#
#   TENANT=acme COMPANY="Acme Builders LLC" OWNER=owner@acme.com OWNER_FIRST=Ann OWNER_LAST=Lee \
#   USERS="bookkeeper@acme.com" ./provision_tenant.sh
#
# Secrets are read by name from AWS Secrets Manager on the host: cloudflare/api-token,
# ctl/burn-books/mariadb-root, ctl/burn-books/admin-password, ctl/burn-books/ses-smtp.
# Idempotent: rerunning updates the Access list and resends nothing unless INVITE=1.
set -euo pipefail
# Any failed docker, curl or AWS step stops the run (set -e, curl -f). On the way out, say which
# step failed, remove helper files copied into the container and drop secrets from the shell.
# Every step is idempotent, so rerunning with the same arguments finishes a partial run.
STEP="start"
cleanup() {
  rc=$?
  docker exec burn-books-backend-1 rm -f /home/frappe/frappe-bench/sites/new_site.py \
    /home/frappe/frappe-bench/sites/provision_user.py >/dev/null 2>&1 || true
  unset DB_ROOT ADMIN_PW SES_JSON CF_TOKEN
  [ "$rc" -eq 0 ] || echo "FAILED at step: $STEP (exit $rc); fix the cause and rerun the same command" >&2
}
trap cleanup EXIT
: "${TENANT:?slug, lower-case letters, digits and dashes}" "${COMPANY:?}" "${OWNER:?}"
[[ "$TENANT" =~ ^[a-z0-9][a-z0-9-]{1,30}$ ]] || { echo "bad TENANT slug" >&2; exit 2; }
ZONE_NAME="${ZONE_NAME:-axiom-x.us}"
SITE="${TENANT}-books.${ZONE_NAME}"
ACCOUNT_ID="${CF_ACCOUNT_ID:-5267d976c9986e534adac2d60d854677}"
TUNNEL_ID="${CF_TUNNEL_ID:-b54ed4c1-c54a-4ebc-9926-b425b140d70a}"
INVITE="${INVITE:-1}"
HERE="$(cd "$(dirname "$0")" && pwd)"
sm() { aws secretsmanager get-secret-value --region us-east-1 --secret-id "$1" --query SecretString --output text; }
CF_TOKEN="$(sm cloudflare/api-token | python3 -c 'import sys,json;t=sys.stdin.read();print(json.loads(t).get("token",t) if t.strip().startswith("{") else t.strip())')"
# The token is passed to curl on stdin (-K -), never on the command line.
cf() { printf 'header = "Authorization: Bearer %s"\n' "$CF_TOKEN" | curl -fsS -K - -H "Content-Type: application/json" "$@"; }
API=https://api.cloudflare.com/client/v4

echo "== site $SITE"; STEP="site"
# Secrets go to docker by name only (-e NAME), so their values never appear in the process list.
DB_ROOT="$(sm ctl/burn-books/mariadb-root)"; ADMIN_PW="$(sm ctl/burn-books/admin-password)"
export DB_ROOT ADMIN_PW
docker cp "$HERE/new_site.py" burn-books-backend-1:/home/frappe/frappe-bench/sites/new_site.py
docker exec -e SITE="$SITE" -e DB_ROOT -e ADMIN_PW -w /home/frappe/frappe-bench/sites burn-books-backend-1 \
  ../env/bin/python new_site.py
docker exec burn-books-backend-1 rm -f /home/frappe/frappe-bench/sites/new_site.py
unset DB_ROOT ADMIN_PW
docker exec burn-books-backend-1 bash -lc "
  cd /home/frappe/frappe-bench
  bench --site $SITE set-config host_name https://$SITE
  bench --site $SITE set-config books_tenant_company \"$COMPANY\"
  bench --site $SITE execute frappe_books.tenant.harden
"

echo "== tunnel ingress"; STEP="tunnel ingress"
CFG="$(cf "$API/accounts/$ACCOUNT_ID/cfd_tunnel/$TUNNEL_ID/configurations")"
NEW="$(CFG="$CFG" SITE="$SITE" python3 -c '
import json, os
site = os.environ["SITE"]
cfg = json.loads(os.environ["CFG"])["result"]["config"]
rules = [r for r in cfg["ingress"] if "hostname" in r and r["hostname"] != site]
rules.append({"hostname": site, "service": "http://frontend:8080", "originRequest": {"httpHostHeader": site}})
cfg["ingress"] = rules + [{"service": "http_status:404"}]
print(json.dumps({"config": cfg}))
')"
cf -X PUT "$API/accounts/$ACCOUNT_ID/cfd_tunnel/$TUNNEL_ID/configurations" --data "$NEW" >/dev/null

echo "== DNS"; STEP="DNS"
ZONE_ID="$(cf "$API/zones?name=$ZONE_NAME" | python3 -c 'import sys,json;print(json.load(sys.stdin)["result"][0]["id"])')"
EXISTING="$(cf "$API/zones/$ZONE_ID/dns_records?name=$SITE" | python3 -c 'import sys,json;r=json.load(sys.stdin)["result"];print(r[0]["id"] if r else "")')"
RECORD="{\"type\":\"CNAME\",\"name\":\"$SITE\",\"content\":\"$TUNNEL_ID.cfargotunnel.com\",\"proxied\":true,\"comment\":\"burn-books tenant $TENANT\"}"
if [ -n "$EXISTING" ]; then cf -X PUT "$API/zones/$ZONE_ID/dns_records/$EXISTING" --data "$RECORD" >/dev/null
else cf -X POST "$API/zones/$ZONE_ID/dns_records" --data "$RECORD" >/dev/null; fi

echo "== Access (exact emails, email code)"; STEP="Access"
EMAILS="$(python3 -c 'import json,sys;print(json.dumps([{"email":{"email":e.strip().lower()}} for e in sys.argv[1:] if e.strip()]))' "$OWNER" ${USERS:-})"
OTP_IDP="$(cf "$API/accounts/$ACCOUNT_ID/access/identity_providers" | python3 -c 'import sys,json;print(next(i["id"] for i in json.load(sys.stdin)["result"] if i["type"]=="onetimepin"))')"
APP_ID="$(cf "$API/accounts/$ACCOUNT_ID/access/apps?domain=$SITE" | python3 -c "import sys,json;r=[a for a in json.load(sys.stdin)['result'] if a.get('domain')=='$SITE'];print(r[0]['id'] if r else '')")"
POLICY="$(TENANT="$TENANT" EMAILS="$EMAILS" python3 -c '
import json, os
name = "Burn Books " + os.environ["TENANT"] + " users - exact emails (email code)"
print(json.dumps({"name": name, "decision": "allow",
  "include": json.loads(os.environ["EMAILS"]), "require": [], "precedence": 1}))
')"
if [ -z "$APP_ID" ]; then
  APP="$(SITE="$SITE" COMPANY="$COMPANY" IDP="$OTP_IDP" POLICY="$POLICY" python3 -c '
import json, os
name = "Burn Books - " + os.environ["COMPANY"] + " (" + os.environ["SITE"] + ")"
print(json.dumps({"name": name, "domain": os.environ["SITE"],
  "type": "self_hosted", "session_duration": "8h", "allowed_idps": [os.environ["IDP"]], "auto_redirect_to_identity": True,
  "http_only_cookie_attribute": True, "same_site_cookie_attribute": "lax", "enable_binding_cookie": True,
  "policies": [json.loads(os.environ["POLICY"])]}))
')"
  cf -X POST "$API/accounts/$ACCOUNT_ID/access/apps" --data "$APP" >/dev/null
else
  PID="$(cf "$API/accounts/$ACCOUNT_ID/access/apps/$APP_ID/policies" | python3 -c 'import sys,json;r=[p for p in json.load(sys.stdin)["result"] if p["decision"]=="allow"];print(r[0]["id"] if r else "")')"
  if [ -n "$PID" ]; then cf -X PUT "$API/accounts/$ACCOUNT_ID/access/apps/$APP_ID/policies/$PID" --data "$POLICY" >/dev/null
  else cf -X POST "$API/accounts/$ACCOUNT_ID/access/apps/$APP_ID/policies" --data "$POLICY" >/dev/null; fi
fi

if [ "$INVITE" = "1" ]; then
  echo "== users and invites"; STEP="users and invites"
  SES_JSON="$(sm ctl/burn-books/ses-smtp)"; export SES_JSON
  docker cp "$HERE/provision_user.py" burn-books-backend-1:/home/frappe/frappe-bench/sites/provision_user.py
  invite() {
    docker exec -e SITE="$SITE" -e SES_JSON -e USER_EMAIL="$1" -e FIRST="$2" -e LAST="$3" -e ROLES="$4" \
      burn-books-backend-1 bash -lc 'cd /home/frappe/frappe-bench/sites && ../env/bin/python provision_user.py' | grep RESULT
  }
  invite "$OWNER" "${OWNER_FIRST:-}" "${OWNER_LAST:-}" "System Manager,Books Manager"
  for u in ${USERS:-}; do invite "$u" "" "" "Books Manager"; done
  docker exec burn-books-backend-1 rm -f /home/frappe/frappe-bench/sites/provision_user.py
fi
unset SES_JSON CF_TOKEN
echo "ready: https://$SITE"
