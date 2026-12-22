# ai-team

ai-team gives one coding agent a team of workers without buying anything new.
A cheap lead runs the conversation, escalates hard problems to a strong lead,
and hands mechanical work to whichever worker still has quota. Work is split
into parallel parts only after a strong model of the other family approves the
split, and non-trivial changes are reviewed by the family that did not write
them.

It is plain configuration plus a few small Python 3.11+ scripts (standard
library only). No server, no daemon, no pip install.

## How it was made

ai-team is my idea, and I use it in my own work. I wanted several coding agents
to work as one team instead of switching between them by hand. I decided what it
should do, and AI coding agents wrote the code, tests and documentation.

## Quick start

Clone the repository, open your coding agent (Claude Code, Codex, OpenCode,
Copilot CLI, Gemini/agy, or any agent that reads `AGENTS.md`) in the folder,
and say:

```
install ai-team
```

The agent reads `AGENTS.md`, detects your CLIs, shows the plan, asks up to four
questions, installs, and runs `ai-doctor` and the test suite. Existing config
files are backed up before a merge.

## Manual install

```
./install.sh --dry-run
./install.sh
ai-doctor
python3 -m pytest -q
```

Options:

- `--dry-run` prints what would change and writes nothing.
- `--yes` allows replacing existing Claude Code files, not unattended execution.
- `--unattended` selects `config/config.unattended.toml` and lets OpenCode
  worker agents launch their own `ai-run <worker> *` command without asking.
- `--cloud` adds Colab and Kaggle to OpenCode and the local worker's model
  list. It does not start either service.
- `--prefix <dir>` installs commands in `<dir>/bin` (default `~/.local/bin`).
- `--only bin,opencode,claude,codex` limits which components are installed.
- `--uninstall` removes symlinks, the Codex marker section, and copied files
  that are unchanged since install, using `~/.config/ai-team/installed.txt`.
  It restores pre-existing files from their install backups if the installed
  versions are unchanged. Modified files are backed up and kept, except that
  the managed Codex section is removed.

The installer is idempotent and non-interactive. It detects `opencode`,
`claude`, `codex`, `copilot`, `agy`, `gh`, `kaggle`, `colab`, and
`cloudflared`, and skips components whose CLI is missing. It creates
`config.toml` only if absent and preserves existing OpenCode settings. A
merge rewrites `opencode.json` as JSON; if it contains `//` comments, the
installer warns and prints the backup path. Reinstalling without an opt-in
flag does not revoke previous grants or remove providers. Review existing
settings before upgrading or switching modes.

## Security model

Workers can run shell commands in your repository. By default, OpenCode asks
before a wrapper launches a worker. Worker CLIs use planning or read-only
modes; a non-interactive CLI may deny a request rather than prompt. The
installer never grants global OpenCode permissions. Your own CLI settings
and project configuration still apply.

`--unattended` is opt-in. It allows edits and shell commands without your
approval. Use a separate Git worktree to isolate changes, or a container to
restrict access to the host. A worktree alone is not a security sandbox.

`ai-orch` runs `verify` commands from `.ai-orch/plan.toml` through a shell.
Treat plans like Makefiles: read them first and run only plans you trust.
Cloud tunnels expose public URLs protected only by the key. Keep it private
and stop the endpoints after use.

## Architecture

```
                   +----------------------+
  you -----------> | cheap lead          |
                   | claude / chatgpt    |
                   +----------+-----------+
                              | hard task
                              v
                   +----------------------+
                   | strong lead          |
                   | opus / astra         |
                   +----------+-----------+
                              | ai-run --level
        +---------+-----------+-----------+---------+
        v         v           v           v         v
   opencode    codex        agy       copilot    claude
   (free)    (ChatGPT)   (Gemini)   (credits)  (Haiku)
        \         |           |           |         /
         +--------+-----+-----+-----------+--------+
                          v
               ai-orch swarm, worktrees,
               verify, retry, cross-family review

  optional on demand:  local LAN endpoint | Colab T4 | Kaggle 2xT4
```

## Workers

| Worker   | What it is                          | Strength                              | Quota signal                     |
|----------|-------------------------------------|---------------------------------------|----------------------------------|
| opencode | OpenCode with free Zen models       | boilerplate, routine edits            | free                             |
| codex    | OpenAI Codex CLI on a ChatGPT plan  | nontrivial logic, algorithms, debug   | `ai-usage` (5 h and 7 d windows) |
| agy      | Antigravity CLI (Gemini)            | modules, refactors, full pages        | `ai-quota` (weekly percent)      |
| copilot  | GitHub Copilot CLI                  | parallel repository work              | `ai-quota` (monthly credits)     |
| claude   | Claude Code                         | tasks on the Claude side              | `ai-usage` (5 h and 7 d windows) |
| local    | LAN, Colab, or Kaggle LLM endpoint  | cheap routine and creative work       | free; one GPU at a time          |

`ai-run auto --level L` walks the `[auto]` chain for that level and skips a
worker whose quota is below its threshold. Unknown quota never skips a worker.

## Tools

### ai-run

Launches one worker and reports the result.

```
ai-run auto --level medium "add pagination to the user list endpoint"
ai-run codex --level high "find why the cache test is flaky"
ai-run opencode --kind creative "write three release names"
ai-run auto --model gpt-6.2-sol:high --effort high "refactor the parser"
```

Flags: `--level low|medium|high|xhigh`, `--kind code|text|vision|creative`,
`--model M`, `--effort E`. The prompt is the last argument.

- Prints `>>> <worker> <model> (level L, kind K) in <cwd>`, the log path, the
  last 60 log lines, and a final line
  `<<< <worker> <model> | <seconds>s | exit <rc> | credits <n|-> | <log path>`.
- On a rate-limit or quota message it tries the next model, then the next
  worker when running `auto`.
- Exit `0` success, `2` usage error, `3` nothing available, otherwise the
  worker's exit code.
- Every run is appended to `~/.cache/ai-team/runs.tsv`; running workers appear
  in `~/.cache/ai-team/running/`.
- `AI_RUN_TIMEOUT` overrides the timeout (default 900 s, local 2400 s);
  `AI_RUN_LABEL` names the running entry; `AI_RUN_SKIP_CODEX=1` drops codex
  from `auto`.

### ai-usage

Shows used percent for the Claude windows (5 h, 7 d) and the Codex windows
from the latest local session, plus a marker for near-limit windows.

```
ai-usage
ai-usage --panel
ai-usage --prefer
ai-usage --near-limit codex
```

- `--near-limit claude|codex` exits `0` when any fresh window is at 90 % or
  more, so `ai-run` can skip that worker.
- `--prefer` prints `claude` or `chatgpt` by remaining quota; when both are
  unknown it prints `chatgpt`.
- Claude numbers come from the cache file written by `ai-usage --capture-claude`
  (fed the Claude Code statusline JSON on stdin).

### ai-quota

One cached quota snapshot for Copilot credits and Antigravity.

```
ai-quota
ai-quota --refresh
ai-quota --json
```

Cached for 10 minutes in `~/.cache/ai-team/quota.json`. Text output looks like
`copilot 61/200 · agy 80%`; unknown values show `?`. Fields:
`copilot_remaining`, `copilot_entitlement`, `copilot_reset`, `agy_percent`.
Failures produce `null` and exit `0`, so a missing `gh` or `agy` never blocks a
run.

### ai-review

A second opinion from the other model family, with a 120-second limit. Pipe
the question to stdin or pass an optional file path. The opinion goes to stdout.

```
echo "question" | ai-review gpt
ai-review claude question.txt
```

`claude` (alias `opus`) uses Claude; `gpt` (alias `astra`) uses Codex in
read-only mode. Model names live under `[review]` in the config.

### ai-orch

Orchestrates a swarm from a plan file at `<repo>/.ai-orch/plan.toml`. Each task
gets its own git worktree, its own files, a verify command, bounded retries,
and a cross-family review.

```toml
[[task]]
name = "api"
files = ["src/api.py"]
worker = "opencode"
level = "low"
verify = "python3 -m pytest -q tests/test_api.py"
review = "cross"
```

```
ai-orch check
ai-orch run
ai-orch status
```

Before a swarm starts, send the split to a strong model of the other family for
approval. Independent parts run in parallel; parts with dependencies run in
order.

### ai-doctor

Prints the detected CLIs, the config path, which workers `auto` will use, and
whether each local endpoint answers.

```
ai-doctor
```

## Configuration

The config is `$AI_TEAM_CONFIG` or `~/.config/ai-team/config.toml`. A missing
file means built-in defaults identical to `config/config.example.toml`. The
cache lives in `$AI_TEAM_CACHE` or `~/.cache/ai-team/` and holds `logs/`,
`runs.tsv`, `running/`, `quota.json`, and `local.lock`.

Key sections of `config/config.example.toml`:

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
```

Model chains are looked up in this order: `"<kind>.<level>"`, `"<kind>"`,
`"<level>"`, `"default"`. Kinds are `code` (default), `text`, `vision`, and
`creative`. A `model:effort` entry sets `{model}` and `{effort}`; without an
effort, `{effort}` equals the level. Copilot with model `auto` omits
`--model`.

For the local worker, list the models to try and the OpenCode config that
holds their provider credentials:

```toml
[workers.local]
models = ["lan/qwen3.6-35b"]
opencode_config = "~/.config/opencode/opencode.json"
timeout = 2400
```

Each model's provider entry supplies `baseURL` and `apiKey`; `{file:path}` and
`{env:VAR}` references are resolved. Before use, `ai-run` requests
`GET <baseURL>/models` and skips the model with a reason if it is unreachable
or the model id is not listed. A `flock` on `local.lock` keeps a single GPU
busy at a time: `auto` skips a busy local worker, a direct `ai-run local`
waits up to 600 seconds.

## Creative kind

Use `--kind creative` for prose, names, story, and ideas; workers run at a
higher temperature. Lookup for `creative` tries `"creative.<level>"`,
`"creative"`, then the `text` lookups before the level lookups. For OpenCode,
the `#creative` suffix is passed through as `provider/model#creative`. For the
local worker the suffix is appended only when the OpenCode config defines that
variant for that model.

```
ai-run auto --kind creative "draft the changelog intro"
```

## Cloud LLMs

Install with `./install.sh --cloud` to include these on-demand endpoints:

- Colab T4 serving `gpt-oss-20b`.
- Kaggle 2xT4 serving `Qwen3.6-35B-A3B`.

Before starting either endpoint, generate a random key:

```sh
mkdir -p ~/.config/ai-team
umask 077; openssl rand -hex 32 > ~/.config/ai-team/cloud-llm.key
chmod 600 ~/.config/ai-team/cloud-llm.key
```

The key must be at least 32 characters and the file must have mode `600`.
The Colab runtime receives the key file. The Kaggle kernel receives only
its SHA-256 hash during setup. To rotate the key, stop both endpoints,
regenerate the file with the commands above, then restart only what you need.

Start and stop them with `cloud-llm/colab/start.sh`, `cloud-llm/colab/stop.sh`,
`cloud-llm/kaggle/start.sh`, and `cloud-llm/kaggle/stop.sh`. Both services
stop after 20 minutes idle so a forgotten session does not burn GPU quota.
Always stop them when finished and never start one without telling the user.
The default local model list contains only `lan/qwen3.6-35b`. `--cloud`
appends `colab/gpt-oss-20b` and `kaggle/qwen3.6-35b` to a new config.

## Privacy

`tests/test_privacy.py` checks tracked files for a limited set of patterns
and reports matches as `file:line`:

- `/home/` followed by a lowercase ASCII letter;
- RFC 1918 private IPv4 addresses;
- email-like strings, except `noreply@` placeholders;
- long alphanumeric strings with certain API token prefixes.

This is not a general secret scanner. Review changes manually. Never commit
tokens or paste secrets into prompts: `ai-run` records prompt prefixes in
`runs.tsv` and saves worker output in logs. Run the check with:

```
python3 -m pytest -q tests/test_privacy.py
```

## License

MIT. See `LICENSE`.
