import pathlib
import subprocess
import sys

import pytest

from aiorch.plan import Plan, PlanError, Task, load_plan, validate
from aiorch.runner import build_prompt, parse_review, run_task


FAKE = pathlib.Path(__file__).with_name("fake_ai_run.py").resolve()
FAKE_REVIEW = pathlib.Path(__file__).with_name("fake_review.py").resolve()


def git(repo, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def make_repo(path, files=None):
    path.mkdir()
    git(path, "init", "-b", "main")
    (path / "base.txt").write_text("base\n")
    for rel, content in (files or {}).items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    git(path, "add", "-A")
    git(path, "commit", "-m", "initial")
    return path


def worktree(tmp_path, repo):
    workdir = tmp_path / "work"
    git(repo, "worktree", "add", str(workdir), "HEAD")
    return workdir, git(repo, "rev-parse", "HEAD")


def write_plan(tmp_path, repo, text):
    path = tmp_path / "plan.toml"
    path.write_text(f'repo = "{repo}"\n' + text)
    return path


@pytest.fixture
def fake_ai(monkeypatch):
    monkeypatch.setenv("AI_ORCH_AI_RUN", f"{sys.executable} {FAKE}")


@pytest.fixture
def reviewer(monkeypatch, tmp_path):
    state = tmp_path / "review-state"
    monkeypatch.setenv("AI_ORCH_REVIEW_CMD", f"{sys.executable} {FAKE_REVIEW} --model {{model}}")
    monkeypatch.setenv("FAKE_REVIEW_STATE", str(state))

    def set_mode(mode):
        monkeypatch.setenv("FAKE_REVIEW", mode)

    set_mode("ok")
    set_mode.state = state
    return set_mode


def test_load_plan_parses_tests_and_review(tmp_path):
    repo = make_repo(tmp_path / "repo", {"tests/test_a.py": "x"})
    path = write_plan(
        tmp_path,
        repo,
        """
review = "sonnet"

[[task]]
id = "one"
files = ["src/**"]
tests = ["tests/test_a.py"]
prompt = "do it"

[[task]]
id = "two"
files = ["lib/**"]
review = "none"
prompt = "do it"
""",
    )
    plan = load_plan(path)
    assert plan.review == "sonnet"
    assert plan.tasks[0].tests == ["tests/test_a.py"]
    assert plan.tasks[0].review is None
    assert plan.tasks[1].tests == []
    assert plan.tasks[1].review == "none"


def test_plan_review_defaults_to_none(tmp_path):
    repo = make_repo(tmp_path / "repo")
    plan = load_plan(write_plan(tmp_path, repo, '[[task]]\nid = "one"\nfiles = ["a"]\nprompt = "x"\n'))
    assert plan.review == "none"


@pytest.mark.parametrize("where", ["plan", "task"])
def test_invalid_review_value_is_rejected(tmp_path, where):
    repo = make_repo(tmp_path / "repo")
    head = 'review = "gpt"\n' if where == "plan" else ""
    task_review = 'review = "gpt"\n' if where == "task" else ""
    path = write_plan(tmp_path, repo, head + f'[[task]]\nid = "one"\nfiles = ["a"]\nprompt = "x"\n{task_review}')
    with pytest.raises(PlanError, match="review"):
        validate(load_plan(path))


def test_validate_requires_committed_test_files(tmp_path):
    repo = make_repo(tmp_path / "repo", {"tests/test_a.py": "x"})
    ok = write_plan(tmp_path, repo, '[[task]]\nid = "one"\nfiles = ["src/**"]\ntests = ["tests/test_a.py"]\nprompt = "x"\nverify = "true"\n')
    validate(load_plan(ok))
    missing = write_plan(tmp_path, repo, '[[task]]\nid = "one"\nfiles = ["src/**"]\ntests = ["tests/test_missing.py"]\nprompt = "x"\nverify = "true"\n')
    with pytest.raises(PlanError, match="test_missing.py"):
        validate(load_plan(missing))


def test_build_prompt_lists_locked_tests(tmp_path):
    task = Task(id="one", files=["src/**", "tests/**"], tests=["tests/test_a.py"], prompt="implement", verify="pytest -q")
    plan = Plan(path=tmp_path / "plan.toml", repo=tmp_path, tasks=[task])
    prompt = build_prompt(plan, task, tmp_path, None)
    assert "tests/test_a.py" in prompt
    assert "Locked tests" in prompt
    assert "do not modify" in prompt


def test_build_prompt_without_tests_has_no_locked_section(tmp_path):
    task = Task(id="one", files=["src/**"], prompt="implement")
    plan = Plan(path=tmp_path / "plan.toml", repo=tmp_path, tasks=[task])
    assert "Locked tests" not in build_prompt(plan, task, tmp_path, None)


def test_locked_test_changes_are_reverted_even_inside_files(tmp_path, fake_ai):
    repo = make_repo(tmp_path / "repo", {"tests/test_a.py": "original\n"})
    workdir, base = worktree(tmp_path, repo)
    task = Task(
        id="one",
        files=["src/**", "tests/**"],
        tests=["tests/test_a.py"],
        prompt="FAKE: write src/a.py=impl;tests/test_a.py=weakened;tests/test_extra.py=extra",
        retries=0,
    )
    result = run_task(Plan(path=repo / "p.toml", repo=repo, tasks=[task]), task, workdir, base)
    assert result.ok
    assert (workdir / "tests/test_a.py").read_text() == "original\n"
    assert "tests/test_a.py" in result.attempts[0].reverted
    assert "tests/test_a.py" not in result.changed
    assert set(result.changed) == {"src/a.py", "tests/test_extra.py"}


def test_review_ok_records_status_and_sends_diff(tmp_path, fake_ai, reviewer):
    repo = make_repo(tmp_path / "repo")
    workdir, base = worktree(tmp_path, repo)
    task = Task(id="one", files=["src/**"], prompt="Implement the parser\nFAKE: write src/a.py=print(1)", retries=0, review="sonnet")
    result = run_task(Plan(path=repo / "p.toml", repo=repo, tasks=[task]), task, workdir, base)
    assert result.ok
    assert result.attempts[0].review == "ok"
    sent = (reviewer.state / "prompt1.txt").read_text()
    assert "Implement the parser" in sent
    assert "src/a.py" in sent
    assert "print(1)" in sent
    assert "REVIEW: OK" in sent and "REVIEW: FAIL" in sent
    assert "sonnet" in (reviewer.state / "argv.txt").read_text()


def test_review_uses_plan_default_when_task_has_none(tmp_path, fake_ai, reviewer):
    repo = make_repo(tmp_path / "repo")
    workdir, base = worktree(tmp_path, repo)
    task = Task(id="one", files=["src/**"], prompt="FAKE: write src/a.py=1", retries=0)
    plan = Plan(path=repo / "p.toml", repo=repo, tasks=[task], review="opus")
    result = run_task(plan, task, workdir, base)
    assert result.attempts[0].review == "ok"
    assert "opus" in (reviewer.state / "argv.txt").read_text()


@pytest.mark.parametrize(
    ("author", "args"),
    [
        ("claude haiku", "--gpt-model\ngpt-6.2-sol"),
        ("copilot gpt-5.4", "--model\nsonnet"),
    ],
)
def test_cross_review_uses_worker_and_model_from_tail(tmp_path, fake_ai, reviewer, monkeypatch, author, args):
    monkeypatch.setenv("FAKE_AI_AUTHOR", author)
    monkeypatch.setenv("AI_ORCH_REVIEW_CMD_GPT", f"{sys.executable} {FAKE_REVIEW} --gpt-model {{model}}")
    repo = make_repo(tmp_path / "repo")
    workdir, base = worktree(tmp_path, repo)
    task = Task(id="one", files=["src/**"], prompt="FAKE: write src/a.py=1", retries=0)
    plan = Plan(path=repo / "p.toml", repo=repo, tasks=[task], review="cross")
    result = run_task(plan, task, workdir, base)
    assert result.ok
    assert result.attempts[0].review == "ok"
    assert (reviewer.state / "argv.txt").read_text() == args
    assert "src/a.py" in (reviewer.state / "prompt1.txt").read_text()


def test_review_none_skips_reviewer(tmp_path, fake_ai, reviewer):
    reviewer("fail")
    repo = make_repo(tmp_path / "repo")
    workdir, base = worktree(tmp_path, repo)
    task = Task(id="one", files=["src/**"], prompt="FAKE: write src/a.py=1", retries=0, review="none")
    plan = Plan(path=repo / "p.toml", repo=repo, tasks=[task], review="opus")
    result = run_task(plan, task, workdir, base)
    assert result.ok
    assert result.attempts[0].review is None
    assert not (reviewer.state / "count").exists()


def test_review_fail_retries_with_feedback(tmp_path, fake_ai, reviewer):
    reviewer("fail_once")
    repo = make_repo(tmp_path / "repo")
    workdir, base = worktree(tmp_path, repo)
    task = Task(id="one", files=["src/**"], prompt="FAKE: write src/a.py=1", retries=2, review="sonnet")
    events = []
    result = run_task(Plan(path=repo / "p.toml", repo=repo, tasks=[task]), task, workdir, base, lambda t, e: events.append(e))
    assert result.ok
    assert len(result.attempts) == 2
    assert result.attempts[0].review == "fail"
    assert "review" in result.attempts[0].error
    assert "empty input" in result.attempts[0].review_output
    assert result.attempts[1].review == "ok"
    assert any("review" in e for e in events)


def test_review_feedback_reaches_next_prompt(tmp_path, fake_ai, reviewer, monkeypatch):
    reviewer("fail_once")
    repo = make_repo(tmp_path / "repo")
    workdir, base = worktree(tmp_path, repo)
    seen = []
    import aiorch.runner as runner

    original = runner.call_worker

    def spy(worker, level, prompt, *args, **kwargs):
        seen.append(prompt)
        return original(worker, level, prompt, *args, **kwargs)

    monkeypatch.setattr(runner, "call_worker", spy)
    task = Task(id="one", files=["src/**"], prompt="FAKE: write src/a.py=1", retries=1, review="sonnet")
    runner.run_task(Plan(path=repo / "p.toml", repo=repo, tasks=[task]), task, workdir, base)
    assert len(seen) == 2
    assert "empty input" in seen[1]


def test_review_always_fail_marks_task_failed(tmp_path, fake_ai, reviewer):
    reviewer("fail")
    repo = make_repo(tmp_path / "repo")
    workdir, base = worktree(tmp_path, repo)
    task = Task(id="one", files=["src/**"], prompt="FAKE: write src/a.py=1", retries=1, review="sonnet")
    result = run_task(Plan(path=repo / "p.toml", repo=repo, tasks=[task]), task, workdir, base)
    assert not result.ok
    assert "review" in result.error


def test_reviewer_crash_does_not_block(tmp_path, fake_ai, reviewer):
    reviewer("crash")
    repo = make_repo(tmp_path / "repo")
    workdir, base = worktree(tmp_path, repo)
    task = Task(id="one", files=["src/**"], prompt="FAKE: write src/a.py=1", retries=0, review="sonnet")
    events = []
    result = run_task(Plan(path=repo / "p.toml", repo=repo, tasks=[task]), task, workdir, base, lambda t, e: events.append(e))
    assert result.ok
    assert result.attempts[0].review == "error"
    assert any("review" in e for e in events)


def test_review_runs_only_after_verify_passes(tmp_path, fake_ai, reviewer):
    repo = make_repo(tmp_path / "repo")
    workdir, base = worktree(tmp_path, repo)
    task = Task(id="one", files=["src/**"], prompt="FAKE: write src/a.py=1", retries=0, review="sonnet", verify="false")
    result = run_task(Plan(path=repo / "p.toml", repo=repo, tasks=[task]), task, workdir, base)
    assert not result.ok
    assert not (reviewer.state / "count").exists()


def test_final_error_keeps_earlier_meaningful_failure(tmp_path, fake_ai):
    repo = make_repo(tmp_path / "repo")
    workdir, base = worktree(tmp_path, repo)
    task = Task(id="one", files=["src/**"], prompt="FAKE: write src/a.py=1", retries=0, verify="false")
    plan = Plan(path=repo / "p.toml", repo=repo, tasks=[task])
    first = run_task(plan, task, workdir, base)
    assert "verify" in first.error

    import aiorch.runner as runner

    original = runner.call_worker
    calls = []

    def flaky(worker, level, prompt, *args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            return 1, "quota", None
        return original(worker, level, prompt, *args, **kwargs)

    task2 = Task(id="two", files=["src/**"], prompt="FAKE: write src/a.py=1", retries=1, verify="false")
    import pytest as _pytest

    mp = _pytest.MonkeyPatch()
    mp.setattr(runner, "call_worker", flaky)
    try:
        result = runner.run_task(Plan(path=repo / "p.toml", repo=repo, tasks=[task2]), task2, workdir, base)
    finally:
        mp.undo()
    assert not result.ok
    assert "<<<" in result.error
    assert "verify failed" in result.error


@pytest.mark.parametrize(
    "output,expected",
    [
        ("ok\nREVIEW: OK", "ok"),
        ("**REVIEW: OK**", "ok"),
        ("`REVIEW: FAIL`\n", "fail"),
        ("> review: fail", "fail"),
        ("REVIEW: OK\nREVIEW: FAIL", "fail"),
        ("no verdict", None),
    ],
)
def test_parse_review_tolerates_markdown(output, expected):
    assert parse_review(output) == expected


def test_review_ignores_prompt_echo_on_stderr(tmp_path, monkeypatch):
    from aiorch import runner
    script = tmp_path / "echo_review.py"
    script.write_text(
        "import sys\n"
        "sys.stderr.write(sys.stdin.read() + '\\nREVIEW: OK\\n')\n"
        "print('no verdict')\n"
    )
    monkeypatch.setenv("AI_ORCH_REVIEW_CMD_GPT", f"{sys.executable} {script}")
    verdict, _ = runner._run_review("Last line REVIEW: OK or REVIEW: FAIL", "sol", tmp_path)
    assert verdict == "error"
