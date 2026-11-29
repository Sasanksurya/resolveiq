import numpy as np

from ml_service import models
from ml_service.models import Encoder


class FakeModel:
    """Embeds text i as [len(text), 1.0]; records the chunk sizes it was given."""

    def __init__(self) -> None:
        self.calls: list[int] = []

    def get_sentence_embedding_dimension(self) -> int:
        return 2

    def encode(self, texts, **_) -> np.ndarray:
        self.calls.append(len(texts))
        return np.array([[len(t), 1.0] for t in texts], dtype=np.float32)


def _encoder(tmp_path) -> tuple[Encoder, FakeModel]:
    enc, fake = Encoder(cache_dir=tmp_path), FakeModel()
    enc._model = fake
    return enc, fake


def test_encode_in_chunks_and_cache(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(models, "CHUNK_SIZE", 4)
    enc, fake = _encoder(tmp_path)
    texts = ["x" * i for i in range(10)]

    vecs = enc.encode(texts, "unit")
    assert fake.calls == [4, 4, 2]
    assert vecs[:, 0].tolist() == list(range(10))
    assert (tmp_path / "unit.npy").exists() and not (tmp_path / "unit.partial.npy").exists()

    again = enc.encode(texts, "unit")  # served from cache, no new model calls
    assert fake.calls == [4, 4, 2]
    np.testing.assert_array_equal(again, vecs)


def test_encode_truncates_long_texts(tmp_path) -> None:
    enc, _ = _encoder(tmp_path)
    vecs = enc.encode(["a" * (models.MAX_CHARS + 500)])
    assert vecs[0, 0] == models.MAX_CHARS
