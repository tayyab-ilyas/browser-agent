"""The web app's server: static UI files and one WebSocket, on 127.0.0.1 only.

Protocol and security model: docs/web-app.md. The page proves it was opened from the link the
terminal printed (a per-start token, kept in an HttpOnly cookie), and every request must name
this server in its Host header (and, for the socket, its Origin), so other sites and DNS
rebinding can't reach it.
"""

from __future__ import annotations

import hmac
import itertools
import json
import logging
import mimetypes
import secrets
import threading
import time
import webbrowser
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any, Callable, Protocol
from urllib.parse import parse_qs, urlsplit

from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response
from websockets.sync.server import ServerConnection, serve

DEFAULT_WEB_PORT = 47670
STATIC = Path(__file__).resolve().parent / "static"
COOKIE = "ba_session"
MAX_MESSAGE = 1 * 1024 * 1024  # what a page may send (frames only go the other way)

log = logging.getLogger("browser_agent.web")


class Backend(Protocol):
    """What runs the chat: the real Session or the demo."""

    def attach(self, hub: "Hub") -> None: ...
    def handle(self, msg: dict) -> None: ...
    def close(self) -> None: ...


class Hub:
    """The one chat, its status and settings, and the pages watching it.

    Backends add and update chat items here; every change goes to every open page, and a page
    that connects (or reloads) gets the whole state in its hello."""

    def __init__(self, version: str = "") -> None:
        self.version = version
        self._lock = threading.RLock()
        self._clients: set[ServerConnection] = set()
        self._ids = itertools.count(1)
        self.chat_id = self._new_chat_id()
        self.items: list[dict] = []
        self.status = {"status": "idle", "detail": ""}
        self.settings: dict[str, Any] = {}
        self.options: dict[str, Any] = {}
        self.history: list[dict] = []
        self.tabs: list[dict] = []
        self.frame: dict | None = None
        self.extension: dict = {"connected": False}

    @staticmethod
    def _new_chat_id() -> str:
        return time.strftime("%Y%m%d-%H%M%S")

    # ---------------------------------------------------------------- state

    def add(self, kind: str, **fields: Any) -> str:
        with self._lock:
            item = {"id": f"i{next(self._ids)}", "kind": kind, **fields}
            self.items.append(item)
            self.send({"type": "item", "item": item})
            return item["id"]

    def update(self, item_id: str, **patch: Any) -> None:
        with self._lock:
            for item in self.items:
                if item["id"] == item_id:
                    item.update(patch)
                    break
            else:
                return
            self.send({"type": "item.update", "id": item_id, "patch": patch})

    def get(self, item_id: str) -> dict | None:
        with self._lock:
            return next((dict(i) for i in self.items if i["id"] == item_id), None)

    def set_status(self, status: str, detail: str = "") -> None:
        with self._lock:
            self.status = {"status": status, "detail": detail}
            self.send({"type": "status", **self.status})

    def set_frame(self, frame: dict) -> None:
        with self._lock:
            self.frame = frame
            self.send({"type": "frame", **frame})

    def set_tabs(self, tabs: list[dict]) -> None:
        with self._lock:
            self.tabs = tabs
            self.send({"type": "tabs", "tabs": tabs})

    def set_history(self, runs: list[dict]) -> None:
        with self._lock:
            self.history = runs
            self.send({"type": "history", "runs": runs})

    def set_settings(self, settings: dict, options: dict | None = None) -> None:
        with self._lock:
            self.settings = settings
            if options is not None:
                self.options = options
            self.send({"type": "settings", "settings": settings, "options": self.options})

    def set_extension(self, info: dict) -> None:
        """{connected, token, folder, port}: what the extension setup card needs."""
        with self._lock:
            self.extension = info
            self.send({"type": "extension", **info})

    def notice(self, text: str, level: str = "info", action: str | None = None, *, in_chat: bool = False) -> None:
        fields = {"level": level, "text": text, **({"action": action} if action else {})}
        if in_chat:
            self.add("notice", **fields)
        else:
            self.send({"type": "notice", **fields})

    def new_chat(self) -> None:
        """Start an empty chat. Writes through an older chat's ChatWriter are dropped from now on."""
        with self._lock:
            chat_id = self._new_chat_id()
            if chat_id == self.chat_id:
                chat_id += f"-{next(self._ids)}"
            self.chat_id = chat_id
            self.items = []
            self.status = {"status": "idle", "detail": ""}
            self.send(self.hello())

    def writer(self) -> "ChatWriter":
        """A handle for one run's writes, tied to the chat open now (see ChatWriter)."""
        return ChatWriter(self, self.chat_id)

    def hello(self) -> dict:
        with self._lock:
            return {
                "type": "hello", "version": self.version, "settings": self.settings,
                "options": self.options, "status": self.status["status"],
                "status_detail": self.status["detail"],
                "chat": {"id": self.chat_id, "items": [dict(i) for i in self.items]},
                "history": self.history, "tabs": self.tabs, "frame": self.frame,
                "extension": self.extension,
            }

    # -------------------------------------------------------------- clients

    def send(self, msg: dict, to: ServerConnection | None = None) -> None:
        data = json.dumps(msg, default=str)
        with self._lock:
            targets = [to] if to is not None else list(self._clients)
            for conn in targets:
                try:
                    conn.send(data)
                except Exception:  # noqa: BLE001 - a page that went away
                    self._clients.discard(conn)

    def join(self, conn: ServerConnection) -> None:
        with self._lock:
            self._clients.add(conn)
            self.send(self.hello(), to=conn)

    def leave(self, conn: ServerConnection) -> None:
        with self._lock:
            self._clients.discard(conn)

    @property
    def watching(self) -> int:
        with self._lock:
            return len(self._clients)


class ChatWriter:
    """One run's view of the hub. A run started in one chat must not write into the next one:
    after "New chat", its late items, updates and status changes are dropped. Frames, tabs and
    notices are about the browser, not the chat, so they still go through."""

    def __init__(self, hub: Hub, chat_id: str) -> None:
        self.hub = hub
        self.chat_id = chat_id

    @property
    def current(self) -> bool:
        return self.hub.chat_id == self.chat_id

    def add(self, kind: str, **fields: Any) -> str:
        with self.hub._lock:
            return self.hub.add(kind, **fields) if self.current else ""

    def update(self, item_id: str, **patch: Any) -> None:
        with self.hub._lock:
            if self.current:
                self.hub.update(item_id, **patch)

    def set_status(self, status: str, detail: str = "") -> None:
        # The final "idle" still goes out after "New chat": it tells the pages the old run has
        # really ended, so a new task can start. (One worker runs everything, so no newer run
        # can be going yet.)
        with self.hub._lock:
            if self.current or status == "idle":
                self.hub.set_status(status, detail)

    def notice(self, text: str, level: str = "info", action: str | None = None, *, in_chat: bool = False) -> None:
        with self.hub._lock:
            if in_chat and not self.current:
                return
            self.hub.notice(text, level, action, in_chat=in_chat)

    def __getattr__(self, name: str) -> Any:  # set_frame, set_tabs, get, send ...
        return getattr(self.hub, name)


def _response(status: int, reason: str, body: bytes = b"", content_type: str = "text/plain; charset=utf-8",
              extra: list[tuple[str, str]] | None = None) -> Response:
    headers = Headers([
        ("Content-Type", content_type), ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
        ("Referrer-Policy", "no-referrer"), ("X-Frame-Options", "DENY"),
        *(extra or []),
    ])
    return Response(status, reason, headers, body)


_NOT_SIGNED_IN = (
    "<!doctype html><meta charset=utf-8><title>browser-agent</title>"
    "<body style='font:16px system-ui;background:#161a18;color:#e8ece9;display:grid;place-items:center;height:100vh;margin:0'>"
    "<p style='max-width:30em;line-height:1.5'>Open the link that <code>browser-agent --web</code> printed in "
    "your terminal. This page only works from that link, so other websites can't use it to drive your browser.</p>"
)


class WebServer:
    """Serves the UI and the socket for one backend. `start()` binds; `url` is the link to open."""

    def __init__(self, backend: Backend, *, port: int = DEFAULT_WEB_PORT, version: str = "",
                 static_dir: Path = STATIC, token: str | None = None) -> None:
        self.backend = backend
        self.port = port
        self.static_dir = static_dir.resolve()
        self.token = token or secrets.token_urlsafe(32)
        self.hub = Hub(version)
        self._server = None
        self._hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self._origins = {f"http://{h}" for h in self._hosts}

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/?t={self.token}"

    def start(self) -> None:
        """Bind 127.0.0.1:<port>. Raises OSError if the port is taken."""
        self._server = serve(
            self._socket, "127.0.0.1", self.port,
            process_request=self._http, max_size=MAX_MESSAGE, compression=None,
            server_header=None, ping_interval=20, ping_timeout=20,
        )
        if self.port == 0:  # tests: pick a free port
            self.port = self._server.socket.getsockname()[1]
            self._hosts = {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}
            self._origins = {f"http://{h}" for h in self._hosts}
        self.backend.attach(self.hub)
        threading.Thread(target=self._server.serve_forever, name="web-server", daemon=True).start()

    def close(self) -> None:
        try:
            self.backend.close()
        finally:
            if self._server is not None:
                self._server.shutdown()

    stop = close

    def open_browser(self) -> None:
        webbrowser.open(self.url)

    # ------------------------------------------------------------------ http

    def _signed_in(self, request: Request) -> bool:
        jar = SimpleCookie()
        try:
            jar.load(request.headers.get("Cookie", ""))
        except Exception:  # noqa: BLE001 - a malformed cookie header
            return False
        got = jar.get(COOKIE)
        return got is not None and hmac.compare_digest(got.value.encode(), self.token.encode())

    def _http(self, conn: ServerConnection, request: Request) -> Response | None:
        if request.headers.get("Host", "") not in self._hosts:
            return _response(403, "Forbidden", b"Wrong host.")
        parts = urlsplit(request.path)
        path = parts.path
        if path == "/" and "t" in parse_qs(parts.query):
            given = parse_qs(parts.query)["t"][0]
            if not hmac.compare_digest(given.encode(), self.token.encode()):
                return _response(403, "Forbidden", _NOT_SIGNED_IN.encode(), "text/html; charset=utf-8")
            cookie = f"{COOKIE}={self.token}; HttpOnly; SameSite=Strict; Path=/"
            return _response(303, "See Other", extra=[("Location", "/"), ("Set-Cookie", cookie)])
        if not self._signed_in(request):
            return _response(401, "Unauthorized", _NOT_SIGNED_IN.encode(), "text/html; charset=utf-8")
        if path == "/ws":
            if request.headers.get("Origin", "") not in self._origins:
                return _response(403, "Forbidden", b"Wrong origin.")
            return None  # go on with the WebSocket handshake
        return self._static(path)

    def _static(self, path: str) -> Response:
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        target = (self.static_dir / rel).resolve()
        if not target.is_file() or self.static_dir not in target.parents:
            return _response(404, "Not Found", b"Not found.")
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml", "application/json"):
            ctype += "; charset=utf-8"
        if target.suffix == ".js":
            ctype = "text/javascript; charset=utf-8"
        csp = (f"default-src 'self'; img-src 'self' data: blob:; font-src 'self'; style-src 'self'; "
               f"script-src 'self'; connect-src 'self' ws://127.0.0.1:{self.port} ws://localhost:{self.port}; "
               f"base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        return _response(200, "OK", target.read_bytes(), ctype, extra=[("Content-Security-Policy", csp)])

    # ---------------------------------------------------------------- socket

    def _socket(self, conn: ServerConnection) -> None:
        if urlsplit(conn.request.path).path != "/ws":
            conn.close(1008, "not here")
            return
        self.hub.join(conn)
        try:
            for raw in conn:
                if isinstance(raw, bytes):
                    continue
                try:
                    msg = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(msg, dict) or not isinstance(msg.get("type"), str):
                    continue
                try:
                    self.backend.handle(msg)
                except Exception as e:  # noqa: BLE001 - report it to the page, keep the socket
                    log.exception("handling %s", msg.get("type"))
                    self.hub.send({"type": "notice", "level": "error", "text": f"Something went wrong: {e}"}, to=conn)
        except ConnectionClosed:
            pass
        finally:
            self.hub.leave(conn)


def start(backend: Backend, *, port: int = 0, open_browser: bool = False, version: str = "",
          token: str | None = None) -> WebServer:
    """Start a server in background threads and return it (tests: port=0 picks a free port).
    The result has .port, .token, .url, .hub and .stop()."""
    server = WebServer(backend, port=port, version=version, token=token)
    server.start()
    if open_browser:
        server.open_browser()
    return server


def run(backend: Backend, *, port: int = DEFAULT_WEB_PORT, open_page: bool = True, version: str = "",
        extra: list[str] | None = None, say: Callable[[str], None] | None = None) -> int:
    """Start the server, print (and open) the link, and serve until Ctrl+C."""
    say = say or (lambda m: print(m, flush=True))  # flushed: tests read the link through a pipe
    server = WebServer(backend, port=port, version=version)
    try:
        server.start()
    except OSError:
        say(f"\033[31mPort {port} on 127.0.0.1 is in use (is browser-agent --web already running?). "
            "Pick another with --web-port.\033[0m")
        return 1
    say(f"browser-agent web app: {server.url}")
    if open_page:
        say("Opening it in your browser. Keep this window open; Ctrl+C stops it.")
    else:
        say("Open that link in your browser. Keep this window open; Ctrl+C stops it.")
    for line in extra or []:
        say(f"\033[2m{line}\033[0m")
    if open_page:
        server.open_browser()
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        say("\nStopping.")
    finally:
        server.close()
    return 0
