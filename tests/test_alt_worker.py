import json
import pathlib
import sys

import pytest

from aiorch.plan import Task
from aiorch.runner import alt_worker, ladder


FAKE_QUOTA = pathlib.Path(__file__).with_name("fake_ai_quota.py").resolve()


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "noreply@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "noreply@example.com")


def quota(tmp_path, monkeypatch, cr, ap):
    monkeypatch.setenv("AI_ORCH_AI_QUOTA", f"{sys.executable} {FAKE_QUOTA}")
    monkeypatch.setenv("FAKE_AI_QUOTA", json.dumps({"copilot_remaining": cr, "agy_percent": ap}))


@pytest.mark.parametrize(
    "worker,cr,ap,expected",
    [
        ("agy", 126, 100, "opencode"),
        ("copilot", 126, 100, "opencode"),
        ("opencode", 126, 100, "agy"),
        ("opencode", 126, 10, "copilot"),
        ("opencode", 5, 10, "codex"),
        ("opencode", None, None, "agy"),
        ("opencode", 5, None, "agy"),
        ("opencode", None, 10, "copilot"),
        ("auto", 0, 0, "auto"),
        ("claude", 126, 100, "claude"),
    ],
)
def test_alt_worker_prefers_free_and_respects_quota(tmp_path, monkeypatch, worker, cr, ap, expected):
    quota(tmp_path, monkeypatch, cr, ap)
    assert alt_worker(worker) == expected


def test_alt_worker_missing_quota_treats_values_as_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv("AI_ORCH_AI_QUOTA", str(tmp_path / "missing"))
    assert alt_worker("agy") == "opencode"
    assert alt_worker("opencode") == "agy"


def test_alt_worker_garbage_quota(tmp_path, monkeypatch):
    script = tmp_path / "ai-quota"
    script.write_text("#!/bin/sh\necho nonsense\n")
    script.chmod(0o755)
    monkeypatch.setenv("AI_ORCH_AI_QUOTA", str(script))
    assert alt_worker("copilot") == "opencode"


def test_ladder_uses_alt_worker(tmp_path, monkeypatch):
    quota(tmp_path, monkeypatch, 126, 100)
    task = Task(id="one", files=["a"], prompt="x", worker="agy", level="medium", retries=4)
    assert ladder(task) == [
        ("agy", "medium"),
        ("agy", "medium"),
        ("agy", "high"),
        ("opencode", "high"),
        ("opencode", "high"),
    ]
