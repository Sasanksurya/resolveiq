"""A deterministic, offline LLM for the Kubernetes cluster and demos (LLM_PROVIDER=mock).

It never makes a network call. For a Draft it copies the code-computed FACTS and the
clause ids out of the prompt context, exactly as a well-behaved model should, so the
draft still goes through the real guardrails. Any other schema (the classifier's second
opinion) gets a keyword answer: the first matching strong keyword (UPI, ATM, card, loan...),
else the RBI category whose description shares the most words with the complaint (no mistake
type: code's keyword rule decides that). Anything else raises LLMFailed.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime

from pydantic import BaseModel

from riq_pipeline.llm import LLMFailed, _log_attempt, estimate_tokens
from riq_pipeline.redact import RedactedText


def _section(context: str, start: str, end: str | None) -> object:
    body = context.split(start, 1)[1]
    body = body.split("\n", 1)[1]
    if end:
        body = body.split(end, 1)[0]
    return json.loads(body)


_STOPWORDS = {"and", "the", "for", "with", "their", "from", "was", "but", "not", "this", "that", "its"}


_STRONG = [(r"\bupi\b|\bimps\b|\bneft\b|mobile banking|net ?banking|wallet", "DIGITAL_BANKING"),
           (r"\batm\b|debit card", "ATM_DEBIT_CARD"), (r"credit card", "CREDIT_CARD"),
           (r"\bloan\b|\bemi\b", "LOANS_AND_ADVANCES")]


class MockLLM:
    name = "mock-llm"

    last_usage: dict | None = None

    def ask[M: BaseModel](self, system: str, complaint: RedactedText, schema: type[M], context: str = "") -> M:
        """Same logging as a real model (prompt version, tokens estimated from text length)."""
        started = time.monotonic()
        try:
            answer = self._answer(complaint, schema, context)
        except LLMFailed as exc:
            _log_attempt(self.name, 1, "call_failed", started, str(exc), system)
            raise
        self.last_usage = {"in": estimate_tokens(system + context + str(complaint)),
                           "out": estimate_tokens(answer.model_dump_json()), "estimated": True}
        _log_attempt(self.name, 1, "ok", started, system=system, usage=self.last_usage)
        return answer

    def _answer[M: BaseModel](self, complaint: RedactedText, schema: type[M], context: str) -> M:
        if schema.__name__ == "SecondOpinion":
            return self._second_opinion(complaint, schema)
        if schema.__name__ != "Draft" or "FACTS" not in context:
            raise LLMFailed(f"{self.name}: no canned answer for {schema.__name__}")
        facts = _section(context, "FACTS", "\n\nCLAUSES:")
        clauses = _section(context, "CLAUSES:", "\n\nYOUR PREVIOUS DRAFT")
        credit_by = facts["credit_by"]
        parts = [
            f"Dear Customer, thank you for writing to us about your transaction of {facts['transaction_date']}.",
            "We have checked our records and confirm that the money was not returned to you in time.",
            f"We will credit the refund of {facts['refund']}",
        ]
        if facts["compensation"] != "Rs 0.00":
            parts[-1] += f" and compensation of {facts['compensation']}, a total of {facts['total_to_credit']},"
        parts[-1] += f" to your account by {credit_by}."
        esc = next((c for c in clauses if "ESCALATION" in c["id"].upper()), None)
        if esc:
            parts.append(f"If you are not satisfied, you may escalate as described in {esc['document']}, "
                         f"paragraph {esc['paragraph']}.")
        parts.append("We apologise for the inconvenience caused.")
        return schema.model_validate({
            "body": " ".join(parts),
            "citations": [c["id"] for c in clauses][:5],
            "resolution_steps": [f"Credit {facts['total_to_credit']} by {credit_by}."],
            "deadline": datetime.strptime(credit_by, "%d %B %Y").date().isoformat(),
        })

    def _second_opinion[M: BaseModel](self, complaint: RedactedText, schema: type[M]) -> M:
        from riq_pipeline.classify import rbi_categories

        def terms(text: str) -> set[str]:
            return set(re.findall(r"[a-z]{3,}", text.lower())) - _STOPWORDS

        text = str(complaint).lower()
        categories = rbi_categories()
        for pattern, code in _STRONG:
            if code in categories and re.search(pattern, text):
                return schema.model_validate({"rbi_category": code, "claimed_issue": None,
                                              "reason": f"{self.name}: keyword /{pattern}/"})
        words = terms(text)
        scores = {code: len(words & terms(desc))
                  for code, desc in categories.items()}
        best = max(scores, key=lambda c: scores[c])  # ties: the first category in the map
        return schema.model_validate({"rbi_category": best, "claimed_issue": None,
                                      "reason": f"{self.name}: keyword overlap ({scores[best]} words)"})
