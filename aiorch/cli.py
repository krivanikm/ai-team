import argparse
import json
import sys
from dataclasses import replace
from pathlib import Path

from aiorch.gitops import GitError, git, list_orch_worktrees, remove_worktree
from aiorch.plan import Plan, PlanError, load_plan, topo_order, validate
from aiorch.runner import build_prompt
from aiorch.scheduler import (
    Orchestrator,
    finish,
    format_table,
    load_report,
    prepare,
    run_single,
)


def _waves(plan: Plan) -> list[list[str]]:
    order = topo_order(plan)
    depths: dict[str, int] = {}
    for task_id in order:
        after = plan.task(task_id).after
        depths[task_id] = 0 if not after else 1 + max(depths[dep] for dep in after)
    return [[task_id for task_id in order if depths[task_id] == depth] for depth in sorted(set(depths.values()))]


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ai-orch", description="Orchestrator for external AI workers")
    sub = parser.add_subparsers(dest="command")

    check = sub.add_parser("check", help="check plan")
    check.add_argument("plan")
    check.add_argument("--show-prompts", action="store_true")

    run = sub.add_parser("run", help="run plan")
    run.add_argument("plan")
    run.add_argument("--max-parallel", type=int)
    run.add_argument("--only")

    status = sub.add_parser("status", help="show run result")
    status.add_argument("repo", nargs="?", default=".")
    status.add_argument("--run")

    clean = sub.add_parser("clean", help="clean worktrees and branches")
    clean.add_argument("repo", nargs="?", default=".")

    prepare_cmd = sub.add_parser("prepare", help="prepare a plan run")
    prepare_cmd.add_argument("plan")
    prepare_cmd.add_argument("--json", action="store_true")

    task_cmd = sub.add_parser("task", help="run a single task")
    task_cmd.add_argument("plan")
    task_cmd.add_argument("--run", required=True)
    task_cmd.add_argument("--id", required=True)

    finish_cmd = sub.add_parser("finish", help="finish a plan run")
    finish_cmd.add_argument("plan")
    finish_cmd.add_argument("--run", required=True)
    return parser


def _check(args: argparse.Namespace) -> int:
    try:
        plan = load_plan(args.plan)
        warnings = validate(plan)
    except (PlanError, OSError) as exc:
        print(f"Plan error: {exc}", file=sys.stderr)
        return 2
    order = topo_order(plan)
    print("Task order:")
    for number, task_id in enumerate(order, 1):
        task = plan.task(task_id)
        print(f"  {number}. {task_id} ({task.worker}/{task.level})")
    print("Parallel waves:")
    for number, wave in enumerate(_waves(plan), 1):
        print(f"  wave {number}: {', '.join(wave)}")
    if warnings:
        print("Warnings:")
        for warning in warnings:
            print(f"  - {warning}")
    else:
        print("Warnings: none")
    if args.show_prompts:
        print("Prompts:")
        for task_id in order:
            task = plan.task(task_id)
            print(f"--- {task_id} ---")
            print(build_prompt(plan, task, plan.repo, None))
    return 0


def _ignore_plan_file(plan: Plan) -> None:
    try:
        relative = plan.path.resolve().relative_to(plan.repo.resolve())
    except ValueError:
        return
    try:
        common = Path(git(plan.repo, "rev-parse", "--git-common-dir"))
        if not common.is_absolute():
            common = plan.repo / common
        exclude = common / "info" / "exclude"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        pattern = "/" + relative.as_posix()
        lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
        if pattern in lines:
            return
        with exclude.open("a", encoding="utf-8") as stream:
            if lines and lines[-1].strip():
                stream.write("\n")
            stream.write(pattern + "\n")
    except (GitError, OSError):
        pass


def _run(args: argparse.Namespace) -> int:
    try:
        plan = load_plan(args.plan)
        validate(plan)
        if args.max_parallel is not None:
            if args.max_parallel < 1:
                raise PlanError("--max-parallel must be a positive number")
            plan = replace(plan, max_parallel=args.max_parallel)
        if args.only is not None:
            ids = [item.strip() for item in args.only.split(",") if item.strip()]
            if not ids:
                raise PlanError("--only requires at least one task")
            known = {task.id for task in plan.tasks}
            unknown = [item for item in ids if item not in known]
            if unknown:
                raise PlanError("Unknown task in --only: " + ", ".join(unknown))
            selected = set(ids)
            tasks = [
                replace(task, after=[dep for dep in task.after if dep in selected])
                for task in plan.tasks
                if task.id in selected
            ]
            plan = replace(plan, tasks=tasks)
    except (PlanError, OSError) as exc:
        print(f"Plan error: {exc}", file=sys.stderr)
        return 2

    def on_event(line: str) -> None:
        print(line, flush=True)

    _ignore_plan_file(plan)
    try:
        report = Orchestrator(plan, on_event=on_event).run()
    except (PlanError, GitError, OSError) as exc:
        print(f"Run error: {exc}", file=sys.stderr)
        return 2
    print(format_table(report))
    return 0 if report.get("ok") else 1


def _status(args: argparse.Namespace) -> int:
    repo = Path(args.repo).expanduser()
    try:
        report = load_report(repo, args.run)
    except (OSError, ValueError, GitError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if not report:
        print("No run to show.", file=sys.stderr)
        return 2
    print(format_table(report))
    return 0


def _worktree_branches(repo: Path) -> dict[Path, str]:
    try:
        output = git(repo, "worktree", "list", "--porcelain")
    except GitError:
        return {}
    branches: dict[Path, str] = {}
    path: Path | None = None
    for line in output.splitlines():
        if line.startswith("worktree "):
            path = Path(line[9:]).resolve()
        elif line.startswith("branch ") and path is not None:
            ref = line[7:]
            if ref.startswith("refs/heads/"):
                branches[path] = ref[len("refs/heads/"):]
            path = None
        elif not line.strip():
            path = None
    return branches


def _clean(args: argparse.Namespace) -> int:
    repo = Path(args.repo).expanduser().resolve()
    try:
        worktrees = list_orch_worktrees(repo)
        branches_by_path = _worktree_branches(repo)
    except GitError as exc:
        print(f"Git error: {exc}", file=sys.stderr)
        return 2
    removed_worktrees = 0
    for raw in worktrees:
        path = Path(raw).expanduser().resolve()
        branch = branches_by_path.get(path)
        if branch is None:
            try:
                relative = path.relative_to(repo / ".ai-orch" / "wt")
                branch = "orch/" + "/".join(relative.parts)
            except ValueError:
                branch = None
        try:
            remove_worktree(repo, path, branch)
            removed_worktrees += 1
        except GitError as exc:
            print(f"Failed to remove worktree {path}: {exc}", file=sys.stderr)
    try:
        output = git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/orch/")
    except GitError as exc:
        print(f"Git error: {exc}", file=sys.stderr)
        return 2
    removed_branches = 0
    for line in output.splitlines():
        branch = line.strip()
        if not branch:
            continue
        git(repo, "branch", "-D", branch, check=False)
        removed_branches += 1
    print(f"Removed {removed_worktrees} worktrees and {removed_branches} branches.")
    return 0


def _prepare(args: argparse.Namespace) -> int:
    try:
        plan = load_plan(args.plan)
        result = prepare(plan)
    except (PlanError, GitError, OSError) as exc:
        print(f"Prepare error: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(result["run_id"])
        for number, wave in enumerate(result["waves"], 1):
            print(f"wave {number}: {', '.join(wave)}")
    return 0


def _task(args: argparse.Namespace) -> int:
    try:
        plan = load_plan(args.plan)
        entry = run_single(
            plan,
            args.run,
            args.id,
            on_event=lambda line: print(line, flush=True),
        )
    except RuntimeError as exc:
        message = str(exc)
        print(f"Error: {message}", file=sys.stderr)
        return 3 if message.startswith("dependencies are not done:") else 2
    except (PlanError, GitError, OSError, ValueError) as exc:
        print(f"Task error: {exc}", file=sys.stderr)
        return 2

    print(
        f"ORCH {entry['id']} {entry['status']} "
        f"{entry['worker']}/{entry['level']} {entry['model']} "
        f"attempts={entry['attempts']} time={entry['duration']:.1f}s "
        f"credits={entry['credits']}"
    )
    if entry["status"] == "failed":
        print(f"ERROR: {entry['error'] or 'task failed'}")
        if entry["worktree"]:
            print(f"WORKTREE: {entry['worktree']}")
        return 1
    return 0


def _finish(args: argparse.Namespace) -> int:
    try:
        plan = load_plan(args.plan)
        report = finish(plan, args.run)
    except (PlanError, GitError, OSError, ValueError) as exc:
        print(f"Run error: {exc}", file=sys.stderr)
        return 2
    print(format_table(report))
    return 0 if report.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.command == "check":
        return _check(args)
    if args.command == "run":
        return _run(args)
    if args.command == "status":
        return _status(args)
    if args.command == "clean":
        return _clean(args)
    if args.command == "prepare":
        return _prepare(args)
    if args.command == "task":
        return _task(args)
    if args.command == "finish":
        return _finish(args)
    parser.print_help()
    return 2
