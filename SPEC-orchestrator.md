# ai-orch - universal orchestrator for external AI workers

Runs a task plan (TOML) through the existing `ai-run` wrapper (workers `auto`, `opencode`, `agy`, `copilot`, `codex`, `claude`, `local`, levels `low`-`xhigh`). The `local` worker runs local models on a single GPU. Each task runs in its own git worktree, may modify only its files, the result is checked with the `verify` command, on failure it retries automatically with feedback and escalation, and successful tasks are merged into the repository's current branch. The lead model (Claude) only writes the plan, runs `ai-orch run`, and checks the result.

Python 3.11+, standard library only (`tomllib`, `subprocess`, `concurrent.futures`, `threading`, `fnmatch`, `json`, `dataclasses`, `shlex`). No comments or docstrings in the code. User-facing output is in English.

## Files and owners

| File | Content |
|---|---|
| `bin/ai-orch` | Python wrapper that inserts the repository root into `sys.path` and runs the `aiorch` CLI `main` |
| `bin/ai-orch-wait` | bash helper that waits for a task process and prints its result lines |
| `aiorch/plan.py` | plan loading and validation |
| `aiorch/gitops.py` | git: worktree, changed files, revert, commit, merge |
| `aiorch/runner.py` | prompt, ai-run call, verify, retries and escalation of one task |
| `aiorch/scheduler.py` | parallel execution by dependencies and limits, state, report |
| `aiorch/cli.py`, `aiorch/__main__.py` | commands `check`, `run`, `status`, `clean`, `prepare`, `task`, `finish` |
| `tests/` | pytest tests with fake ai-run and fake ai-quota |

Modules call each other only through the interfaces below.

## Plan format (TOML)

```toml
repo = "."
max_parallel = 4
rules = "Python 3.12, standard library only, no comments."
context = ["CONTRACT.md"]
final_verify = "python -m pytest -q"
review = "sonnet"

[limits]
agy = 2
copilot = 2
opencode = 3
codex = 2
auto = 2
local = 1

[[task]]
id = "combat"
worker = "agy"
level = "high"
files = ["rpg/combat.py"]
after = []
prompt = """Implement rpg/combat.py according to CONTRACT.md."""
verify = "python -c 'import rpg.combat'"
tests = ["tests/test_combat.py"]
review = "haiku"
retries = 3
timeout = 900
```

Defaults: `repo` = directory of the plan (relative path is resolved against the plan directory, `~` is expanded), `max_parallel` 4, `limits` `{"agy": 2, "copilot": 2, "opencode": 3, "codex": 2, "auto": 2, "local": 1}` (given values override only their keys), `rules` "", `context` [], `final_verify` None, `review` "none"; in a task `worker` "auto", `level` "medium", `after` [], `verify` None, `tests` [], `review` None (inherits the plan), `retries` 3, `timeout` 900, `model` None. `id`, `files` (non-empty list of glob patterns relative to the repo), and `prompt` are required. `tests` are glob patterns of tests that the worker must not modify; every pattern must match a file in the repo, so tests must be written and committed before the run. `review` allows `none`, `haiku`, `sonnet`, `opus`, `sol`, `astra`, and `cross`.

## `aiorch/plan.py`

```python
LEVELS = ["low", "medium", "high", "xhigh"]
WORKERS = ["auto", "opencode", "agy", "copilot", "codex", "claude", "local"]

class PlanError(Exception): ...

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

    def task(self, task_id: str) -> Task: ...

def load_plan(path: str | Path) -> Plan: ...
def validate(plan: Plan) -> list[str]: ...
def topo_order(plan: Plan) -> list[str]: ...
def depends_on(plan: Plan, a: str, b: str) -> bool: ...
def owns(task: Task, relpath: str) -> bool: ...
```

- `load_plan` reads TOML, fills in defaults, and returns a `Plan` with an absolute `repo`. Bad TOML or a missing required field raises `PlanError` with a clear message (which task, which field).
- `validate` raises `PlanError` on: duplicate `id`, `id` outside `[a-z0-9_-]+`, unknown dependency in `after`, a cycle (the message contains the tasks in the cycle), invalid `worker` or `level`, `retries` < 0, a missing `repo`, or file overlap. Overlap: two tasks neither of which (transitively) depends on the other, and some pattern of one matches the pattern of the other (`fnmatch(a, b) or fnmatch(b, a)`) or a file in the repo matches both patterns. Returns a list of warnings (for example a missing `context` file, a task without `verify`).
- `topo_order`: stable topological order (ties keep the plan order).
- `depends_on(plan, a, b)`: True if `a` transitively depends on `b`.
- `owns`: True if `relpath` (using `/`) matches some pattern via `fnmatch.fnmatchcase`; a pattern ending in `/**` matches everything under that directory.

## `aiorch/gitops.py`

```python
class GitError(Exception): ...

def git(repo: Path, *args: str, check: bool = True) -> str: ...
def ensure_clean(repo: Path) -> None: ...
def exclude_orch_dir(repo: Path) -> None: ...
def head(repo: Path) -> str: ...
def current_branch(repo: Path) -> str: ...
def create_worktree(repo: Path, path: Path, branch: str, base: str) -> None: ...
def remove_worktree(repo: Path, path: Path, branch: str | None = None) -> None: ...
def changed_files(wt: Path, base: str) -> list[str]: ...
def revert_files(wt: Path, base: str, paths: list[str]) -> None: ...
def commit_all(wt: Path, message: str) -> str | None: ...
def merge_branch(repo: Path, branch: str, message: str) -> None: ...
def list_orch_worktrees(repo: Path) -> list[Path]: ...
```

- `git` runs `git -C repo ...` and returns stdout without the trailing `\n`; on error with `check` it raises `GitError` with stderr.
- `ensure_clean`: raises `GitError` if `git status --porcelain` (ignoring `.ai-orch/`) is not empty or the repo has no commits.
- `exclude_orch_dir`: adds the line `.ai-orch/` to `.git/info/exclude` if it is not there (for a worktree, find the common git dir via `git rev-parse --git-common-dir`).
- `create_worktree`: `git worktree add -b branch path base` (creates parent directories).
- `remove_worktree`: `git worktree remove --force path`, then if `branch` is given, `git branch -D branch`; errors are ignored if the worktree no longer exists.
- `changed_files`: all files changed, added, or deleted against `base`, including untracked ones (`git add -A` and `git diff --cached --name-only base`), sorted.
- `revert_files`: for each path: if it exists in `base`, restore it (`git checkout base -- p`), otherwise delete the file; then `git add -A`.
- `commit_all`: `git add -A`, if nothing changed returns None, otherwise commits with the message (author from git config, with missing config use `-c user.name=ai-orch -c user.email=ai-orch@localhost`) and returns the sha.
- `merge_branch`: `git merge --no-ff -m message branch` in repo; on conflict `git merge --abort` and `GitError`.
- `list_orch_worktrees`: worktree paths under `repo/.ai-orch/wt/` from `git worktree list --porcelain`. Worktrees stay inside `repo/.ai-orch/wt`.

## `aiorch/runner.py`

```python
AI_RUN_ENV = "AI_ORCH_AI_RUN"
AI_QUOTA_ENV = "AI_ORCH_AI_QUOTA"
NEXT_LEVEL = {"low": "medium", "medium": "high", "high": "xhigh", "xhigh": "xhigh"}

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

def ai_run_cmd() -> list[str]: ...
def ai_quota_cmd() -> list[str]: ...
def alt_worker(worker: str) -> str: ...
def ladder(task: Task) -> list[tuple[str, str]]: ...
def build_prompt(plan: Plan, task: Task, workdir: Path, feedback: str | None) -> str: ...
def parse_tail(output: str) -> dict | None: ...
def call_worker(worker: str, level: str, prompt: str, cwd: Path, timeout: int, label: str | None = None, model: str | None = None) -> tuple[int, str, dict | None]: ...
def run_verify(cmd: str, cwd: Path, timeout: int = 600) -> tuple[bool, str]: ...
def run_task(plan: Plan, task: Task, workdir: Path, base: str, on_event: Callable[[str, str], None]) -> TaskResult: ...
```

- `ai_run_cmd`: `shlex.split(os.environ.get(AI_RUN_ENV) or "ai-run")` (tests substitute a fake script).
- `ai_quota_cmd`: `shlex.split(os.environ.get(AI_QUOTA_ENV) or "ai-quota")` (tests substitute a fake script).
- `ladder`: list of `(worker, level)` for attempts, length `task.retries + 1` (truncated): 1. `(w, l)`, 2. `(w, l)` with feedback, 3. `(w, NEXT_LEVEL[l])`, 4. `(alt_worker(w), NEXT_LEVEL[l])`, later entries repeat the last one.
- `alt_worker`: reads quotas from `ai-quota --json` (see CONTRACT; `copilot_remaining` and `agy_percent`, `null` = unknown; cache lives in `$AI_TEAM_CACHE` or `~/.cache/ai-team`). A failed or unparseable command yields unknown values. Available: agy >= 15 %, copilot >= 20 credits, opencode always (free: Zen + NVIDIA NIM); an unknown value counts as available (do not skip). Order: agy -> opencode, copilot; copilot -> opencode, agy; opencode -> agy, copilot; auto/claude -> itself; none available -> opencode.
- Fallbacks for `local` are, in order, `opencode`, `copilot`, `agy`. In the ai-orch fallback map, `local` is only a starting worker.
- `build_prompt` builds an English prompt: working directory `workdir` (absolute path), list of allowed files (`task.files`) with a sentence that other files must not be modified or created (changes outside will be discarded), `plan.rules`, a reference to files from `plan.context` (read them), `task.prompt` itself, the `task.verify` command (if present) with a sentence that it must pass, and at the end, if `feedback` is set, a "Previous attempt failed" section with the feedback text.
- Changes matching `task.tests` are always reverted, even if they are in `task.files`. The effective reviewer is `task.review`, otherwise `plan.review`. Review runs after verify, receives the diff of allowed files via stdin, and has a timeout of 600 seconds. `REVIEW: FAIL` triggers another attempt. If the process fails or the output format is wrong, the task may still succeed.
- Claude models are run with `claude -p --model {model} --allowedTools Read,Grep,Glob`, overridable via `AI_ORCH_REVIEW_CMD`. Models `sol` and `astra` are run with `codex exec --ephemeral --skip-git-repo-check --sandbox read-only` with effort `medium` and `approval_policy="never"`. The `AI_ORCH_REVIEW_CMD_GPT` variable overrides the command and substitutes `gpt-6.2-sol` or `gpt-6.3-astra` for `{model}`.
- `cross` picks the reviewer from the actual worker and model in the `<<<` line. For a Claude-family author it picks `sol`, for GPT it picks `sonnet`. For others it picks `sonnet`, and when `ai-usage --near-limit claude` exits with code 0 it chooses `sol`. A missing or failing command leaves `sonnet` for others.
- `parse_tail`: finds the last line starting with `<<< ` in the form `<<< worker model | 12s | exit 0 | credits 0.5 | /path/log` and returns `{"worker", "model", "duration", "exit", "credits", "log"}` (duration float in seconds, exit int, credits string); if the line is missing or has another shape -> None.
- `call_worker`: runs `ai_run_cmd() + [worker, "--level", level]` plus optional `["--model", model]` and the prompt in `cwd`, stdout+stderr combined, timeout `task.timeout + 60`; on timeout returns exit 124. Returns `(exit_code, output, parse_tail(output))`. If `label` is set, sets `AI_RUN_LABEL=label` for the subprocess while preserving the rest of the environment.
- `run_verify`: `subprocess.run(cmd, shell=True, cwd=cwd)`; returns `(returncode == 0, last 4000 characters of output)`; timeout -> `(False, "timeout")`.
- `run_task` for each attempt from `ladder`:
  1. `on_event(task.id, "attempt N: worker/level")`, `call_worker`.
  2. If the `<<< ` line is missing or exit != 0 -> attempt failed, feedback = last 3000 characters of output.
  3. `changed = gitops.changed_files(workdir, base)`; files outside `owns` -> `revert_files` and recorded in `reverted`.
  4. If after revert no owned file is changed -> failure, feedback "No allowed files changed: ...".
  5. If `verify` is set, `run_verify` in `workdir`; failure -> feedback = verify output.
  6. Success -> `TaskResult(ok=True)`. The next attempt continues from the current state of the worktree (nothing is deleted).
  After attempts are exhausted `TaskResult(ok=False, error=last reason)`. `model` and `credits` come from `parse_tail` (otherwise `"?"` and `"-"`).

## `aiorch/scheduler.py`

```python
@dataclass
class TaskState:
    id: str
    status: str
    result: TaskResult | None = None
    started: float | None = None
    finished: float | None = None
    worktree: str | None = None

class Orchestrator:
    def __init__(self, plan: Plan, on_event: Callable[[str], None] = print, keep_failed: bool = True): ...
    run_id: str
    run_dir: Path
    states: dict[str, TaskState]
    def run(self) -> dict: ...

def format_table(report: dict) -> str: ...
def load_report(repo: Path, run_id: str | None = None) -> dict: ...
```

- `status` is one of `pending`, `running`, `done`, `failed`, `skipped`.
- `run`: `validate`, `ensure_clean`, `exclude_orch_dir`; `run_id` = `YYYYmmdd-HHMMSS`; `run_dir` = `repo/.ai-orch/runs/<run_id>/`; symlink or file `repo/.ai-orch/runs/latest` -> `run_id`.
- A task is ready when all `after` tasks are `done`; if any is `failed` or `skipped`, the task becomes `skipped` (with a reason). At most `max_parallel` tasks run at once and at most `limits.get(worker, 2)` per `worker`.
- When a task starts (under the lock shared with merge): `base = head(repo)`, worktree `repo/.ai-orch/wt/<run_id>/<id>`, branch `orch/<run_id>/<id>`.
- Task run in `ThreadPoolExecutor`: `run_task`; success -> `commit_all(worktree, "orch(<id>): <first line of prompt, max 60 chars>")`, under the lock `merge_branch(repo, branch, "orch: merge <id>")`, `remove_worktree` including the branch, `done`. Merge conflict -> `failed`. Failure -> `failed`, worktree and branch stay (with `keep_failed`), path is recorded in the state.
- Events via `on_event` one line at a time with a timestamp: `[HH:MM:SS] <id>: <text>` (start, attempts, revert, verify, merge, done/failed, skip).
- After every state change it writes `run_dir/state.json`. At the end, if everything is `done` and `final_verify` is set, it runs it in `repo`.
- `run` returns and writes `run_dir/report.json`: `{"run_id", "repo", "ok", "duration", "tasks": [{"id", "status", "worker", "level", "model", "review", "attempts", "duration", "credits", "changed", "reverted", "error", "worktree"}], "final_verify": {"ok", "output"} | null}`. `review` is the last attempt result (`ok`, `fail`, `error`, or `null`). `ok` = everything `done` and `final_verify` passed (or is absent). `worker/level/model` come from the last attempt, `credits` is the sum of numeric credits of all attempts or `"-"`.
- `format_table`: text table (columns id, status, review, worker, level, model, attempts, time, credits) + a line with final_verify and the overall result + on failures the error and worktree.
- `load_report`: loads `report.json` of the given or last run, or `state.json` if the report does not exist yet.

## `aiorch/cli.py` + `aiorch/__main__.py`

`python -m aiorch <command>` and the wrapper `bin/ai-orch`.

- `check PLAN [--show-prompts]`: loads, validates, prints the order, parallel waves (tasks at the same dependency depth), warnings; with `--show-prompts` prints each task prompt (`build_prompt` with `workdir` = repo). Error -> exit 2.
- `run PLAN [--max-parallel N] [--only ID,ID]`: starts `Orchestrator`, events stream to stdout (flush), at the end `format_table`. Exit 0 if `ok`, otherwise 1, plan/git error 2. `--only` runs only selected tasks (dependencies outside the selection are treated as done).
- `status [REPO] [--run RUN_ID]`: `format_table(load_report(...))`.
- `clean [REPO]`: removes all worktrees under `.ai-orch/wt/` and branches `orch/*`, prints the count.
- `main(argv: list[str] | None = None) -> int`; `__main__.py` only `raise SystemExit(main())`.

## Verification

`python3 -m pytest -q tests`. Tests use a fake ai-run (`tests/fake_ai_run.py`, set via `AI_ORCH_AI_RUN="python /abs/tests/fake_ai_run.py"`) which writes files according to markers in the prompt, prints the line `<<< fake model | 1s | exit 0 | credits 0.1 | /dev/null`, and can simulate failure, writing outside allowed files, and success only on the Nth attempt. Tests also use a fake ai-quota (`tests/fake_ai_quota.py`, set via `AI_ORCH_AI_QUOTA`) returning JSON with `copilot_remaining` and `agy_percent`. Tests create temporary git repositories in `tmp_path`.

## Per-task mode (each task as a separate process / visible agent)

Claude starts a separate subagent for each task, which calls `ai-orch task`. Multiple `ai-orch` processes then work on one repo at the same time.

### Inter-process lock
`aiorch/scheduler.py` has `repo_lock(repo)` - a context manager using `fcntl.flock` on the file `repo/.ai-orch/lock` (creates it). It is held around: selecting `base` + `create_worktree`, `merge_branch` + `remove_worktree`, and every read-modify-write of `state.json`. `Orchestrator` uses it too (inside its threading lock).

### Functions in `aiorch/scheduler.py`
```python
def repo_lock(repo: Path): ...
def waves(plan: Plan) -> list[list[str]]: ...
def prepare(plan: Plan) -> dict: ...
def run_single(plan: Plan, run_id: str, task_id: str, on_event: Callable[[str], None] = print) -> dict: ...
def finish(plan: Plan, run_id: str) -> dict: ...
```
- `waves`: tasks grouped by dependency depth (wave 0 = no dependencies), in plan order.
- `prepare`: `validate`, `ensure_clean`, `exclude_orch_dir`, new `run_id` and `run_dir`, `latest`, writes `state.json` in report format with all tasks `pending`; returns `{"run_id", "run_dir", "waves"}`.
- `run_single`: under the lock loads `state.json`; if any dependency is not `done` -> `RuntimeError("dependencies are not done: a, b")`; if the task is neither `pending` nor `failed` -> `RuntimeError`. Sets `running`, then does exactly the same as `Orchestrator._run_one` (worktree `wt/<run_id>/<id>`, branch `orch/<run_id>/<id>`, `run_task`, commit, merge, cleanup, `keep_failed`), events `[HH:MM:SS] id: text` via `on_event`. At the end, under the lock, rewrites only this task's record in `state.json` (format as an item of `tasks` in the report). Returns that record.
- `finish`: under the lock loads `state.json`, marks `pending` tasks whose dependency is `failed`/`skipped` as `skipped`; if everything is `done` and `final_verify` is set, runs it; writes `report.json` (same format as `Orchestrator.run`) and returns it.
- `Orchestrator._run_one` and `run_single` share one helper function; do not copy the logic.

### `aiorch/runner.py`
`call_worker(..., label: str | None = None)` - if `label` is set, sets the environment variable `AI_RUN_LABEL=label` for the subprocess (preserving the rest of the environment). `run_task` passes `label=task.id`.

### CLI
- `prepare PLAN [--json]`: calls `prepare`; without `--json` prints `run_id` and waves (`wave 1: a, b`), with `--json` prints the JSON result. Exit 2 on plan/git error.
- `task PLAN --run RUN_ID --id ID`: `run_single`, events streamed (flush), at the end one line `ORCH <id> <status> <worker>/<level> <model> attempts=<n> time=<s>s credits=<k>` and on failure another line `ERROR: <error>` and `WORKTREE: <path>`. Exit 0 `done`, 1 `failed`, 3 unmet dependencies, 2 plan error.
- `finish PLAN --run RUN_ID`: `finish` + `format_table`, exit 0 if `ok`, otherwise 1.
