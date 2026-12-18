from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
import fcntl
import json
import os
from pathlib import Path
import threading
import time
from typing import Callable, Iterator

from aiorch.gitops import (
    commit_all,
    create_worktree,
    ensure_clean,
    exclude_orch_dir,
    head,
    merge_branch,
    remove_worktree,
)
from aiorch.plan import Plan, PlanError, Task, topo_order, validate
from aiorch.runner import Attempt, TaskResult, run_task, run_verify


@contextmanager
def repo_lock(repo: Path) -> Iterator[None]:
    lock_dir = Path(repo) / ".ai-orch"
    lock_dir.mkdir(parents=True, exist_ok=True)
    with (lock_dir / "lock").open("a", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def waves(plan: Plan) -> list[list[str]]:
    depths: dict[str, int] = {}
    for task_id in topo_order(plan):
        dependencies = plan.task(task_id).after
        depths[task_id] = 0 if not dependencies else 1 + max(depths[item] for item in dependencies)
    return [
        [task.id for task in plan.tasks if depths[task.id] == depth]
        for depth in sorted(set(depths.values()))
    ]


@dataclass
class TaskState:
    id: str
    status: str
    result: TaskResult | None = None
    started: float | None = None
    finished: float | None = None
    worktree: str | None = None


def _sum_credits(attempts: list[Attempt]) -> str:
    total = Decimal("0")
    has_numeric = False
    for attempt in attempts:
        raw = attempt.credits.strip()
        if not raw or raw == "-":
            continue
        try:
            total += Decimal(raw)
            has_numeric = True
        except InvalidOperation:
            continue
    if not has_numeric:
        return "-"
    if total == 0:
        return "0"
    text = format(total, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def _atomic_write_json(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _empty_task_entry(task: Task) -> dict:
    return {
        "id": task.id,
        "status": "pending",
        "worker": task.worker,
        "level": task.level,
        "model": "-",
        "attempts": 0,
        "duration": 0.0,
        "credits": "-",
        "changed": [],
        "reverted": [],
        "review": None,
        "error": None,
        "worktree": None,
    }


def _result_entry(
    task: Task,
    status: str,
    result: TaskResult | None,
    started: float,
    finished: float,
    error: str | None,
    worktree: str | None,
) -> dict:
    attempts = result.attempts if result is not None else []
    last = attempts[-1] if attempts else None
    reverted = list(dict.fromkeys(path for attempt in attempts for path in attempt.reverted))
    return {
        "id": task.id,
        "status": status,
        "worker": last.worker if last else task.worker,
        "level": last.level if last else task.level,
        "model": last.model if last else "-",
        "attempts": len(attempts),
        "duration": round(finished - started, 2),
        "credits": _sum_credits(attempts),
        "changed": list(result.changed) if result is not None else [],
        "reverted": reverted,
        "review": last.review if last else None,
        "error": error or (result.error if result is not None else None),
        "worktree": worktree,
    }


def _run_task_shared(
    plan: Plan,
    task: Task,
    run_id: str,
    keep_failed: bool,
    emit: Callable[[str], None],
    on_worktree: Callable[[str], None],
) -> tuple[TaskResult | None, str, str | None, str | None]:
    wt_path = plan.repo / ".ai-orch" / "wt" / run_id / task.id
    branch = f"orch/{run_id}/{task.id}"
    wt_created = False
    result: TaskResult | None = None
    error: str | None = None
    status = "failed"
    final_wt: str | None = None

    try:
        with repo_lock(plan.repo):
            base = head(plan.repo)
            create_worktree(plan.repo, wt_path, branch, base)
            wt_created = True
        on_worktree(str(wt_path))
        result = run_task(
            plan,
            task,
            wt_path,
            base,
            lambda _task_id, text: emit(text),
        )
        if result.ok:
            first_line = next((line.strip() for line in task.prompt.splitlines() if line.strip()), "")
            commit_all(wt_path, f"orch({task.id}): {first_line[:60]}")
            emit("merge")
            with repo_lock(plan.repo):
                merge_branch(plan.repo, branch, f"orch: merge {task.id}")
                remove_worktree(plan.repo, wt_path, branch)
                wt_created = False
            status = "done"
        else:
            error = result.error or "task failed"
    except Exception as exc:
        error = str(exc)
        status = "failed"
        if result is not None and result.ok:
            result = TaskResult(
                task_id=task.id,
                ok=False,
                attempts=result.attempts,
                changed=result.changed,
                error=error,
            )

    if status == "failed":
        if keep_failed:
            final_wt = str(wt_path) if wt_created else None
        elif wt_created:
            with repo_lock(plan.repo):
                remove_worktree(plan.repo, wt_path, branch)
    return result, status, error, final_wt


class Orchestrator:
    def __init__(
        self,
        plan: Plan,
        on_event: Callable[[str], None] = print,
        keep_failed: bool = True,
    ) -> None:
        self.plan = plan
        self.on_event = on_event
        self.keep_failed = keep_failed
        self.run_id: str = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.run_dir: Path = self.plan.repo / ".ai-orch" / "runs" / self.run_id
        self.states: dict[str, TaskState] = {
            task.id: TaskState(id=task.id, status="pending")
            for task in self.plan.tasks
        }
        self._errors: dict[str, str] = {}
        self._event_lock = threading.Lock()
        self._state_lock = threading.Lock()

    def _emit(self, task_id: str, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        line = f"[{stamp}] {task_id}: {text}"
        with self._event_lock:
            self.on_event(line)

    def _task_entry(self, task: Task, now: float) -> dict:
        state = self.states[task.id]
        result = state.result
        attempts = result.attempts if result is not None else []
        if attempts:
            last = attempts[-1]
            worker = last.worker
            level = last.level
            model = last.model
        else:
            worker = task.worker
            level = task.level
            model = "-"
        if state.started is not None and state.finished is not None:
            duration = round(state.finished - state.started, 2)
        elif state.started is not None:
            duration = round(now - state.started, 2)
        else:
            duration = 0.0
        reverted: list[str] = []
        for attempt in attempts:
            for relpath in attempt.reverted:
                if relpath not in reverted:
                    reverted.append(relpath)
        error = result.error if result is not None and result.error else self._errors.get(task.id)
        return {
            "id": task.id,
            "status": state.status,
            "worker": worker,
            "level": level,
            "model": model,
            "attempts": len(attempts),
            "duration": duration,
            "credits": _sum_credits(attempts),
            "changed": list(result.changed) if result is not None else [],
            "reverted": reverted,
            "review": attempts[-1].review if attempts else None,
            "error": error,
            "worktree": state.worktree,
        }

    def _build_report(
        self,
        run_start: float,
        ok: bool,
        final_verify: dict | None,
    ) -> dict:
        now = time.time()
        return {
            "run_id": self.run_id,
            "repo": str(self.plan.repo),
            "ok": ok,
            "duration": round(now - run_start, 2),
            "tasks": [self._task_entry(task, now) for task in self.plan.tasks],
            "final_verify": final_verify,
        }

    def _write_state(self, run_start: float) -> None:
        data = self._build_report(run_start, ok=False, final_verify=None)
        with repo_lock(self.plan.repo):
            _atomic_write_json(self.run_dir / "state.json", data)

    def _update_latest(self) -> None:
        runs_dir = self.plan.repo / ".ai-orch" / "runs"
        latest = runs_dir / "latest"
        if latest.is_symlink() or latest.exists():
            latest.unlink()
        try:
            latest.symlink_to(self.run_id)
        except OSError:
            latest.write_text(self.run_id, encoding="utf-8")

    def _run_one(self, task: Task, run_start: float) -> None:
        def remember_worktree(path: str) -> None:
            with self._state_lock:
                self.states[task.id].worktree = path
                self._write_state(run_start)

        result, status, err_msg, final_wt = _run_task_shared(
            self.plan,
            task,
            self.run_id,
            self.keep_failed,
            lambda text: self._emit(task.id, text),
            remember_worktree,
        )

        finished_at = time.time()
        with self._state_lock:
            state = self.states[task.id]
            state.status = status
            state.result = result
            state.finished = finished_at
            state.worktree = final_wt
            if err_msg is not None:
                self._errors[task.id] = err_msg
            started_at = state.started
            self._write_state(run_start)

        if status == "done":
            dur = finished_at - (started_at if started_at is not None else finished_at)
            self._emit(task.id, f"done ({dur:.1f}s)")
        else:
            self._emit(task.id, f"failed: {err_msg or 'unknown error'}")

    def run(self) -> dict:
        validate(self.plan)
        ensure_clean(self.plan.repo)
        exclude_orch_dir(self.plan.repo)

        with repo_lock(self.plan.repo):
            while self.run_dir.exists():
                time.sleep(0.1)
                self.run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
                self.run_dir = self.plan.repo / ".ai-orch" / "runs" / self.run_id
            self.run_dir.mkdir(parents=True, exist_ok=False)
            self._update_latest()

        run_start = time.time()
        with self._state_lock:
            self._write_state(run_start)

        with ThreadPoolExecutor(max_workers=max(1, self.plan.max_parallel)) as pool:
            futures: dict[Future[None], Task] = {}
            while True:
                to_skip: list[tuple[Task, str]] = []
                to_start: list[Task] = []
                unschedulable: list[tuple[Task, str]] = []

                with self._state_lock:
                    skipped_any = True
                    while skipped_any:
                        skipped_any = False
                        for task in self.plan.tasks:
                            state = self.states[task.id]
                            if state.status != "pending":
                                continue
                            failed_deps = [
                                dep
                                for dep in task.after
                                if dep in self.states
                                and self.states[dep].status in ("failed", "skipped")
                            ]
                            if failed_deps:
                                reason = f"skipped because dependency failed: {', '.join(failed_deps)}"
                                state.status = "skipped"
                                self._errors[task.id] = reason
                                to_skip.append((task, reason))
                                self._write_state(run_start)
                                skipped_any = True

                    running_tasks = [
                        t for t in self.plan.tasks if self.states[t.id].status == "running"
                    ]
                    running_total = len(running_tasks)
                    running_by_worker: dict[str, int] = {}
                    for rt in running_tasks:
                        running_by_worker[rt.worker] = running_by_worker.get(rt.worker, 0) + 1

                    for task in self.plan.tasks:
                        state = self.states[task.id]
                        if state.status != "pending":
                            continue
                        if not all(
                            dep not in self.states or self.states[dep].status == "done"
                            for dep in task.after
                        ):
                            continue
                        worker_limit = self.plan.limits.get(task.worker, 2)
                        if running_total >= self.plan.max_parallel:
                            break
                        if running_by_worker.get(task.worker, 0) >= worker_limit:
                            continue
                        state.status = "running"
                        state.started = time.time()
                        running_total += 1
                        running_by_worker[task.worker] = running_by_worker.get(task.worker, 0) + 1
                        to_start.append(task)
                        self._write_state(run_start)

                    if not futures and not to_start:
                        pending = [
                            t for t in self.plan.tasks if self.states[t.id].status == "pending"
                        ]
                        if pending:
                            now = time.time()
                            for task in pending:
                                reason = (
                                    f"cannot start (limit {task.worker}="
                                    f"{self.plan.limits.get(task.worker, 2)}, "
                                    f"max_parallel={self.plan.max_parallel})"
                                )
                                state = self.states[task.id]
                                state.status = "failed"
                                state.finished = now
                                self._errors[task.id] = reason
                                unschedulable.append((task, reason))
                            self._write_state(run_start)

                for task, reason in to_skip:
                    self._emit(task.id, reason)
                for task, reason in unschedulable:
                    self._emit(task.id, f"failed: {reason}")
                for task in to_start:
                    self._emit(task.id, f"start ({task.worker}/{task.level})")
                    fut = pool.submit(self._run_one, task, run_start)
                    futures[fut] = task

                if unschedulable:
                    continue

                if not futures:
                    break

                done_futs, _ = wait(futures.keys(), return_when=FIRST_COMPLETED)
                for fut in done_futs:
                    futures.pop(fut)
                    fut.result()

        all_done = all(state.status == "done" for state in self.states.values())
        final_verify_res: dict | None = None
        if all_done and self.plan.final_verify:
            self._emit("final_verify", f"running: {self.plan.final_verify}")
            fv_ok, fv_out = run_verify(self.plan.final_verify, self.plan.repo)
            final_verify_res = {"ok": fv_ok, "output": fv_out}
            self._emit("final_verify", "ok" if fv_ok else "failed")

        overall_ok = all_done and (final_verify_res is None or bool(final_verify_res["ok"]))
        with self._state_lock:
            report = self._build_report(run_start, ok=overall_ok, final_verify=final_verify_res)
            with repo_lock(self.plan.repo):
                _atomic_write_json(self.run_dir / "state.json", report)
                _atomic_write_json(self.run_dir / "report.json", report)
        return report


def _update_latest(repo: Path, run_id: str) -> None:
    runs_dir = repo / ".ai-orch" / "runs"
    latest = runs_dir / "latest"
    if latest.is_symlink() or latest.exists():
        latest.unlink()
    try:
        latest.symlink_to(run_id)
    except OSError:
        latest.write_text(run_id, encoding="utf-8")


def prepare(plan: Plan) -> dict:
    validate(plan)
    ensure_clean(plan.repo)
    exclude_orch_dir(plan.repo)
    runs_dir = plan.repo / ".ai-orch" / "runs"
    runs_dir.mkdir(parents=True, exist_ok=True)
    with repo_lock(plan.repo):
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        while (runs_dir / run_id).exists():
            time.sleep(0.1)
            run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
        run_dir = runs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=False)
        _update_latest(plan.repo, run_id)
        report = {
            "run_id": run_id,
            "repo": str(plan.repo),
            "ok": False,
            "duration": 0.0,
            "tasks": [_empty_task_entry(task) for task in plan.tasks],
            "final_verify": None,
        }
        _atomic_write_json(run_dir / "state.json", report)
    return {"run_id": run_id, "run_dir": str(run_dir), "waves": waves(plan)}


def run_single(
    plan: Plan,
    run_id: str,
    task_id: str,
    on_event: Callable[[str], None] = print,
) -> dict:
    validate(plan)
    task = plan.task(task_id)
    run_dir = plan.repo / ".ai-orch" / "runs" / run_id
    state_path = run_dir / "state.json"
    with repo_lock(plan.repo):
        report = json.loads(state_path.read_text(encoding="utf-8"))
        entries = {entry["id"]: entry for entry in report.get("tasks", [])}
        entry = entries.get(task_id)
        if entry is None:
            raise PlanError(f"Task {task_id} missing from run state")
        dependencies = [
            dependency
            for dependency in task.after
            if entries.get(dependency, {}).get("status") != "done"
        ]
        if dependencies:
            raise RuntimeError(f"dependencies are not done: {', '.join(dependencies)}")
        if entry.get("status") not in ("pending", "failed"):
            raise RuntimeError(f"Task {task_id} is neither pending nor failed")
        if entry.get("status") == "failed":
            remove_worktree(
                plan.repo,
                plan.repo / ".ai-orch" / "wt" / run_id / task_id,
                f"orch/{run_id}/{task_id}",
            )
        entry["status"] = "running"
        entry["error"] = None
        entry["worktree"] = None
        _atomic_write_json(state_path, report)

    started = time.time()

    def emit(text: str) -> None:
        on_event(f"[{time.strftime('%H:%M:%S')}] {task_id}: {text}")

    emit(f"start ({task.worker}/{task.level})")

    def remember_worktree(path: str) -> None:
        with repo_lock(plan.repo):
            current = json.loads(state_path.read_text(encoding="utf-8"))
            current_entry = next(item for item in current["tasks"] if item["id"] == task_id)
            current_entry["worktree"] = path
            _atomic_write_json(state_path, current)

    result, status, error, worktree = _run_task_shared(
        plan,
        task,
        run_id,
        True,
        emit,
        remember_worktree,
    )
    finished = time.time()
    final_entry = _result_entry(task, status, result, started, finished, error, worktree)
    with repo_lock(plan.repo):
        current = json.loads(state_path.read_text(encoding="utf-8"))
        for index, item in enumerate(current["tasks"]):
            if item["id"] == task_id:
                current["tasks"][index] = final_entry
                break
        _atomic_write_json(state_path, current)
    emit(f"done ({finished - started:.1f}s)" if status == "done" else f"failed: {error or 'unknown error'}")
    return final_entry


def finish(plan: Plan, run_id: str) -> dict:
    validate(plan)
    run_dir = plan.repo / ".ai-orch" / "runs" / run_id
    state_path = run_dir / "state.json"
    with repo_lock(plan.repo):
        report = json.loads(state_path.read_text(encoding="utf-8"))
        entries = {entry["id"]: entry for entry in report.get("tasks", [])}
        changed = True
        while changed:
            changed = False
            for task in plan.tasks:
                entry = entries.get(task.id)
                if entry is None or entry.get("status") != "pending":
                    continue
                failed_dependencies = [
                    dependency
                    for dependency in task.after
                    if entries.get(dependency, {}).get("status") in ("failed", "skipped")
                ]
                if failed_dependencies:
                    entry["status"] = "skipped"
                    entry["error"] = (
                        "skipped because dependency failed: "
                        + ", ".join(failed_dependencies)
                    )
                    changed = True
        _atomic_write_json(state_path, report)

    all_done = all(entry.get("status") == "done" for entry in report.get("tasks", []))
    final_verify = None
    if all_done and plan.final_verify:
        ok, output = run_verify(plan.final_verify, plan.repo)
        final_verify = {"ok": ok, "output": output}
    overall_ok = all_done and (final_verify is None or bool(final_verify["ok"]))
    try:
        run_started = datetime.strptime(run_id, "%Y%m%d-%H%M%S").timestamp()
        duration = round(max(0.0, time.time() - run_started), 2)
    except ValueError:
        duration = round(sum(float(item.get("duration", 0.0)) for item in report.get("tasks", [])), 2)
    report.update(
        {
            "run_id": run_id,
            "repo": str(plan.repo),
            "ok": overall_ok,
            "duration": duration,
            "final_verify": final_verify,
        }
    )
    with repo_lock(plan.repo):
        _atomic_write_json(state_path, report)
        _atomic_write_json(run_dir / "report.json", report)
    return report


def format_table(report: dict) -> str:
    headers = ("id", "status", "review", "worker", "level", "model", "attempts", "time", "credits")
    rows: list[tuple[str, ...]] = []
    tasks = report.get("tasks", [])
    for task in tasks:
        rows.append(
            (
                str(task.get("id", "")),
                str(task.get("status", "")),
                str(task.get("review") or "-"),
                str(task.get("worker", "-")),
                str(task.get("level", "-")),
                str(task.get("model", "-")),
                str(task.get("attempts", 0)),
                f"{float(task.get('duration', 0.0)):.1f}s",
                str(task.get("credits", "-")),
            )
        )

    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            if len(cell) > widths[i]:
                widths[i] = len(cell)

    def _fmt_row(values: tuple[str, ...]) -> str:
        parts = []
        for i, val in enumerate(values):
            if i in (6, 7, 8):
                parts.append(val.rjust(widths[i]))
            else:
                parts.append(val.ljust(widths[i]))
        return "  ".join(parts)

    lines = [_fmt_row(headers), "  ".join("-" * w for w in widths)]
    for row in rows:
        lines.append(_fmt_row(row))

    fv = report.get("final_verify")
    if fv is None:
        fv_text = "-"
    elif fv.get("ok"):
        fv_text = "OK"
    else:
        fv_text = "FAILED"
    lines.append("")
    lines.append(f"final_verify: {fv_text}")

    overall = "OK" if report.get("ok") else "FAILED"
    duration = float(report.get("duration", 0.0))
    lines.append(f"Result: {overall} ({duration:.1f}s)")

    failures = [
        t
        for t in tasks
        if t.get("status") in ("failed", "skipped") or t.get("error") or t.get("worktree")
    ]
    if failures:
        lines.append("")
        lines.append("Failures:")
        for t in failures:
            err = t.get("error") or "-"
            lines.append(f"  {t.get('id', '')} [{t.get('status', '')}]: {err}")
            if t.get("worktree"):
                lines.append(f"    worktree: {t['worktree']}")

    if fv is not None and not fv.get("ok") and fv.get("output"):
        lines.append("")
        lines.append("final_verify output:")
        lines.append(str(fv["output"]))

    return "\n".join(lines)


def load_report(repo: Path, run_id: str | None = None) -> dict:
    runs_dir = Path(repo) / ".ai-orch" / "runs"
    if run_id is None:
        latest = runs_dir / "latest"
        if latest.is_symlink():
            target = os.readlink(latest)
            run_dir = runs_dir / target
            if not run_dir.exists():
                run_dir = latest.resolve()
        elif latest.is_file():
            rid = latest.read_text(encoding="utf-8").strip()
            run_dir = runs_dir / rid
        else:
            candidates = (
                sorted((p for p in runs_dir.iterdir() if p.is_dir()), key=lambda p: p.name)
                if runs_dir.is_dir()
                else []
            )
            if not candidates:
                raise FileNotFoundError(f"No run found in {runs_dir}")
            run_dir = candidates[-1]
    else:
        run_dir = runs_dir / run_id

    report_path = run_dir / "report.json"
    if report_path.is_file():
        return json.loads(report_path.read_text(encoding="utf-8"))
    state_path = run_dir / "state.json"
    if state_path.is_file():
        return json.loads(state_path.read_text(encoding="utf-8"))
    raise FileNotFoundError(f"Found neither report.json nor state.json in {run_dir}")
