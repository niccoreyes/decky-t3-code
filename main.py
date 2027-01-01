"""Backend for the T3 Code panel.

Nothing here repeats on a timer. While the panel is open, T3 reports changes over its
live channel (live.py) and only then is anything read again. Chats on this device are
read over T3's local HTTP interface with a read-only pass, and a message is sent by
running the `t3` command once. Chats on linked machines and answers to questions go
through machines.py.
"""
import asyncio
import glob
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import decky

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import live  # noqa: E402
import machines  # noqa: E402

HOME = decky.DECKY_USER_HOME
T3_HOME = os.path.join(HOME, ".t3")
CONFIG = os.path.join(decky.DECKY_PLUGIN_SETTINGS_DIR, "session.json")
PROTOCOL = {"x-t3-orchestration-protocol": "2"}
MAX_MESSAGES = 30
MAX_CHARS = 4000
MAX_FOLLOWED = 8
ACTIVE = ("running", "starting", "preparing", "queued", "waiting")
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


def in_order(rows: list[dict]) -> list[dict]:
    rank = {"needs-you": 0, "working": 1}
    rows.sort(key=lambda r: r["updatedAt"], reverse=True)
    rows.sort(key=lambda r: (r["settled"], rank.get(r["state"], 2)))
    return rows[:40]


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
            "parent": (t.get("lineage") or {}).get("parentThreadId"), "side": bool((t.get("lineage") or {}).get("sideChat")),
        })
    return in_order(rows)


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


def valid(*ids: str) -> None:
    if not all(ID.match(i) for i in ids):
        raise PanelError("That chat can't be opened.")


async def open_feeds() -> live.Feeds:
    token = load_config().get("token") or await new_token()
    for attempt in (1, 2):
        try:
            return await live.Feeds.connect(origin(), token)
        except live.Refused as e:
            if e.status == 401 and attempt == 1:
                token = await new_token()
                continue
            raise PanelError("This T3 Code version isn't supported yet.") from e
        except OSError as e:
            raise PanelError("T3 Code isn't answering.") from e


class Latest:
    """Runs a job when something changed. Changes during a run lead to one more run, not a queue."""

    def __init__(self, job):
        self.job, self.task, self.again = job, None, False

    def poke(self) -> None:
        if self.task and not self.task.done():
            self.again = True
        else:
            self.task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        while True:
            self.again = False
            try:
                await self.job()
            except Exception:
                decky.logger.exception("an update failed")
            if not self.again:
                return

    def stop(self) -> None:
        self.again = False
        if self.task:
            self.task.cancel()


class Watch:
    """Everything that is live while the panel is open. Closing the panel ends all of it."""

    def __init__(self, plugin: "Plugin"):
        self.plugin = plugin
        self.feeds: live.Feeds | None = None
        self.opened: tuple[str, str] | None = None
        self.rows: dict[str, list[dict]] = {}
        self.names: dict[str, str] = {}
        self.followed: dict[tuple[str, str], str] = {}
        self.ended: dict[tuple[str, str], int] = {}
        self.machines: dict[str, Latest] = {}
        self.here = Latest(self._read_here)
        self.others = Latest(self._read_others)
        self.task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        self.others.poke()
        try:
            self.feeds = await open_feeds()
            # Every message, the first one included, means "the list is different now".
            self.feeds.subscribe("orchestration.subscribeShell", {"omitIdleSubagents": True, "omitOlderSettled": True},
                                 lambda values: self.here.poke(), lambda end: self.feeds.close())
            self.follow()
            await self.feeds.run()
            error = "Live updates stopped. Press Refresh."
        except PanelError as e:
            error = str(e)
        except Exception:
            decky.logger.exception("the live channel failed")
            error = "Live updates stopped. Press Refresh."
        finally:
            if self.feeds:
                self.feeds.close()
                self.feeds = None
        self.here.stop()
        await decky.emit("here", {"ok": False, "error": error})

    async def _read_here(self) -> None:
        await decky.emit("here", await self.plugin.threads())

    async def _read_others(self) -> None:
        result = await self.plugin.other_machines()
        if result["ok"]:
            for machine in result["data"]["machines"]:
                self.names[machine["id"]] = machine["name"]
                self.rows[machine["id"]] = machine["threads"]
            self.follow()
        await decky.emit("others", result)

    def refresh(self, machine: str) -> None:
        if machine not in self.names:
            return
        if machine not in self.machines:
            async def read_one():
                found = await self.plugin._machine({"environmentId": machine, "label": self.names[machine], "status": "reachable"})
                self.rows[machine] = found["threads"]
                self.follow()
                await decky.emit("machine", found)
            self.machines[machine] = Latest(read_one)
        self.machines[machine].poke()

    def follow(self) -> None:
        """Follow the chat on screen and those at work or waiting. Finished chats have nothing to report."""
        if not self.feeds:
            return
        wanted = [self.opened] if self.opened else []
        wanted += [(m, t["id"]) for m, rows in self.rows.items() for t in rows if t["state"] in ("working", "needs-you")]
        wanted = [k for k in dict.fromkeys(wanted) if self.ended.get(k, 0) < 2][:MAX_FOLLOWED]
        for key in [k for k in self.followed if k not in wanted]:
            self.feeds.stop(self.followed.pop(key))
        for key in wanted:
            if key not in self.followed:
                self.followed[key] = self.feeds.subscribe(
                    "peerLinks.subscribeThread",
                    {"environmentId": key[0], "threadId": key[1], "acceptCompactTurnItems": True,
                     "acceptDedupedBodies": True, "acceptCompactItemBodies": True},
                    lambda values, key=key: self._changed(key, values), lambda end, key=key: self._ended(key))

    def _changed(self, key: tuple[str, str], values: list[dict]) -> None:
        listed = talk = False
        for value in values:
            if value.get("kind") == "snapshot":
                # It may have finished between reading the list and following it.
                row = next((t for t in self.rows.get(key[0], []) if t["id"] == key[1]), None)
                at_work = any(r.get("status") in ACTIVE for r in value["projection"].get("runs", []))
                listed |= bool(row) and (row["state"] == "working") != at_work
            elif value.get("kind") == "event":
                event = value["event"]
                kind = event.get("type", "")
                listed |= kind.startswith(("run.", "runtime-request.", "thread."))
                # While a reply is being written, wait for the finished text.
                talk |= kind == "message.updated" and not event.get("payload", {}).get("streaming")
        if listed:
            self.refresh(key[0])
        if (listed or talk) and key == self.opened:
            asyncio.ensure_future(decky.emit("chat_changed", *key))

    def _ended(self, key: tuple[str, str]) -> None:
        """T3 lost that machine. Look once more, then leave it until the panel is opened again."""
        self.followed.pop(key, None)
        self.ended[key] = self.ended.get(key, 0) + 1
        self.refresh(key[0])

    def stop(self) -> None:
        for job in (self.here, self.others, *self.machines.values()):
            job.stop()
        self.task.cancel()


class Plugin:
    client: machines.Client | None = None
    signing_in: asyncio.Task | None = None
    watching: Watch | None = None

    async def watch(self):
        """The panel opened. From here on, changes arrive as events."""
        await self.unwatch()
        self.watching = Watch(self)

    async def unwatch(self):
        """The panel closed."""
        if self.watching:
            self.watching.stop()
            self.watching = None

    async def look_at(self, machine: str, thread_id: str):
        """Follow the chat on screen. Chats on this device are already covered by the list."""
        if self.watching and (not machine or (ID.match(machine) and ID.match(thread_id))):
            self.watching.opened = (machine, thread_id) if machine else None
            self.watching.follow()

    def _moved(self, machine: str) -> None:
        if self.watching and machine:
            self.watching.refresh(machine)

    async def _tool(self, name: str, machine: str = "", **arguments):
        token = load_config().get("machines")
        if not token:
            raise PanelError("Connect your other machines first.")
        base = origin()
        if not self.client or (self.client.base, self.client.token) != (base, token):
            self.client = machines.Client(base, token)
        if machine:
            arguments["environmentId"] = machine
        try:
            return await asyncio.to_thread(self.client.tool, name, **arguments)
        except machines.SignInNeeded as e:
            config = load_config()
            config.pop("machines", None)
            save_config(config)
            raise PanelError("T3 Code ended this panel's access to your other machines. Connect again.") from e
        except machines.ToolError as e:
            raise PanelError(str(e)) from e
        except (OSError, ValueError, KeyError) as e:
            raise PanelError("That machine isn't answering.") from e

    @answers
    async def threads(self):
        return summarize_threads(await read("/api/orchestration/shell?omitIdleSubagents=true&omitOlderSettled=true"))

    @answers
    async def other_machines(self):
        """Every linked machine with its open chats. One that is off doesn't hold up the others."""
        if not load_config().get("machines"):
            return {"connected": False, "machines": []}
        links = (await self._tool("t3_environment_links")).get("links", [])
        return {"connected": True, "machines": list(await asyncio.gather(*(self._machine(link) for link in links)))}

    async def _machine(self, link: dict) -> dict:
        result = {"id": link["environmentId"], "name": link.get("label") or "Machine", "threads": [], "error": ""}
        if link.get("status") != "reachable":
            result["error"] = "Not answering. It may be asleep or off."
            return result
        try:
            page = await self._tool("t3_thread_list", result["id"], allProjects=True, settled=False, limit=40)
            result["threads"] = in_order([machines.row(t) for t in page.get("threads", []) if t.get("relationshipToParent") != "subagent"])
        except PanelError as e:
            result["error"] = str(e)
        return result

    @answers
    async def thread(self, machine: str, thread_id: str):
        valid(thread_id, *([machine] if machine else []))
        if not machine:
            return summarize_messages(await read(f"/api/orchestration/threads/{urllib.parse.quote(thread_id, safe='')}/bounded?deferWork=true"))
        page = await self._tool("t3_thread_read", machine, threadId=thread_id, view="messages", limit=MAX_MESSAGES, maxCharsPerItem=MAX_CHARS)
        return machines.conversation(page, MAX_MESSAGES)

    @answers
    async def send(self, machine: str, thread_id: str, text: str):
        valid(thread_id, *([machine] if machine else []))
        if not text.strip():
            raise PanelError("There's nothing to send.")
        if machine:
            await self._tool("t3_thread_send", machine, threadId=thread_id, message=text.strip(), mode="queue")
            self._moved(machine)
        else:
            await run_t3("thread", "send", thread_id, "-", stdin=text.strip())

    @answers
    async def question(self, machine: str, thread_id: str):
        """What the agent is asking, or None when it waits for an approval, which only the full app can give."""
        valid(thread_id, *([machine] if machine else []))
        ids = (await self._tool("t3_pending_request", machine, action="list", threadId=thread_id)).get("requestIds", [])
        if not ids:
            return None
        found = await self._tool("t3_pending_request", machine, action="read", threadId=thread_id, requestId=ids[0])
        return machines.question_view(ids[0], found.get("questions", []))

    @answers
    async def answer(self, machine: str, thread_id: str, request_id: str, replies: dict):
        valid(thread_id, *([machine] if machine else []))
        await self._tool("t3_pending_request", machine, action="respond", threadId=thread_id, requestId=request_id, answers=replies)
        self._moved(machine)

    @answers
    async def connect_machines(self):
        """Returns T3's approval page. The pass arrives when you approve it there."""
        if self.signing_in:
            self.signing_in.cancel()
        sign_in = machines.SignIn(origin())
        try:
            url = await sign_in.begin()
        except (OSError, ValueError, KeyError) as e:
            raise PanelError("This T3 Code version can't connect outside apps.") from e

        async def wait():
            try:
                token = await sign_in.finish()
            except (OSError, ValueError, KeyError):
                decky.logger.error("sign-in failed")
                token = None
            if token:
                config = load_config()
                config["machines"] = token
                save_config(config)
            await decky.emit("machines_connected", bool(token))
            if token and self.watching:
                self.watching.others.poke()
        self.signing_in = asyncio.create_task(wait())
        return url

    @answers
    async def full_app_url(self, machine: str, thread_id: str, fresh: bool):
        """First use signs Steam's browser in with a one-time link; later uses go straight to the chat."""
        if machine:
            valid(machine, thread_id)
            # T3's hosted page reaches every machine, whatever network it is on.
            return f"https://app.t3.codes/threads/{machine}/{urllib.parse.quote(thread_id, safe='')}"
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

    async def _unload(self):
        await self.unwatch()
        if self.signing_in:
            self.signing_in.cancel()

    async def _uninstall(self):
        token = load_config().get("machines")
        if token:
            try:
                await asyncio.to_thread(machines.post, origin() + "/oauth/mcp/revoke", None, {"token": token})
            except (PanelError, OSError):
                pass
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
