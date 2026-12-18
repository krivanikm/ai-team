from __future__ import annotations

import fnmatch
import heapq
import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

LEVELS = ["low", "medium", "high", "xhigh"]
WORKERS = ["auto", "opencode", "agy", "copilot", "codex", "claude", "local"]
REVIEW_MODELS = ["none", "haiku", "sonnet", "opus", "sol", "astra", "cross"]


class PlanError(Exception):
    pass


@dataclass
class Task:
    id: str
    files: list[str]
    prompt: str
    worker: str = "auto"
    level: str = "medium"
    after: list[str] = field(default_factory=list)
    verify: str | None = None
    retries: int = 3
    timeout: int = 900
    model: str | None = None
    tests: list[str] = field(default_factory=list)
    review: str | None = None


@dataclass
class Plan:
    path: Path
    repo: Path
    tasks: list[Task]
    max_parallel: int = 4
    limits: dict[str, int] = field(default_factory=dict)
    rules: str = ""
    context: list[str] = field(default_factory=list)
    final_verify: str | None = None
    review: str = "none"

    def task(self, task_id: str) -> Task:
        for task in self.tasks:
            if task.id == task_id:
                return task
        raise PlanError(f"Unknown task: {task_id}")


def _require_type(value: object, expected: type, field_name: str, task_id: str | None = None):
    if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
        prefix = f"Task {task_id}: " if task_id is not None else ""
        raise PlanError(f"{prefix}field {field_name} must be of type {expected.__name__}")


def load_plan(path: str | Path) -> Plan:
    plan_path = Path(path).expanduser().resolve()
    try:
        with plan_path.open("rb") as stream:
            data = tomllib.load(stream)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise PlanError(f"Failed to load plan {plan_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise PlanError("Plan must be a TOML table")

    repo_value = data.get("repo", str(plan_path.parent))
    _require_type(repo_value, str, "repo")
    repo_path = Path(repo_value).expanduser()
    if not repo_path.is_absolute():
        repo_path = plan_path.parent / repo_path

    max_parallel = data.get("max_parallel", 4)
    _require_type(max_parallel, int, "max_parallel")

    raw_limits = data.get("limits", {})
    _require_type(raw_limits, dict, "limits")
    limits = {"agy": 2, "copilot": 2, "opencode": 3, "codex": 2, "auto": 2, "local": 1}
    for worker, limit in raw_limits.items():
        if not isinstance(worker, str):
            raise PlanError("Key in limits must be a worker name")
        _require_type(limit, int, f"limits.{worker}")
        limits[worker] = limit

    rules = data.get("rules", "")
    _require_type(rules, str, "rules")
    context = data.get("context", [])
    _require_type(context, list, "context")
    if not all(isinstance(item, str) for item in context):
        raise PlanError("Each context item must be a string")
    final_verify = data.get("final_verify")
    if final_verify is not None:
        _require_type(final_verify, str, "final_verify")
    review = data.get("review", "none")
    _require_type(review, str, "review")

    raw_tasks = data.get("task", [])
    _require_type(raw_tasks, list, "task")
    tasks = []
    for index, raw_task in enumerate(raw_tasks, 1):
        task_name = str(raw_task.get("id", index)) if isinstance(raw_task, dict) else str(index)
        if not isinstance(raw_task, dict):
            raise PlanError(f"Task {task_name}: expected a TOML table")
        for required in ("id", "files", "prompt"):
            if required not in raw_task:
                raise PlanError(f"Task {task_name}: missing required field {required}")
        for key in ("id", "prompt"):
            _require_type(raw_task[key], str, key, task_name)
        _require_type(raw_task["files"], list, "files", task_name)
        if not all(isinstance(item, str) for item in raw_task["files"]):
            raise PlanError(f"Task {task_name}: each files item must be a string")

        worker = raw_task.get("worker", "auto")
        level = raw_task.get("level", "medium")
        after = raw_task.get("after", [])
        verify = raw_task.get("verify")
        retries = raw_task.get("retries", 3)
        timeout = raw_task.get("timeout", 900)
        model = raw_task.get("model")
        tests = raw_task.get("tests", [])
        task_review = raw_task.get("review")
        _require_type(worker, str, "worker", task_name)
        _require_type(level, str, "level", task_name)
        _require_type(after, list, "after", task_name)
        if not all(isinstance(item, str) for item in after):
            raise PlanError(f"Task {task_name}: each after item must be a string")
        if verify is not None:
            _require_type(verify, str, "verify", task_name)
        _require_type(retries, int, "retries", task_name)
        _require_type(timeout, int, "timeout", task_name)
        if model is not None:
            _require_type(model, str, "model", task_name)
        _require_type(tests, list, "tests", task_name)
        if not all(isinstance(item, str) for item in tests):
            raise PlanError(f"Task {task_name}: each tests item must be a string")
        if task_review is not None:
            _require_type(task_review, str, "review", task_name)
        tasks.append(
            Task(
                id=raw_task["id"],
                files=raw_task["files"],
                prompt=raw_task["prompt"],
                worker=worker,
                level=level,
                after=after,
                verify=verify,
                retries=retries,
                timeout=timeout,
                model=model,
                tests=tests,
                review=task_review,
            )
        )

    return Plan(
        path=plan_path,
        repo=repo_path.resolve(),
        tasks=tasks,
        max_parallel=max_parallel,
        limits=limits,
        rules=rules,
        context=context,
        final_verify=final_verify,
        review=review,
    )


def _dependency_cycles(plan: Plan) -> list[list[str]]:
    ids = {task.id for task in plan.tasks}
    state: dict[str, int] = {}
    stack: list[str] = []
    cycles: list[list[str]] = []
    recorded: set[tuple[str, ...]] = set()

    def visit(task_id: str) -> None:
        state[task_id] = 1
        stack.append(task_id)
        task = next(task for task in plan.tasks if task.id == task_id)
        for dependency in task.after:
            if dependency not in ids:
                continue
            if state.get(dependency, 0) == 0:
                visit(dependency)
            elif state.get(dependency) == 1:
                cycle = stack[stack.index(dependency):] + [dependency]
                core = cycle[:-1]
                rotations = [tuple(core[i:] + core[:i]) for i in range(len(core))]
                key = min(rotations)
                if key not in recorded:
                    recorded.add(key)
                    cycles.append(cycle)
        stack.pop()
        state[task_id] = 2

    for task in plan.tasks:
        if state.get(task.id, 0) == 0:
            visit(task.id)
    return cycles


def _repo_files(repo: Path) -> list[str]:
    result = []
    for root, dirs, files in os.walk(repo):
        dirs[:] = [name for name in dirs if name not in {".git", ".ai-orch"}]
        for name in files:
            path = Path(root) / name
            result.append(path.relative_to(repo).as_posix())
    return result


def _patterns_overlap(first: str, second: str, files: list[str]) -> bool:
    if fnmatch.fnmatch(first, second) or fnmatch.fnmatch(second, first):
        return True
    return any(
        fnmatch.fnmatchcase(path, first) and fnmatch.fnmatchcase(path, second)
        for path in files
    )


def validate(plan: Plan) -> list[str]:
    errors = []
    warnings = []
    by_id: dict[str, Task] = {}
    id_pattern = re.compile(r"[a-z0-9_-]+\Z")

    for task in plan.tasks:
        if task.id in by_id:
            errors.append(f"Duplicate task id: {task.id}")
        else:
            by_id[task.id] = task
        if not id_pattern.fullmatch(task.id):
            errors.append(f"Invalid task id {task.id!r}; allowed are [a-z0-9_-]+")
        if task.worker not in WORKERS:
            errors.append(f"Task {task.id}: invalid worker {task.worker!r}")
        if task.level not in LEVELS:
            errors.append(f"Task {task.id}: invalid level {task.level!r}")
        if task.review is not None and task.review not in REVIEW_MODELS:
            errors.append(f"Task {task.id}: invalid review {task.review!r}")
        if task.retries < 0:
            errors.append(f"Task {task.id}: retries must not be negative")
        if not task.files:
            errors.append(f"Task {task.id}: files must be a non-empty list")
        for pattern in task.files:
            if not pattern or Path(pattern).is_absolute():
                errors.append(f"Task {task.id}: invalid relative file pattern {pattern!r}")
        for pattern in task.tests:
            if not pattern or Path(pattern).is_absolute():
                errors.append(f"Task {task.id}: invalid relative tests pattern {pattern!r}")
        if not task.verify:
            warnings.append(f"Task {task.id} has no verify")

    if plan.review not in REVIEW_MODELS:
        errors.append(f"Invalid plan review model: {plan.review!r}")

    for task in plan.tasks:
        for dependency in task.after:
            if dependency not in by_id:
                errors.append(f"Task {task.id}: unknown dependency {dependency}")

    for cycle in _dependency_cycles(plan):
        errors.append(f"Dependency cycle: {' -> '.join(cycle)}")

    if not plan.repo.exists() or not plan.repo.is_dir():
        errors.append(f"Repository does not exist or is not a directory: {plan.repo}")

    for context_path in plan.context:
        candidate = Path(context_path).expanduser()
        if not candidate.is_absolute():
            candidate = plan.repo / candidate
        if not candidate.exists():
            warnings.append(f"Context file does not exist: {context_path}")

    if plan.repo.exists() and plan.repo.is_dir():
        repo_files = _repo_files(plan.repo)
        for task in plan.tasks:
            for pattern in task.tests:
                matched = any(
                    (path.startswith(pattern[:-3].rstrip("/") + "/") if pattern.endswith("/**") else fnmatch.fnmatchcase(path, pattern))
                    for path in repo_files
                )
                if not matched:
                    errors.append(
                        f"Task {task.id}: test pattern {pattern!r} matches no file; tests must be written and committed before the run"
                    )
        tasks = plan.tasks
        for index, first in enumerate(tasks):
            for second in tasks[index + 1:]:
                if depends_on(plan, first.id, second.id) or depends_on(plan, second.id, first.id):
                    continue
                if any(
                    _patterns_overlap(pattern_a, pattern_b, repo_files)
                    for pattern_a in first.files
                    for pattern_b in second.files
                ):
                    errors.append(
                        f"File overlap between tasks {first.id} and {second.id}"
                    )

    if errors:
        raise PlanError("\n".join(errors))
    return warnings


def topo_order(plan: Plan) -> list[str]:
    ids = {task.id for task in plan.tasks}
    positions = {task.id: index for index, task in enumerate(plan.tasks)}
    by_id = {task.id: task for task in plan.tasks}
    indegree = {task.id: 0 for task in plan.tasks}
    dependents: dict[str, list[str]] = {task.id: [] for task in plan.tasks}
    for task in plan.tasks:
        for dependency in task.after:
            if dependency not in ids:
                raise PlanError(f"Task {task.id}: unknown dependency {dependency}")
            indegree[task.id] += 1
            dependents[dependency].append(task.id)

    ready = [(positions[task_id], task_id) for task_id, count in indegree.items() if count == 0]
    heapq.heapify(ready)
    result = []
    while ready:
        _, task_id = heapq.heappop(ready)
        result.append(task_id)
        for dependent in dependents[task_id]:
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                heapq.heappush(ready, (positions[dependent], dependent))

    if len(result) != len(plan.tasks):
        cycle = _dependency_cycles(plan)
        detail = f": {' -> '.join(cycle[0])}" if cycle else ""
        raise PlanError(f"Dependency cycle{detail}")
    return result


def depends_on(plan: Plan, a: str, b: str) -> bool:
    by_id = {task.id: task for task in plan.tasks}
    if a not in by_id or b not in by_id:
        return False
    pending = list(by_id[a].after)
    seen = set()
    while pending:
        dependency = pending.pop()
        if dependency == b:
            return True
        if dependency not in seen and dependency in by_id:
            seen.add(dependency)
            pending.extend(by_id[dependency].after)
    return False


def owns(task: Task, relpath: str) -> bool:
    path = relpath.replace("\\", "/")
    for pattern in task.files:
        normalized = pattern.replace("\\", "/")
        if normalized.endswith("/**"):
            directory = normalized[:-3].rstrip("/")
            if (directory and path.startswith(directory + "/")) or (not directory and path):
                return True
        elif fnmatch.fnmatchcase(path, normalized):
            return True
    return False
