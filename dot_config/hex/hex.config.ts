import { defineHexConfig } from "@hex/commands"
import { execFile } from "node:child_process"
import { promisify } from "node:util"

const run = promisify(execFile)

type Ctx = { config: string; cache: string; runtimeDir: string; darwin: boolean }
let CTX: Ctx | null = null

// Hex's transform sandbox has no env/process access, so resolve HOME, uid, and
// OS once via a shell, then cache it.
async function ctx(): Promise<Ctx> {
  if (CTX) return CTX
  let home = ""
  let uid = ""
  let osname = ""
  try {
    const { stdout } = await run("sh", ["-c", 'printf "%s\\n" "$HOME" "$(id -u)" "$(uname -s)"'], {
      timeout: 3000,
    })
    const lines = stdout.trim().split("\n")
    home = lines[0] || ""
    uid = lines[1] || ""
    osname = lines[2] || ""
  } catch (error) {
    console.log(`opencode-agent: env resolve failed: ${String(error)}`)
  }
  const darwin = osname === "Darwin"
  CTX = {
    config: home + "/.config/hex",
    cache: home + "/.cache/opencode",
    runtimeDir: darwin || !uid ? "" : "/run/user/" + uid,
    darwin,
  }
  return CTX
}

const TOGGLE_PHRASES = new Set([
  "toggle action",
  "toggle the action",
  "toggle agent",
  "toggle the agent",
  "toggle agent mode",
  "toggle the agent mode",
])

const REDIRECT_ON_PHRASES = new Set([
  "redirect on",
  "redirect mode on",
  "start redirect",
  "redirect on mode",
])

const REDIRECT_OFF_PHRASES = new Set([
  "redirect off",
  "redirect mode off",
  "stop redirect",
  "redirect off mode",
])

// Safe words (spoken alone): suppress the send in redirect mode, modes stay on.
const SAFE_WORDS = new Set([
  "jumanji",
  "jumanjis",
  "safewordjumanji",
  "1984",
  "bravenewworld",
  "neuromancer",
  "bladerunner",
  "fahrenheit451",
  "aclockworkorange",
  "thehandmaidstale",
])

// "Shut up" phrases (space-stripped): kill in-progress TTS playback.
const STOP_PHRASES = new Set([
  "shutup",
  "stoptalking",
  "stopspeaking",
  "bequiet",
  "silence",
  "quiet",
  "shush",
  "hush",
])

function normalize(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9\s]/g, " ").replace(/\s+/g, " ").trim()
}

export default defineHexConfig({
  transformations: {
    "opencode-agent": {
      name: "OpenCode agent / Zellij redirect (voice toggles)",
      description:
        "Say 'toggle action' for the OpenCode agent, 'redirect on'/'redirect off' to send dictation to a Zellij pane, and 'select <pane>' to pick that pane.",
      timeout: 60000,
      transform: async (text) => {
        const C = await ctx()
        const FLAG = C.config + "/opencode-agent-on" // agent mode
        const REDIRECT_FLAG = C.config + "/redirect-on" // zellij redirect mode
        const RUNNER = C.config + "/agent_runner.py"
        const REDIRECT_HELPER = C.config + "/redirect_to_zellij.py"
        const DEBUG_LOG = C.cache + "/safeword-debug.log"

        // Status cues: espeak-ng on Linux, `say` on macOS.
        const sayBin = C.darwin ? "say" : "espeak-ng"
        const sayArgs = C.darwin ? ["-v", "Whisper", "-r", "130"] : ["-v", "en-us+whisper", "-s", "130"]
        const playEnv = C.darwin ? {} : { XDG_RUNTIME_DIR: C.runtimeDir }

        const say = async (msg: string): Promise<void> => {
          try {
            await run(sayBin, [...sayArgs, msg], { env: playEnv, timeout: 15000 })
          } catch (error) {
            console.log(`opencode-agent: say failed: ${String(error)}`)
          }
        }
        const flagExists = async (flag: string): Promise<boolean> => {
          try {
            await run("test", ["-f", flag])
            return true
          } catch {
            return false
          }
        }

        const phrase = normalize(text)

        // "shut up" / "stop talking" — kill any in-progress TTS playback, paste nothing.
        const compactPhrase = phrase.replace(/\s+/g, "")
        if (STOP_PHRASES.has(compactPhrase)) {
          for (const p of ["aplay", "paplay", "ffplay", "afplay", "espeak-ng", "say"]) {
            await run("pkill", ["-x", p]).catch(() => {})
          }
          await run("pkill", ["-f", "localhost:8000/tts"]).catch(() => {})
          return ""
        }

        // "select <pane>" — pick the redirect target pane.
        const sel = phrase.match(/^select (.+)$/)
        if (sel) {
          try {
            await run("python3", [REDIRECT_HELPER, "select", sel[1]], { timeout: 15000 })
            await say("selected")
          } catch (error) {
            console.log(`redirect select failed: ${String(error)}`)
            const code = (error as { code?: unknown }).code
            if (code === 2) {
              await say(`No pane named '${sel[1]}'.`)
            } else if (code === 4) {
              await say("The agents session is not running.")
            } else {
              await say("No match.")
            }
          }
          return ""
        }

        // Redirect mode on/off.
        if (REDIRECT_ON_PHRASES.has(phrase)) {
          await run("touch", [REDIRECT_FLAG])
          await say("redirect mode on")
          return ""
        }
        if (REDIRECT_OFF_PHRASES.has(phrase)) {
          await run("rm", ["-f", REDIRECT_FLAG])
          await say("redirect mode off")
          return ""
        }

        // Redirect mode takes precedence: forward the dictation to the pane.
        // The safe word only suppresses this one send; the mode stays on.
        if (await flagExists(REDIRECT_FLAG)) {
          const compact = phrase.replace(/\s+/g, "")
          let safe = false
          for (const w of SAFE_WORDS) {
            if (compact === w || compact.startsWith(w) || compact.endsWith(w)) {
              safe = true
              break
            }
          }
          await run("mkdir", ["-p", C.cache], { timeout: 2000 }).catch(() => {})
          await run("tee", ["-a", DEBUG_LOG], {
            input: `${compact}\tsafe=${safe}\n`,
            timeout: 2000,
          }).catch(() => {})
          if (safe) {
            await say("not sent")
            return ""
          }
          try {
            await run("python3", [REDIRECT_HELPER, "send", text], { timeout: 15000 })
          } catch (error) {
            console.log(`redirect send failed: ${String(error)}`)
          }
          return ""
        }

        // Agent mode toggle.
        if (TOGGLE_PHRASES.has(phrase)) {
          if (await flagExists(FLAG)) {
            await run("rm", ["-f", FLAG])
            await say("agent mode off")
          } else {
            await run("touch", [FLAG])
            await say("agent mode on")
          }
          return ""
        }

        // Plain mode.
        if (!(await flagExists(FLAG))) {
          return text
        }

        if (!text.trim()) return ""

        // Agent mode: launch the detached runner.
        try {
          await run("setsid", ["-f", "python3", RUNNER, text], { timeout: 5000 })
          console.log("opencode-agent: launched agent runner")
        } catch (error) {
          console.log(`opencode-agent: launch failed: ${String(error)}`)
        }

        return ""
      },
    },
  },
})
