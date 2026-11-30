"""Which GitHub workflows would a change trigger? (pull_request path filters, read from .github/workflows)

    python3 scripts/prompt_change_triggers.py                    # files changed vs origin/main
    python3 scripts/prompt_change_triggers.py --base feat/x      # vs another ref
    python3 scripts/prompt_change_triggers.py config/prompts/draft_reply.md   # explicit files

Prints each workflow and whether it runs; exits 0. Glob rules follow GitHub's: `*` stays within
one folder, `**` crosses folders. A workflow without `paths` runs on every pull request.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[1]


def glob_to_regex(pattern: str) -> re.Pattern:
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z")


def pr_paths(workflow: Path) -> list[str] | None:
    """The pull_request `paths` filter; None = no filter (runs on every PR); [] = not a PR workflow."""
    doc = yaml.safe_load(workflow.read_text(encoding="utf-8"))
    on = doc.get("on", doc.get(True))  # YAML 1.1 reads a bare `on:` key as True
    if isinstance(on, str | list):
        events = [on] if isinstance(on, str) else on
        return None if "pull_request" in events else []
    pr = (on or {}).get("pull_request", "absent")
    if pr == "absent":
        return []
    return (pr or {}).get("paths")


def triggered(files: list[str], workflows_dir: Path = REPO / ".github" / "workflows") -> dict[str, bool]:
    result = {}
    for wf in sorted(workflows_dir.glob("*.y*ml")):
        paths = pr_paths(wf)
        if paths is None:
            result[wf.name] = bool(files)
        else:
            regexes = [glob_to_regex(p) for p in paths]
            result[wf.name] = any(r.match(f) for f in files for r in regexes)
    return result


def changed_files(base: str) -> list[str]:
    out = subprocess.run(["git", "diff", "--name-only", f"{base}...HEAD"], cwd=REPO, capture_output=True,
                         text=True, check=True).stdout
    return [line for line in out.splitlines() if line]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*")
    parser.add_argument("--base", default="origin/main")
    args = parser.parse_args(argv)
    files = args.files or changed_files(args.base)
    for name, runs in triggered(files).items():
        print(f"{name:20} {'RUNS' if runs else 'skipped'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
