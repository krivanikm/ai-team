# ai-team contract

Public, English-only, generic. No personal data: no real names, emails, home paths (`/home/<user>`), LAN IPs, hostnames, API keys, tokens. Use `~` and placeholders (`http://127.0.0.1:8080/v1`, `example-host`). No code comments. Python 3.11+, stdlib only (tomllib). Bash only where trivial.

## Layout
```
bin/ai-run            worker launcher (Python)
bin/ai-usage          quota snapshot for Claude and Codex + --prefer
bin/ai-quota          Copilot credits and Antigravity quota (cached)
bin/ai-review         bounded second opinion from the other model family
bin/ai-orch           wrapper for the aiorch package
aiorch/               orchestrator package (plan.toml, worktrees, verify, retry, review)
config/config.example.toml
config/config.unattended.toml          opt-in worker commands
opencode/team.md                       team rules for lead agents
opencode/opencode.example.jsonc        agents, commands, permissions, creative variants
opencode/plugins/team-handoff/index.ts escalate tool, quota handoff, start side by quota
claude-code/agents/*.md                Claude Code subagents wrapping ai-run
claude-code/skills/router/SKILL.md     routing skill
codex/AGENTS.md                        brief for Codex as an equal lead
cloud-llm/                             on-demand Colab/Kaggle llama.cpp endpoints
tests/                                 pytest, stub workers, no network
install.sh  README.md  LICENSE (MIT)
```

## Paths and environment
- Config: `$AI_TEAM_CONFIG` or `~/.config/ai-team/config.toml`. Missing file = built-in defaults equal to `config/config.example.toml`.
- Cache: `$AI_TEAM_CACHE` or `~/.cache/ai-team/` containing `logs/`, `runs.tsv`, `running/`, `quota.json`, `local.lock`.
- Local model list: `[workers.local] models` in config. OpenCode config path: `[workers.local] opencode_config`, default `~/.config/opencode/opencode.json`.

## config.toml schema
```toml
[auto]
low = ["opencode", "copilot", "codex", "agy", "local"]
medium = ["agy", "opencode", "codex", "copilot", "local"]
high = ["codex", "agy", "copilot", "opencode"]
xhigh = ["codex", "agy", "copilot", "opencode"]

[quota]
copilot_min_credits = 20
agy_min_percent = 15
codex_max_used_percent = 90

[workers.opencode]
command = ["opencode", "run", "--agent", "plan", "--model", "{model}", "{prompt}"]
[workers.opencode.models]
low = ["opencode/big-pickle", "opencode/deepseek-v4.1-flash-free"]
default = ["opencode/deepseek-v4.1-flash-free", "opencode/big-pickle"]
creative = ["opencode/deepseek-v4.1-flash-free#creative"]

[workers.codex]
command = ["codex", "exec", "--sandbox", "read-only", "-c", "model_reasoning_effort=\"{effort}\"", "-m", "{model}", "{prompt}"]
[workers.codex.models]
"code.low" = ["gpt-6-luna:medium"]
"code.medium" = ["gpt-6.2-sol:medium"]
"code.high" = ["gpt-6.2-sol:high", "gpt-6.3-astra:medium"]
"code.xhigh" = ["gpt-6.3-astra:high"]
"text.medium" = ["gpt-6-luna:medium"]

[workers.agy]
command = ["agy", "-p", "{prompt}", "--model", "{model}", "--sandbox", "--mode", "plan"]
[workers.agy.models]
low = ["gemini-4-hydrogen-low"]
medium = ["gemini-4-hydrogen-medium"]
high = ["gemini-4-hydrogen-high"]
xhigh = ["gemini-4-hydrogen-xhigh"]

[workers.copilot]
command = ["copilot", "-p", "{prompt}", "--plan"]
model_flag = ["--model", "{model}"]
[workers.copilot.models]
default = ["auto"]

[workers.claude]
command = ["claude", "-p", "{prompt}", "--model", "{model}", "--permission-mode", "plan"]
[workers.claude.models]
default = ["haiku"]

[workers.local]
command = ["opencode", "run", "--agent", "plan", "--model", "{model}", "{prompt}"]
models = ["lan/qwen3.6-35b"]
opencode_config = "~/.config/opencode/opencode.json"
timeout = 2400
```
- Model chain lookup order: `"<kind>.<level>"`, `"<kind>"`, `"<level>"`, `"default"`. Kinds: `code` (default), `text`, `vision`, `creative`. `creative` falls back to `text` lookups before level lookups.
- `model:effort` splits into `{model}` and `{effort}`; when no effort is given, `{effort}` = level (`--effort` overrides). `copilot` with model `auto` omits `model_flag`.
- `#creative` variant suffix is passed through to OpenCode (`provider/model#creative`); for `local` it is appended only if the OpenCode config defines that variant for that model.

## ai-run CLI
`ai-run <auto|worker> [--level low|medium|high|xhigh] [--kind code|text|vision|creative] [--model M] [--effort E] "prompt"`
- Prints `>>> <worker> <model> (level L, kind K) in <cwd>`, `>>> log: <path>`, the last 60 log lines, and ends with exactly
  `<<< <worker> <model> | <seconds>s | exit <rc> | credits <n|-> | <log path>`.
- On a rate-limit/quota message (regex: rate.?limit|usage limit|quota|exceeded|429|too many requests|insufficient|out of credits|resource.?exhausted|model is unavailable) tries the next model, then the next worker (auto only).
- Exit 0 ok, 2 usage error, 3 nothing available (`<<< exhausted (last: …) -> use a stronger fallback | <log|->`), otherwise the worker's exit code.
- `auto` skips copilot below `copilot_min_credits`, agy below `agy_min_percent`, codex when `ai-usage --near-limit codex` exits 0 or `AI_RUN_SKIP_CODEX=1`.
- `local`: reads each model's provider `baseURL`/`apiKey` from the OpenCode config (supports `{file:path}` and `{env:VAR}`), checks `GET <baseURL>/models` (5 s, Bearer key if set) lists the model id, else skips with a reason; one GPU at a time via `flock` on `local.lock` (auto: non-blocking, direct: wait 600 s); timeout from config.
- Appends to `runs.tsv`: `time  worker  model  cwd  seconds  rc  credits  prompt[:70]`. Writes `running/<pid>-<worker>` while running.
- `AI_RUN_TIMEOUT` overrides timeout (default 900, local 2400). `AI_RUN_LABEL` labels the running file.

## ai-usage CLI
`ai-usage` prints used % for Claude (5 h / 7 d, from `~/.cache/ai-team/claude-usage.json` written by `ai-usage --capture-claude` reading the Claude Code statusline JSON on stdin) and Codex (from latest `~/.codex/sessions/**/*.jsonl` `token_count.rate_limits`). `--near-limit claude|codex` exit 0 if any fresh window ≥ 90. `--prefer` prints `claude` or `chatgpt` using stale-but-unreset values as lower bounds (both known: lower max wins, tie chatgpt; one known: it if < 70 else the other; none: chatgpt). `--panel` compact table.

## ai-review CLI
`ai-review claude|gpt [question.txt]` reads stdin when the file is omitted (`echo "question" | ai-review gpt`), bounded 120 s, prints the opinion. `claude` → `claude --print --model opus …`, `gpt` → `codex exec --sandbox read-only … --output-last-message`. Aliases `opus`=`claude`, `astra`=`gpt`. Models configurable in config `[review]`.

## Agent-driven install (primary install path)
The user hands the whole repo to their coding agent (Claude Code, Codex, OpenCode, Copilot CLI, Gemini/agy…) and says "install this". Therefore:
- `AGENTS.md` (root, plus `CLAUDE.md` = one line `@AGENTS.md`) is the install guide written FOR an agent: what the project is, step list, at most four questions (preferred lead side, worker accounts, cloud endpoints, unattended workers), what never to do (overwrite existing configs, print/commit secrets, push), how to verify, how to uninstall.
- `install.sh` is idempotent and non-interactive by default: `./install.sh [--dry-run] [--yes] [--cloud] [--unattended] [--prefix ~/.local] [--only bin,opencode,claude,codex] [--uninstall]`.
  - Detects installed CLIs (`opencode`, `claude`, `codex`, `copilot`, `agy`, `gh`, `kaggle`, `colab`, `cloudflared`) and prints a table; components for missing CLIs are skipped with a note.
  - Symlinks `bin/*` into `<prefix>/bin`; copies the `aiorch` package path via the `bin/ai-orch` wrapper (no pip needed).
  - Writes `~/.config/ai-team/config.toml` only if absent; enables only detected workers in `[auto]` chains. Default commands use planning or read-only modes.
  - `--unattended` warns that workers may edit and run commands without approval, selects `config/config.unattended.toml`, and changes only the matching wrapper agent's `ai-run <worker> *` shell rule from `ask` to `allow`. Never merge global `permission` or `permissions` keys.
  - `--cloud` independently includes `colab` and `kaggle` under both `provider` and `providers` and appends `colab/gpt-oss-20b` and `kaggle/qwen3.6-35b` to the new local model list. Neither opt-in is implied by `--yes`.
  - OpenCode: copies plugin to `~/.config/opencode/plugins/team-handoff/`, `team.md` to `~/.config/opencode/team.md`; merges agents/commands/variants from `opencode.example.jsonc` into the user's `opencode.json` with a Python JSON merge that never overwrites existing keys, after a timestamped backup. Warn before dropping `//` comments and give the backup path. `--dry-run` reports the proposed changes without writing files.
  - Claude Code: copies agents to `~/.claude/agents/` and the skill to `~/.claude/skills/router/` (skip existing files unless `--yes`).
  - Codex: appends an `ai-team` section to `~/.codex/AGENTS.md` between `<!-- ai-team:start -->` / `<!-- ai-team:end -->` markers (replace on reinstall).
  - Ends with `ai-team doctor` style checks: `ai-run --help`, `ai-usage`, `python3 -m pytest -q` in repo, and prints next steps.
  - `--uninstall` removes matching symlinks and unchanged files or restores verified original backups, without creating additional backups. Back up and keep modified files, removing only the managed Codex marker section. Manifest: `~/.config/ai-team/installed.txt`.
- `bin/ai-doctor` prints detected CLIs, config path, which workers auto will use, local endpoints reachability.

## Privacy gate
- `tests/test_privacy.py` scans tracked files for `/home/[a-z]`, RFC 1918 IPv4 addresses, email-like strings (except `noreply@` placeholders), and alphanumeric token patterns (`sk-` or `ghp_` plus at least 16 characters, `hf_` or `KGAT_` plus at least 20). It does not detect all personal data or secrets.
- Local model provider in examples is named `lan` (not a hostname), baseURL `http://127.0.0.1:8080/v1`.

## ai-quota CLI
`ai-quota [--refresh] [--json]` caches to `quota.json` (10 min). Fields: `copilot_remaining`, `copilot_entitlement`, `copilot_reset`, `agy_percent` (remaining %, 0-100); unknown = `null`. Text output: `copilot 61/200 · agy 80%` with `?` for unknown. Sources: `gh api /copilot_internal/user` and `agy usage`; each with timeout 40 s; failures give `null`, exit 0.
ai-run auto reads `ai-quota --json`: skip copilot only if `copilot_remaining` is a number `< copilot_min_credits`; skip agy only if `agy_percent` is a number `< agy_min_percent`; `null` = do not skip.
