import { existsSync, mkdirSync, readFileSync } from "node:fs"
import { appendFile } from "node:fs/promises"
import { dirname, join } from "node:path"
import { spawn } from "node:child_process"
import { homedir } from "node:os"

// Resolve paths at runtime (no hardcoded home/XDG dirs).
const HOME = homedir()
const CONFIG = join(process.env.XDG_CONFIG_HOME || join(HOME, ".config"), "hex")
const CACHE = join(process.env.XDG_CACHE_HOME || join(HOME, ".cache"), "opencode")

// Only speak when Hex redirect mode is on.
const FLAG = join(CONFIG, "redirect-on")
const PRONOUNCE_FILE = join(CONFIG, "pronunciation.json")
const LOG = join(CACHE, "tts-redirect.log")

// Pocket TTS streaming server.
const TTS_URL = "http://localhost:8000/tts"
const VOICE = "alba"

const IS_DARWIN = process.platform === "darwin"
const RUNTIME_DIR =
  process.env.XDG_RUNTIME_DIR || (IS_DARWIN ? "" : "/run/user/" + (process.getuid?.() ?? ""))

// Reply playback: aplay streams stdin on Linux; macOS uses ffplay (afplay can't stream).
const STREAM_BIN = IS_DARWIN ? "ffplay" : "aplay"
const STREAM_ARGS = IS_DARWIN
  ? ["-nodisp", "-autoexit", "-loglevel", "error", "-i", "-"]
  : ["-q"]

try {
  mkdirSync(dirname(LOG), { recursive: true })
} catch {}

const log = (s: string) =>
  appendFile(LOG, new Date().toISOString() + " " + s + "\n").catch(() => {})

function loadPronunciation(): Record<string, string> {
  try {
    const data = JSON.parse(readFileSync(PRONOUNCE_FILE, "utf8"))
    if (data && typeof data === "object") {
      const out: Record<string, string> = {}
      for (const [k, v] of Object.entries(data)) out[String(k)] = String(v)
      return out
    }
  } catch (e) {
    log("pronunciation load error: " + String(e))
  }
  return {}
}

function applyPronunciation(text: string): string {
  for (const [src, dst] of Object.entries(loadPronunciation())) {
    if (!src) continue
    const esc = src.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")
    try {
      text = text.replace(new RegExp(`(?<!\\w)${esc}(?!\\w)`, "gi"), () => dst)
    } catch {}
  }
  return text
}

function speak(text: string) {
  const t = applyPronunciation(text.trim()).slice(0, 1500)
  if (!t) return
  log(`speak ${t.length} chars`)
  const env: Record<string, string | undefined> = { ...process.env }
  if (RUNTIME_DIR) env.XDG_RUNTIME_DIR = RUNTIME_DIR
  try {
    const curl = spawn(
      "curl",
      ["-s", "-X", "POST", TTS_URL, "--form-string", "text=" + t, "--form-string", "voice_url=" + VOICE],
      { env },
    )
    const player = spawn(STREAM_BIN, STREAM_ARGS, { env })
    if (curl.stdout && player.stdin) {
      curl.stdout.pipe(player.stdin)
    }
    curl.on("error", (e) => log("curl error: " + String(e)))
    player.on("error", (e) => log("player error: " + String(e)))
  } catch (e) {
    log("speak error: " + String(e))
  }
}

export const TtsRedirect = async (_ctx: any) => {
  return {
    "experimental.text.complete": async (_input: any, output: any) => {
      if (!existsSync(FLAG)) return
      speak(String(output?.text ?? ""))
    },
  }
}
