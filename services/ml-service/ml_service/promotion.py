"""Promotion gate for the registered classifier: a new version gets the `champion` alias only if
it beats the current champion on macro-F1 AND no category's F1 drops by more than a threshold.

    uv run python -m ml_service.promotion check  --version 7     # decide + move the alias (exit 0 / 4)
    uv run python -m ml_service.promotion check  --version 7 --dry-run
    uv run python -m ml_service.promotion status                  # champion + every version's verdict

Why per category: macro-F1 can rise while one small category (say, Fair Practices Code) collapses;
a bank would rather keep the old model than silently stop routing those complaints well.

Metrics come from the version's training run: `test_macro_f1` and `test_f1.<label>` (written by
`log_eval`, which train.py calls). Rules: config/promotion_rules.yaml. Each verdict is recorded on
the version as tags (`promotion`, `promotion_reasons`, `compared_with`), so the registry is the
audit trail. Store: same SQLite store as training, or MLFLOW_TRACKING_URI.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import dataclass, field

import yaml
from sklearn.metrics import f1_score

from ml_service.quality import REPO, tracking_uri

RULES = REPO / "config" / "promotion_rules.yaml"
PER_CLASS = "test_f1."
REJECT_EXIT = 4


def rules() -> dict:
    return yaml.safe_load(RULES.read_text(encoding="utf-8"))


def per_class_f1(y_true: Sequence[str], y_pred: Sequence[str]) -> dict[str, float]:
    labels = sorted(set(y_true) | set(y_pred))
    scores = f1_score(y_true, y_pred, labels=labels, average=None, zero_division=0)
    return {label: float(s) for label, s in zip(labels, scores, strict=True)}


def metric_key(label: str) -> str:
    """MLflow metric names allow letters, digits, _ - . / and spaces; map anything else to _."""
    return PER_CLASS + "".join(ch if ch.isalnum() or ch in "_-. /" else "_" for ch in label)


def eval_metrics(y_true: Sequence[str], y_pred: Sequence[str]) -> dict[str, float]:
    """Macro-F1 exactly as train.py computes it (sklearn macro over all labels seen) + per category."""
    per = per_class_f1(y_true, y_pred)
    return {"test_macro_f1": sum(per.values()) / len(per)} | {metric_key(k): v for k, v in per.items()}


def log_eval(y_true: Sequence[str], y_pred: Sequence[str]) -> dict[str, float]:
    """Log macro-F1 + per-category F1 in the active MLflow run."""
    import mlflow

    metrics = eval_metrics(y_true, y_pred)
    mlflow.log_metrics(metrics)
    return metrics


@dataclass
class Decision:
    promote: bool
    reasons: list[str] = field(default_factory=list)


def decide(candidate: dict[str, float], champion: dict[str, float] | None, r: dict | None = None) -> Decision:
    """Pure rule. Both dicts hold the run metrics (test_macro_f1 + test_f1.<label>)."""
    r = r or rules()
    metric, gain, drop = r["metric"], float(r["min_macro_f1_gain"]), float(r["max_category_drop"])
    if metric not in candidate:
        return Decision(False, [f"candidate has no {metric}"])
    if not any(k.startswith(PER_CLASS) for k in candidate):
        return Decision(False, ["candidate has no per-category F1 (test_f1.*); re-run its evaluation"])
    if champion is None:
        return Decision(True, ["no current champion"])
    reasons, ok = [], True
    now, before = candidate[metric], champion.get(metric, 0.0)
    if now - before > gain:
        reasons.append(f"{metric} {before:.4f} -> {now:.4f} (+{now - before:.4f})")
    else:
        ok = False
        reasons.append(f"{metric} {before:.4f} -> {now:.4f}: not better by more than {gain}")
    for key in sorted(k for k in champion if k.startswith(PER_CLASS)):
        fell = champion[key] - candidate.get(key, 0.0)
        if fell > drop:
            ok = False
            reasons.append(f"{key.removeprefix(PER_CLASS)} F1 {champion[key]:.4f} -> "
                           f"{candidate.get(key, 0.0):.4f} (drop {fell:.4f} > {drop})")
    return Decision(ok, reasons)


# ---------- registry ----------


def _client():
    import mlflow

    mlflow.set_tracking_uri(tracking_uri())
    return mlflow.MlflowClient()


def version_metrics(client, name: str, version: str) -> dict[str, float]:
    mv = client.get_model_version(name, str(version))
    return dict(client.get_run(mv.run_id).data.metrics) if mv.run_id else {}


def champion_version(client, name: str, alias: str) -> str | None:
    try:
        return str(client.get_model_version_by_alias(name, alias).version)
    except Exception:  # noqa: BLE001  (MlflowException when the alias is not set)
        return None


def check(name: str, version: str, dry_run: bool = False) -> tuple[Decision, str | None]:
    r = rules()
    client = _client()
    current = champion_version(client, name, r["alias"])
    if current == str(version):
        return Decision(True, [f"version {version} already {r['alias']}"]), current
    champ = version_metrics(client, name, current) if current else None
    d = decide(version_metrics(client, name, version), champ, r)
    if not dry_run:
        client.set_model_version_tag(name, str(version), "promotion", "promoted" if d.promote else "rejected")
        client.set_model_version_tag(name, str(version), "promotion_reasons", "; ".join(d.reasons)[:4000])
        client.set_model_version_tag(name, str(version), "compared_with", current or "none")
        if d.promote:
            client.set_registered_model_alias(name, r["alias"], str(version))
    return d, current


def status(name: str) -> dict:
    r = rules()
    client = _client()
    versions = sorted(client.search_model_versions(f"name='{name}'"), key=lambda v: int(v.version))
    return {"champion": champion_version(client, name, r["alias"]),
            "versions": [{"version": str(v.version), "promotion": v.tags.get("promotion", "unchecked"),
                          "reasons": v.tags.get("promotion_reasons", "")} for v in versions]}


def main(argv: list[str] | None = None) -> int:
    from ml_service.tracking import REGISTERED_NAME

    p = argparse.ArgumentParser(prog="ml_service.promotion")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--version", required=True)
    c.add_argument("--name", default=REGISTERED_NAME)
    c.add_argument("--dry-run", action="store_true")
    s = sub.add_parser("status")
    s.add_argument("--name", default=REGISTERED_NAME)
    a = p.parse_args(argv)
    if a.cmd == "status":
        print(json.dumps(status(a.name), indent=2))
        return 0
    d, current = check(a.name, a.version, a.dry_run)
    verdict = "PROMOTED" if d.promote else "REJECTED"
    print(f"{verdict}: {a.name} v{a.version} vs champion {current or 'none'}"
          f"{' (dry run)' if a.dry_run else ''}")
    for line in d.reasons:
        print(f"  - {line}")
    return 0 if d.promote else REJECT_EXIT


if __name__ == "__main__":
    sys.exit(main())
