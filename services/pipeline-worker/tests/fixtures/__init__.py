"""Shared test fixtures: 20 synthetic Indian-style complaints (complaints.yaml)."""

from functools import lru_cache
from pathlib import Path

import yaml

PATH = Path(__file__).with_name("complaints.yaml")


@lru_cache(maxsize=1)
def complaints() -> list[dict]:
    return yaml.safe_load(PATH.read_text(encoding="utf-8"))


def complaint(complaint_id: str) -> dict:
    return next(c for c in complaints() if c["id"] == complaint_id)
