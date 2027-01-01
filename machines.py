"""Chats on your other machines, through T3's own sign-in for outside apps (MCP with OAuth).

You approve the sign-in once on T3's page. T3 on this device then forwards each
request to the machine it is linked to. T3 does not let outside apps approve
permission requests, so those are opened in the full app instead.
"""
import asyncio
import base64
import hashlib
import html
import json
import secrets
import urllib.error
import urllib.parse
import urllib.request

APPROVE_LIMIT = 300
REDIRECT_PATH = "/decky-t3-code"


class SignInNeeded(Exception):
    pass


class ToolError(Exception):
    pass


def post(url: str, body: dict | None = None, form: dict | None = None, headers: dict | None = None, timeout: float = 20):
    headers = dict(headers or {})
    if form is not None:
        data, headers["Content-Type"] = urllib.parse.urlencode(form).encode(), "application/x-www-form-urlencoded"
    else:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read().decode(), response.headers


def parse_reply(raw: str, content_type: str, wanted: int) -> dict:
    """A reply is either plain JSON or a short event stream that contains it."""
    if "text/event-stream" in content_type:
        found = []
        for event in raw.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(line[5:].lstrip() for line in event.split("\n") if line.startswith("data:"))
            if data:
                found.append(json.loads(data))
    else:
        found = json.loads(raw)
        found = found if isinstance(found, list) else [found]
    for message in found:
        if message.get("id") == wanted:
            return message
    raise ToolError("T3 Code sent an empty answer.")


class Client:
    """One signed-in connection to the T3 server on this device."""

    def __init__(self, base: str, token: str):
        self.base, self.token, self.session, self.counter = base, token, None, 0

    def _request(self, method: str, params: dict, notify: bool = False):
        headers = {"Authorization": "Bearer " + self.token, "Accept": "application/json, text/event-stream"}
        if method != "initialize":
            headers["MCP-Protocol-Version"] = "2025-06-18"
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        body = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            self.counter += 1
            body["id"] = wanted = self.counter
        raw, reply_headers = post(self.base + "/mcp", body, headers=headers)
        if notify:
            return None
        if method == "initialize":
            self.session = reply_headers.get("Mcp-Session-Id")
        reply = parse_reply(raw, reply_headers.get("Content-Type", ""), wanted)
        if "error" in reply:
            raise ToolError(str(reply["error"].get("message", ""))[:300])
        return reply["result"]

    def _start(self):
        self.session = None
        self._request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "Decky T3 Code panel", "version": "1"}})
        self._request("notifications/initialized", {}, notify=True)
        self.ready = True

    ready = False

    def tool(self, name: str, **arguments):
        for attempt in (1, 2):
            try:
                if not self.ready:
                    self._start()
                result = self._request("tools/call", {"name": name, "arguments": arguments})
                break
            except urllib.error.HTTPError as e:
                if e.code in (401, 403):
                    raise SignInNeeded() from e
                # The server forgets sessions when it restarts.
                if e.code in (400, 404) and attempt == 1:
                    self.ready = False
                    continue
                raise
        data = result.get("structuredContent")
        if data is None:
            text = "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
            try:
                data = json.loads(text)
            except ValueError:
                data = {"message": text}
        if result.get("isError") or (isinstance(data, dict) and "code" in data and "message" in data):
            raise ToolError(str(data.get("message", "T3 Code refused the request."))[:300])
        return data


class SignIn:
    """Waits on this device, once, for the browser to come back from T3's approval page."""

    def __init__(self, base: str):
        self.base = base
        self.verifier, self.state = secrets.token_urlsafe(48), secrets.token_urlsafe(24)
        self.answer: asyncio.Future = asyncio.get_running_loop().create_future()

    async def begin(self) -> str:
        self.server = await asyncio.start_server(self._callback, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        self.redirect = f"http://127.0.0.1:{port}{REDIRECT_PATH}"
        try:
            raw, _ = await asyncio.to_thread(post, self.base + "/oauth/mcp/register", {
                "client_name": "Decky T3 Code panel", "redirect_uris": [self.redirect]})
        except BaseException:
            self.server.close()
            raise
        self.client = json.loads(raw)["client_id"]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(self.verifier.encode()).digest()).rstrip(b"=").decode()
        return self.base + "/oauth/mcp/authorize?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": self.client, "redirect_uri": self.redirect, "state": self.state,
            "code_challenge": challenge, "code_challenge_method": "S256", "resource": self.base + "/mcp",
            "scope": "orchestration:read orchestration:operate"})

    async def _callback(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        status, text = "404 Not Found", "Not found."
        try:
            line = (await asyncio.wait_for(reader.readline(), 5)).decode(errors="replace").split(" ")
            url = urllib.parse.urlsplit(line[1] if len(line) > 1 else "")
            query = dict(urllib.parse.parse_qsl(url.query))
            if line[0] == "GET" and url.path == REDIRECT_PATH and secrets.compare_digest(query.get("state", "").encode(), self.state.encode()):
                status = "200 OK"
                text = "Connected. You can close this page and open the T3 Code panel." if query.get("code") else "Access wasn't given."
                if not self.answer.done():
                    self.answer.set_result(query.get("code"))
            page = f"<!doctype html><meta charset=utf-8><title>T3 Code panel</title><p style='font:20px sans-serif;margin:3em'>{html.escape(text)}</p>".encode()
            writer.write(f"HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {len(page)}\r\nConnection: close\r\n\r\n".encode() + page)
            await writer.drain()
        except (OSError, asyncio.TimeoutError, ValueError):
            pass
        finally:
            writer.close()

    async def finish(self) -> str | None:
        """The pass, or None when access was refused or nobody answered."""
        try:
            code = await asyncio.wait_for(self.answer, APPROVE_LIMIT)
            if not code:
                return None
            raw, _ = await asyncio.to_thread(post, self.base + "/oauth/mcp/token", None, {
                "grant_type": "authorization_code", "code": code, "client_id": self.client,
                "redirect_uri": self.redirect, "code_verifier": self.verifier, "resource": self.base + "/mcp"})
            return json.loads(raw)["access_token"]
        except asyncio.TimeoutError:
            return None
        finally:
            self.server.close()


def row(t: dict) -> dict:
    status = t.get("status")
    state = ("needs-you" if t.get("waitingForInput") or status == "waiting"
             else "working" if status in ("running", "starting", "preparing", "queued")
             else "failed" if status == "failed" else "done")
    parent = t.get("parentThreadId")
    return {"id": t["threadId"], "title": t.get("title") or "Untitled", "project": "", "state": state,
            "updatedAt": t.get("updatedAt", ""), "settled": bool(t.get("settledAt")),
            "parent": parent, "side": bool(t.get("sideChat")) or bool(parent and t.get("relationshipToParent") != "subagent")}


def conversation(page: dict, limit: int) -> dict:
    roles = {"user_message": "user", "assistant_message": "assistant"}
    return {"title": page["thread"].get("title", ""), "messages": [
        {"id": i["itemId"], "role": roles[i["type"]], "text": i["text"], "cut": bool(i.get("textTruncated")), "at": i.get("updatedAt", "")}
        for i in page.get("items", []) if i.get("type") in roles and (i.get("text") or "").strip()][-limit:]}


def question_view(request_id: str, questions: list[dict]) -> dict:
    return {"requestId": request_id, "questions": [{
        "id": q["id"], "text": q.get("question") or q.get("header") or "Question", "multi": bool(q.get("multiSelect")),
        "min": q.get("minSelections") or 1, "custom": q.get("allowCustomAnswer", True) is not False,
        "options": [{"label": o["label"], "description": o.get("description") or "", "value": o.get("value") or o["label"]} for o in q.get("options", [])],
    } for q in questions]}
