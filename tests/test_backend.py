"""Run with: python3 -m unittest discover -s tests"""
import asyncio
import importlib.util
import json
import logging
import os
import sys
import tempfile
import types
import unittest
import urllib.error
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load(home):
    decky = types.ModuleType("decky")
    decky.DECKY_USER_HOME = home
    decky.DECKY_PLUGIN_SETTINGS_DIR = os.path.join(home, "settings")
    decky.logger = logging.getLogger("test")
    decky.logger.disabled = True
    sys.modules["decky"] = decky
    spec = importlib.util.spec_from_file_location("backend", os.path.join(ROOT, "main.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def thread(id, **extra):
    return {"id": id, "projectId": "p", "title": id, "status": "completed", "updatedAt": "2027-01-01T00:00:00Z", **extra}


class Backend(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.m = load(self.dir.name)
        self.plugin = self.m.Plugin()

    def call(self, name, *args):
        return asyncio.run(getattr(self.plugin, name)(*args))

    def test_threads_needing_an_answer_come_first_and_subagents_are_hidden(self):
        rows = self.m.summarize_threads({"projects": [{"id": "p", "title": "P"}], "threads": [
            thread("finished", updatedAt="2027-01-01T05:00:00Z"),
            thread("settled", settledAt="2027-01-01T00:00:00Z", status="running"),
            thread("working", status="running"),
            thread("asks", pendingRuntimeRequest={"kind": "x"}),
            thread("child", lineage={"relationshipToParent": "subagent"}),
            thread("archived", archivedAt="2027-01-01T00:00:00Z"),
        ]})
        self.assertEqual([r["id"] for r in rows], ["asks", "working", "finished", "settled"])

    def test_messages_are_ordered_limited_and_shortened(self):
        messages = [{"id": str(i), "role": "user", "text": "x" * 5000, "createdAt": f"{i:03}"} for i in range(50)][::-1]
        out = self.m.summarize_messages({"projection": {"thread": {"title": "t"}, "messages": messages}})["messages"]
        self.assertEqual(len(out), 30)
        self.assertEqual(out[-1]["id"], "49")
        self.assertTrue(out[-1]["cut"])
        self.assertEqual(len(out[-1]["text"]), 4000)

    def test_not_running_gives_a_readable_error(self):
        self.m.save_config({"token": "t"})
        self.assertEqual(self.call("threads"), {"ok": False, "error": "T3 Code isn't running on this device."})

    def test_expired_pass_is_replaced_once(self):
        self.m.save_config({"token": "old"})
        seen = []

        def get_json(path, token):
            seen.append(token)
            if token == "old":
                raise urllib.error.HTTPError(path, 401, "", {}, None)
            return {"threads": [], "projects": []}

        async def run_t3(*args, stdin=None):
            return json.dumps({"token": "new", "sessionId": "s"})
        with mock.patch.object(self.m, "get_json", get_json), mock.patch.object(self.m, "run_t3", run_t3):
            self.assertEqual(self.call("threads"), {"ok": True, "data": []})
        self.assertEqual(seen, ["old", "new"])
        self.assertEqual(os.stat(self.m.CONFIG).st_mode & 0o777, 0o600)

    def test_full_app_opens_the_chat_once_paired(self):
        os.makedirs(os.path.join(self.dir.name, ".t3", "userdata"))
        with open(os.path.join(self.dir.name, ".t3", "userdata", "environment-id"), "w") as f:
            f.write("environment-1")

        async def run_t3(*args, stdin=None):
            return json.dumps({"url": "http://t3/pair#token=x"})
        with mock.patch.object(self.m, "origin", lambda: "http://t3"), mock.patch.object(self.m, "run_t3", run_t3):
            self.assertEqual(self.call("full_app_url", "", "abcdefgh-1", False)["data"], "http://t3/pair#token=x")
            self.assertEqual(self.call("full_app_url", "", "abcdefgh-1", False)["data"], "http://t3/environment-1/abcdefgh-1")
            self.assertEqual(self.call("full_app_url", "", "", False)["data"], "http://t3")

    def test_message_text_goes_through_stdin_not_arguments(self):
        calls = []

        async def run_t3(*args, stdin=None):
            calls.append((args, stdin))
            return ""
        with mock.patch.object(self.m, "run_t3", run_t3):
            self.assertTrue(self.call("send", "", "abcdefgh-1", " --fresh hi ")["ok"])
            self.assertTrue(self.m.ID.match("mcp:98b7b46f-02e4"))
            self.assertFalse(self.call("send", "", "--fresh x", "hi")["ok"])
            self.assertFalse(self.call("send", "", "abcdefgh-1", "  ")["ok"])
        self.assertEqual(calls, [(("thread", "send", "abcdefgh-1", "-"), "--fresh hi")])


if __name__ == "__main__":
    unittest.main()
