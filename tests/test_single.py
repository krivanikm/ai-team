import concurrent.futures
import json
import os
import pathlib
import subprocess
import sys
import threading

import pytest

from aiorch import runner
from aiorch.cli import main
from aiorch.plan import Plan, Task
from aiorch.scheduler import finish, prepare, run_single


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


def test_prepare_creates_state_with_all_pending_and_waves(tmp_path):
    repo = make_repo(tmp_path / "repo")
    tasks = [
        Task(id="a", files=["a.txt"], prompt="FAKE: write a.txt=a"),
        Task(id="b", files=["b.txt"], prompt="FAKE: write b.txt=b"),
        Task(id="c", files=["c.txt"], prompt="FAKE: write c.txt=c", after=["a"]),
        Task(id="d", files=["d.txt"], prompt="FAKE: write d.txt=d", after=["b"]),
        Task(id="e", files=["e.txt"], prompt="FAKE: write e.txt=e", after=["c", "d"]),
    ]
    plan = Plan(path=repo / "plan.toml", repo=repo, tasks=tasks, max_parallel=2)
    result = prepare(plan)
    assert set(result) == {"run_id", "run_dir", "waves"}
    state = json.loads((pathlib.Path(result["run_dir"]) / "state.json").read_text())
    assert state["run_id"] == result["run_id"]
    assert state["repo"] == str(repo)
    assert state["ok"] is False
    assert state["final_verify"] is None
    assert [item["id"] for item in state["tasks"]] == ["a", "b", "c", "d", "e"]
    assert all(item["status"] == "pending" for item in state["tasks"])
    assert all(item["attempts"] == 0 and item["changed"] == [] for item in state["tasks"])
    assert result["waves"] == [["a", "b"], ["c", "d"], ["e"]]


def test_run_single_from_two_threads_merges_both_changes(tmp_path, fake_ai):
    repo = make_repo(tmp_path / "repo")
    tasks = [
        Task(id="left", files=["left.txt"], prompt="FAKE: write left.txt=left"),
        Task(id="right", files=["right.txt"], prompt="FAKE: write right.txt=right"),
    ]
    plan = Plan(path=repo / "plan.toml", repo=repo, tasks=tasks, max_parallel=2)
    run_id = prepare(plan)["run_id"]
    events = []
    barrier = threading.Barrier(2)

    def emitter(task_id):
        waited = False

        def emit(line):
            nonlocal waited
            events.append(line)
            if not waited:
                waited = True
                barrier.wait(timeout=10)

        return emit

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(run_single, plan, run_id, task_id, emitter(task_id))
            for task_id in ("left", "right")
        ]
        entries = [future.result(timeout=60) for future in futures]

    assert [entry["status"] for entry in entries] == ["done", "done"]
    assert [entry["changed"] for entry in entries] == [["left.txt"], ["right.txt"]]
    assert (repo / "left.txt").read_text() == "left"
    assert (repo / "right.txt").read_text() == "right"
    state = json.loads(
        (repo / ".ai-orch" / "runs" / run_id / "state.json").read_text()
    )
    assert {item["id"]: item["status"] for item in state["tasks"]} == {
        "left": "done",
        "right": "done",
    }
    assert any("merge" in line for line in events)


def test_run_single_before_dependency_done_raises(tmp_path, fake_ai):
    repo = make_repo(tmp_path / "repo")
    tasks = [
        Task(id="first", files=["first.txt"], prompt="FAKE: write first.txt=first"),
        Task(
            id="dependent",
            files=["dependent.txt"],
            prompt="FAKE: write dependent.txt=x",
            after=["first"],
        ),
    ]
    plan = Plan(path=repo / "plan.toml", repo=repo, tasks=tasks)
    run_id = prepare(plan)["run_id"]
    with pytest.raises(RuntimeError, match="dependencies are not done: first"):
        run_single(plan, run_id, "dependent", on_event=lambda _: None)
    assert not (repo / "dependent.txt").exists()
    state = json.loads(
        (repo / ".ai-orch" / "runs" / run_id / "state.json").read_text()
    )
    assert {item["id"]: item["status"] for item in state["tasks"]} == {
        "first": "pending",
        "dependent": "pending",
    }


def test_finish_skips_dependent_after_failed_task(tmp_path, fake_ai):
    repo = make_repo(tmp_path / "repo")
    tasks = [
        Task(id="bad", files=["bad.txt"], prompt="FAKE: fail", retries=0),
        Task(
            id="dependent",
            files=["dependent.txt"],
            prompt="FAKE: write dependent.txt=x",
            after=["bad"],
        ),
    ]
    plan = Plan(path=repo / "plan.toml", repo=repo, tasks=tasks)
    run_id = prepare(plan)["run_id"]
    failed = run_single(plan, run_id, "bad", on_event=lambda _: None)
    assert failed["status"] == "failed"
    report = finish(plan, run_id)
    assert report["ok"] is False
    assert {item["id"]: item["status"] for item in report["tasks"]} == {
        "bad": "failed",
        "dependent": "skipped",
    }
    dependent_entry = next(item for item in report["tasks"] if item["id"] == "dependent")
    assert "dependency failed: bad" in dependent_entry["error"]
    assert not (repo / "dependent.txt").exists()
    run_dir = repo / ".ai-orch" / "runs" / run_id
    assert json.loads((run_dir / "report.json").read_text()) == report
    assert json.loads((run_dir / "state.json").read_text()) == report


def test_finish_runs_final_verify(tmp_path, fake_ai):
    repo = make_repo(tmp_path / "repo")
    tasks = [
        Task(id="one", files=["one.txt"], prompt="FAKE: write one.txt=one"),
        Task(id="two", files=["two.txt"], prompt="FAKE: write two.txt=two"),
    ]
    plan = Plan(
        path=repo / "plan.toml",
        repo=repo,
        tasks=tasks,
        final_verify="python -c \"from pathlib import Path; assert Path('one.txt').read_text() == 'one' and Path('two.txt').read_text() == 'two'\"",
    )
    run_id = prepare(plan)["run_id"]
    for task_id in ("one", "two"):
        assert run_single(plan, run_id, task_id, on_event=lambda _: None)["status"] == "done"
    report = finish(plan, run_id)
    assert report["ok"] is True
    assert report["final_verify"] is not None
    assert report["final_verify"]["ok"] is True


def test_cli_prepare_task_and_finish_via_main(tmp_path, fake_ai, capsys):
    repo = make_repo(tmp_path / "repo")
    plan_path = tmp_path / "plan.toml"
    plan_path.write_text(
        f'repo = "{repo}"\n'
        "\n"
        "[[task]]\n"
        'id = "cli_a"\n'
        'files = ["cli_a.txt"]\n'
        'prompt = "FAKE: write cli_a.txt=a"\n'
        "\n"
        "[[task]]\n"
        'id = "cli_b"\n'
        'files = ["cli_b.txt"]\n'
        'prompt = "FAKE: write cli_b.txt=b"\n'
    )
    assert main(["prepare", str(plan_path), "--json"]) == 0
    prepared = json.loads(capsys.readouterr().out)
    assert prepared["waves"] == [["cli_a", "cli_b"]]
    run_id = prepared["run_id"]
    for task_id in ("cli_a", "cli_b"):
        assert main(["task", str(plan_path), "--run", run_id, "--id", task_id]) == 0
        output = capsys.readouterr().out
        assert any(line.startswith(f"ORCH {task_id} done ") for line in output.splitlines())
    assert main(["finish", str(plan_path), "--run", run_id]) == 0
    assert "Result: OK" in capsys.readouterr().out
    report = json.loads(
        (repo / ".ai-orch" / "runs" / run_id / "report.json").read_text()
    )
    assert report["ok"] is True
    assert (repo / "cli_a.txt").read_text() == "a"
    assert (repo / "cli_b.txt").read_text() == "b"


def test_ai_run_label_is_passed_to_worker_environment(tmp_path, fake_ai, monkeypatch):
    repo = make_repo(tmp_path / "repo")
    labels = []
    environments = []
    original_run = runner.subprocess.run

    def spy_run(*args, **kwargs):
        env = kwargs.get("env")
        if isinstance(env, dict) and "AI_RUN_LABEL" in env:
            labels.append(env["AI_RUN_LABEL"])
            environments.append(env)
        return original_run(*args, **kwargs)

    monkeypatch.setattr(runner.subprocess, "run", spy_run)
    task = Task(id="labelled", files=["labelled.txt"], prompt="FAKE: write labelled.txt=labelled")
    plan = Plan(path=repo / "plan.toml", repo=repo, tasks=[task])
    run_id = prepare(plan)["run_id"]
    entry = run_single(plan, run_id, "labelled", on_event=lambda _: None)
    assert entry["status"] == "done"
    assert labels == ["labelled"]
    assert environments[0]["AI_ORCH_AI_RUN"] == os.environ["AI_ORCH_AI_RUN"]
