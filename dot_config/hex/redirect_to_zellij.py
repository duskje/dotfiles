import json
import os
import subprocess
import sys
import time

# Resolve paths at runtime (no hardcoded home/XDG dirs).
HOME = os.path.expanduser("~")
CONFIG = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config"), "hex")
CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(HOME, ".cache"), "opencode")

ZELLIJ = os.path.join(HOME, ".cargo", "bin", "zellij")
STATE = os.path.join(CONFIG, "redirect-pane.json")
LOG = os.path.join(CACHE, "redirect.log")

IS_DARWIN = sys.platform == "darwin"
RUNTIME_DIR = "" if IS_DARWIN else "/run/user/" + str(os.getuid())

# Paste, then press Enter to submit. Set False to only paste (review before sending).
AUTO_SUBMIT = True

# Appended to every redirected prompt so the reply is pleasant to hear via TTS.
CONVERSATIONAL_HINT = "\n\nReply in a brief, natural, conversational tone suitable for being read aloud."


def log(msg: str) -> None:
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S") + " " + msg + "\n")
    except Exception:
        pass


def env() -> dict:
    e = dict(os.environ)
    if RUNTIME_DIR:
        e["XDG_RUNTIME_DIR"] = RUNTIME_DIR
    return e


def zellij(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([ZELLIJ, "action", *args], capture_output=True, text=True, timeout=10, env=env())


def list_panes() -> list:
    out = zellij("list-panes")
    panes = []
    for line in out.stdout.splitlines():
        if not line or line.startswith("PANE_ID"):
            continue
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        panes.append({"id": parts[0], "type": parts[1], "title": parts[2].strip()})
    return panes


def resolve(name: str):
    n = name.strip().lower()
    panes = list_panes()
    # explicit pane id forms: "terminal_7", "terminal 7", "7"
    for p in panes:
        pid = p["id"].lower()
        if n == pid or n == pid.replace("_", " "):
            return p, "id"
    if n.isdigit():
        for p in panes:
            if p["id"].lower() == "terminal_" + n:
                return p, "id"
    exact = [p for p in panes if p["title"].lower() == n]
    if exact:
        return exact[0], "exact title"
    prefix = [p for p in panes if p["title"].lower().startswith(n)]
    if prefix:
        return prefix[0], "title prefix"
    contains = [p for p in panes if n in p["title"].lower()]
    if contains:
        return contains[0], "title contains"
    return None, "none"


def cmd_list() -> int:
    for p in list_panes():
        print(f'{p["id"]:12s} {p["type"]:8s} {p["title"]}')
    return 0


def cmd_select(name: str) -> int:
    pane, how = resolve(name)
    if not pane:
        log(f"select: no match for {name!r}")
        return 1
    try:
        with open(STATE, "w") as f:
            json.dump({"id": pane["id"], "title": pane["title"]}, f)
    except Exception as e:
        log("select: write state failed: " + str(e))
        return 1
    log(f"select: {pane['id']} {pane['title']!r} ({how})")
    return 0


def cmd_send(text: str) -> int:
    if not text.strip():
        return 0
    if not os.path.exists(STATE):
        log("send: no pane selected")
        return 2
    try:
        target = json.load(open(STATE))
    except Exception:
        return 2
    pid = target.get("id")
    if not pid:
        return 2
    payload = text.rstrip() + CONVERSATIONAL_HINT
    r = zellij("paste", "--pane-id", pid, payload)
    if r.returncode != 0:
        log("send: paste failed: " + (r.stderr or "").strip()[:200])
        return 3
    if AUTO_SUBMIT:
        r2 = zellij("send-keys", "--pane-id", pid, "Enter")
        if r2.returncode != 0:
            log("send: enter failed: " + (r2.stderr or "").strip()[:200])
    log(f"sent {len(text)} chars to {pid} ({target.get('title')!r}) submit={AUTO_SUBMIT}")
    return 0


def main() -> int:
    if len(sys.argv) < 2:
        return 1
    sub = sys.argv[1]
    if sub == "list":
        return cmd_list()
    if sub == "select" and len(sys.argv) >= 3:
        return cmd_select(" ".join(sys.argv[2:]))
    if sub == "send" and len(sys.argv) >= 3:
        return cmd_send(" ".join(sys.argv[2:]))
    if sub == "status":
        print(open(STATE).read().strip() if os.path.exists(STATE) else "no target")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
