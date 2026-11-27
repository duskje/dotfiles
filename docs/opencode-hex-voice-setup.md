# OpenCode + Hex voice pipeline — setup notes & technical debt

Status: working, but held together with duct tape. This document records what was
built, why, how it works, and the debt to clean up. Written 2026-11-25.

## Goal

Dictate with Hex (local dictation app). Instead of pasting the transcript, route it
to an OpenCode *agent* (which can call tools), run it in the background (no 60s cap),
then speak the reply.

> Config lives in `~/dotfiles` and is deployed by **chezmoi** (see “Managed by chezmoi”).

There are three dictation modes, toggled by voice:

- **Agent mode** (default): dictation → OpenCode agent → reply is written to a file and
  spoken aloud.
- **Redirect mode**: dictation → pasted into a chosen Zellij pane (usually an OpenCode
  TUI running there), so you talk to that session without switching panes.
- **Plain mode**: dictation pasted verbatim into the focused app (normal Hex).

Voice commands:

- **"toggle action"** (or "toggle agent" / "toggle the agent" / "toggle agent mode") —
  flip agent mode.
- **"redirect on"** / **"redirect off"** — enable/disable redirect-to-Zellij.
- **"select &lt;pane name&gt;"** — choose the target Zellij pane (by title or pane id).
- **Safe words** (redirect mode only) — say one *alone* and that dictation is simply
  *not* sent to the pane; the modes stay on (plays the "Not sent." cue). Current words:
  `Jumanji`, `1984`, `Brave New World`, `Neuromancer`, `Blade Runner`, `Fahrenheit 451`,
  `A Clockwork Orange`, `The Handmaid's Tale`.
- **"shut up" / "stop talking"** (also "be quiet", "silence", "quiet", "hush") — kill all
  in-progress TTS playback (`pkill -x aplay/paplay/ffplay/afplay/espeak-ng/say` plus the feeding
  `curl` to `localhost:8000/tts`). Works in any mode; pastes nothing.
- Precedence when more than one is on: **redirect > agent > plain**.

## Managed by chezmoi

Everything here lives in `~/dotfiles` and is deployed by chezmoi. Source layout:

```
dot_config/hex/hex.config.ts
dot_config/hex/agent_runner.py
dot_config/hex/redirect_to_zellij.py
dot_config/hex/pronunciation.json
dot_config/opencode/plugins/tts-redirect.ts
run_onchange_after_hex-opencode-setup.sh.tmpl
docs/opencode-hex-voice-setup.md             (this file; .chezmoiignore'd, not deployed)
```

These are **plain files (no path templating)**; every script resolves paths at runtime:
`$HOME` (and `XDG_CONFIG_HOME`/`XDG_CACHE_HOME` when set), `~/.config/hex` and
`~/.cache/opencode`, `/run/user/<uid>` on Linux, and the OS. `hex.config.ts` runs in Hex's
sandbox (no env/process), so it resolves HOME/uid/OS once via a cached `sh -c`. Status cues
are spoken live with `espeak-ng -v en-us+whisper -s 130` (Linux) / `say -v Whisper -r 130` (macOS); replies
stream through `aplay` (Linux) or `ffplay` (macOS). The
`run_onchange_after_hex-opencode-setup.sh.tmpl` script creates `~/.cache/opencode`, sets the
Global mode transform via `hex settings apply`, and prints the approval reminder. It installs
nothing.

Intentionally **not** in chezmoi: runtime state (mode flags, `agent-session-id`,
`redirect-pane.json`), the systemd TTS unit (→ docker-compose later), and the GNOME raw
shortcut.

## Where things live

| Path | Role |
|------|------|
| `~/.config/hex/hex.config.ts` | Hex transform `opencode-agent` (toggle + dispatch) |
| `~/.config/hex/agent_runner.py` | Detached runner: runs the agent, writes + speaks |
| `~/.config/hex/redirect_to_zellij.py` | Redirect helper: list/select panes, paste+submit into a pane |
| `~/.config/opencode/plugins/tts-redirect.ts` | OpenCode plugin: while redirect is on, speaks assistant replies |
| `~/.config/hex/opencode-agent-on` | Mode flag: exists = agent mode, absent = plain |
| `~/.config/hex/redirect-on` | Mode flag: exists = redirect-to-Zellij mode |
| `~/.config/hex/redirect-pane.json` | Selected redirect target `{id, title}` |
| `~/.config/hex/agent-session-id` | Persists the ongoing OpenCode session id |
| `~/.config/hex/opencode-server-password` | **Dead artifact** from the abandoned `opencode serve` attempt |
| `~/hex-agent-output.txt` | Last agent reply (plain text) |
| `~/.cache/opencode/*` | Runner/redirect/plugin logs, lock, fallback wav, safe-word debug log |
| `~/.config/systemd/user/pocket-tts.service` | TTS server unit — NOT managed by chezmoi (→ docker-compose later) |

## Hotkeys (GNOME Wayland)

Hex's `GlobalShortcuts` portal fails to bind on this GNOME setup, so Hex falls back
to writing **GNOME custom keyboard shortcuts**. Two relevant keys:

- **`Ctrl+Alt+Space`** — `hex dictation toggle` → the `opencode-agent` transform
  (the agent/plain dispatcher). This is Hex's `dictation_hotkey`.
- **`Ctrl+Alt+Shift+Space`** — a *manually added* GNOME shortcut running
  `hex dictation toggle --raw` (forced plain, bypasses the transform).

`raw_dictation_hotkey` (Hex's own "Dictate without processing") is `none`.

The manual one lives at:
`org.gnome.settings-daemon.plugins.media-keys.custom-keybinding:/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/hex-raw-dictation/`

## Data flow

```
Ctrl+Alt+Space → Hex dictation → transcribe → transform "opencode-agent"

  transform:
    phrase == toggle phrase?  → flip flag file, play on/off wav, return ""    (toggle)
    flag absent?              → return text                                   (plain paste)
    flag present?             → setsid -f python3 agent_runner.py "<text>"; return ""  (agent)

  agent_runner.py (detached, survives Hex):
    flock (busy → say "busy", skip)
    say "working" cue (espeak-ng / say)
    opencode run --format json --model opencode/deepseek-v4-pro [--session ID] "<text>"  (75s timeout)
    parse JSON text events → reply
    save session id
    write ~/hex-agent-output.txt
    speak: curl POST localhost:8000/tts | aplay  (Linux) / ffplay (macOS)
           fallback: pocket-tts generate → paplay (Linux) / afplay (macOS)
```

## Redirect mode (Zellij)

Talks to an OpenCode session running in another Zellij pane without switching panes.

- **"select &lt;pane&gt;"** resolves the spoken name against `zellij action list-panes`
  titles (exact → prefix → contains; also accepts `terminal_7` / `7`) and saves
  `{id, title}` to `redirect-pane.json` (the transform plays a confirmation cue).
- **"redirect on"** writes the `redirect-on` flag; **"redirect off"** removes it.
- In redirect mode, dictation → `redirect_to_zellij.py send "<text>"`, which runs
  `zellij action paste --pane-id <id> "<text>"` then `zellij action send-keys --pane-id
  <id> Enter` (bracketed paste + submit). Nothing pastes back into Hex; the reply shows
  up in the target pane.

Zellij specifics: the helper uses `{{ .chezmoi.homeDir }}/.cargo/bin/zellij` (not on the
minimal PATH), sets `XDG_RUNTIME_DIR` on Linux only, and relies on zellij auto-detecting the
single active session (no `ZELLIJ_SESSION_NAME` needed when exactly one session is running).

**Speaking the reply.** `~/.config/opencode/plugins/tts-redirect.ts` is a global OpenCode
plugin. It hooks `experimental.text.complete` (fires once with the assistant's reply
text) and, when `~/.config/hex/redirect-on` exists, POSTs the text to the Pocket TTS
server and pipes it to `aplay` (Linux) or `ffplay` (macOS). So while redirect is on, the
reply from the target pane's OpenCode session is spoken. Every redirected prompt also gets
this sentence appended so the reply is pleasant to hear: *"Reply in a brief, natural,
conversational tone suitable for being read aloud."* (set in `redirect_to_zellij.py` as
`CONVERSATIONAL_HINT`).

## Pronunciation table

Before any text is POSTed to Pocket TTS — in both the agent runner's `speak()` and the
redirect plugin's `speak()` — `~/.config/hex/pronunciation.json` is applied. Each key is
replaced by its value, case-insensitively and on word boundaries, so `"nginx": "engine x"`
turns "nginx" into "engine x" for speech. Edit the JSON to tune how names/terms are spoken.
Only the spoken text is affected; `~/hex-agent-output.txt` keeps the original wording.

## How to use

1. Ensure `pocket-tts serve` is running on `localhost:8000`.
2. Ensure the Hex config is **approved** in Hex → Output pane (exec permission).
3. `Ctrl+Alt+Space`, say a task → "working" cue (espeak-ng) → reply spoken.
4. Say "toggle action" → "agent mode on/off" speech.
5. Plain dictation: toggle to plain, or use `Ctrl+Alt+Shift+Space` (raw).

## Known technical debt (prioritized)

1. **`setsid -f` escape hatch.** Hex ends the transform's whole process group the
   moment the transform returns, so the only way to run past it is `setsid` to start a
   new session. Fragile and undocumented-in-code. A supported "spawn detached" or an
   out-of-process worker would be the real fix.
2. **Intermittent model stalls.** `opencode run` occasionally stalls 60–90s
   (server-side / model reasoning). Mitigated by a 75s timeout + "timed out" speech,
   but the latency is unpredictable. No retry.
3. **Concurrent dictation is dropped, not queued.** If a run is in progress, a new
   dictation gets a "busy" cue and is *discarded*. Queue-per-utterance would be better.
4. **`opencode serve` dead end.** The intended design was a persistent
   `opencode serve` + fire-and-forget `POST /api/session/{id}/prompt` + a watcher.
   That server, in this build (1.19.4), only exposes **free** models (provider
   `opencode`); the default `qwen4-max-free` is "unavailable" and any explicitly-set
   model makes the agent never start. The `opencode-go`/`deepseek-v4-pro` provider that
   the TUI uses is not in the server catalog. So the watcher/server plan was abandoned
   for the `setsid` + CLI runner. Leftover: `opencode-server-password`.
5. **Paths/UID — resolved at runtime.** Scripts expand `$HOME` (`XDG_CONFIG_HOME`/
   `XDG_CACHE_HOME` when set), compute `~/.config/hex` + `~/.cache/opencode`, derive
   `/run/user/<uid>` on Linux, and detect OS at runtime — no hardcoded home. Tool locations
   remain `$HOME`-relative (`~/.opencode/bin/opencode`, `~/.local/bin/pocket-tts`,
   `~/.cargo/bin/zellij`); verify the macOS install paths (or resolve via `which`).
6. **TTS server is a systemd user unit** (not managed by chezmoi — slated for the
   docker-compose migration below). `pocket-tts.service` runs
   `pocket-tts serve --host 127.0.0.1 --port 8000`, `WantedBy=graphical-session.target`,
   `Restart=on-failure`. Starts on graphical login (no lingering); a generate+play
   fallback exists if it's down. Manage with `systemctl --user {status,restart} pocket-tts`.
7. **Audio tools differ by OS + deps.** Status cues are live
   `espeak-ng -v en-us+whisper -s 130` (Linux) / `say -v Whisper -r 130` (macOS) — so Linux now needs
   `espeak-ng` installed. Replies stream via `aplay` (Linux) / `ffplay` (macOS; fallback
   `paplay`/`afplay`). Audio goes to the default sink (currently *Headphones*) — wrong
   sink = silence.
8. **"failed: text replacements produced empty output".** Returning `""` to suppress
   paste makes Hex log this (cosmetic). No clean "paste nothing" return value exists.
9. **Config edit re-locks permissions.** Any edit to `hex.config.ts` invalidates Hex's
   exec approval; user must re-approve in the Output pane. Noted because it bites
   repeatedly during development.
10. **Manual GNOME shortcut is volatile.** Hex rewrites its GNOME keybinding list on
    settings changes/launch; it may drop `hex-raw-dictation`. The raw key is also now
    largely redundant with the voice toggle.
11. **Exact-match toggle phrase.** After normalization, only exact phrases match. A
    mis-hearing (e.g. "table action") is sent to the agent as a task instead.
12. **Session context growth.** The ongoing session (`--session`) accumulates context;
    the model can get slower/flakier on long contexts, and there's no reset UI (delete
    `agent-session-id` to start fresh).
13. **Truncation.** Speech capped at 1500 chars; the file keeps the full reply. Long
     answers are silently shortened for audio.
14. **Tool permissions.** `opencode run` is non-interactive; tool use works for
    read-only actions, but anything needing approval may stall. No `--auto` configured.
15. **Test debris.** Several throwaway sessions were created in the OpenCode DB during
    bring-up.
16. **Redirect auto-submit is dangerous.** `redirect_to_zellij.py` pastes *and* presses
    Enter (`AUTO_SUBMIT = True`). If the selected pane is a shell (not an OpenCode TUI),
    the dictated text is executed as a command. Set `AUTO_SUBMIT = False` to paste only.
17. **Pane names aren't unique.** Multiple panes can share a title (two are "OpenCode"),
    so `select opencode` picks the first match silently. Use a pane id
    (`select terminal_13`) or rename panes for precision.
18. **Zellij assumptions.** The helper hardcodes `/home/david/.cargo/bin/zellij` and
    relies on there being exactly one active Zellij session; with several active, session
    auto-detection is ambiguous. Would need `ZELLIJ_SESSION_NAME`/socket plumbing.
19. **TTS plugin is global, not session-scoped.** `tts-redirect.ts` speaks *every*
    OpenCode session's reply while the redirect flag is on — including the control
    session in this pane, not just the target pane. It can't tell which session is the
    redirect target (the redirect helper tracks a pane id, not an OpenCode session id).
20. **Plugin depends on experimental API + TTS server.** It hooks the
    `experimental.text.complete` hook (authored against `@opencode-ai/plugin` 1.17.13
    types while the binary is 1.19.4), so it can break on upgrades. It also needs
     `pocket-tts serve` up and `aplay` working, and reloads only when OpenCode reloads
     its config (existing sessions may need a restart).
21. **Pronunciation table is global and order-sensitive.** Rules are applied in JSON order
    with word boundaries; overlapping keys can double-apply or mask each other, and there's
    no per-language table or per-voice override. Keep it small and non-overlapping. It's read
    fresh on each `speak()`, but the plugin only re-reads after an OpenCode reload for code
    changes (the JSON itself is read per call).
22. **"shut up" only stops current audio.** It kills the players/curl now playing, but a
    pending agent run that hasn't reached `speak()` yet will still speak when it finishes
    (say it again). Killing the whole `agent_runner.py` (aborting the task) would be needed
    to cancel future speech. `stream_tts` returns true once streaming starts so a killed
    player doesn't trigger the generate→replay fallback.

## Recommended next steps

- Replace the `setsid` hack: a small long-lived systemd user worker that owns the
  queue, runs the agent, and does TTS. No per-dictation process spawning.
- ~~Install `pocket-tts serve` as a systemd user unit~~ — done: `pocket-tts.service`.
- Make `agent_runner.py` env/path driven (no hardcoded UID/home).
- Queue utterances instead of dropping them; add a bounded retry on stall.
- Revisit the `opencode serve` API if/when the server exposes the real model catalog
  (then a proper persistent agent + SSE watcher is the cleaner architecture).
- Decide whether the manual raw GNOME shortcut is still wanted.
- **Migrate to a `docker compose` file.** Package the whole stack (pocket-tts server,
  the OpenCode agent/session, the runner/watcher, and the TTS plugin) into one
  compose project for reproducible, isolated, reboot-surviving deployment instead of the
  current mix of systemd user units, `setsid`, and host-installed CLIs. Would also
  remove the hardcoded `/home/david` / `/run/user/1000` paths and the port/PATH coupling.

## Disable / clean up

```sh
# stop routing to the agent (plain dictation):
rm -f ~/.config/hex/opencode-agent-on

# remove the transform from the Global mode:
hex settings set dictation_processing.default_mode \
  '{"applications":[],"browser_hosts":[],"name":"Global","post_processing":{"deadline_seconds":30,"enabled":false,"model":null,"prompt":"Rewrite the transcript into clear, natural text while preserving the speaker\u2019s intended meaning.","variant":null},"replacements":[],"transformations":[]}'

# dead artifacts:
rm -f ~/.config/hex/opencode-server-password
```
