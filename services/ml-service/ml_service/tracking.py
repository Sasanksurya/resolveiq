"""MLflow setup and saving the chosen classifier as a registered model."""

from __future__ import annotations

from pathlib import Path

import joblib
import mlflow
import mlflow.pyfunc
import pandas as pd
from mlflow.models import infer_signature

from ml_service.data import SERVICE_ROOT
from ml_service.models import EmbeddingLGBM, TfidfLogReg

ARTIFACTS = SERVICE_ROOT / "artifacts"
TRACKING_URI = f"sqlite:///{ARTIFACTS / 'mlflow.db'}"
EXPERIMENT = "stage3-complaint-classifier"
REGISTERED_NAME = "resolveiq-complaint-classifier"


def setup() -> None:
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    mlflow.set_tracking_uri(TRACKING_URI)
    if mlflow.get_experiment_by_name(EXPERIMENT) is None:
        mlflow.create_experiment(EXPERIMENT, artifact_location=(ARTIFACTS / "mlruns").as_uri())
    mlflow.set_experiment(EXPERIMENT)


def as_texts(model_input) -> list[str]:
    """Accept a DataFrame with a `text` column, a Series, or a list of strings."""
    if isinstance(model_input, pd.DataFrame):
        column = "text" if "text" in model_input.columns else model_input.columns[0]
        return model_input[column].astype(str).tolist()
    return [str(t) for t in model_input]


class ComplaintClassifierPyfunc(mlflow.pyfunc.PythonModel):
    """Serving wrapper for either model: complaint text in, product label out.

    Why not MLflow's sklearn flavour: (1) MLflow 3 saves sklearn with skops by
    default, and skops stores each of the ~200k numpy ints in the TF-IDF
    vocabulary as its own zip entry, rescanning the zip each time, so the save
    never finishes; (2) pyfunc hands a list input to sklearn as a DataFrame,
    which TfidfVectorizer reads as column names. The model file is joblib
    (pickle): fine for our own model loaded by our own services.
    """

    def load_context(self, context) -> None:
        self.kind = context.model_config["kind"]
        self.model = joblib.load(context.artifacts["model"])
        if self.kind == "embedding_lgbm":
            from ml_service.models import Encoder

            self.encoder = Encoder(context.model_config["embed_model"])

    def predict(self, context, model_input, params=None):
        texts = as_texts(model_input)
        if self.kind == "embedding_lgbm":
            return list(self.model.predict(self.encoder.encode(texts)))
        return list(self.model.predict(texts))


def log_and_register(model: TfidfLogReg | EmbeddingLGBM, workdir: Path) -> str:
    """Log the model in the active run and register it. Returns the model URI."""
    path = workdir / "model.joblib"
    if isinstance(model, TfidfLogReg):
        joblib.dump(model.pipeline, path)
        config = {"kind": "tfidf_logreg"}
    else:
        joblib.dump(model.booster, path)
        config = {"kind": "embedding_lgbm", "embed_model": model.encoder.model_name}
    signature = infer_signature(
        pd.DataFrame({"text": ["My credit report shows an account I never opened."]}), ["Credit card"]
    )
    info = mlflow.pyfunc.log_model(
        name="model",
        python_model=ComplaintClassifierPyfunc(),
        artifacts={"model": str(path)},
        model_config=config,
        code_paths=[str(SERVICE_ROOT / "ml_service")],
        registered_model_name=REGISTERED_NAME,
        signature=signature,
    )
    return info.model_uri
