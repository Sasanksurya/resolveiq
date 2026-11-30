"""Publish the classifier and the golden test set to Hugging Face (free account, public repos).

    scripts/publish_hf.sh <hf-username>              # needs HF_TOKEN (a write token) in the env or .env
    scripts/publish_hf.sh <hf-username> --dry-run    # stage the files + cards locally, no network

Two repos:
- model   <user>/resolveiq-complaint-classifier : the registered MLflow model (TF-IDF + logistic
          regression, CFPB product labels), its pinned SHA-256, and a model card.
- dataset <user>/resolveiq-golden               : eval/golden/golden.jsonl (300 simulated complaints with
          code-derived answers) and a dataset card.

The model comes from services/ml-service/artifacts/<path in config/classifier_model.sha256>; run
scripts/fetch_model.sh first if it isn't there (it verifies the SHA-256). The model card is the
governance one (docs/governance/), so the Hub shows what the repo says. Uses huggingface_hub, which
ml-service already has (via sentence-transformers): no new dependency.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PIN = REPO / "config" / "classifier_model.sha256"
GOLDEN = REPO / "eval" / "golden"
MODEL_NAME, DATASET_NAME = "resolveiq-complaint-classifier", "resolveiq-golden"


def model_dir() -> Path:
    rel = next(line.removeprefix("path=") for line in PIN.read_text().splitlines() if line.startswith("path="))
    return REPO / "services" / "ml-service" / "artifacts" / rel


def governance_card() -> str:
    cards = sorted((REPO / "docs" / "governance").glob("model*card*.md"))
    return cards[0].read_text(encoding="utf-8") if cards else ""


def model_card(user: str) -> str:
    sha = PIN.read_text().split()[0]
    return f"""---
license: mit
library_name: mlflow
pipeline_tag: text-classification
language: [en]
tags: [banking, complaints, cfpb, sklearn, resolveiq]
datasets: [{user}/{DATASET_NAME}]
---

# ResolveIQ complaint classifier

TF-IDF + logistic regression saved as an MLflow pyfunc model. Input: complaint text; output: CFPB
product label, which ResolveIQ maps to an RBI complaint category (`config/category_map.yaml`).
Trained on a public CFPB complaint snapshot (see the project README). Same file as the GitHub
Release asset, SHA-256 `{sha}` (pinned in `config/classifier_model.sha256`).

```python
import mlflow
from huggingface_hub import snapshot_download
model = mlflow.pyfunc.load_model(snapshot_download("{user}/{MODEL_NAME}") + "/model")
model.predict(["My card was charged twice for one purchase"])
```

English only: Hinglish and Telugu-English complaints are handled by ResolveIQ's keyword rules and
an LLM second opinion, not by this model.

{governance_card()}
"""


def dataset_card(user: str) -> str:
    readme = (GOLDEN / "README.md").read_text(encoding="utf-8")
    return f"""---
license: mit
task_categories: [text-classification]
language: [en, hi, te]
tags: [banking, complaints, synthetic, evaluation, india, code-mixed]
size_categories: [n<1K]
configs:
  - config_name: default
    data_files: golden.jsonl
---

Simulated data: no real customers. Used by the model at {user}/{MODEL_NAME} and by ResolveIQ's
scorecard.

{readme}
"""


def stage(user: str, out: Path, require_model: bool) -> dict[str, Path]:
    shutil.rmtree(out, ignore_errors=True)
    model, data = out / "model", out / "dataset"
    data.mkdir(parents=True)
    shutil.copy(GOLDEN / "golden.jsonl", data / "golden.jsonl")
    (data / "README.md").write_text(dataset_card(user), encoding="utf-8")
    src = model_dir()
    if (src / "MLmodel").exists():
        shutil.copytree(src, model / "model")
    elif require_model:
        sys.exit(f"no model at {src}: run scripts/fetch_model.sh first")
    model.mkdir(exist_ok=True)
    shutil.copy(PIN, model / PIN.name)
    (model / "README.md").write_text(model_card(user), encoding="utf-8")
    return {"model": model, "dataset": data}


def upload(user: str, staged: dict[str, Path], token: str) -> list[str]:
    from huggingface_hub import HfApi

    api, urls = HfApi(token=token), []
    for kind, name in (("model", MODEL_NAME), ("dataset", DATASET_NAME)):
        repo_id = f"{user}/{name}"
        api.create_repo(repo_id, repo_type=kind, exist_ok=True)
        api.upload_folder(repo_id=repo_id, repo_type=kind, folder_path=str(staged[kind]),
                          commit_message="Publish from ResolveIQ (scripts/publish_hf.py)")
        urls.append(f"https://huggingface.co/{'datasets/' if kind == 'dataset' else ''}{repo_id}")
    return urls


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("user", help="your Hugging Face username (or organisation)")
    p.add_argument("--dry-run", action="store_true", help="stage files and cards only, no upload")
    p.add_argument("--out", type=Path, default=REPO / "services" / "ml-service" / "artifacts" / "hf-staging")
    a = p.parse_args(argv)
    staged = stage(a.user, a.out, require_model=not a.dry_run)
    files = sorted(str(f.relative_to(a.out)) for f in a.out.rglob("*") if f.is_file())
    print(f"staged {len(files)} files under {a.out}")
    if a.dry_run:
        for f in files[:20]:
            print("  ", f)
        return 0
    try:
        from dotenv import load_dotenv

        load_dotenv(REPO / ".env")
    except ImportError:
        pass
    token = os.environ.get("HF_TOKEN", "").strip()
    if not token:
        sys.exit("HF_TOKEN is not set: create a write token at https://huggingface.co/settings/tokens")
    for url in upload(a.user, staged, token):
        print("published", url)
    return 0


if __name__ == "__main__":
    sys.exit(main())
