"""ML_BACKEND=onnx: the NumPy classifier must give scikit-learn's answers, and failures
must look like an ml-service failure so the pipeline degrades the same way."""

import numpy as np
import pytest
from riq_pipeline.ml_client import MLClient, MLServiceError
from riq_pipeline.onnx_ml import Classifier, LocalML, export_classifier, mean_pool, terms
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline

PRODUCTS = ["Credit card", "Mortgage", "Student loan"]
TRAIN = {"Credit card": ["my credit card was charged twice", "card annual fee charged again", "credit card statement wrong"],
         "Mortgage": ["mortgage escrow payment lost", "home loan mortgage rate changed", "mortgage servicer café fee"],
         "Student loan": ["student loan servicer ignored me", "student loan payment not applied", "my student loan balance"]}
QUERIES = ["I was charged twice on my credit card", "Mortgage payment at the CAFÉ was lost, lost, lost",
           "naïve student-loan question ₹12,000", "zzzz unknown words only", ""]


@pytest.fixture(scope="module")
def fitted() -> Pipeline:
    texts = [t for label in PRODUCTS for t in TRAIN[label]]
    labels = [label for label in PRODUCTS for _ in TRAIN[label]]
    return Pipeline([("tfidf", TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True, strip_accents="unicode")),
                     ("lr", LogisticRegression(C=4.0, class_weight="balanced"))]).fit(texts, labels)


def test_numpy_classifier_matches_scikit_learn(fitted, tmp_path) -> None:
    export_classifier(fitted, tmp_path)
    ours = Classifier(tmp_path)
    assert ours.classes == list(fitted.classes_)
    for query in QUERIES:
        np.testing.assert_allclose(ours.predict_proba(query), fitted.predict_proba([query])[0], atol=1e-6,
                                   err_msg=query)


def test_terms_are_scikit_learns(fitted) -> None:
    analyse = fitted.named_steps["tfidf"].build_analyzer()
    for query in QUERIES:
        assert sorted(terms(query)) == sorted(analyse(query))


def test_export_refuses_a_model_it_cannot_reproduce(tmp_path) -> None:
    other = Pipeline([("tfidf", TfidfVectorizer()), ("lr", LogisticRegression())]).fit(["a a", "bb", "cc"], PRODUCTS)
    with pytest.raises(ValueError, match="does not reproduce"):
        export_classifier(other, tmp_path)


def test_local_classify_maps_to_rbi_categories(fitted, tmp_path) -> None:
    export_classifier(fitted, tmp_path / "classifier")
    out = LocalML(tmp_path, version="2").classify("my credit card was charged twice")
    assert (out.product, out.rbi_category, out.model_version) == ("Credit card", "CREDIT_CARD", "2")
    assert out.confidence == out.top[0].probability and len(out.top) == 3


def test_missing_models_raise_the_ml_service_error(tmp_path) -> None:
    ml = LocalML(tmp_path)
    for call in (lambda: ml.classify("x"), lambda: ml.embed(["x"]), lambda: ml.rerank("x", ["y"])):
        with pytest.raises(MLServiceError):
            call()


def test_mean_pool_ignores_padding_and_normalises() -> None:
    hidden = np.array([[[3.0, 0.0], [0.0, 4.0], [100.0, 100.0]]], dtype=np.float32)
    np.testing.assert_allclose(mean_pool(hidden, np.array([[1, 1, 0]])), [[0.6, 0.8]], rtol=1e-6)


def test_ml_backend_selects_the_client(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ML_BACKEND", "onnx")
    monkeypatch.setenv("ONNX_MODEL_DIR", str(tmp_path))
    assert isinstance(MLClient.from_env(), LocalML)
    monkeypatch.setenv("ML_BACKEND", "service")
    monkeypatch.setenv("ML_SERVICE_URL", "http://127.0.0.1:1")
    assert isinstance(MLClient.from_env(), MLClient)
    monkeypatch.setenv("ML_BACKEND", "torch")
    with pytest.raises(RuntimeError, match="ML_BACKEND"):
        MLClient.from_env()


def test_one_client_per_process_so_models_load_once(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("ML_BACKEND", "onnx")
    monkeypatch.setenv("ONNX_MODEL_DIR", str(tmp_path))
    assert MLClient.from_env() is MLClient.from_env()
