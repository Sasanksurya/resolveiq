#!/usr/bin/env bash
# Unattended Groq work, run once a night:
#   1. model (c) eval (services/ml-service llm_eval) until 500/500
#   2. scorecard LLM cache fill (eval scorecard --fill) until a full, valid run
# Each step retries every RETRY_MIN minutes (Groq's free tier counts tokens over a
# rolling 24 h, so quota frees up gradually). Stops itself at STOP_AT_IST.
#
#   setsid nohup scripts/overnight_groq.sh >/dev/null 2>&1 &
#
# Log: ~/overnight_groq.log (no secrets are printed; .env is read by the Python code).
set -u

REPO="$(cd "$(dirname "$0")/.." && pwd)"
LOG="${OVERNIGHT_LOG:-$HOME/overnight_groq.log}"
UV="${UV:-$(command -v uv || echo "$HOME/.local/bin/uv")}"
RETRY_MIN="${RETRY_MIN:-45}"
STOP_AT_IST="${STOP_AT_IST:-11:00}"
MAX_LIVE_CALLS="${MAX_LIVE_CALLS:-150}"

# Deadline: the next STOP_AT_IST (today if still ahead, else tomorrow), as epoch seconds.
deadline=$(TZ=Asia/Kolkata date -d "today $STOP_AT_IST" +%s)
[ "$deadline" -le "$(date +%s)" ] && deadline=$(TZ=Asia/Kolkata date -d "tomorrow $STOP_AT_IST" +%s)

log() { echo "$(TZ=Asia/Kolkata date '+%F %T IST') $*" >> "$LOG"; }
past_deadline() { [ "$(date +%s)" -ge "$deadline" ]; }

# Sleep RETRY_MIN minutes, or until the deadline if that comes first. Returns 1 at the deadline.
wait_retry() {
  local until=$(( $(date +%s) + RETRY_MIN * 60 ))
  [ "$until" -gt "$deadline" ] && until=$deadline
  log "waiting until $(TZ=Asia/Kolkata date -d "@$until" '+%T IST')"
  while [ "$(date +%s)" -lt "$until" ]; do sleep 60; done
  ! past_deadline
}

log "=== start (pid $$), stops at $(TZ=Asia/Kolkata date -d "@$deadline" '+%F %T IST') ==="

# ---- 1. model (c) -------------------------------------------------------------
model_c_done=0
while ! past_deadline; do
  log "model (c): running llm_eval"
  out=$(cd "$REPO/services/ml-service" && "$UV" run python -m ml_service.llm_eval 2>&1)
  status=$(grep -E "^\(c\) Groq zero-shot" <<<"$out" | tail -1)
  log "model (c): ${status:-no status line (see below)}"
  [ -z "$status" ] && log "$(tail -5 <<<"$out")"
  if grep -q "complete, 500/500" <<<"$status"; then
    model_c_done=1
    log "model (c): DONE"
    grep -E "^\|" <<<"$out" >> "$LOG"
    break
  fi
  wait_retry || break
done

# ---- 2. scorecard cache fill ----------------------------------------------------
fill_done=0
if [ "$model_c_done" = 1 ]; then
  while ! past_deadline; do
    log "cache fill: running scorecard --fill --max-live-calls $MAX_LIVE_CALLS"
    out=$(cd "$REPO/eval" && "$UV" run python -m riq_eval.scorecard --fill --max-live-calls "$MAX_LIVE_CALLS" 2>&1)
    code=$?
    log "cache fill: exit $code; $(grep -E "^Run: " <<<"$out" | tail -1)"
    grep -E "^STOPPED|INVALID RUN" <<<"$out" | head -2 | while read -r line; do log "  $line"; done
    if [ "$code" = 0 ]; then
      fill_done=1
      log "cache fill: DONE (valid run, no cache misses)"
      break
    fi
    [ "$code" != 2 ] && log "$(tail -5 <<<"$out")"
    wait_retry || break
  done
fi

cached=$(wc -l < "$REPO/eval/cache/llm_answers.jsonl" 2>/dev/null || echo 0)
answered=$(wc -l < "$REPO/services/ml-service/artifacts/llm_cache/qwen__qwen3.8-27b.jsonl" 2>/dev/null || echo 0)
log "=== end: model_c_done=$model_c_done ($answered/500 cached answers) fill_done=$fill_done ($cached cached second opinions) ==="
