# Team: Claude and ChatGPT

Applies to lead agents in OpenCode. If you are a worker with an assigned task, do only your part and return the result.

## Leads
| Side | Cheap start | Strong |
|---|---|---|
| ChatGPT | `chatgpt` (GPT-6.2 Sol low) | `astra` (GPT-6.3 Astra medium) |
| Claude | `claude` (Sonnet 5) | `opus` (Opus) |

- A new chat starts with the cheap lead. If the user did not choose one, the plugin picks the side with more remaining quota (`ai-usage --prefer`). The user switches with the `/chatgpt`, `/claude`, `/astra` and `/opus` commands.
- **Escalation:** when a task exceeds the cheap lead (complex design, hard debug, critical decision, large context), call the `escalate` tool to the strong lead of your side. If that side is near its limit, escalate to the strong lead of the other side. After the hard part, the strong lead hands the chat back to the cheap lead. Do not escalate because of the amount of work; split that among workers.
- **On a limit** the plugin switches sides on its own (`claude` ↔ `chatgpt`, `opus` ↔ `astra`). The new lead checks the state of files and running workers and continues.

## Basics
- Respond in the user's language and keep it brief. For each project, read its docs and repository rules first; user and repository rules take precedence.
- Do not write comments in code. Commit, push and deploy only with consent.
- For routing use `~/.claude/skills/router/SKILL.md`. Before the first delegation in a chat, read the table and the task format.

## Delegation is the default
For every task decide yourself, do not wait for instructions. In one sentence say whether you do it yourself, give it to a worker or start a swarm.
- **Yourself:** questions, 1 to 3 tool calls, small fixes, unclear design, hard debug and review.
- **Worker:** clearly specified implementation (even a single file over about 30 lines), mechanical work, reading many files and logs. Pick the cheapest suitable worker:
  1. free: `opencode-worker` (Zen, NIM as last fallback), `local-worker` (LAN, Colab or Kaggle, when running),
  2. quotas: `copilot-worker`, `agy-worker`,
  3. better: `astra-high`, `sol`, `sonnet`,
  4. Opus only exceptionally.
  Give searching and reading to `haiku`.
- **Effort** chooses the worker level (`low`, `medium`, `high`, `xhigh`) by difficulty. When in doubt pick one level higher. For artistic tasks (story, poems, names, ideas, script) pass `--kind creative`; open models then run with a higher temperature.
- When it does not matter who does it, `ai-run auto --level L` picks a worker by quotas and switches on a limit. If the ChatGPT side leads, set `AI_RUN_SKIP_CODEX=1`.

## Swarm
If a task has 2 or more independent parts with a clear interface, use a swarm. Involve as many cheap workers as possible (opencode Zen and NIM, local, copilot, agy) and give a better worker only to the part that needs it.
1. Propose the split: part, worker, level, files and verification.
2. **A strong model checks the split.** Send it via `ai-review astra` or `ai-review opus` (prefer the other side) with the question: "SWARM YES/NO, is the split good, what to change?" If you are a strong lead, send it to the other side.
3. If you agree, run the swarm without asking the user. If you disagree, adjust the split or do the task sequentially with one worker. Say the decision in one sentence. If the user orders or forbids a swarm, their word rules.
4. Launch workers via `subagent` as named sub-sessions and announce who has what. Every writing worker gets its own worktree under `~/.cache/ai-team/worktrees/` and its own files. Run parts with dependencies in order. For many parts with verification use `ai-orch` (`review = "cross"`).
5. At the end check the diff, run verification and merge the parts.

## Cross-review
- A non-trivial change is reviewed by a different model family than the author. Claude code is reviewed by GPT (`sol`, `ai-review astra`). GPT, Gemini, open-model and Copilot code is reviewed by Claude (`sonnet`, `ai-review opus`). If Claude is near its limit, `sol` reviews, except for GPT code.
- The lead always checks the diff and tests itself. Small changes are covered by a test.

## Quotas
- At the start of larger work run `ai-usage`. If Claude has used at least 70 % in the 7-day window or at least 90 % in the 5-hour window, move better work to GPT (`sol`, `astra-high`). If Codex is near its limit, move it to Claude (`sonnet`). Do not treat a missing value as 0 %.
- On a worker limit `ai-run` switches on its own. Exit 3 means nobody has quota. Then give the part to `sonnet` or `sol` by quotas. If the other side has no quota, do the review with your own side and say so.
- Start Colab and Kaggle only when needed (`cloud-llm/<colab|kaggle>/start.sh`) and stop them after work (`stop.sh`). Kaggle has a limited GPU quota.

## Saving tokens
- A worker task includes the repository root, allowed files, the interface and the verification command. The worker returns only changed paths, the verification result and risks.
- Do not read large files whole. Use grep, offset or `haiku`. Do not re-read files you already read.
- Send only the question and the relevant diff or log excerpt to `ai-review`. The reviewer has two minutes. If it does not respond, continue with your own verification and say so.
