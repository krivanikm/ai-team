import json
import pathlib
import subprocess
import sys

import pytest

from aiorch.plan import WORKERS, Plan, Task
from aiorch.runner import _run_review, alt_worker, build_prompt, ladder, parse_tail, run_task, select_cross_reviewer


FAKE = pathlib.Path(__file__).with_name("fake_ai_run.py").resolve()
FAKE_QUOTA = pathlib.Path(__file__).with_name("fake_ai_quota.py").resolve()


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "noreply@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "noreply@example.com")


def set_quota(monkeypatch, cr, ap):
    monkeypatch.setenv("AI_ORCH_AI_QUOTA", f"{sys.executable} {FAKE_QUOTA}")
    monkeypatch.setenv("FAKE_AI_QUOTA", json.dumps({"copilot_remaining": cr, "agy_percent": ap}))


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


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def make_plan(repo, task):
    return Plan(path=repo / "plan.toml", repo=repo, tasks=[task])


@pytest.fixture
def fake_ai(monkeypatch):
    monkeypatch.setenv("AI_ORCH_AI_RUN", f"{sys.executable} {FAKE}")


def test_ladder_escalates_and_switches_worker(tmp_path, monkeypatch):
    set_quota(monkeypatch, 126, 10)
    task = Task(id="one", files=["a"], prompt="x", worker="opencode", level="low", retries=4)
    assert ladder(task) == [
        ("opencode", "low"),
        ("opencode", "low"),
        ("opencode", "medium"),
        ("copilot", "medium"),
        ("copilot", "medium"),
    ]


def test_local_worker_falls_back_to_opencode(tmp_path, monkeypatch):
    set_quota(monkeypatch, 126, 95)
    task = Task(id="one", files=["a"], prompt="x", worker="local")
    assert ladder(task) == [
        ("local", "medium"),
        ("local", "medium"),
        ("local", "high"),
        ("opencode", "high"),
    ]
    assert all(alt_worker(worker) != "local" for worker in WORKERS if worker != "local")


@pytest.mark.parametrize("near_limit", [False, True])
@pytest.mark.parametrize(
    ("worker", "model", "family"),
    [
        ("claude", "haiku", "claude"),
        ("codex", "gpt-6.2-sol:medium", "gpt"),
        ("opencode", "opencode/big-pickle", None),
        ("agy", "gemini-4-hydrogen-medium", None),
        ("copilot", "auto", None),
        ("local", "lan/qwen", None),
        ("unknown", "unknown", None),
        ("opencode", "anthropic/claude-sonnet-4-6", "claude"),
        ("copilot", "gpt-5.4", "gpt"),
    ],
)
def test_select_cross_reviewer(monkeypatch, worker, model, family, near_limit):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0 if near_limit else 1)

    monkeypatch.setattr(subprocess, "run", run)
    expected = "sol" if family == "claude" or (family is None and near_limit) else "sonnet"
    assert select_cross_reviewer(worker, model) == expected
    assert calls == ([["ai-usage", "--near-limit", "claude"]] if family is None else [])


@pytest.mark.parametrize("error", [FileNotFoundError(), PermissionError(), subprocess.TimeoutExpired("ai-usage", 5)])
def test_cross_reviewer_uses_sonnet_when_quota_check_errors(monkeypatch, error):
    def run(*args, **kwargs):
        raise error

    monkeypatch.setattr(subprocess, "run", run)
    assert select_cross_reviewer("local", "lan/qwen") == "sonnet"


@pytest.mark.parametrize(("review", "model"), [("sol", "gpt-6.2-sol"), ("astra", "gpt-6.3-astra")])
def test_gpt_review_default_command(monkeypatch, tmp_path, review, model):
    monkeypatch.delenv("AI_ORCH_REVIEW_CMD_GPT", raising=False)
    monkeypatch.setenv("AI_ORCH_REVIEW_CMD", "unused-claude-command")

    def run(command, *, cwd, input, **kwargs):
        assert command == [
            "codex", "exec", "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only",
            "-c", 'approval_policy="never"', "-c", 'model_reasoning_effort="medium"', "-m", model, "-",
        ]
        assert cwd == tmp_path
        assert input == "review prompt"
        return subprocess.CompletedProcess(command, 0, stdout="Analysis\nREVIEW: FAIL\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert _run_review("review prompt", review, tmp_path)[0] == "fail"


def test_parse_tail_uses_last_valid_tail():
    output = "<<< fake old | 2s | exit 1 | credits 0.2 | /old\nnoise\n<<< copilot model-x | 1.5s | exit 0 | credits 0.5 | /tmp/log\n"
    assert parse_tail(output) == {
        "worker": "copilot",
        "model": "model-x",
        "duration": 1.5,
        "exit": 0,
        "credits": "0.5",
        "log": "/tmp/log",
    }
    assert parse_tail("no tail") is None
    assert parse_tail("<<< malformed") is None


def test_build_prompt_contains_constraints_context_and_feedback(tmp_path):
    task = Task(id="one", files=["src/a.py", "docs/**"], prompt="implement this", verify="pytest -q")
    plan = Plan(
        path=tmp_path / "plan.toml",
        repo=tmp_path,
        tasks=[task],
        rules="Keep it small",
        context=["CONTRACT.md"],
    )
    prompt = build_prompt(plan, task, tmp_path / "work", "verification failed")
    assert str((tmp_path / "work").resolve()) in prompt
    assert "src/a.py" in prompt and "docs/**" in prompt
    assert "Keep it small" in prompt
    assert "CONTRACT.md" in prompt
    assert "implement this" in prompt
    assert "pytest -q" in prompt
    assert "verification failed" in prompt
    assert "Previous attempt failed" in prompt


def test_run_task_success_and_reverts_unowned_file(tmp_path, fake_ai):
    repo = make_repo(tmp_path / "repo")
    workdir = tmp_path / "work"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", str(workdir), "HEAD"], check=True, capture_output=True)
    base = git(repo, "rev-parse", "HEAD")
    task = Task(id="one", files=["allowed.txt"], prompt="FAKE: write allowed.txt=ok\nFAKE: outside=rogue.txt", retries=0)
    events = []
    result = run_task(make_plan(repo, task), task, workdir, base, lambda task_id, text: events.append((task_id, text)))
    assert result.ok
    assert result.changed == ["allowed.txt"]
    assert result.attempts[0].reverted == ["rogue.txt"]
    assert (workdir / "allowed.txt").read_text() == "ok"
    assert not (workdir / "rogue.txt").exists()
    assert events


def test_run_task_succeeds_on_third_attempt(tmp_path, fake_ai):
    repo = make_repo(tmp_path / "repo")
    workdir = tmp_path / "work"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", str(workdir), "HEAD"], check=True, capture_output=True)
    base = git(repo, "rev-parse", "HEAD")
    task = Task(
        id="one",
        files=["result.txt"],
        prompt="FAKE: succeed_on=3\nFAKE: write result.txt=done",
        retries=2,
    )
    result = run_task(make_plan(repo, task), task, workdir, base, lambda *_: None)
    assert result.ok
    assert len(result.attempts) == 3
    assert result.changed == ["result.txt"]
    assert (workdir / "result.txt").read_text() == "done"


def test_run_task_fails_after_retries_exhausted(tmp_path, fake_ai):
    repo = make_repo(tmp_path / "repo")
    workdir = tmp_path / "work"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", str(workdir), "HEAD"], check=True, capture_output=True)
    base = git(repo, "rev-parse", "HEAD")
    task = Task(id="one", files=["result.txt"], prompt="FAKE: fail", retries=1)
    result = run_task(make_plan(repo, task), task, workdir, base, lambda *_: None)
    assert not result.ok
    assert len(result.attempts) == 2
    assert result.error
