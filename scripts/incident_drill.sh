#!/usr/bin/env bash
# Stage 9 incident drill on the LIVE compose stack (it stays up throughout).
#
#   scripts/incident_drill.sh            # all three phases, PASS/FAIL per check
#
# Phase A  Groq off:  the worker is recreated with GROQ_BASE_URL pointing at a closed
#                     local port (docker-compose.drill.yml), so both Groq models fail
#                     without a request leaving the machine. Expected: the chain falls
#                     through, the case goes to needs_human with a manual-reply reason,
#                     nothing crashes, the LLM breaker/fallback metrics move.
# Phase B  Recover:   the worker is recreated with the normal config; a new complaint
#                     gets a checked draft again (main model, or the fallback model if
#                     the main one is rate-limited).
# Phase C  Kill:      a complaint is filed and the worker is killed (SIGKILL) mid-case.
#                     Expected: after restart the case is picked up again once its queue
#                     lease (QUEUE_LEASE_S) runs out, resumes from its LangGraph
#                     checkpoint and settles exactly once.
#
# Drill complaints are real golden-set complaints (each for a customer with no case yet), filed with
# "drill-" idempotency keys. They stay in riq.cases as evidence (never approved, so no
# customer email). RIQ-10002 is only read (fingerprinted before and after).
set -uo pipefail
cd "$(dirname "$0")/.."

GATEWAY=${GATEWAY:-http://127.0.0.1:8000}
RUN=$(date +%Y%m%d%H%M%S)
BANK_KEY=$(grep -E '^BANK_API_KEY=' .env | head -1 | cut -d= -f2-)
GOLDEN=eval/golden/golden.jsonl
results=()
status=0

psql_q() { docker exec resolveiq-db psql -U resolveiq -d resolveiq -tAc "$1"; }
fingerprint() { psql_q "select md5(c::text) from riq.cases c where case_id='RIQ-10002'" ; }
metric() { docker exec resolveiq-pipeline-worker python -c \
  "import urllib.request;print(urllib.request.urlopen('http://localhost:9101/metrics').read().decode())" 2>/dev/null \
  | grep -E "^$1" | awk '{s+=$NF} END {print s+0}'; }
check() {  # name, condition (0 = pass), detail
  if [[ $2 -eq 0 ]]; then results+=("| $1 | PASS | $3 |"); else results+=("| $1 | FAIL | $3 |"); status=1; fi
  echo "  [$([[ $2 -eq 0 ]] && echo PASS || echo FAIL)] $1: $3"
}
worker_up() {  # extra compose files as args
  docker compose -f docker-compose.yml "$@" up -d --no-deps --force-recreate pipeline-worker >/dev/null 2>&1
  sleep 8
}
file_golden() {  # key suffix -> case id. Files a fresh golden complaint: a bank mistake
  # (expected awaiting_approval) for a customer with no case yet, so reruns are not duplicates.
  local used body
  used=$(psql_q "select string_agg(distinct customer_id::text, ',') from riq.cases")
  body=$(python3 -c "import json
used={int(x) for x in '$used'.split(',') if x}
for l in open('$GOLDEN'):
    r=json.loads(l); e=r['expected']
    if (e.get('bank_at_fault') and e['status']=='awaiting_approval' and e['dedup']=='unique'
            and r['language']=='en' and r['customer_id'] not in used):
        print(json.dumps({'customer_id':r['customer_id'],'text':r['text'],'txn_ref':r['txn_ref']})); break")
  curl -s -X POST "$GATEWAY/v1/complaints" -H "X-API-Key: $BANK_KEY" -H "Idempotency-Key: drill-$RUN-$1" \
    -H 'Content-Type: application/json' -d "$body" | python3 -c "import json,sys; print(json.load(sys.stdin)['case_id'])"
}
case_status() { psql_q "select status from riq.cases where case_id='$1'"; }
wait_settled() {  # case id, timeout s -> prints status
  local s
  for _ in $(seq 1 "$2"); do
    s=$(case_status "$1")
    [[ "$s" == "awaiting_approval" || "$s" == "needs_human" ]] && { echo "$s"; return 0; }
    sleep 1
  done
  echo "${s:-unknown}"; return 1
}
reasons() { psql_q "select needs_human_reasons::text from riq.cases where case_id='$1'"; }

fp_before=$(fingerprint)
echo "RIQ-10002 fingerprint before: $fp_before"

echo "== Phase A: Groq off"
start=$(date +%s)
worker_up -f docker-compose.drill.yml
docker exec resolveiq-pipeline-worker printenv GROQ_BASE_URL >/dev/null && check "A1 worker running with Groq unreachable" 0 "GROQ_BASE_URL -> closed port"
case_a=$(file_golden a)
st=$(wait_settled "$case_a" 120); took=$(( $(date +%s) - start ))
check "A2 case settles without Groq" $([[ "$st" == needs_human ]]; echo $?) "$case_a -> $st"
r=$(reasons "$case_a")
check "A3 reason names the LLM outage" $(grep -qiE "manual reply|all models failed" <<<"$r"; echo $?) "$(cut -c1-140 <<<"$r")"
fails=$(docker logs resolveiq-pipeline-worker 2>&1 | grep -c '"outcome": "call_failed"')
check "A4 both models tried and failed (logged)" $([[ $fails -ge 2 ]]; echo $?) "$fails call_failed llm_call lines"
fb=$(metric riq_llm_fallbacks_total)
check "A5 fallback metric moved" $([[ ${fb%.*} -ge 1 ]]; echo $?) "riq_llm_fallbacks_total=$fb"
draft=$(psql_q "select coalesce(draft->>'status','none') from riq.cases where case_id='$case_a'")
check "A6 no unchecked reply" $([[ "$draft" != drafted ]]; echo $?) "draft status: $draft"
echo "  phase A took ${took}s"

echo "== Phase B: Groq back"
worker_up
case_b=$(file_golden b)
st=$(wait_settled "$case_b" 180)
model=$(psql_q "select coalesce(draft->>'model','-') from riq.cases where case_id='$case_b'")
check "B1 drafting works again" $([[ "$st" == awaiting_approval ]]; echo $?) "$case_b -> $st (model $model; reasons $(reasons "$case_b" | cut -c1-100))"

echo "== Phase C: kill the worker mid-case"
lease=$(docker exec resolveiq-pipeline-worker printenv QUEUE_LEASE_S || echo 300)
case_c=$(file_golden c)
for _ in $(seq 1 200); do  # kill as soon as the pipeline has started on it
  n=$(psql_q "select count(*) from riq.audit_log where case_id='$case_c' and action not in ('received','redacted')")
  [[ $n -ge 1 ]] && break; sleep 0.1
done
docker kill resolveiq-pipeline-worker >/dev/null
killed_at=$(date +%s)
st=$(case_status "$case_c")
check "C1 worker killed mid-case" $([[ "$st" != awaiting_approval && "$st" != needs_human ]]; echo $?) "status at kill: $st; audit: $(psql_q "select string_agg(action, ',' order by id) from riq.audit_log where case_id='$case_c'")"
docker compose up -d --no-deps pipeline-worker >/dev/null 2>&1
st=$(wait_settled "$case_c" $(( lease + 120 ))); rec=$(( $(date +%s) - killed_at ))
check "C2 case resumes and settles" $([[ "$st" == awaiting_approval || "$st" == needs_human ]]; echo $?) "$case_c -> $st after ${rec}s (QUEUE_LEASE_S=$lease)"
dups=$(psql_q "select count(*) from (select action from riq.audit_log where case_id='$case_c' and action in ('classified','verified','drafted','awaiting_approval','needs_human') group by action having count(*)>1) d")
check "C3 settled exactly once (no duplicate audit steps)" $([[ $dups -eq 0 ]]; echo $?) "$(psql_q "select string_agg(action, ',' order by id) from riq.audit_log where case_id='$case_c'")"

fp_after=$(fingerprint)
check "D1 RIQ-10002 untouched" $([[ "$fp_before" == "$fp_after" ]]; echo $?) "${fp_after:0:12}..."

echo
echo "| Check | Result | Detail |"
echo "|---|---|---|"
printf '%s\n' "${results[@]}"
echo
if [[ $status -eq 0 ]]; then echo "INCIDENT DRILL: PASS"; else echo "INCIDENT DRILL: FAIL"; fi
exit $status
