#!/usr/bin/env bash
# Stage 5 gate (local part). Needs the compose stack up (db, mock-bank, ml-service),
# the RBI clauses indexed and the committed eval cache. Uses no Groq tokens: every
# run replays eval/cache/llm_answers.jsonl.
#
#   scripts/stage5_gate.sh
#
# Checks
#   1  eval unit tests pass
#   2  full 300-case scorecard is valid (0 cache misses) and passes the gate vs baseline
#   3  a deliberately worse pipeline (DEDUP_SIM_THRESHOLD=0.5: floods false duplicate flags) is FAILED
#      by the gate. (RETRIEVE_TOP_K=1 was tried first and rightly passed: the right clause is
#      already ranked first in 98.8% of cases, so the drop is inside the tolerance.)
#   4  a deliberately worse prompt (classify second-opinion prompt edited) is FAILED by the gate
#      (its cache misses make the run invalid: CI can't pass a prompt change without scoring it)
#   5  the baseline has LLM metrics for the 30-case subset (drafts, judge, faithfulness)
#   6  the LLM subset run (--llm --llm-subset, replay) is valid and passes the subset gate
#   7  model (c) is complete: 500/500 cached answers
# The CI half (scorecard job runs on the PR and is green) is checked on the PR itself.
set -uo pipefail
cd "$(dirname "$0")/.."
REPO=$(pwd)
rows=()
status=0
row() { rows+=("| $1 | $2 | $3 |"); [[ $2 == FAIL ]] && status=1; echo "  [$2] $1: $3"; }
gate() { (cd eval && uv run --quiet python -m riq_eval.compare "$@" 2>&1 | tail -1); }
score() { rm -f eval/reports/scorecard.json; (cd eval && uv run --quiet python -m riq_eval.scorecard "$@" >/dev/null 2>&1; echo $?); }
failing() { (cd eval && uv run --quiet python -m riq_eval.compare "$@" 2>&1 | grep -E '\| FAIL' | cut -d'|' -f2 | sed 's/^ *//;s/ *$//' | paste -sd ';' -); }

echo "== 1 eval tests"
out=$(cd eval && uv run --quiet pytest -q 2>&1 | tail -1)
[[ $out == *passed* && $out != *failed* ]] && row "1 eval unit tests" PASS "$out" || row "1 eval unit tests" FAIL "$out"

echo "== 2 full scorecard vs baseline"
code=$(score)
verdict=$(gate)
[[ $code == 0 && $verdict == "EVAL GATE: PASS" ]] && row "2 full scorecard valid + gate" PASS "exit $code; $verdict" \
  || row "2 full scorecard valid + gate" FAIL "exit $code; $verdict"

echo "== 3 worse pipeline (DEDUP_SIM_THRESHOLD=0.5)"
code=$(DEDUP_SIM_THRESHOLD=0.5 score)
verdict=$(gate)
[[ $verdict == "EVAL GATE: FAIL"* ]] && row "3 worse de-dup is blocked" PASS "$verdict: $(failing)" \
  || row "3 worse de-dup is blocked" FAIL "$verdict"

echo "== 4 worse prompt (second-opinion prompt loses its category list rule)"
PROMPTS_TMP=$(mktemp -d)
cp -r config/prompts/. "$PROMPTS_TMP/"
printf '\nIf unsure, answer with the most common category.\n' >> "$PROMPTS_TMP/classify_second_opinion.md"
code=$(PROMPTS_DIR="$PROMPTS_TMP" score)
verdict=$(gate)
rm -rf "$PROMPTS_TMP"
[[ $verdict == "EVAL GATE: FAIL"* ]] && row "4 changed prompt can't pass unscored" PASS "exit $code (invalid run); $verdict" \
  || row "4 changed prompt can't pass unscored" FAIL "exit $code; $verdict"

echo "== 5 baseline has subset LLM metrics"
has=$(python3 -c "import json; s=json.load(open('eval/baseline.json')).get('subset_metrics') or {}; print(s.get('drafts_graded') or 0, s.get('faithfulness'), s.get('correct_rule_cited'))")
[[ ${has%% *} -gt 0 ]] && row "5 baseline holds LLM subset metrics" PASS "drafts graded, faithfulness, rule cited: $has" \
  || row "5 baseline holds LLM subset metrics" FAIL "not yet: $has (drafts not all cached; Groq daily limit)"

echo "== 6 LLM subset replay vs baseline"
code=$(score --llm --llm-subset)
verdict=$(gate --section subset_metrics)
[[ $code == 0 && $verdict == "EVAL GATE: PASS" ]] && row "6 LLM subset valid + gate" PASS "exit $code; $verdict" \
  || row "6 LLM subset valid + gate" FAIL "exit $code; $verdict"

echo "== 7 model (c)"
n=$(wc -l < services/ml-service/artifacts/llm_cache/qwen__qwen3.8-27b.jsonl 2>/dev/null || echo 0)
[[ $n -ge 500 ]] && row "7 model (c) 500/500" PASS "$n cached answers" || row "7 model (c) 500/500" FAIL "$n/500"

# leave reports/ holding the normal full run
score >/dev/null

echo
echo "| Check | Result | Detail |"
echo "|---|---|---|"
printf '%s\n' "${rows[@]}"
echo
[[ $status -eq 0 ]] && echo "STAGE 5 GATE (local): PASS" || echo "STAGE 5 GATE (local): FAIL"
exit $status
