"""Local WebSocket bridge between the CLI (server) and the browser-agent Chrome extension (client).

Protocol: docs/extension-mode.md. Summary:
  - One server, bound to 127.0.0.1 only, accepts one extension connection at a time.
  - The handshake Origin must be chrome-extension://<id>.
  - The first message must be {"op": "hello", "token": ...} with the pairing token.
  - Requests  CLI -> ext: {"id": n, "op": "...", ...args}
    Responses ext -> CLI: {"id": n, "ok": true, "result": {...}} | {"id": n, "ok": false, "error": "..."}
    Events    ext -> CLI: {"event": "...", ...}
"""

from __future__ import annotations

import hmac
import itertools
import json
import logging
import os
import queue
import re
import secrets
import threading
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any, Callable

from websockets.exceptions import ConnectionClosed
from websockets.sync.server import Server, ServerConnection, serve

DEFAULT_PORT = 47661
PING_EVERY = 20.0
HELLO_TIMEOUT = 10.0
CLOSE_BAD_TOKEN = 4001
CLOSE_BUSY = 4002
EXTENSION_ORIGIN = re.compile(r"^chrome-extension://[a-p]{32}$")
MAX_MESSAGE = 64 * 1024 * 1024  # full-page screenshots as base64 can be several MB

log = logging.getLogger("browser_agent.bridge")


class BridgeError(Exception):
    """The extension answered a request with ok: false."""


class BridgeClosed(Exception):
    """The extension is not connected (or disconnected mid-request)."""


def load_or_create_token(path: Path, *, regenerate: bool = False) -> str:
    """The pairing token lives in ~/.browser-agent/extension-token (32 random bytes, urlsafe)."""
    if path.is_file() and not regenerate:
        token = path.read_text(encoding="utf-8").strip()
        if len(token) >= 32:
            return token
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    path.write_text(token + "\n", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return token


class Bridge:
    """The CLI side of the bridge. Thread-safe `request()`; events go to `on_event` on a worker thread."""

    def __init__(self, token: str, port: int = DEFAULT_PORT, *, on_event: Callable[[dict], None] | None = None,
                 on_log: Callable[[str], None] | None = None) -> None:
        self._token = token
        self.port = port
        self.on_event = on_event
        self._log = on_log or (lambda _m: None)
        self._server: Server | None = None
        self._conn: ServerConnection | None = None
        self._conn_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._ids = itertools.count(1)
        self._pending: dict[int, Future] = {}
        self._pending_lock = threading.Lock()
        self._events: queue.Queue = queue.Queue()
        self._connected = threading.Event()
        self._stopping = threading.Event()
        self.extension_info: dict = {}

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        """Bind 127.0.0.1:<port> and serve in background threads. Raises OSError if the port is taken."""
        self._server = serve(
            self._handle,
            "127.0.0.1",
            self.port,
            origins=[EXTENSION_ORIGIN],  # anything else gets HTTP 403 during the handshake
            max_size=MAX_MESSAGE,
            ping_interval=PING_EVERY,  # protocol-level keepalive
            ping_timeout=PING_EVERY,
            compression=None,
            server_header=None,
        )
        threading.Thread(target=self._server.serve_forever, name="bridge-server", daemon=True).start()
        threading.Thread(target=self._dispatch_events, name="bridge-events", daemon=True).start()
        threading.Thread(target=self._ping_loop, name="bridge-ping", daemon=True).start()

    def close(self) -> None:
        self._stopping.set()
        self._events.put(None)
        if self._server is not None:
            self._server.shutdown()
        self._fail_pending(BridgeClosed("bridge closed"))

    def wait_connected(self, timeout: float) -> bool:
        return self._connected.wait(timeout)

    @property
    def connected(self) -> bool:
        return self._connected.is_set()

    # ------------------------------------------------------------- requests

    def request(self, op: str, *, timeout: float = 30.0, **args: Any) -> Any:
        """Send a request and wait for its response. Returns `result`; raises BridgeError / BridgeClosed."""
        conn = self._conn
        if conn is None or not self._connected.is_set():
            raise BridgeClosed("the browser-agent extension is not connected")
        msg_id = next(self._ids)
        fut: Future = Future()
        with self._pending_lock:
            self._pending[msg_id] = fut
        try:
            self._send(conn, {"id": msg_id, "op": op, **args})
            try:
                resp = fut.result(timeout=timeout)
            except FutureTimeout:
                raise BridgeError(f"the extension did not answer {op} within {timeout:.0f}s") from None
        finally:
            with self._pending_lock:
                self._pending.pop(msg_id, None)
        if resp.get("ok"):
            return resp.get("result") or {}
        raise BridgeError(str(resp.get("error") or f"{op} failed"))

    def _send(self, conn: ServerConnection, payload: dict) -> None:
        try:
            with self._send_lock:
                conn.send(json.dumps(payload))
        except ConnectionClosed:
            raise BridgeClosed("the browser-agent extension disconnected") from None

    def _fail_pending(self, exc: Exception) -> None:
        with self._pending_lock:
            pending, self._pending = self._pending, {}
        for fut in pending.values():
            if not fut.done():
                fut.set_exception(exc)

    # ---------------------------------------------------------- connection

    def _handle(self, conn: ServerConnection) -> None:
        # Pairing: the first frame must be a hello with the right token.
        try:
            first = json.loads(conn.recv(timeout=HELLO_TIMEOUT))
        except (TimeoutError, ValueError, ConnectionClosed):
            conn.close(CLOSE_BAD_TOKEN, "expected hello")
            return
        token = first.get("token") if isinstance(first, dict) else None
        if (not isinstance(first, dict) or first.get("op") != "hello" or not isinstance(token, str)
                or not hmac.compare_digest(token.encode(), self._token.encode())):
            self._log("Rejected an extension connection: wrong pairing token.")
            conn.close(CLOSE_BAD_TOKEN, "bad token")
            return

        with self._conn_lock:
            if self._conn is not None:
                conn.close(CLOSE_BUSY, "another extension is already connected")
                return
            self._conn = conn
        self.extension_info = {"version": first.get("version"), "chrome": first.get("chrome")}
        try:
            self._send(conn, {"op": "welcome"})
            self._connected.set()
            self._log(f"Extension connected (v{first.get('version', '?')}, Chrome {first.get('chrome', '?')}).")
            for raw in conn:
                if isinstance(raw, bytes):
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict):
                    continue
                if "id" in msg and ("ok" in msg or "result" in msg or "error" in msg):
                    with self._pending_lock:
                        fut = self._pending.get(msg["id"])
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
                elif "event" in msg:
                    self._events.put(msg)
        except (ConnectionClosed, BridgeClosed):
            pass
        finally:
            with self._conn_lock:
                if self._conn is conn:
                    self._conn = None
                    self._connected.clear()
            self._fail_pending(BridgeClosed("the browser-agent extension disconnected"))
            if not self._stopping.is_set():
                self._events.put({"event": "bridge.disconnected"})

    def _dispatch_events(self) -> None:
        # Its own thread: a handler may call request() (e.g. Fetch.continueRequest) without
        # blocking the connection thread that delivers the response.
        while True:
            msg = self._events.get()
            if msg is None:
                return
            if self.on_event is None:
                continue
            try:
                self.on_event(msg)
            except Exception:  # noqa: BLE001 - never let one bad event kill the dispatcher
                log.exception("error handling extension event %s", msg.get("event"))

    def _ping_loop(self) -> None:
        # App-level ping per the spec (keeps the MV3 service worker busy); fire and forget.
        while not self._stopping.wait(PING_EVERY):
            conn = self._conn
            if conn is not None and self._connected.is_set():
                try:
                    self._send(conn, {"op": "ping"})
                except BridgeClosed:
                    pass
