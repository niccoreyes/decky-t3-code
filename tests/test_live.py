"""The live channel, against a small stand-in for the T3 server."""
import asyncio
import json
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_backend import load  # noqa: E402

MAC = "machine-0001"
CHAT = "thread-00001"


class FakeT3:
    def __init__(self):
        self.requests, self.acks, self.stopped, self.closed = {}, 0, [], asyncio.Event()

    async def start(self):
        self.server = await asyncio.start_server(self.serve, "127.0.0.1", 0)
        return f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}"

    async def serve(self, reader, writer):
        self.writer = writer
        self.head = (await reader.readuntil(b"\r\n\r\n")).decode()
        writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n\r\n")
        try:
            while True:
                first, second = await reader.readexactly(2)
                size = second & 127
                if size == 126:
                    size, = struct.unpack("!H", await reader.readexactly(2))
                mask = await reader.readexactly(4)
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(await reader.readexactly(size)))
                if first & 15 == 8:
                    break
                if first & 15 != 1:
                    continue
                message = json.loads(data)
                if message["_tag"] == "Request":
                    self.requests[message["payload"].get("threadId", "list")] = message["id"]
                elif message["_tag"] == "Interrupt":
                    self.stopped.append(message["requestId"])
                else:
                    self.acks += 1
        except asyncio.IncompleteReadError:
            pass
        self.closed.set()
        writer.close()

    def say(self, about, *values, split=False):
        data = json.dumps({"_tag": "Chunk", "requestId": self.requests[about], "values": values}).encode()
        for i, part in enumerate([data[:70], data[70:]] if split else [data]):
            first = (0 if i else 1) | (0x80 if i or not split else 0)
            self.writer.write(bytes([first]) + (bytes([len(part)]) if len(part) < 126 else struct.pack("!BH", 126, len(part))) + part)


class Live(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.m = load(self.dir.name)
        self.events, self.reads = [], []
        self.t3 = FakeT3()
        base = await self.t3.start()
        self.m.origin = lambda: base
        self.m.save_config({"token": "pass", "machines": "pass"})
        self.status = "running"

        async def emit(name, *args):
            self.events.append((name, *args))
        self.m.decky.emit = emit

        async def read(path):
            self.reads.append("here")
            return {"threads": [], "projects": []}
        self.m.read = read

        async def tool(name, machine="", **arguments):
            self.reads.append(name)
            if name == "t3_environment_links":
                return {"links": [{"environmentId": MAC, "label": "Mac", "status": "reachable"}]}
            return {"threads": [{"threadId": CHAT, "status": self.status}]}
        self.plugin = self.m.Plugin()
        self.plugin._tool = tool
        await self.plugin.watch()
        await self.settle()

    async def asyncTearDown(self):
        await self.plugin.unwatch()
        self.t3.server.close()

    async def settle(self):
        await asyncio.sleep(0.1)

    async def test_a_change_is_read_once_and_silence_reads_nothing(self):
        self.reads.clear()
        await self.settle()
        self.assertEqual(self.reads, [])
        self.t3.say("list", {"kind": "thread.updated"}, split=True)
        await self.settle()
        self.assertEqual(self.reads, ["here"])
        self.assertEqual(self.events[-1], ("here", {"ok": True, "data": []}))
        self.assertEqual(self.t3.acks, 1)
        self.assertIn("Authorization: Bearer pass", self.t3.head)

    async def test_a_chat_at_work_elsewhere_is_followed_until_it_is_done(self):
        self.assertIn(CHAT, self.t3.requests)
        self.status = "waiting"
        self.t3.say(CHAT, {"kind": "event", "event": {"type": "runtime-request.updated", "payload": {}}})
        await self.settle()
        name, machine = self.events[-1]
        self.assertEqual((name, machine["threads"][0]["state"]), ("machine", "needs-you"))
        self.assertEqual(self.t3.stopped, [])
        self.status = "completed"
        self.t3.say(CHAT, {"kind": "event", "event": {"type": "run.updated", "payload": {}}})
        await self.settle()
        self.assertEqual(self.t3.stopped, [self.t3.requests[CHAT]])

    async def test_the_open_chat_hears_about_finished_messages_only(self):
        await self.plugin.look_at(MAC, CHAT)
        for streaming in (True, False):
            self.t3.say(CHAT, {"kind": "event", "event": {"type": "message.updated", "payload": {"streaming": streaming}}})
        await self.settle()
        self.assertEqual([e for e in self.events if e[0] == "chat_changed"], [("chat_changed", MAC, CHAT)])

    async def test_closing_the_panel_ends_the_connection(self):
        await self.plugin.unwatch()
        await asyncio.wait_for(self.t3.closed.wait(), 1)
        self.events.clear()
        await self.settle()
        self.assertEqual(self.events, [])

    async def test_a_stopped_server_is_reported(self):
        self.t3.writer.close()
        await self.settle()
        self.assertEqual(self.events[-1], ("here", {"ok": False, "error": "Live updates stopped. Press Refresh."}))


if __name__ == "__main__":
    unittest.main()
