"""Backend for the T3 Code panel.

There is no loop, timer or child process here: every function runs only when the
open panel asks for something. Reads use T3's local HTTP interface with a
read-only pass; sending a message runs the `t3` command once.
"""
import asyncio
import glob
import json
import os
import re
import time
import urllib.error
import urllib.request

import decky

HOME = decky.DECKY_USER_HOME
T3_HOME = os.path.join(HOME, ".t3")
CONFIG = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "session.json")
PROTOCOL = {"x-t3-orchestration-protocol": "2"}
MAX_MESSAGES = 30
MAX_CHARS = 4000
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:_-]{7,119}$")


class PanelError(Exception):
    """An error whose text is meant for the person reading the panel."""


def load_config() -> dict:
    try:
        with open(CONFIG, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_config(config: dict) -> None:
    os.makedirs(os.path.dirname(CONFIG), exist_ok=True)
    tmp = CONFIG + ".tmp"
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(config, f)
    os.replace(tmp, CONFIG)


def origin() -> str:
    try:
        with open(os.path.join(T3_HOME, "userdata", "server-runtime.json"), encoding="utf-8") as f:
            runtime = json.load(f)
        os.kill(int(runtime["pid"]), 0)
    except PermissionError:
        pass
    except (OSError, ValueError, KeyError) as e:
        raise PanelError("T3 Code isn't running on this device.") from e
    return runtime["origin"].rstrip("/")


def t3_binary() -> str:
    launcher = os.path.join(HOME, ".local", "bin", "t3")
    if os.access(launcher, os.X_OK):
        return launcher
    found = glob.glob(os.path.join(T3_HOME, "runtime", "versions", "*", "t3"))
    if not found:
        raise PanelError("The t3 command wasn't found.")
    return max(found, key=os.path.getmtime)


def clean_env() -> dict:
    # Decky's own bundled libraries must not leak into other programs.
    env = {k: v for k, v in os.environ.items() if k not in ("LD_LIBRARY_PATH", "LD_PRELOAD", "PYTHONHOME", "PYTHONPATH")}
    env["HOME"] = HOME
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    return env


async def run_t3(*args: str, stdin: str | None = None) -> str:
    process = await asyncio.create_subprocess_exec(
        t3_binary(), *args, cwd=HOME, env=clean_env(),
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(process.communicate(stdin.encode() if stdin is not None else None), 30)
    except asyncio.TimeoutError as e:
        process.kill()
        await process.wait()
        raise PanelError("T3 Code took too long to answer.") from e
    if process.returncode != 0:
        decky.logger.error("t3 %s failed (%s): %s", args[0], process.returncode, err.decode(errors="replace")[-300:])
        raise PanelError("T3 Code refused the request.")
    return out.decode()


def get_json(path: str, token: str):
    request = urllib.request.Request(origin() + path, headers={"Authorization": "Bearer " + token, **PROTOCOL})
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


async def new_token() -> str:
    issued = json.loads(await run_t3(
        "auth", "session", "issue", "--scope", "orchestration:read", "--ttl", "30d",
        "--label", "Decky panel (read only)", "--json"))
    config = load_config()
    config.update(token=issued["token"], session=issued["sessionId"])
    save_config(config)
    return issued["token"]


async def read(path: str):
    token = load_config().get("token") or await new_token()
    for attempt in (1, 2):
        try:
            return await asyncio.to_thread(get_json, path, token)
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt == 1:
                token = await new_token()
                continue
            if e.code == 404:
                raise PanelError("That thread no longer exists.") from e
            decky.logger.error("T3 answered %s", e.code)
            raise PanelError("This T3 Code version isn't supported yet." if e.code == 400
                             else f"T3 Code answered with error {e.code}.") from e
        except (OSError, ValueError) as e:
            raise PanelError("T3 Code isn't answering.") from e


def thread_page(thread_id: str) -> str:
    try:
        with open(os.path.join(T3_HOME, "userdata", "environment-id"), encoding="utf-8") as f:
            environment = f.read().strip()
    except OSError:
        return ""
    return f"/{environment}/{thread_id}" if ID.match(environment) and ID.match(thread_id) else ""


def state_of(thread: dict) -> str:
    if thread.get("pendingRuntimeRequest") or thread.get("hasActionableProposedPlan") or thread.get("status") == "waiting":
        return "needs-you"
    if thread.get("status") in ("running", "starting", "preparing", "queued"):
        return "working"
    if thread.get("status") == "failed":
        return "failed"
    return "done"


def summarize_threads(shell: dict) -> list[dict]:
    projects = {p["id"]: p.get("title", "") for p in shell.get("projects", [])}
    rows = []
    for t in shell.get("threads", []):
        if t.get("deletedAt") or t.get("archivedAt"):
            continue
        if (t.get("lineage") or {}).get("relationshipToParent") == "subagent":
            continue
        rows.append({
            "id": t["id"], "title": t.get("title") or "Untitled", "project": projects.get(t.get("projectId"), ""),
            "state": state_of(t), "updatedAt": t.get("updatedAt", ""), "settled": bool(t.get("settledAt")),
        })
    rank = {"needs-you": 0, "working": 1}
    rows.sort(key=lambda r: r["updatedAt"], reverse=True)
    rows.sort(key=lambda r: (r["settled"], rank.get(r["state"], 2)))
    return rows[:40]


def summarize_messages(snapshot: dict) -> dict:
    projection = snapshot["projection"]
    messages = [m for m in projection.get("messages", []) if m.get("role") in ("user", "assistant") and (m.get("text") or "").strip()]
    messages.sort(key=lambda m: m.get("createdAt", ""))
    return {
        "title": projection["thread"].get("title", ""),
        "messages": [{"id": m["id"], "role": m["role"], "text": m["text"][:MAX_CHARS],
                      "cut": len(m["text"]) > MAX_CHARS, "at": m.get("createdAt", "")}
                     for m in messages[-MAX_MESSAGES:]],
    }


def answers(function):
    """Return {ok, data} or {ok, error} so the panel can always show something sensible."""
    async def wrapped(*args):
        try:
            return {"ok": True, "data": await function(*args)}
        except PanelError as e:
            return {"ok": False, "error": str(e)}
        except Exception:
            decky.logger.exception("%s failed", function.__name__)
            return {"ok": False, "error": "Something went wrong. Details are in the plugin log."}
    wrapped.__name__ = function.__name__
    return wrapped


class Plugin:
    @answers
    async def threads(self):
        return summarize_threads(await read("/api/orchestration/shell?omitIdleSubagents=true&omitOlderSettled=true"))

    @answers
    async def thread(self, thread_id: str):
        if not ID.match(thread_id):
            raise PanelError("That thread can't be opened.")
        return summarize_messages(await read(f"/api/orchestration/threads/{thread_id}/bounded?deferWork=true"))

    @answers
    async def send(self, thread_id: str, text: str):
        if not ID.match(thread_id) or not text.strip():
            raise PanelError("There's nothing to send.")
        await run_t3("thread", "send", thread_id, "-", stdin=text.strip())

    @answers
    async def full_app_url(self, thread_id: str, fresh: bool):
        """First use signs Steam's browser in with a one-time link; later uses go straight to the chat."""
        base = origin()
        config = load_config()
        if config.get("paired") == base and not fresh:
            return base + thread_page(thread_id)
        made = json.loads(await run_t3("auth", "pairing", "create", "--ttl", "5m", "--label", "Steam browser",
                                       "--base-url", base, "--json"))
        url = next((v for v in made.values() if isinstance(v, str) and v.startswith(base + "/pair")), None)
        if not url:
            raise PanelError("T3 Code didn't return a sign-in link.")
        config = load_config()
        config.update(paired=base, pairedAt=int(time.time()))
        save_config(config)
        return url

    async def _uninstall(self):
        session = load_config().get("session")
        if session:
            try:
                await run_t3("auth", "session", "revoke", session)
            except PanelError:
                pass
        try:
            os.remove(CONFIG)
        except OSError:
            pass
