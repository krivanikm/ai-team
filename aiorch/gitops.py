from pathlib import Path
import subprocess


class GitError(Exception):
    pass


def git(repo: Path, *args: str, check: bool = True) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 and check:
        raise GitError(result.stderr.strip() or result.stdout.strip())
    return result.stdout.rstrip("\n")


def ensure_clean(repo: Path) -> None:
    if not git(repo, "rev-parse", "--verify", "HEAD", check=False):
        raise GitError("repository has no commits")
    status = git(repo, "status", "--porcelain")
    for line in status.splitlines():
        path = line[3:]
        if path == ".ai-orch/" or path.startswith(".ai-orch/"):
            continue
        raise GitError("repository has uncommitted changes: " + line)


def exclude_orch_dir(repo: Path) -> None:
    common = Path(git(repo, "rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = repo / common
    exclude = common / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    text = exclude.read_text() if exclude.exists() else ""
    if ".ai-orch/" in text.splitlines():
        return
    with exclude.open("a") as handle:
        if text and not text.endswith("\n"):
            handle.write("\n")
        handle.write(".ai-orch/\n")


def head(repo: Path) -> str:
    return git(repo, "rev-parse", "HEAD")


def current_branch(repo: Path) -> str:
    return git(repo, "rev-parse", "--abbrev-ref", "HEAD")


def create_worktree(repo: Path, path: Path, branch: str, base: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-b", branch, str(path), base)


def remove_worktree(repo: Path, path: Path, branch: str | None = None) -> None:
    if path.exists():
        git(repo, "worktree", "remove", "--force", str(path), check=False)
    if branch:
        git(repo, "branch", "-D", branch, check=False)


def changed_files(wt: Path, base: str) -> list[str]:
    git(wt, "add", "-A")
    return sorted(line for line in git(wt, "diff", "--cached", "--name-only", base).splitlines() if line)


def revert_files(wt: Path, base: str, paths: list[str]) -> None:
    for path in paths:
        try:
            git(wt, "cat-file", "-e", f"{base}:{path}")
        except GitError:
            (wt / path).unlink(missing_ok=True)
        else:
            git(wt, "checkout", base, "--", path)
    git(wt, "add", "-A")


def commit_all(wt: Path, message: str) -> str | None:
    git(wt, "add", "-A")
    if not git(wt, "diff", "--cached", "--name-only"):
        return None
    options: list[str] = []
    if not git(wt, "config", "--get", "user.name", check=False) or not git(wt, "config", "--get", "user.email", check=False):
        options = ["-c", "user.name=ai-orch", "-c", "user.email=ai-orch@localhost"]
    git(wt, *options, "commit", "-m", message)
    return head(wt)


def merge_branch(repo: Path, branch: str, message: str) -> None:
    try:
        git(repo, "merge", "--no-ff", "-m", message, branch)
    except GitError as exc:
        git(repo, "merge", "--abort", check=False)
        raise GitError(str(exc)) from exc


def list_orch_worktrees(repo: Path) -> list[Path]:
    root = (repo / ".ai-orch" / "wt").resolve()
    result: list[Path] = []
    for line in git(repo, "worktree", "list", "--porcelain").splitlines():
        if not line.startswith("worktree "):
            continue
        path = Path(line.removeprefix("worktree "))
        if path.resolve().is_relative_to(root):
            result.append(path)
    return result
