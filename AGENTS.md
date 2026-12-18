# ai-team: install guide for a coding agent

You are the agent installing ai-team for the user. Read this file fully, then
follow the steps in order. Do not improvise file layouts, do not edit files
outside the ones `install.sh` manages, and do not change the user's existing
configuration beyond what the steps below describe.

## What ai-team is

ai-team turns one lead agent into a small engineering team that spends quota
wisely:

- A cheap lead (`claude` Sonnet or `chatgpt` Sol) handles the chat. When a task
  exceeds it, it escalates to the strong lead of its own side (`opus` or
  `astra`), and returns to the cheap lead afterwards.
- The starting side is chosen by free quota, so a new chat begins on whichever
  side has more room left.
- `ai-run` routes each unit of work to a worker by difficulty level
  (`low`, `medium`, `high`, `xhigh`) and by remaining quota, falling through to
  the next worker when one is exhausted.
- A swarm splits work into independent parts. The split is approved by a strong
  model of the other family before workers start.
- Non-trivial changes are reviewed by the other model family than the author.
- `--kind creative` runs the same workers at a higher temperature for prose,
  names, and ideas.
- Local and cloud LLMs (LAN endpoint, Colab, Kaggle) are used on demand and are
  never left running.

Everything is configuration and small CLIs. Nothing is installed with pip and
nothing runs as a daemon.

## Before you start

Read `README.md` fully. It lists every path ai-team touches and every CLI it
exposes. If `CONTRACT.md` is present in the checkout, treat it as the source of
truth for behavior and flags.

Check which CLIs the user actually has:

```
for c in opencode claude codex copilot agy gh kaggle colab cloudflared; do
  command -v "$c" >/dev/null 2>&1 && echo "present $c" || echo "missing $c"
done
```

Record the result. Missing CLIs are not an error: their components are skipped
with a note, and the user can install them later and re-run the installer.

## Steps

1. Show the plan. Run:

   ```
   ./install.sh --dry-run
   ```

   Paste the plan to the user: which files would be created, which would be
   backed up, and which components are skipped because their CLI is missing.

2. Ask at most these four questions. Skip any the user has already answered.

   - Which lead side should be preferred, `claude` or `chatgpt`? (If the user
     has no preference, say that the installer picks the side with more free
     quota.)
   - Which of the detected workers do they have accounts or quota for:
     `opencode`, `codex`, `agy`, `copilot`, `claude`, `local`?
   - Do they want the cloud LLM endpoints (Colab, Kaggle) enabled? Add
     `--cloud` only for an explicit yes (default: no).
   - Do they want to run workers unattended? Explain that this allows edits
     and shell commands without approval. Add `--unattended` only for an
     explicit yes (default: no).

   Do not ask about paths, models, ports, or shell setup. The defaults are
   correct.

3. Install:

   ```
   ./install.sh
   ```

   Apply the flags from questions 3 and 4 independently. Preview the selected
   flags with `--dry-run` first. Existing `config.toml` files and OpenCode
   permissions are preserved; report any settings that need manual review.
   Add `--yes` only to replace existing Claude Code files with explicit consent.
   Add `--only bin,opencode,claude,codex` only if the user asked to skip a
   component. Add `--prefix <dir>` only if the user asked for a different bin
   directory.

4. Verify:

   ```
   ai-doctor
   python3 -m pytest -q
   ```

   `ai-doctor` must show the config path, the detected CLIs, the workers `auto`
   will use, and local endpoint reachability. The test suite must pass. If a
   test fails, report the failing file and line instead of editing the tests.

5. Report to the user:

   - files written and files backed up (with their timestamped backup names);
   - which workers are enabled in the `[auto]` chains;
   - which components were skipped and which CLI to install to enable them;
   - the one command to try first, for example
     `ai-run auto --level medium "list the failing tests"`.

## Hard rules

- Never overwrite an existing configuration file. The installer backs up and
  merges; if you edit config by hand, back it up first and change only the
  ai-team keys.
- Never print, paste, or commit secrets. Redact `apiKey` values. For `--cloud`,
  follow the key setup in `README.md`; never replace a key without consent.
- Never run `git push`, and never commit on the user's behalf unless asked.
- Never start a cloud GPU (Colab, Kaggle) without asking the user first. They
  are billed against limited GPU quota and must be stopped after use.
- Check quota before launching a batch of workers: `ai-quota` for Copilot
  credits and Antigravity percentage, `ai-usage` for Claude and Codex windows.
  Do not queue work on a worker that is near its limit.
- Do not modify `CONTRACT.md`, `tests/`, or anything under `bin/` to make an
  install succeed. Fix the environment instead.
- Keep the repository public-safe: no personal data, no hostnames, no private
  IPs, no tokens in any file you write.

## Uninstall

```
./install.sh --uninstall
```

This removes the symlinks it created, the marker section it appended to
`~/.codex/AGENTS.md`, and copied files that are unchanged since install, using
the manifest at `~/.config/ai-team/installed.txt`. Unchanged files with an
install backup are restored from it. Afterwards, list what remains and tell
the user which files they may delete themselves:

```
test ! -f ~/.config/ai-team/installed.txt || cat ~/.config/ai-team/installed.txt
ls ~/.config/ai-team ~/.config/opencode/plugins/team-handoff
```

Files the user edited after install are kept on purpose. Say so rather than
deleting them.

## Troubleshooting

- `ai-run` exits `3`: no worker was available. Every candidate was skipped for
  quota or rate limits. Run `ai-quota` and `ai-usage`, then retry with a
  different level or a specific worker, or wait for a window to reset.
- Rate limits or quota messages mid-run: `ai-run` already tried the next model
  and then the next worker. If it still fails, the worker's own limit is hit;
  switch worker or side instead of retrying the same one.
- Local endpoint down: `ai-run` checks `GET <baseURL>/models` before use and
  skips the model with a reason. Start the endpoint (`cloud-llm/<colab|kaggle>/start.sh`)
  or remove the model from `[workers.local] models`. Only one GPU is used at a
  time; a stale lock in `~/.cache/ai-team/local.lock` blocks the next run.
- A component is missing after install: its CLI was not on `PATH`. Install the
  CLI, re-run `./install.sh`, and confirm with `ai-doctor`.
- Wrong side chosen for a new chat: the side comes from `ai-usage --prefer`.
  The user can switch explicitly with `/claude`, `/chatgpt`, `/opus`, or
  `/astra`; do not hardcode a side in configuration.
