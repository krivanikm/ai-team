import pathlib
import subprocess
import sys

import pytest

from aiorch.cli import main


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


def plan_file(repo, task_text=None):
    if task_text is None:
        task_text = """
[[task]]
id = "write"
files = ["result.txt"]
prompt = "FAKE: write result.txt=ok"
"""
    path = repo / "plan.toml"
    path.write_text(f'repo = "{repo}"\n' + task_text)
    return path


@pytest.fixture
def fake_ai(monkeypatch):
    monkeypatch.setenv("AI_ORCH_AI_RUN", f"{sys.executable} {FAKE}")


def test_cli_check_success_and_plan_error(tmp_path, capsys):
    repo = make_repo(tmp_path / "repo")
    plan = plan_file(repo)
    assert main(["check", str(plan)]) == 0
    assert "write" in capsys.readouterr().out

    invalid = plan_file(
        repo,
        """
[[task]]
id = "bad id"
files = ["bad.txt"]
prompt = "bad"
""",
    )
    assert main(["check", str(invalid)]) == 2
    assert capsys.readouterr().err or capsys.readouterr().out


def test_cli_run_through_main(tmp_path, fake_ai, capsys):
    repo = make_repo(tmp_path / "repo")
    plan = plan_file(repo)
    assert main(["run", str(plan)]) == 0
    assert (repo / "result.txt").read_text() == "ok"
    output = capsys.readouterr().out
    assert "write" in output
