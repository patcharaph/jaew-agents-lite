"""Cheap, offline secret scan over git-tracked files.

Fails if a real env file is tracked or if a key-shaped string appears in any tracked file.
For a deeper scan, see the gitleaks command in README.md.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]

KEY_PATTERNS = {
    "openrouter": re.compile(r"sk-or-v1-[0-9a-f]{32,}"),
    "openai-style": re.compile(r"\bsk-[A-Za-z0-9_-]{32,}"),
    "github-token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}"),
    "aws-access-key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "private-key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
}


def _tracked_files() -> list[str]:
    if shutil.which("git") is None or not (REPO / ".git").exists():
        pytest.skip("not a git checkout")
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True
    ).stdout
    return [p for p in out.decode().split("\0") if p]


def test_no_env_file_tracked():
    bad = [
        p
        for p in _tracked_files()
        if Path(p).name.startswith(".env") and Path(p).name != ".env.example"
    ]
    assert not bad, f"env files must not be committed: {bad}"


def test_no_key_shaped_strings_tracked():
    hits = []
    for rel in _tracked_files():
        path = REPO / rel
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for name, pat in KEY_PATTERNS.items():
            if pat.search(text):
                hits.append(f"{rel}: {name}")
    assert not hits, f"key-shaped strings found: {hits}"


def test_env_example_has_no_values_for_secrets():
    example = (REPO / ".env.example").read_text(encoding="utf-8")
    for line in example.splitlines():
        if line.startswith(("#", " ")) or "=" not in line:
            continue
        key, _, value = line.partition("=")
        if any(w in key.upper() for w in ("KEY", "TOKEN", "SECRET", "PASSWORD")):
            assert value.strip() == "", f"{key} in .env.example must be blank"
