import json
import pathlib
import subprocess
import sys

import pytest

from aiorch.plan import Plan, Task
from aiorch.scheduler import Orchestrator, format_table


FAKE = pathlib.Path(__file__).with_name("fake_ai_run.py").resolve()


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "noreply@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "noreply@example.com")


def make_repo(path):
    path.mkdir()
    subprocess.run(["git", "-C", str(path), "init", "-b", "main"], check=True, capture_output=True)
    (path / "base.txt").write_text("base\n")
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(path), "add", "-A"],
        check=True,
    )
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(path), "commit", "-m", "initial"],
        check=True,
        capture_output=True,
    )
    return path


@pytest.fixture
def fake_ai(monkeypatch):
    monkeypatch.setenv("AI_ORCH_AI_RUN", f"{sys.executable} {FAKE}")


def test_parallel_tasks_dependency_merge_report_and_final_verify(tmp_path, fake_ai):
    repo = make_repo(tmp_path / "repo")
    tasks = [
        Task(id="first", files=["first.txt"], prompt="FAKE: write first.txt=first"),
        Task(id="second", files=["second.txt"], prompt="FAKE: write second.txt=second"),
        Task(
            id="third",
            files=["third.txt"],
            prompt="FAKE: write third.txt=third",
            after=["first", "second"],
        ),
    ]
    plan = Plan(
        path=repo / "plan.toml",
        repo=repo,
        tasks=tasks,
        max_parallel=2,
        final_verify="python -c \"from pathlib import Path; assert all(Path(p).exists() for p in ['first.txt', 'second.txt', 'third.txt'])\"",
    )
    events = []
    orchestrator = Orchestrator(plan, on_event=events.append)
    report = orchestrator.run()
    assert report["ok"]
    assert {task["id"]: task["status"] for task in report["tasks"]} == {
        "first": "done",
        "second": "done",
        "third": "done",
    }
    assert report["final_verify"]["ok"]
    assert (repo / "first.txt").read_text() == "first"
    assert (repo / "second.txt").read_text() == "second"
    assert (repo / "third.txt").read_text() == "third"
    report_path = orchestrator.run_dir / "report.json"
    assert json.loads(report_path.read_text()) == report
    table = format_table(report)
    assert all(task_id in table for task_id in ("first", "second", "third"))
    assert "final_verify" in table or "final verify" in table.lower()
    assert events


def test_failed_task_skips_dependent(tmp_path, fake_ai):
    repo = make_repo(tmp_path / "repo")
    tasks = [
        Task(id="bad", files=["bad.txt"], prompt="FAKE: fail", retries=0),
        Task(id="dependent", files=["dependent.txt"], prompt="FAKE: write dependent.txt=x", after=["bad"]),
    ]
    plan = Plan(path=repo / "plan.toml", repo=repo, tasks=tasks)
    report = Orchestrator(plan, on_event=lambda _: None).run()
    assert not report["ok"]
    assert {task["id"]: task["status"] for task in report["tasks"]} == {
        "bad": "failed",
        "dependent": "skipped",
    }
    assert not (repo / "dependent.txt").exists()
    assert report["final_verify"] is None
