import pathlib
import subprocess

import pytest

from aiorch.gitops import (
    GitError,
    changed_files,
    commit_all,
    create_worktree,
    ensure_clean,
    merge_branch,
    remove_worktree,
    revert_files,
)


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "noreply@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "noreply@example.com")


def git(repo, *args):
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def make_repo(path):
    path.mkdir()
    git(path, "init", "-b", "main")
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
def repo(tmp_path):
    return make_repo(tmp_path / "repo")


def test_ensure_clean_detects_changes_and_missing_commit(tmp_path, repo):
    ensure_clean(repo)
    (repo / "base.txt").write_text("changed\n")
    with pytest.raises(GitError):
        ensure_clean(repo)

    empty = tmp_path / "empty"
    empty.mkdir()
    git(empty, "init", "-b", "main")
    with pytest.raises(GitError):
        ensure_clean(empty)


def test_create_and_remove_worktree(repo, tmp_path):
    path = tmp_path / "nested" / "wt"
    branch = "orch/test/work"
    create_worktree(repo, path, branch, git(repo, "rev-parse", "HEAD"))
    assert (path / "base.txt").read_text() == "base\n"
    assert git(repo, "branch", "--list", branch)
    remove_worktree(repo, path, branch)
    assert not path.exists()
    assert not git(repo, "branch", "--list", branch)


def test_changed_files_includes_untracked_added_modified_and_deleted(repo):
    base = git(repo, "rev-parse", "HEAD")
    (repo / "base.txt").write_text("changed\n")
    (repo / "added.txt").write_text("added\n")
    (repo / "deleted.txt").write_text("delete\n")
    git(repo, "add", "deleted.txt")
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-C", str(repo), "commit", "-m", "add deletion target"],
        check=True,
        capture_output=True,
    )
    base = git(repo, "rev-parse", "HEAD")
    (repo / "base.txt").write_text("changed\n")
    (repo / "added.txt").write_text("added\n")
    (repo / "deleted.txt").unlink()
    (repo / "untracked.txt").write_text("new\n")
    assert changed_files(repo, base) == ["added.txt", "base.txt", "deleted.txt", "untracked.txt"]


def test_revert_files_restores_tracked_and_removes_new(repo):
    base = git(repo, "rev-parse", "HEAD")
    (repo / "base.txt").write_text("changed\n")
    (repo / "new.txt").write_text("new\n")
    revert_files(repo, base, ["base.txt", "new.txt"])
    assert (repo / "base.txt").read_text() == "base\n"
    assert not (repo / "new.txt").exists()
    assert changed_files(repo, base) == []


def test_commit_all_and_merge_branch(repo, tmp_path):
    assert commit_all(repo, "empty") is None
    base = git(repo, "rev-parse", "HEAD")
    worktree = tmp_path / "wt"
    create_worktree(repo, worktree, "orch/change", base)
    (worktree / "feature.txt").write_text("feature\n")
    sha = commit_all(worktree, "feature")
    assert sha
    merge_branch(repo, "orch/change", "merge feature")
    assert (repo / "feature.txt").read_text() == "feature\n"
    assert git(repo, "log", "-1", "--pretty=%s") == "merge feature"
