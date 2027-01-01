import asyncio
import http.server
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import machines  # noqa: E402


class FakeT3(http.server.BaseHTTPRequestHandler):
    sessions, calls, stream = set(), [], False

    def log_message(self, *args):
        pass

    def reply(self, status, body=None, headers=None, kind="application/json"):
        data = (body if isinstance(body, str) else json.dumps(body) if body is not None else "").encode()
        self.send_response(status)
        for k, v in {"Content-Type": kind, "Content-Length": str(len(data)), **(headers or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path == "/oauth/mcp/register":
            return self.reply(201, {"client_id": "client"})
        if self.path == "/oauth/mcp/token":
            form = dict(urllib.parse.parse_qsl(raw))
            return self.reply(200, {"access_token": "pass:" + form["code"]}) if len(form["code_verifier"]) >= 43 else self.reply(400)
        body = json.loads(raw)
        if self.headers["Authorization"] != "Bearer good":
            return self.reply(401)
        if body["method"] == "initialize":
            name = f"s{len(self.calls)}"
            self.sessions.add(name)
            self.calls.append("initialize")
            return self.reply(200, {"jsonrpc": "2.0", "id": body["id"], "result": {}}, {"Mcp-Session-Id": name})
        if self.headers["Mcp-Session-Id"] not in self.sessions:
            return self.reply(404)
        if "id" not in body:
            return self.reply(202)
        self.calls.append(body["params"]["name"])
        failed = body["params"]["name"] == "broken"
        result = {"isError": failed, "content": [{"type": "text", "text": json.dumps({"message": "No."} if failed else {"echo": body["params"]["arguments"]})}]}
        message = {"jsonrpc": "2.0", "id": body["id"], "result": result}
        if self.stream:
            return self.reply(200, f"event: message\ndata: {json.dumps(message)}\n\n", kind="text/event-stream")
        self.reply(200, message)


class Machines(unittest.TestCase):
    def setUp(self):
        FakeT3.sessions, FakeT3.calls, FakeT3.stream = set(), [], False
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeT3)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def test_calls_reuse_one_session_and_recover_when_the_server_restarts(self):
        client = machines.Client(self.base, "good")
        self.assertEqual(client.tool("a", x=1), {"echo": {"x": 1}})
        FakeT3.stream = True
        self.assertEqual(client.tool("b"), {"echo": {}})
        FakeT3.sessions.clear()
        self.assertEqual(client.tool("c"), {"echo": {}})
        self.assertEqual(FakeT3.calls, ["initialize", "a", "b", "initialize", "c"])

    def test_errors_are_told_apart(self):
        with self.assertRaises(machines.SignInNeeded):
            machines.Client(self.base, "bad").tool("a")
        with self.assertRaisesRegex(machines.ToolError, "No."):
            machines.Client(self.base, "good").tool("broken")

    def test_sign_in_accepts_only_its_own_answer(self):
        def visit(url):
            try:
                return urllib.request.urlopen(url, timeout=5).status
            except urllib.error.HTTPError as e:
                e.close()
                return e.code

        async def go():
            s = machines.SignIn(self.base)
            query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(await s.begin()).query))
            waiting = asyncio.create_task(s.finish())
            forged = await asyncio.to_thread(visit, query["redirect_uri"] + "?code=evil&state=wrong")
            real = await asyncio.to_thread(visit, query["redirect_uri"] + "?code=abc&state=" + query["state"])
            return forged, real, await waiting
        self.assertEqual(asyncio.run(go()), (404, 200, "pass:abc"))

    def test_rows_and_questions(self):
        base = {"threadId": "t", "title": "T", "status": "running"}
        self.assertEqual(machines.row({**base, "waitingForInput": True})["state"], "needs-you")
        side = machines.row({**base, "parentThreadId": "p", "relationshipToParent": "fork"})
        self.assertEqual((side["state"], side["side"], side["parent"]), ("working", True, "p"))
        q = machines.question_view("r", [{"id": "q", "question": "?", "options": [{"label": "A"}, {"label": "B", "value": "b"}]}])["questions"][0]
        self.assertEqual(([o["value"] for o in q["options"]], q["custom"], q["min"]), (["A", "b"], True, 1))


if __name__ == "__main__":
    unittest.main()
