import { Plugin } from "@opencode/plugin"
import { execFile } from "node:child_process"

const pair: Record<string, string> = { opus: "astra", astra: "opus", claude: "chatgpt", chatgpt: "claude" }
const leads = ["claude", "chatgpt", "opus", "astra"]
const starters = ["claude", "chatgpt"]
const quota = /subscription limit reached|usage limit (?:has been )?reached|hit your (?:usage )?limit|usage_limit_reached|quota ?exceeded|insufficient_quota/i
const ignore = /free usage limit|router policy|context (?:window|length)|permission/i
const cooldown = 10 * 60 * 1000

export function isQuota(error: { type?: string; message?: string } | undefined) {
  const text = `${error?.type ?? ""} ${error?.message ?? ""}`
  return quota.test(text) && !ignore.test(text)
}

function preferred(): Promise<string | undefined> {
  return new Promise((resolve) => {
    execFile("ai-usage", ["--prefer"], { timeout: 5000 }, (error, stdout) => {
      const side = String(stdout ?? "").trim()
      resolve(!error && starters.includes(side) ? side : undefined)
    })
  })
}

export default Plugin.define({
  id: "team-handoff",
  async setup(ctx) {
    const last = new Map<string, number>()
    const pending = new Set<string>()
    const controller = new AbortController()

    const handoff = async (sessionID: string, agent: string, text: string) => {
      await ctx.session.switchAgent({ sessionID, agent })
      await ctx.session.command({ sessionID, name: agent, text })
    }

    await ctx.tool.transform((editor) => {
      editor.add({
        name: "escalate",
        description:
          "Hands this chat to another lead. A cheap lead (claude, chatgpt) escalates to opus or astra when the task exceeds its abilities. A strong lead (opus, astra) may hand the chat back to the cheap lead after the hard part. After calling, end your reply with one sentence; the handoff happens after the reply ends.",
        input: {
          type: "object",
          properties: {
            target: { type: "string", enum: leads },
            reason: { type: "string" },
          },
          required: ["target", "reason"],
          additionalProperties: false,
        },
        options: { codemode: false },
        execute: async (input, context) => {
          const { target, reason } = input as { target: string; reason: string }
          const sessionID = context.sessionID
          const session = await ctx.session.get({ sessionID })
          if (session.parentID) return { content: "Escalation works only in the main chat, not in a sub-session." }
          if (!leads.includes(target)) return { content: `Unknown lead ${target}.` }
          if (target === session.agent) return { content: `You are already ${target}.` }
          if (pending.has(sessionID)) return { content: "A handoff is already pending." }
          pending.add(sessionID)
          const from = session.agent ?? "lead"
          void (async () => {
            try {
              await ctx.session.wait({ sessionID })
              await handoff(
                sessionID,
                target,
                `Handoff from ${from}. Reason: ${reason}. Check the current state of files and running workers and continue from the last unfinished step.`,
              )
            } catch (cause) {
              console.error("team-handoff escalate", cause)
            } finally {
              pending.delete(sessionID)
            }
          })()
          return { content: `The chat will be taken over by ${target} after this reply ends. End your reply with one sentence.` }
        },
      })
    })

    void (async () => {
      for await (const event of ctx.event.subscribe({
        types: ["session.execution.failed", "session.step.failed"],
        signal: controller.signal,
      })) {
        try {
          const { sessionID, error } = event.data as { sessionID: string; error?: { type?: string; message?: string } }
          if (!isQuota(error)) continue
          const now = Date.now()
          if (now - (last.get(sessionID) ?? 0) < cooldown) continue
          const session = await ctx.session.get({ sessionID })
          const next = session.agent ? pair[session.agent] : undefined
          if (!next || session.parentID) continue
          last.set(sessionID, now)
          await handoff(
            sessionID,
            next,
            `Quota limit reached on ${session.agent}. Check the current state of files and running workers and continue from the last unfinished step.`,
          )
        } catch (cause) {
          console.error("team-handoff", cause)
        }
      }
    })()

    void (async () => {
      for await (const event of ctx.event.subscribe({
        types: ["session.created"],
        signal: controller.signal,
      })) {
        try {
          const data = event.data as { sessionID?: string; id?: string; info?: { id?: string } }
          const sessionID = data.sessionID ?? data.info?.id ?? data.id
          if (!sessionID) continue
          const session = await ctx.session.get({ sessionID })
          if (session.parentID || session.agent !== "chatgpt") continue
          const side = await preferred()
          if (side && side !== session.agent) await ctx.session.switchAgent({ sessionID, agent: side })
        } catch (cause) {
          console.error("team-handoff start", cause)
        }
      }
    })()

    return () => controller.abort()
  },
})
