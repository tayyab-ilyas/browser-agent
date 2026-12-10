"""Shared helpers for the web app tests: start a server, talk HTTP and WebSocket to it.

The one place that knows how the server is started. Everything else goes through
`running_server()` and the small clients below, so a change to the server's start
interface touches only this file.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _server_module():
    try:
        from browser_agent.web import server  # noqa: PLC0415
    except ImportError as e:  # the server hasn't landed yet
        raise unittest.SkipTest(f"browser_agent.web.server not available: {e}") from e
    if not hasattr(server, "start"):
        raise unittest.SkipTest("browser_agent.web.server has no start()")
    return server


def demo_session():
    try:
        from browser_agent.web import demo  # noqa: PLC0415
    except ImportError as e:
        raise unittest.SkipTest(f"browser_agent.web.demo not available: {e}") from e
    cls = getattr(demo, "DemoBackend", None)
    if cls is None:
        raise unittest.SkipTest("browser_agent.web.demo has no DemoBackend")
    return cls(step_delay=0.05)  # fast: the tests check order and rules, not pacing


class NullBackend:
    """The smallest backend: keeps the hub, records every client message, does nothing."""

    def __init__(self):
        self.hub = None
        self.messages: list[dict] = []

    def attach(self, hub):
        self.hub = hub

    def handle(self, msg: dict):
        self.messages.append(msg)

    def close(self):
        pass


@contextlib.contextmanager
def running_server(backend=None):
    """Start the server on a free port (no browser opened); yield its handle; stop it.

    backend: any object with attach(hub), handle(msg), close(). Default: the demo.
    """
    server = _server_module()
    handle = server.start(backend if backend is not None else demo_session(), port=0, open_browser=False)
    try:
        yield handle
    finally:
        handle.stop()


# ---------- HTTP ----------

def http_get(port: int, path: str, *, host: str | None = None, headers: dict | None = None,
             connect_to: str = "127.0.0.1"):
    """GET with full control of the Host header; returns (status, headers dict lower-cased, body)."""
    conn = http.client.HTTPConnection(connect_to, port, timeout=10)
    try:
        conn.putrequest("GET", path, skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", host if host is not None else f"127.0.0.1:{port}")
        for k, v in (headers or {}).items():
            conn.putheader(k, v)
        conn.endheaders()
        r = conn.getresponse()
        body = r.read()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, body, r.msg.get_all("set-cookie") or []
    finally:
        conn.close()


def ws_handshake_status(port: int, *, cookie: str | None, host: str | None = None,
                        origin: str | None = "same") -> int:
    """Send a raw WebSocket upgrade for /ws and return the HTTP status (101 = accepted)."""
    hdrs = {
        "Upgrade": "websocket",
        "Connection": "Upgrade",
        "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        "Sec-WebSocket-Version": "13",
    }
    if origin == "same":
        origin = f"http://127.0.0.1:{port}"
    if origin is not None:
        hdrs["Origin"] = origin
    if cookie is not None:
        hdrs["Cookie"] = cookie
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.putrequest("GET", "/ws", skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", host if host is not None else f"127.0.0.1:{port}")
        for k, v in hdrs.items():
            conn.putheader(k, v)
        conn.endheaders()
        r = conn.getresponse()
        return r.status
    finally:
        conn.close()


def session_cookie(handle) -> str:
    return f"ba_session={handle.token}"


# ---------- WebSocket client ----------

class WS:
    """A small sync client for /ws with a receive buffer and `wait_for`."""

    def __init__(self, handle, *, origin: str | None = None):
        from websockets.sync.client import connect  # noqa: PLC0415
        self.conn = connect(
            f"ws://127.0.0.1:{handle.port}/ws",
            origin=origin or f"http://127.0.0.1:{handle.port}",
            additional_headers={"Cookie": session_cookie(handle)},
            proxy=None,
            open_timeout=10,
        )
        self.seen: list[dict] = []

    def send(self, msg: dict) -> None:
        self.conn.send(json.dumps(msg))

    def recv(self, timeout: float = 10) -> dict:
        msg = json.loads(self.conn.recv(timeout=timeout))
        self.seen.append(msg)
        return msg

    def wait_for(self, pred, timeout: float = 15) -> dict:
        """Receive until pred(msg) is true; return that message. Everything is kept in self.seen."""
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError(f"timed out; last messages: {[m.get('type') for m in self.seen[-10:]]}")
            msg = self.recv(timeout=left)
            if pred(msg):
                return msg

    def close(self) -> None:
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def is_type(t: str, **fields):
    def pred(m: dict) -> bool:
        return m.get("type") == t and all(m.get(k) == v for k, v in fields.items())
    return pred


def is_item(kind: str, **fields):
    def pred(m: dict) -> bool:
        it = m.get("item") or {}
        return m.get("type") == "item" and it.get("kind") == kind and all(it.get(k) == v for k, v in fields.items())
    return pred
