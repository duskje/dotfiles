import fcntl
import json
import os
import platform
import re
import subprocess
import sys
import time

# Resolve paths at runtime (no hardcoded home)/XDG dirs.
HOME = os.path.expanduser("~")
CONFIG = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config"), "hex")
CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(HOME, ".cache"), "opencode")

OPENCODE = os.path.join(HOME, ".opencode", "bin", "opencode")
POCKET_TTS = os.path.join(HOME, ".local", "bin", "pocket-tts")
PRONOUNCE_FILE = os.path.join(CONFIG, "pronunciation.json")
OUTPUT = os.path.join(HOME, "hex-agent-output.txt")
RESPONSE_WAV = os.path.join(CACHE, "agent-response.wav")
SESSION_FILE = os.path.join(CONFIG, "agent-session-id")
LOCK_FILE = os.path.join(CACHE, "agent-runner.lock")
LOG = os.path.join(CACHE, "agent-runner.log")

# Reliable model (what the TUI uses). Was "opencode/flint-40b-free", which stalled.
MODEL = "opencode/deepseek-v4-pro"

# Bound on how long the agent may run before we give up and say so.
TIMEOUT_SECONDS = 75

# Pocket TTS streaming server.
TTS_URL = "http://localhost:8000/tts"
TTS_HEALTH = "http://localhost:8000/health"
VOICE = "alba"

IS_DARWIN = platform.system() == "Darwin"
# Linux needs XDG_RUNTIME_DIR for the audio players; macOS needs nothing.
RUNTIME_DIR = "" if IS_DARWIN else "/run/user/" + str(os.getuid())

# Status cues: espeak-ng on Linux, `say` on macOS.
SAY_BIN = "say" if IS_DARWIN else "espeak-ng"
SAY_ARGS = ["-v", "Whisper", "-r", "130"] if IS_DARWIN else ["-v", "en-us+whisper", "-s", "130"]

# Reply: pocket-tts stream (aplay Linux / ffplay macOS); fallback file via paplay/afplay.
CUE_PLAYER = "afplay" if IS_DARWIN else "paplay"
STREAM_PLAYER = (
    ["ffplay", "-nodisp", "-autoexit", "-loglevel", "error", "-i", "-"]
    if IS_DARWIN
    else ["aplay", "-q"]
)


def log(msg: str) -> None:
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + msg + "\n")
    except Exception:
        pass


def base_env() -> dict:
    env = dict(os.environ)
    env["HOME"] = HOME
    if RUNTIME_DIR:
        env["XDG_RUNTIME_DIR"] = RUNTIME_DIR
    return env


def extract_text(stdout: str) -> str:
    parts = []
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue
        if ev.get("type") == "text" and ev.get("part", {}).get("type") == "text":
            parts.append(ev["part"].get("text", ""))
    return " ".join(parts).strip() or stdout.strip()


def extract_session_id(stdout: str) -> str:
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except Exception:
            continue
        sid = ev.get("sessionID") or (ev.get("part") or {}).get("sessionID")
        if sid:
            return sid
    return ""


def play_file(path: str) -> None:
    try:
        subprocess.run([CUE_PLAYER, path], timeout=30, env=base_env())
    except Exception as e:
        log("play error: " + str(e))


def say(text: str, timeout: int = 15) -> None:
    try:
        subprocess.run([SAY_BIN, *SAY_ARGS, text], timeout=timeout, env=base_env())
    except Exception as e:
        log("say error: " + str(e))


def stream_tts(t: str) -> bool:
    # Only stream if the server answers; otherwise report failure so speak()
    # can fall back to generate + play.
    try:
        health = subprocess.run(
            ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "--max-time", "2", TTS_HEALTH],
            capture_output=True,
            text=True,
            timeout=5,
            env=base_env(),
        )
        if health.stdout.strip() != "200":
            log("tts server health=" + health.stdout.strip())
            return False
        curl = subprocess.Popen(
            [
                "curl", "-s", "-X", "POST", TTS_URL,
                "--form-string", "text=" + t,
                "--form-string", "voice_url=" + VOICE,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=base_env(),
        )
        player = subprocess.Popen(STREAM_PLAYER, stdin=curl.stdout, env=base_env())
        if curl.stdout:
            curl.stdout.close()
        player.wait(timeout=120)
        curl.wait(timeout=10)
        # Reaching here means we streamed. Don't fall back if the player was
        # killed (e.g. a "shut up" command) — otherwise we'd re-speak the reply.
        return True
    except Exception as e:
        log("stream tts error: " + str(e))
        return False


def load_pronunciation() -> dict:
    try:
        with open(PRONOUNCE_FILE) as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except Exception as e:
        log("pronunciation load error: " + str(e))
    return {}


def apply_pronunciation(text: str) -> str:
    for src, dst in load_pronunciation().items():
        if not src:
            continue
        text = re.sub(r"(?<!\w)" + re.escape(src) + r"(?!\w)", dst, text, flags=re.IGNORECASE)
    return text


def speak(text: str) -> None:
    t = apply_pronunciation(text).strip()[:1500]
    if not t:
        return
    if stream_tts(t):
        return
    log("streaming tts unavailable; falling back to generate")
    try:
        subprocess.run(
            [POCKET_TTS, "generate", "--text", t, "--output-path", RESPONSE_WAV, "--quiet"],
            capture_output=True,
            timeout=120,
            env=base_env(),
        )
        play_file(RESPONSE_WAV)
    except Exception as e:
        log("tts/play error: " + str(e))


def write_output(text: str) -> None:
    try:
        with open(OUTPUT, "w") as f:
            f.write(text)
    except Exception as e:
        log("write error: " + str(e))


def main() -> None:
    prompt = " ".join(sys.argv[1:])
    if not prompt.strip():
        return
    try:
        os.makedirs(CACHE, exist_ok=True)
    except Exception:
        pass
    log("prompt(" + str(len(prompt)) + "): " + prompt[:80])

    lock = open(LOCK_FILE, "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("busy; a previous request is still running, skipping")
        say("busy")
        lock.close()
        return

    try:
        run(prompt)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def run(prompt: str) -> None:
    session_id = ""
    if os.path.exists(SESSION_FILE):
        try:
            session_id = open(SESSION_FILE).read().strip()
        except Exception:
            session_id = ""

    cmd = [OPENCODE, "run", "--format", "json", "--model", MODEL]
    if session_id:
        cmd += ["--session", session_id]
    cmd += [prompt]

    log("opencode start (model=" + MODEL + ", session=" + (session_id or "new") + ")")
    say("working")
    started = time.time()
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT_SECONDS, env=base_env())
    except subprocess.TimeoutExpired:
        log("opencode timed out after " + str(TIMEOUT_SECONDS) + "s")
        write_output("The agent timed out.")
        speak("The agent timed out.")
        return
    except Exception as e:
        log("opencode error: " + str(e))
        write_output("OpenCode error: " + str(e))
        return
    log("opencode exit=" + str(proc.returncode) + " elapsed=" + str(round(time.time() - started, 1)) + "s stderr=" + (proc.stderr or "").strip()[:200])

    new_sid = extract_session_id(proc.stdout)
    if new_sid and new_sid != session_id:
        try:
            with open(SESSION_FILE, "w") as f:
                f.write(new_sid)
        except Exception:
            pass

    text = extract_text(proc.stdout)
    if not text:
        text = (proc.stderr or proc.stdout or "").strip() or "No response"
    log("session=" + (session_id or "-") + " reply(" + str(len(text)) + " chars)")

    write_output(text)
    speak(text)


if __name__ == "__main__":
    main()
