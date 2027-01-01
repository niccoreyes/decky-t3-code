"""T3's live channel: one WebSocket over which T3 reports changes as they happen.

Uses only the standard library, because plugins can't rely on other packages being there.
"""
import asyncio
import base64
import json
import os
import ssl
import struct
import urllib.parse

LARGEST = 64 * 1024 * 1024


class Refused(OSError):
    def __init__(self, status: int):
        super().__init__(f"the server answered {status}")
        self.status = status


class WebSocket:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer

    @classmethod
    async def connect(cls, url: str, headers: dict) -> "WebSocket":
        at = urllib.parse.urlsplit(url)
        secure = at.scheme in ("https", "wss")
        opening = asyncio.open_connection(at.hostname, at.port or (443 if secure else 80), limit=2 ** 20,
                                          ssl=ssl.create_default_context() if secure else None)
        reader, writer = await asyncio.wait_for(opening, 10)
        try:
            lines = [f"GET {at.path or '/'}{'?' + at.query if at.query else ''} HTTP/1.1", f"Host: {at.netloc}",
                     "Upgrade: websocket", "Connection: Upgrade", "Sec-WebSocket-Version: 13",
                     "Sec-WebSocket-Key: " + base64.b64encode(os.urandom(16)).decode(),
                     *(f"{k}: {v}" for k, v in headers.items())]
            writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
            status = int(head.split(b" ", 2)[1])
            if status != 101:
                raise Refused(status)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, IndexError, ValueError) as e:
            writer.close()
            raise OSError("not a live channel") from e
        except BaseException:
            writer.close()
            raise
        return cls(reader, writer)

    def _write(self, kind: int, data: bytes) -> None:
        size = len(data)
        head = (bytes([0x80 | kind, 0x80 | size]) if size < 126
                else struct.pack("!BBH", 0x80 | kind, 0xFE, size) if size < 65536
                else struct.pack("!BBQ", 0x80 | kind, 0xFF, size))
        # A zero mask is valid and leaves the data as it is. Masking only matters for browsers behind proxies.
        self.writer.write(head + b"\0\0\0\0" + data)

    def send(self, message: dict) -> None:
        self._write(1, json.dumps(message).encode())

    async def receive(self):
        """The next message, or None once the other side has closed."""
        parts = []
        size = 0
        try:
            while True:
                first, second = await self.reader.readexactly(2)
                kind, length = first & 15, second & 127
                if length == 126:
                    length, = struct.unpack("!H", await self.reader.readexactly(2))
                elif length == 127:
                    length, = struct.unpack("!Q", await self.reader.readexactly(8))
                size += length
                if size > LARGEST:
                    return None
                data = await self.reader.readexactly(length)
                if kind == 8:
                    return None
                if kind == 9:
                    self._write(10, data)
                if kind > 2:
                    continue
                parts.append(data)
                if first & 0x80:
                    return json.loads(b"".join(parts))
        except (asyncio.IncompleteReadError, OSError):
            return None

    def close(self) -> None:
        try:
            self._write(8, b"")
        except (OSError, RuntimeError):
            pass
        self.writer.close()


class Feeds:
    """Several subscriptions over one WebSocket. `on_values` and `on_end` are plain functions."""

    def __init__(self, socket: WebSocket):
        self.socket = socket
        self.handlers: dict[str, tuple] = {}
        self.last = 0

    @classmethod
    async def connect(cls, base: str, token: str) -> "Feeds":
        return cls(await WebSocket.connect(base + "/ws?orchestrationProtocol=2", {"Authorization": "Bearer " + token}))

    def subscribe(self, name: str, payload: dict, on_values, on_end) -> str:
        self.last += 1
        number = str(self.last)
        self.handlers[number] = (on_values, on_end)
        self.socket.send({"_tag": "Request", "id": number, "tag": name, "payload": payload, "headers": []})
        return number

    def stop(self, number: str | None) -> None:
        if number and self.handlers.pop(number, None):
            self.socket.send({"_tag": "Interrupt", "requestId": number})

    async def run(self) -> None:
        """Hands out updates until the connection ends."""
        while (received := await self.socket.receive()) is not None:
            for message in received if isinstance(received, list) else [received]:
                number = message.get("requestId")
                if message["_tag"] == "Chunk":
                    self.socket.send({"_tag": "Ack", "requestId": number})
                    if number in self.handlers:
                        self.handlers[number][0](message["values"])
                elif message["_tag"] == "Exit" and number in self.handlers:
                    self.handlers.pop(number)[1](message["exit"])

    def close(self) -> None:
        self.handlers.clear()
        self.socket.close()
