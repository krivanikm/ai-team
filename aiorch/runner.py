from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from aiorch.gitops import GitError, changed_files, git, revert_files
from aiorch.plan import Plan, Task, owns

AI_RUN_ENV = "AI_ORCH_AI_RUN"
AI_QUOTA_ENV = "AI_ORCH_AI_QUOTA"
NEXT_LEVEL = {"low": "medium", "medium": "high", "high": "xhigh", "xhigh": "xhigh"}
GPT_REVIEW_MODELS = {"sol": "gpt-6.2-sol", "astra": "gpt-6.3-astra"}

_TAIL_RE = re.compile(
    r"^<<<\s+(\S+)\s+(.+?)\s*\|\s*(\d+(?:\.\d+)?)s\s*\|\s*exit\s+(-?\d+)\s*\|\s*credits\s+([^|]+?)\s*\|\s*(.+?)\s*$"
)


@dataclass
class Attempt:
    n: int
    worker: str
    level: str
    model: str
    duration: float
    exit_code: int
    credits: str
    log: str
    verify_ok: bool | None
    verify_output: str
    reverted: list[str]
    error: str | None
    review: str | None = None
    review_output: str = ""


@dataclass
class TaskResult:
    task_id: str
    ok: bool
    attempts: list[Attempt]
    changed: list[str]
    error: str | None


def ai_run_cmd() -> list[str]:
    return shlex.split(os.environ.get(AI_RUN_ENV) or "ai-run")


def ai_quota_cmd() -> list[str]:
    return shlex.split(os.environ.get(AI_QUOTA_ENV) or "ai-quota")


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _read_quotas() -> tuple[float | None, float | None]:
    try:
        proc = subprocess.run(
            ai_quota_cmd() + ["--json"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            errors="replace",
            timeout=90,
        )
    except (OSError, subprocess.SubprocessError):
        return None, None
    if proc.returncode != 0:
        return None, None
    try:
        data = json.loads(proc.stdout or "")
    except ValueError:
        return None, None
    if not isinstance(data, dict):
        return None, None
    return _number(data.get("copilot_remaining")), _number(data.get("agy_percent"))


def alt_worker(worker: str) -> str:
    candidates = {
        "agy": ("opencode", "copilot", "codex"),
        "copilot": ("opencode", "agy", "codex"),
        "opencode": ("agy", "copilot", "codex"),
        "codex": ("agy", "copilot", "opencode"),
        "local": ("opencode", "copilot", "agy"),
    }.get(worker)
    if candidates is None:
        return worker
    credits, percent = _read_quotas()
    available = {
        "agy": percent is None or percent >= 15,
        "copilot": credits is None or credits >= 20,
        "opencode": True,
        "codex": True,
    }
    for candidate in candidates:
        if available.get(candidate, False):
            return candidate
    return "opencode"


def ladder(task: Task) -> list[tuple[str, str]]:
    w = task.worker
    l = task.level
    nl = NEXT_LEVEL.get(l, l)
    aw = alt_worker(w)
    seq = [(w, l), (w, l), (w, nl), (aw, nl)]
    total = max(1, task.retries + 1)
    while len(seq) < total:
        seq.append(seq[-1])
    return seq[:total]


def build_prompt(plan: Plan, task: Task, workdir: Path, feedback: str | None) -> str:
    parts = [
        f"Working directory: {workdir.resolve()}",
        "Allowed files:\n"
        + "\n".join(f"- {f}" for f in task.files)
        + "\nDo not modify or create other files (changes outside allowed files will be discarded).",
    ]
    if task.tests:
        parts.append(
            "Locked tests (do not modify them; the implementation must pass them):\n"
            + "\n".join(f"- {pattern}" for pattern in task.tests)
        )
    if plan.rules:
        parts.append(f"Rules:\n{plan.rules}")
    if plan.context:
        parts.append(
            "Context files (read them):\n"
            + "\n".join(f"- {c}" for c in plan.context)
        )
    parts.append(f"Task:\n{task.prompt}")
    if task.verify:
        parts.append(f"Verification:\n{task.verify}\nThis command must pass.")
    if feedback:
        parts.append(f"Previous attempt failed:\n{feedback}")
    return "\n\n".join(parts)


def _matches_test(task: Task, relpath: str) -> bool:
    path = relpath.replace("\\", "/")
    for pattern in task.tests:
        normalized = pattern.replace("\\", "/")
        if normalized.endswith("/**"):
            directory = normalized[:-3].rstrip("/")
            if (directory and path.startswith(directory + "/")) or (not directory and path):
                return True
        elif fnmatch.fnmatchcase(path, normalized):
            return True
    return False


def _review_prompt(
    plan: Plan,
    task: Task,
    model: str,
    workdir: Path,
    base: str,
    changed: list[str],
) -> str:
    diff = git(workdir, "diff", base, "--", *changed) if changed else ""
    diff = diff[:60000]
    contexts = []
    for relpath in plan.context:
        path = Path(relpath).expanduser()
        if not path.is_absolute():
            path = plan.repo / path
        if path.is_file():
            contexts.append(f"--- {relpath} ---\n{path.read_text(encoding='utf-8', errors='replace')}")
        else:
            contexts.append(f"--- {relpath} (missing) ---")
    parts = [
        f"You are a strict reviewer of changes for model {model}.",
        f"Plan rules:\n{plan.rules or '(none)'}",
        "Context files:\n" + ("\n\n".join(contexts) if contexts else "(none)"),
        f"Task prompt:\n{task.prompt}",
        "Locked tests (must not be modified):\n"
        + ("\n".join(f"- {pattern}" for pattern in task.tests) if task.tests else "(none)"),
        "Diff of allowed changed files:\n"
        + (diff if diff else "(no changes)"),
        "Find real errors: logic against the task, edge cases, security and contract compliance. Ignore style nitpicks. Before the last line, list the errors if any. The last line must be exactly \"REVIEW: OK\" or \"REVIEW: FAIL\".",
    ]
    return "\n\n".join(parts)


def _claude_near_limit() -> bool:
    try:
        proc = subprocess.run(
            ["ai-usage", "--near-limit", "claude"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def select_cross_reviewer(worker: str, model: str) -> str:
    if worker == "claude":
        return "sol"
    if worker == "codex":
        return "sonnet"
    model_id = model.lower().rsplit("/", 1)[-1].split(":", 1)[0]
    if model_id in {"claude", "haiku", "sonnet", "opus"} or model_id.startswith("claude-"):
        return "sol"
    if model_id == "codex" or model_id.startswith(("gpt-", "codex-")):
        return "sonnet"
    return "sol" if _claude_near_limit() else "sonnet"


def _run_review(prompt: str, model: str, workdir: Path) -> tuple[str, str]:
    if model in GPT_REVIEW_MODELS:
        model = GPT_REVIEW_MODELS[model]
        template = os.environ.get(
            "AI_ORCH_REVIEW_CMD_GPT",
            "codex exec --ephemeral --skip-git-repo-check --sandbox read-only "
            "-c 'approval_policy=\"never\"' -c 'model_reasoning_effort=\"medium\"' -m {model} -",
        )
    else:
        template = os.environ.get(
            "AI_ORCH_REVIEW_CMD",
            "claude -p --model {model} --allowedTools Read,Grep,Glob",
        )
    try:
        command = shlex.split(template.replace("{model}", model))
    except ValueError as exc:
        return "error", str(exc)
    if not command:
        return "error", "empty review command"
    try:
        proc = subprocess.run(
            command,
            cwd=workdir,
            input=prompt,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            timeout=600,
        )
    except subprocess.TimeoutExpired as exc:
        output = exc.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        return "error", f"timeout\n{output}"
    except OSError as exc:
        return "error", str(exc)
    output = proc.stdout or ""
    if proc.returncode != 0:
        return "error", output + (proc.stderr or "")
    verdict = parse_review(output)
    return (verdict or "error"), output


_REVIEW_RE = re.compile(r"REVIEW:\s*(OK|FAIL)\b", re.IGNORECASE)


def parse_review(output: str) -> str | None:
    for line in reversed(output.splitlines()):
        m = _REVIEW_RE.search(line.strip(" \t*_`\"'>#-"))
        if m:
            return m.group(1).lower()
    return None


def parse_tail(output: str) -> dict | None:
    tail_line = None
    for raw in reversed(output.splitlines()):
        line = raw.rstrip()
        if line.startswith("<<< "):
            tail_line = line
            break
    if tail_line is None:
        return None
    m = _TAIL_RE.match(tail_line)
    if m is None:
        return None
    return {
        "worker": m.group(1),
        "model": m.group(2).strip(),
        "duration": float(m.group(3)),
        "exit": int(m.group(4)),
        "credits": m.group(5).strip(),
        "log": m.group(6).strip(),
    }


def call_worker(
    worker: str,
    level: str,
    prompt: str,
    cwd: Path,
    timeout: int,
    label: str | None = None,
    model: str | None = None,
) -> tuple[int, str, dict | None]:
    cmd = ai_run_cmd() + [worker, "--level", level] + (["--model", model] if model else []) + [prompt]
    env = os.environ.copy()
    if label is not None:
        env["AI_RUN_LABEL"] = label
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=timeout,
            env=env,
        )
        output = proc.stdout or ""
        return proc.returncode, output, parse_tail(output)
    except subprocess.TimeoutExpired as exc:
        raw = exc.stdout or ""
        output = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
        if output and not output.endswith("\n"):
            output += "\n"
        output += "timeout"
        return 124, output, parse_tail(output)


def run_verify(cmd: str, cwd: Path, timeout: int = 600) -> tuple[bool, str]:
    try:
        proc = subprocess.run(
            cmd,
            shell=True,
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=timeout,
        )
        output = proc.stdout or ""
        return proc.returncode == 0, output[-4000:]
    except subprocess.TimeoutExpired:
        return False, "timeout"


def run_task(
    plan: Plan,
    task: Task,
    workdir: Path,
    base: str,
    on_event: Callable[[str, str], None] | None = None,
) -> TaskResult:
    attempts: list[Attempt] = []
    feedback: str | None = None
    last_error: str | None = None
    meaningful_error: str | None = None
    last_failure_kind: str | None = None
    last_changed: list[str] = []

    for n, (worker, level) in enumerate(ladder(task), start=1):
        if on_event is not None:
            on_event(task.id, f"attempt {n}: {worker}/{level}")
        prompt = build_prompt(plan, task, workdir, feedback)
        t0 = time.monotonic()
        exit_code, output, tail = call_worker(worker, level, prompt, workdir, task.timeout + 60, label=task.id, model=task.model if worker == task.worker else None)
        elapsed = time.monotonic() - t0

        attempt = Attempt(
            n=n,
            worker=worker,
            level=level,
            model=tail["model"] if tail else "?",
            duration=tail["duration"] if tail else round(elapsed, 2),
            exit_code=exit_code,
            credits=tail["credits"] if tail else "-",
            log=tail["log"] if tail else "",
            verify_ok=None,
            verify_output="",
            reverted=[],
            error=None,
        )
        attempts.append(attempt)

        if tail is None or exit_code != 0 or tail["exit"] != 0:
            code = exit_code if exit_code != 0 else (tail["exit"] if tail else exit_code)
            err = (
                f"worker failed (exit {code})"
                if tail is not None and code != 0
                else "worker output error (missing <<< line)"
            )
            attempt.error = err
            feedback = output[-3000:] or err
            last_error = err
            last_failure_kind = "worker"
            continue

        changed = changed_files(workdir, base)
        allowed = [p for p in changed if owns(task, p)]
        disallowed = [p for p in changed if not owns(task, p)]
        locked = [p for p in allowed if _matches_test(task, p)]
        allowed = [p for p in allowed if p not in locked]
        to_revert = list(dict.fromkeys(disallowed + locked))
        attempt.reverted = to_revert
        if to_revert:
            revert_files(workdir, base, to_revert)
            if on_event is not None:
                on_event(task.id, f"revert: {', '.join(to_revert)}")

        if not allowed:
            err = f"No allowed files changed: {', '.join(task.files)}"
            attempt.error = err
            feedback = err
            last_error = err
            last_failure_kind = "output"
            last_changed = []
            continue

        last_changed = allowed
        if task.verify:
            verify_ok, verify_output = run_verify(task.verify, workdir)
            attempt.verify_ok = verify_ok
            attempt.verify_output = verify_output
            if on_event is not None:
                on_event(task.id, f"verify: {'ok' if verify_ok else 'failed'}")
            if not verify_ok:
                err = "verify failed"
                attempt.error = err
                feedback = verify_output or err
                last_error = err
                meaningful_error = err
                last_failure_kind = "meaningful"
                continue

        effective_review = task.review if task.review is not None else plan.review
        if effective_review == "cross":
            effective_review = select_cross_reviewer(tail["worker"], tail["model"])
        if effective_review != "none":
            try:
                review_prompt = _review_prompt(plan, task, effective_review, workdir, base, allowed)
            except (GitError, OSError) as exc:
                review_status, review_output = "error", str(exc)
            else:
                review_status, review_output = _run_review(review_prompt, effective_review, workdir)
            attempt.review = review_status
            attempt.review_output = review_output
            if on_event is not None:
                if review_status == "error":
                    detail = review_output.strip().splitlines()
                    on_event(task.id, f"review: error {detail[-1] if detail else 'invalid output'}")
                elif review_status == "fail":
                    on_event(task.id, "review: rejected changes")
                else:
                    on_event(task.id, "review: ok")
            if review_status == "fail":
                err = "review rejected changes"
                attempt.error = err
                feedback = review_output
                last_error = err
                meaningful_error = err
                last_failure_kind = "meaningful"
                continue
        return TaskResult(
            task_id=task.id,
            ok=True,
            attempts=attempts,
            changed=allowed,
            error=None,
        )

    if last_failure_kind == "worker" and meaningful_error:
        last_error = f"{last_error}; earlier: {meaningful_error}"
    return TaskResult(
        task_id=task.id,
        ok=False,
        attempts=attempts,
        changed=last_changed,
        error=last_error,
    )
