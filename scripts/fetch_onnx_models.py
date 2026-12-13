"""Build the model folder for ML_BACKEND=onnx: download the pinned ONNX files and convert
the registered classifier to NumPy arrays. Used by Dockerfile.render and for local runs.

    cd services/pipeline-worker
    uv run --extra onnx python ../../scripts/fetch_onnx_models.py ../../data/onnx

Then: ML_BACKEND=onnx ONNX_MODEL_DIR=<that folder>. Needs scikit-learn and joblib (build
time only). The classifier comes from scripts/fetch_model.sh's download, or, when that is
missing, straight from the GitHub release; both are checked against their SHA-256 pin.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ONNX_PIN = ROOT / "config" / "onnx_models.sha256"
CLASSIFIER_PIN = ROOT / "config" / "classifier_model.sha256"
ARTIFACTS = ROOT / "services" / "ml-service" / "artifacts"


def download(url: str, want: str) -> bytes:
    with urllib.request.urlopen(url, timeout=300) as response:  # noqa: S310 - https URLs from this file
        data = response.read()
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        raise SystemExit(f"SHA-256 mismatch for {url}: got {got}, want {want}")
    return data


def externalise(source: Path, target: Path) -> None:
    """Rewrite a model with its weights in a separate file, which ONNX Runtime memory-maps
    instead of copying: about 70 MB less per model, same outputs. ORT writes it itself."""
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_BASIC  # hardware independent
    options.optimized_model_filepath = str(target)
    options.add_session_config_entry("session.optimized_model_external_initializers_file_name",
                                     f"{target.stem}.data")
    options.add_session_config_entry("session.optimized_model_external_initializers_min_size_in_bytes", "1024")
    ort.InferenceSession(str(source), options, providers=["CPUExecutionProvider"])


def fetch_onnx(out: Path) -> None:
    for line in ONNX_PIN.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        sha, target, repo, revision, file = line.split()
        path = out / target
        done = path.with_name(path.name + ".sha256")  # pin of the download this file was made from
        if path.is_file() and done.is_file() and done.read_text(encoding="utf-8") == sha:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        data = download(f"https://huggingface.co/{repo}/resolve/{revision}/{file}", sha)
        if path.suffix == ".onnx":
            source = path.with_name("download.onnx")
            source.write_bytes(data)
            path.with_suffix(".data").unlink(missing_ok=True)  # ORT appends to an existing file
            externalise(source, path)
            source.unlink()
        else:
            path.write_bytes(data)
        done.write_text(sha, encoding="utf-8")
        print(f"verified {target}")


def classifier_joblib(out: Path) -> Path:
    """The registered model's model.joblib, downloading the pinned release if needed."""
    first, second = CLASSIFIER_PIN.read_text(encoding="utf-8").splitlines()[:2]
    sha, name = first.split()
    relative = second.removeprefix("path=")
    local = ARTIFACTS / relative / "artifacts" / "model.joblib"
    if local.is_file():
        return local
    tag = name.removeprefix("resolveiq-").removesuffix(".tar.gz")
    repo = os.environ.get("REPO_SLUG") or "Sasanksurya/resolveiq"
    archive = download(f"https://github.com/{repo}/releases/download/{tag}/{name}", sha)
    unpacked = out / "download"
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(unpacked, filter="data")
    return unpacked / relative / "artifacts" / "model.joblib"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path, help="folder to write (ONNX_MODEL_DIR)")
    args = parser.parse_args()
    import joblib
    from riq_pipeline.onnx_ml import export_classifier

    args.out.mkdir(parents=True, exist_ok=True)
    fetch_onnx(args.out)
    # joblib is pickle: only ever load our own model, whose archive was checked above.
    export_classifier(joblib.load(classifier_joblib(args.out)), args.out / "classifier")
    print(f"ONNX_MODEL_DIR={args.out.resolve()}")


if __name__ == "__main__":
    main()
