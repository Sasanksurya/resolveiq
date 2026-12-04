#!/usr/bin/env bash
# Create/refresh the Kubernetes Secret "resolveiq-secrets" in namespace resolveiq from .env.
# Nothing is written to disk. The cluster's own database passwords and the webhook signing
# key are generated here (the cluster never gets your real DB password).
#   ANALYST_PASSWORD_HASH=... overrides the .env login (the gate uses a throwaway one).
#   MANAGER_USERNAME / MANAGER_PASSWORD_HASH likewise: the checker. Empty = no manager account.
#   KEEP_DB_PASSWORDS=1 keeps the generated values of an existing Secret (e.g. on upgrade).
set -euo pipefail
cd "$(dirname "$0")/.."
NS=${NS:-resolveiq}
get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//"; }
gen() { python3 -c 'import secrets; print(secrets.token_hex(24))'; }
old() { kubectl -n "$NS" get secret resolveiq-secrets -o "jsonpath={.data.$1}" 2>/dev/null | base64 -d; }
keep() { if [ "${KEEP_DB_PASSWORDS:-0}" = 1 ] && [ -n "$(old "$1")" ]; then old "$1"; else gen; fi; }

for k in BANK_API_KEY JWT_SECRET ANALYST_USERNAME ANALYST_PASSWORD_HASH TEST_CUSTOMER_EMAIL TEST_CUSTOMER_PHONE; do
  [ -n "$(get $k)" ] || { echo "$k is empty in .env" >&2; exit 1; }
done
dedup=$(get DEDUP_HASH_KEY); [ -n "$dedup" ] || dedup=$(gen)
alert_token=$(get ALERT_WEBHOOK_TOKEN); [ -n "$alert_token" ] || alert_token=$(gen)

kubectl create namespace "$NS" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl -n "$NS" create secret generic resolveiq-secrets --dry-run=client -o yaml \
  --from-literal=BANK_API_KEY="$(get BANK_API_KEY)" \
  --from-literal=JWT_SECRET="$(get JWT_SECRET)" \
  --from-literal=ANALYST_USERNAME="$(get ANALYST_USERNAME)" \
  --from-literal=ANALYST_PASSWORD_HASH="${ANALYST_PASSWORD_HASH:-$(get ANALYST_PASSWORD_HASH)}" \
  --from-literal=MANAGER_USERNAME="${MANAGER_USERNAME:-$(get MANAGER_USERNAME)}" \
  --from-literal=MANAGER_PASSWORD_HASH="${MANAGER_PASSWORD_HASH:-$(get MANAGER_PASSWORD_HASH)}" \
  --from-literal=TEST_CUSTOMER_EMAIL="$(get TEST_CUSTOMER_EMAIL)" \
  --from-literal=TEST_CUSTOMER_PHONE="$(get TEST_CUSTOMER_PHONE)" \
  --from-literal=DEDUP_HASH_KEY="$dedup" \
  --from-literal=POSTGRES_PASSWORD="$(keep POSTGRES_PASSWORD)" \
  --from-literal=RIQ_APP_DB_PASSWORD="$(keep RIQ_APP_DB_PASSWORD)" \
  --from-literal=MOCK_BANK_DB_PASSWORD="$(keep MOCK_BANK_DB_PASSWORD)" \
  --from-literal=WEBHOOK_SECRET="$(keep WEBHOOK_SECRET)" \
  --from-literal=ALERT_WEBHOOK_TOKEN="$alert_token" \
  | kubectl apply -f - >/dev/null
echo "secret resolveiq-secrets ready in namespace $NS (values not shown)"
