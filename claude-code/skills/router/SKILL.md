---
name: router
description: Routing tasks among workers - auto-worker (picks by itself), opencode-worker (OpenCode, free Zen models), agy-worker (Google agy, Gemini 4 Hydrogen), copilot-worker (GitHub Copilot CLI), codex-worker (OpenAI Codex CLI), sonnet-worker, haiku-worker and the main lead. Shows remaining quota and recent runs, splits work into parts, picks a worker and level/model, sends tasks in parallel and verifies the result. Use before every non-trivial implementation and whenever the user says "quota", "how much quota is left", "worker status", "what are workers doing", "give it to copilot/codex/antigravity/opencode/sonnet/haiku", "split it among workers", "who should do it", "router" or "/router".
---

# Worker router

Communicate briefly. Goal: as little Claude usage as possible, work split among external workers, quality verified by the main model.

## Status and quota
- `ai-quota` - Copilot remaining credits and Antigravity weekly quota (cached for 10 minutes, unknown shown as `?`), `--refresh` bypasses the cache, `--json` for machine-readable output; recent runs are in `~/.cache/ai-team/runs.tsv` and logs in `~/.cache/ai-team/logs/`.
- `ai-usage` shows used % for Claude and Codex (5 h / 7 days) plus Copilot/agy quota; `ai-usage --prefer` prints the side with more headroom (`claude`|`chatgpt`).
- Logs: `~/.cache/ai-team/logs/`, run overview: `~/.cache/ai-team/runs.tsv`.

When the user only asks about status, run `ai-quota` and show the output, nothing else.

## Who picks the worker
The main model picks the worker by the table below (or the user does). Copilot is just an ordinary worker, not a decision maker. `auto` = fixed order by level and quotas.

## Task procedure
1. **Split** the task into independent parts with clear file ownership (one file = one worker). If parts share an interface (CSS class names, API, types), write it into every part's task.
2. **Assign** a worker by the table below (or auto-worker / `worker = "auto"` when it does not matter).
3. **Prepare git**: external workers run only in a git repository with a clean state. If there is no git, run `git init` + `.gitignore` + an initial commit (local, reversible) and say so in one sentence.
4. **Run in parallel** in one step (subagent / Agent tool, each with its own task). Tell the user in one line: who got what.
5. **Verify**: `git diff --stat`, build/tests, for web take a screenshot (chromium --headless). Check in `runs.tsv` or by the `<<< ` line that the external worker really did the task - if it is missing, Haiku did it itself; say so.
6. Do not repeat a bad result blindly - fix it via sonnet-worker or yourself. Commit (no AI attribution).
7. At the end a short table: worker, model, task, result, time/quota.

## How to determine difficulty
Ask: how many files, what logic, how clear the task is, whether it needs this session's context.
- **low**: the result can be described in 3 sentences, no decisions, errors are easy to spot (HTML section from a template, config, .gitignore, translation, renaming, CRUD boilerplate).
- **medium**: clear task, 1-3 files, common logic (whole page, CSS theme, CLI script, module with tests).
- **high**: more files at once, algorithms, state/concurrency, API integration, larger refactoring - but the task is still clear.
- **lead itself**: unclear task, architecture to choose, unknown cause of a bug, review, security.
- When in doubt pick one level higher; if the result does not fit, try the next level up or sonnet-worker.
- Do not delegate: 1-2 tool calls.

## Orchestrator ai-orch (default way for 2+ tasks)
When work can be split into 2 or more parts (or a single part has a clear `verify`), do not use the Agent tool with wrappers - write a plan and run `ai-orch`. It saves Claude tokens (no Haiku middlemen), guards files, verifies and retries on its own.

1. The repo must be git with a clean state (otherwise `git init` / commit). If there is a shared interface, first write it to a file in the repo (CONTRACT.md / SPEC.md) and commit it.
2. Write the plan to `<repo>/.ai-orch/plan.toml` (the directory is ignored, `repo = ".."`):
   ```toml
   repo = ".."
   rules = "language, libraries, style; no comments in code"
   context = ["CONTRACT.md"]
   final_verify = "python -m pytest -q"
   [limits]
   agy = 2
   [[task]]
   id = "combat"
   worker = "auto"         # auto (by level and quota)|opencode|agy|copilot|codex|claude|local
   level = "high"          # low|medium|high|xhigh
   files = ["rpg/combat.py"]   # glob patterns it may change; parallel tasks must not overlap
   after = []              # dependencies (runs after they are merged)
   prompt = """what exactly to do"""
   verify = "command that must pass"   # always set when possible - without it there is no feedback
   tests = ["tests/test_combat.py"]   # test-first: the lead writes and commits tests BEFORE the run; the worker must not change them (changes are reverted)
   review = "cross"        # none|haiku|sonnet|opus|sol|astra|cross - after verify checks the diff (claude -p or codex read-only); cross = different family than the real author; FAIL = next attempt with feedback (also at plan level)
   ```
   - **Quality first:** for non-trivial logic write the key tests yourself (contract + examples), commit them, put them in `tests`, and set `review = "sonnet"` (for security/architecture `opus`). Unclear tasks are not caught by tests - that is why the lead writes the tests, not the worker.
   - Never symlink `node_modules` in `verify` (use `npm ci --prefer-offline`).
3. `ai-orch check <plan>` (validation, waves, warnings; `--show-prompts` shows prompts).
4. **By default visibly (the user wants to see named workers):** `ai-orch prepare <plan> --json` -> you get `run_id` and waves. For each task in a wave launch in one step a subagent with `subagent_type` by the task's `worker` (`opencode` -> opencode-worker, `agy` -> agy-worker, `copilot` -> copilot-worker, `codex` -> codex-worker, `auto` -> auto-worker), `description` = "<worker>: <what it does>" and prompt:
   `Orchestrator mode. Repo: <repo>, id: <id>. Command: ai-orch task .ai-orch/plan.toml --run <run_id> --id <id>`
   Start the next wave when its dependencies finish (exit 3 = dependencies are not ready yet). At the end `ai-orch finish <plan> --run <run_id>` (table + final_verify).
   Without the need for visibility (long overnight runs): `ai-orch run <plan>` via Bash with `run_in_background: true`.
5. When done: `ai-orch status <repo>`, check `git log`/`git diff` of merged changes, for web/games take a screenshot. Failed tasks have a worktree in `.ai-orch/wt/...` - look at the diff, fix the plan/prompt and run the task again (`ai-orch task` with the same run_id also works for a failed task), or give it to sonnet-worker. At the end `ai-orch clean <repo>`.
- What it does itself: each task in its own git worktree, changes outside `files` are discarded, `verify` failures are retried with feedback (2nd attempt the same, 3rd higher level, 4th fallback worker by quota - free opencode has priority, copilot and agy below their configured minimum quota are skipped), success is merged `--no-ff` into the current branch, dependent tasks are skipped after a failure, at the end `final_verify`. Logs: `.ai-orch/runs/<id>/state.json|report.json`.
- Commits are local to the given repo only, nothing is pushed.
- A single small task without verification is fine with `ai-run <worker> --level L "..."` directly in Bash.

## Leads, swarm and review
Rules for leads (cheap start `chatgpt`/`claude` -> escalation `astra`/`opus`), swarms with the split checked by a strong model and review by the other model family are in `~/.config/opencode/team.md`; they apply equally in Claude Code and Codex.

## Who does what

| Task | Worker | Level |
|---|---|---|
| finding files/text, summarizing logs, translations, simple shell work | haiku-worker | - |
| boilerplate, mechanical change, renaming, formatting, simple file | opencode-worker (free Zen) or local-worker (LAN/Colab/Kaggle, when running) | low |
| common implementation from a clear spec (page, module, script) | agy-worker, opencode-worker (Zen deepseek/big-pickle) or copilot-worker | medium |
| artistic tasks (story, poems, names, ideas, script) | opencode-worker or local-worker with `--kind creative` (higher temperature) | by difficulty |
| harder implementation, larger refactoring, algorithm, debug | codex-worker or agy-worker | high/xhigh |
| when it does not matter who: by level and quota | auto-worker | by difficulty |
| second parallel piece of mechanical work | copilot-worker | low/medium |
| work following session context, needs certainty, tests, debug with a known cause | sonnet-worker | - |
| architecture, design, splitting work, hard debug, review, unclear task | main lead itself | - |
| 1-2 tool calls | main model itself, do not delegate | - |

## Automatic model selection (ai-run)
- `ai-run <worker> --level low|medium|high|xhigh "task"` - the model is set automatically:
  - agy: low -> gemini-4-hydrogen-low, medium -> medium, high -> high, xhigh -> xhigh
  - opencode: free Zen, NVIDIA NIM only as last fallback (often overloaded, weaker models). low: big-pickle -> deepseek-v4.1-flash-free -> other Zen -> NIM; medium/high: deepseek -> big-pickle -> other Zen -> NIM (minimax -> nemotron-ultra -> glm -> kimi). `--kind creative`: deepseek#creative -> big-pickle#creative -> minimax#creative (temperature 1.0). On rate limit automatically the next one.
  - local: models from `[workers.local] models` in config.toml (`provider/model`, provider defined in opencode.json); before a run it checks that the server is up and serves the model, otherwise it skips; one GPU = `flock` (in auto a busy one is skipped, direct waits 10 min); timeout from config (default 40 min). A new local model (Qwen, Gemma, DeepSeek...) = add an entry and a provider. For creative it uses the `#creative` variant if the model has one.
  - copilot: `auto` (Copilot picks itself)
  - codex: model:effort by `--kind` x level, later entries are fallbacks on a limit; `--effort E` / `--model M` overrides; sandbox workspace-write, approval never. Defaults in the config example:

    | kind \ level | low | medium | high | xhigh |
    |---|---|---|---|---|
    | code (default) | luna:medium | sol:medium | sol:high -> astra:medium | astra:high |
    | text (review, summary, translation) | luna:medium | luna:medium | sol:high | astra:medium |

    (sol = gpt-6.2-sol, astra = gpt-6.3-astra, luna = gpt-6-luna; exact chains are in `[workers.codex.models]` of `config.toml`)
    Pick kind and level for codex consciously by the task, not automatically high; astra only for really hard things.
- `ai-run auto --level L "task"` picks a worker by level and quotas, switches to the next on a limit:
  - fixed order:
  - low: opencode -> copilot -> codex -> agy -> local
  - medium: agy -> opencode -> codex -> copilot -> local
  - high/xhigh: codex -> agy -> copilot -> opencode
  - copilot and agy are skipped below their configured minimum quota (missing value is not skipped); exit 3 = nobody has quota -> sonnet-worker.
- Pass `--model` only when the user specifies it.

## Task for an external worker
External workers start without context. The task must contain:
- the absolute directory path and exactly which files it may change (and which not),
- requirements and constraints (language, libraries, style - no comments in code),
- shared interface with other workers,
- verification command (build/test) and what to return (briefly).

## Running
- For 2+ tasks use `ai-orch` (above). For one task the subagent / Agent tool with `subagent_type` auto-worker / opencode-worker / agy-worker / copilot-worker / codex-worker / sonnet-worker / haiku-worker - the conversation shows who is running.
- Directly without a subagent (cheaper when you have context and wait for the result): Bash `ai-run ...` in the target directory, long runs with `run_in_background`. Output ends with the line `<<< worker model | time | exit | quota | log`.
- The user may pick a worker themselves ("give it to copilot") - respect it.
