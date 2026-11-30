"""Check that docs/governance/ matches the code. Exit 1 on any mismatch.

    cd services/pipeline-worker && uv run python ../../scripts/check_governance.py

Facts are read from the code, not from the documents:
  * every governance document exists
  * prompt card: each prompt id@version in config/prompts is listed, with the right version
  * PII: every entity in redact.ENTITIES is listed in data-and-pii.md
  * audit trail: every audit action the code writes is listed in audit-trail.md
  * human-in-the-loop: the roles (auth.ROLES) and the decision endpoints are listed
  * flags and thresholds: env flags exist in .env.example; the confidence threshold default matches
  * model card: the registered model version matches the deployed one (Helm values / chart)
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GOV = REPO / "docs" / "governance"
DOCS = ["README.md", "model-card-classifier.md", "model-card-llm.md", "data-and-pii.md", "audit-trail.md",
        "human-in-the-loop.md", "risk-register.md"]


def read(rel: str) -> str:
    return (REPO / rel).read_text(encoding="utf-8")


def const(rel: str, name: str):
    """A module-level constant, read with ast (no imports of heavy code)."""
    for node in ast.parse(read(rel)).body:
        targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
        if any(isinstance(t, ast.Name) and t.id == name for t in targets):
            return ast.literal_eval(node.value)
    raise KeyError(f"{name} not found in {rel}")


def audit_actions() -> set[str]:
    actions = set()
    for rel in ("services/pipeline-worker/riq_pipeline/graph.py", "services/gateway-api/app/runner.py"):
        actions |= set(re.findall(r'record\([^,]+, "([a-z_]+)"', read(rel)))
    actions |= set(re.findall(r'_audit\(conn, case_id, [^,]+, "([a-z_]+)"', read("services/gateway-api/app/db.py")))
    actions |= const("services/gateway-api/app/db.py", "STATUS_ACTIONS")  # status changes are recorded by name
    return actions


def checks() -> list[tuple[str, bool, str]]:
    sys.path.insert(0, str(REPO / "services" / "pipeline-worker"))
    from riq_pipeline.prompts import all_prompts

    out: list[tuple[str, bool, str]] = []
    missing = [d for d in DOCS if not (GOV / d).exists()]
    out.append(("all governance documents exist", not missing, f"missing: {missing}" if missing else f"{len(DOCS)} files"))
    if missing:
        return out
    doc = {d: (GOV / d).read_text(encoding="utf-8") for d in DOCS}

    bad = [p.tag for p in all_prompts().values()
           if not re.search(rf"`{p.id}`\s*\|\s*\*\*v{p.version}\*\*", doc["model-card-llm.md"])]
    out.append(("prompt card lists every prompt at its current version", not bad,
                f"wrong/missing: {bad}" if bad else ", ".join(p.tag for p in all_prompts().values())))

    entities = const("services/pipeline-worker/riq_pipeline/redact.py", "ENTITIES")
    bad = [e for e in entities if f"`{e}`" not in doc["data-and-pii.md"]]
    out.append(("PII doc lists every redacted entity", not bad, f"missing: {bad}" if bad else f"{len(entities)} entities"))

    actions = audit_actions()
    bad = sorted(a for a in actions if f"`{a}`" not in doc["audit-trail.md"])
    out.append(("audit-trail doc lists every action the code records", not bad,
                f"missing: {bad}" if bad else f"{len(actions)} actions"))

    roles = const("services/gateway-api/app/auth.py", "ROLES")
    endpoints = re.findall(r'@app\.post\("(/v1/cases/\{case_id\}/\w+)"', read("services/gateway-api/app/main.py"))
    hitl = doc["human-in-the-loop.md"].replace("{id}", "{case_id}")
    bad = [r for r in roles if f"`{r}`" not in hitl] + [e for e in endpoints if e not in hitl]
    out.append(("HITL policy names the roles and every decision endpoint", not bad,
                f"missing: {bad}" if bad else f"roles {list(roles)}, {len(endpoints)} endpoints"))

    env = read(".env.example")
    flags = ["NOTIFY_MODE", "ALLOWED_EMAILS", "SHADOW_MODE", "LLM_PROVIDER", "LANGFUSE_ENABLED",
             "CLASSIFIER_CONFIDENCE_THRESHOLD", "WEBHOOK_SECRET", "DEDUP_HASH_KEY"]
    all_docs = "\n".join(doc.values())
    bad = [f for f in flags if not re.search(rf"^{f}=", env, re.M)] + [f for f in flags if f"`{f}" not in all_docs]
    threshold = const("services/pipeline-worker/riq_pipeline/classify.py", "DEFAULT_THRESHOLD")
    if f"**{threshold}**" not in doc["model-card-classifier.md"]:
        bad.append(f"threshold {threshold}")
    out.append(("flags exist in .env.example and docs; threshold matches code", not bad,
                f"problems: {bad}" if bad else f"{len(flags)} flags, threshold {threshold}"))

    deployed = re.search(r'CLASSIFIER_MODEL_VERSION, value: "(\d+)"', read("deploy/helm/resolveiq/templates/ml-service.yaml"))
    ok = bool(deployed) and f"**version {deployed.group(1)}**" in doc["model-card-classifier.md"]
    out.append(("model card version = deployed classifier version", ok,
                f"chart deploys v{deployed.group(1) if deployed else '?'}"))
    return out


def main() -> int:
    results = checks()
    for name, ok, detail in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}")
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
