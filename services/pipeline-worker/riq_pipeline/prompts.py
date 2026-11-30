"""Versioned prompts: config/prompts/<id>.md (front matter + template) and a lock file.

    uv run python -m riq_pipeline.prompts            # list prompts, check the lock (exit 1 on a problem)
    uv run python -m riq_pipeline.prompts --lock     # record the current versions in the lock

Each prompt file has `id`, `version`, `used_by`, `variables`, `description` and the template
(everything after the closing `---`, minus the file's final newline). The lock
(config/prompts/prompts.lock.json) keeps the SHA-256 of every version ever locked, so:
  * text changed but `version` not bumped  -> lock problem (CI test fails)
  * new version not yet locked             -> lock problem until `--lock` is run
The lock is the prompt version history; git keeps the old texts.

render() returns a PromptText: a str (so the LLM call and the eval cache key see exactly
the same text as before) that also carries prompt_id / prompt_version / prompt_sha for logs.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import yaml

PROMPTS_DIR = Path(os.environ.get("PROMPTS_DIR") or Path(__file__).resolve().parents[3] / "config" / "prompts")
LOCK_NAME = "prompts.lock.json"


class PromptText(str):
    """The rendered prompt text, tagged with where it came from."""

    prompt_id: str
    prompt_version: int
    prompt_sha: str

    def __new__(cls, text: str, prompt: Prompt) -> PromptText:
        obj = super().__new__(cls, text)
        obj.prompt_id, obj.prompt_version, obj.prompt_sha = prompt.id, prompt.version, prompt.sha256[:12]
        return obj


@dataclass(frozen=True)
class Prompt:
    id: str
    version: int
    template: str
    variables: tuple[str, ...]
    used_by: str
    description: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.template.encode()).hexdigest()

    @property
    def tag(self) -> str:
        return f"{self.id}@v{self.version}"

    def render(self, **values: str) -> PromptText:
        missing = set(self.variables) - set(values)
        if missing:
            raise KeyError(f"{self.tag}: missing variables {sorted(missing)}")
        return PromptText(self.template.format(**values) if self.variables else self.template, self)


def parse(path: Path) -> Prompt:
    raw = path.read_text(encoding="utf-8")
    if not raw.startswith("---\n"):
        raise ValueError(f"{path.name}: missing front matter")
    head, _, body = raw[4:].partition("\n---\n")
    meta = yaml.safe_load(head) or {}
    if meta.get("id") != path.stem:
        raise ValueError(f"{path.name}: id {meta.get('id')!r} must match the file name")
    return Prompt(id=meta["id"], version=int(meta["version"]), template=body.removesuffix("\n"),
                  variables=tuple(meta.get("variables") or ()), used_by=meta.get("used_by", ""),
                  description=meta.get("description", ""))


def all_prompts(directory: Path | None = None) -> dict[str, Prompt]:
    directory = directory or PROMPTS_DIR
    return {p.stem: parse(p) for p in sorted(directory.glob("*.md"))}


@cache
def load(prompt_id: str) -> Prompt:
    path = PROMPTS_DIR / f"{prompt_id}.md"
    if not path.exists():
        raise KeyError(f"no prompt {prompt_id!r} in {PROMPTS_DIR}")
    return parse(path)


def read_lock(directory: Path | None = None) -> dict[str, dict[str, str]]:
    path = (directory or PROMPTS_DIR) / LOCK_NAME
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def lock_problems(directory: Path | None = None) -> list[str]:
    lock, problems = read_lock(directory), []
    for pid, prompt in all_prompts(directory).items():
        versions = lock.get(pid, {})
        locked = versions.get(str(prompt.version))
        if locked is None:
            problems.append(f"{prompt.tag} is not in {LOCK_NAME}: run `python -m riq_pipeline.prompts --lock`")
        elif locked != prompt.sha256:
            problems.append(f"{prompt.tag}: the text changed but the version did not; bump `version` "
                            "(the eval cache and the history depend on it)")
        if versions and prompt.version < max(int(v) for v in versions):
            problems.append(f"{prompt.tag}: version went backwards (lock has v{max(int(v) for v in versions)})")
    return problems


def write_lock(directory: Path | None = None) -> dict:
    directory = directory or PROMPTS_DIR
    lock = read_lock(directory)
    for pid, prompt in all_prompts(directory).items():
        old = lock.setdefault(pid, {}).get(str(prompt.version))
        if old is not None and old != prompt.sha256:
            raise SystemExit(f"{prompt.tag} is already locked with different text: bump its version first")
        lock[pid][str(prompt.version)] = prompt.sha256
    (directory / LOCK_NAME).write_text(json.dumps(lock, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return lock


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--lock"]:
        write_lock()
    for prompt in all_prompts().values():
        print(f"{prompt.tag:34} sha {prompt.sha256[:12]}  {prompt.used_by}")
    problems = lock_problems()
    for p in problems:
        print("PROBLEM:", p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
