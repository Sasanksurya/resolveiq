"""Stage 8 gate helper (runs in ml-service's venv): the classifier promotion gate on a scratch registry.

Registers three versions of a tiny model, each with metrics computed by promotion.eval_metrics from
predictions on the same 300 labels: v1 baseline, v2 better everywhere, v3 better macro-F1 but one
category collapses. Then runs the real CLI (`promotion check`) on each and prints the status as JSON.
MLFLOW_TRACKING_URI must point at a scratch store.
"""

from __future__ import annotations

import json
import random

import mlflow
import mlflow.pyfunc
from ml_service import promotion

NAME = "resolveiq-complaint-classifier-gate"
LABELS = ["Checking or savings account", "Credit card", "Debt collection", "Mortgage", "Student loan"]


class Echo(mlflow.pyfunc.PythonModel):
    def predict(self, context, model_input, params=None):
        return list(model_input)


def predictions(truth: list[str], wrong: dict[str, float], seed: int) -> list[str]:
    rng = random.Random(seed)
    return [rng.choice([x for x in LABELS if x != t]) if rng.random() < wrong.get(t, 0) else t for t in truth]


def register(truth: list[str], wrong: dict[str, float], seed: int) -> str:
    with mlflow.start_run():
        promotion.log_eval(truth, predictions(truth, wrong, seed))
        info = mlflow.pyfunc.log_model(name="model", python_model=Echo(), registered_model_name=NAME)
    return str(info.registered_model_version)


def main() -> None:
    mlflow.set_experiment("gate8-promotion")
    truth = [LABELS[i % len(LABELS)] for i in range(300)]
    base = dict.fromkeys(LABELS, 0.25)
    versions = [register(truth, base, 1),
                register(truth, dict.fromkeys(LABELS, 0.15), 2),
                register(truth, dict.fromkeys(LABELS, 0.0) | {"Student loan": 0.3}, 3)]
    codes = [promotion.main(["check", "--version", v, "--name", NAME]) for v in versions]
    print("GATE_JSON " + json.dumps({"codes": codes, **promotion.status(NAME)}))


if __name__ == "__main__":
    main()
