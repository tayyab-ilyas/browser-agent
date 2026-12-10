"""A pretend backend for `browser-agent --web --demo`: scripted runs, no API key, no browser.

It plays what a real run sends (steps that start and finish, frames, narration, an approval
that waits for the page's answer, a step that fails and is retried, a final answer) so the UI
can be built and tested against the protocol in docs/web-app.md.
"""

from __future__ import annotations

import base64
import html
import queue
import threading
import time
from typing import Any

from .server import ChatWriter, Hub

STEP_DELAY = 0.7

SETTINGS = {"browser": "extension", "headless": False, "provider": "auto", "model": "", "effort": "medium",
            "approve": "risky", "allow": []}
OPTIONS = {
    "browsers": [{"id": "extension", "label": "Your Chrome (extension)"}, {"id": "chromium", "label": "Own Chromium"},
                 {"id": "chrome", "label": "Own Chrome"}, {"id": "msedge", "label": "Own Edge"}],
    "providers": ["anthropic", "openai"],
    "models": {"anthropic": ["claude-opus-5-5", "claude-sonnet-5-5"], "openai": ["gpt-5.5"]},
    "efforts": ["low", "medium", "high", "max"],
}
HISTORY = [
    {"id": "20261210-201500", "title": "summarize the top 5 stories on news.ycombinator.com",
     "started": "2026-12-10T20:15:00", "steps": 4},
    {"id": "20261209-181200", "title": "when does my latest Amazon order arrive?",
     "started": "2026-12-09T18:12:00", "steps": 3},
]


def _frame_svg(url: str, title: str, lines: list[str], highlight: str = "") -> str:
    """A fake page as an SVG data URL (the real backend sends JPEG screenshots)."""
    rows = "".join(
        f'<rect x="40" y="{150 + i * 56}" width="{560 - (i % 3) * 90}" height="18" rx="4" fill="#d8ddd9"/>'
        f'<text x="40" y="{141 + i * 56}" font-size="15" fill="#2a302c">{html.escape(t)}</text>'
        for i, t in enumerate(lines)
    )
    mark = (f'<rect x="640" y="150" width="200" height="44" rx="8" fill="#6c8e63"/>'
            f'<text x="740" y="178" font-size="16" fill="#fff" text-anchor="middle">{html.escape(highlight)}</text>'
            if highlight else "")
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="960" height="600" font-family="system-ui,sans-serif">'
           f'<rect width="960" height="600" fill="#f4f6f4"/><rect width="960" height="64" fill="#fff"/>'
           f'<text x="40" y="40" font-size="20" font-weight="600" fill="#1d2321">{html.escape(title)}</text>'
           f'<text x="920" y="40" font-size="13" fill="#59605c" text-anchor="end">{html.escape(url)}</text>'
           f'{rows}{mark}</svg>')
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


class Stopped(Exception):
    pass


class DemoBackend:
    def __init__(self, step_delay: float = STEP_DELAY) -> None:
        self.delay = step_delay
        self.hub: Hub | None = None
        self.run: ChatWriter | None = None  # the current run's writes
        self._tasks: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._why = ""  # "stop" or "new_chat": why the run was stopped
        self._open_step = ""  # the step item still running, closed as skipped on stop
        self._running = False
        self._approvals: dict[str, queue.Queue] = {}
        self._lock = threading.Lock()
        self._worker = threading.Thread(target=self._work, name="demo", daemon=True)

    # --------------------------------------------------------------- backend

    def attach(self, hub: Hub) -> None:
        self.hub = hub
        hub.set_settings(dict(SETTINGS), OPTIONS)
        hub.set_history(HISTORY)
        hub.set_extension({"connected": True, "token": "demo-token-not-real", "folder": "C:/demo/extension",
                           "port": 47661})
        hub.set_tabs([{"tab_id": "tab-1", "title": "New tab", "url": "about:blank", "active": True}])
        self._worker.start()

    def handle(self, msg: dict) -> None:
        hub = self.hub
        kind = msg.get("type")
        if kind == "task.send":
            text = str(msg.get("text", "")).strip()
            if not text:
                return
            with self._lock:
                if self._running:
                    hub.notice("A task is already running. Stop it first, or wait for it to finish.", "warn")
                    return
                self._running = True
            self._stop.clear()
            self._why = ""
            self.run = hub.writer()
            self.run.add("user", text=text)
            self._tasks.put(text)
        elif kind == "task.stop":
            if self._running:
                self._stop.set()
                self._why = "stop"
                hub.set_status("stopping", "Stopping after this step")
                self._deny_all()
        elif kind == "approval.answer":
            box = self._approvals.get(str(msg.get("id")))
            if box is not None:
                box.put(bool(msg.get("approve")))
        elif kind == "settings.set":
            new = {**hub.settings, **{k: v for k, v in (msg.get("settings") or {}).items() if k in SETTINGS}}
            hub.set_settings(new)
            hub.set_extension({**hub.extension, "connected": new.get("browser") == "extension"})
        elif kind == "chat.new":
            if self._running:
                self._stop.set()
                self._why = "new_chat"
                self._deny_all()
            hub.new_chat()
        elif kind == "history.get":
            run = next((r for r in HISTORY if r["id"] == msg.get("id")), None)
            if run is None:
                hub.notice("That run isn't in the history any more.", "warn")
                return
            items = [{"id": "h1", "kind": "user", "text": run["title"]},
                     {"id": "h2", "kind": "step", "n": 1, "tool": "navigate", "summary": "news.ycombinator.com",
                      "state": "ok", "error": "", "result": "Loaded."},
                     {"id": "h3", "kind": "answer", "text": "Here is what I found (from the demo history).",
                      "stopped": False}]
            hub.send({"type": "history.run", **run, "items": items})
        elif kind == "frame.request":
            if hub.frame:
                hub.set_frame(hub.frame)

    def close(self) -> None:
        self._stop.set()
        self._deny_all()
        self._tasks.put(None)

    # ------------------------------------------------------------- the runs

    def _deny_all(self) -> None:
        for box in list(self._approvals.values()):
            box.put(False)

    def _work(self) -> None:
        while True:
            text = self._tasks.get()
            if text is None:
                return
            run = self.run
            try:
                self._play(text)
            except Stopped:
                run.add("answer", text="", stopped=True)  # the UI writes the stop wording
            except Exception as e:  # noqa: BLE001 - keep the demo alive
                run.notice(f"The demo failed: {e}", "error", in_chat=True)
            finally:
                with self._lock:
                    self._running = False
                run.set_status("idle")

    def _wait(self, seconds: float | None = None) -> None:
        if self._stop.wait(self.delay if seconds is None else seconds):
            raise Stopped

    def _step(self, n: int, tool: str, summary: str, *, frame: dict | None = None, error: str = "",
              result: str = "", screenshot: bool = False) -> None:
        hub = self.run
        self._wait(0.15)
        item = hub.add("step", n=n, tool=tool, summary=summary, state="running", error="", result="")
        self._open_step = item
        try:
            self._wait()
        except Stopped:
            hub.update(item, state="skipped")
            raise
        finally:
            self._open_step = ""
        patch: dict[str, Any] = {"state": "error" if error else "ok", "error": error, "result": result or "Done."}
        if frame is not None and screenshot:
            patch["frame"] = frame["image"]
        hub.update(item, **patch)
        if frame is not None:
            hub.set_frame({**frame, "step": n})

    def _approve(self, question: str, reason: str, tool: str, target: str) -> bool:
        hub = self.run
        item = hub.add("approval", question=question, reason=reason, tool=tool, target=target, state="pending")
        box: queue.Queue = queue.Queue()
        self._approvals[item] = box
        hub.set_status("approval", question)
        try:
            ok = box.get()  # no timeout: a closed page never counts as yes
        finally:
            self._approvals.pop(item, None)
        hub.update(item, state="approved" if ok else "denied",
                   **({"denied_by": self._why} if not ok and self._why else {}))
        if self._stop.is_set():
            raise Stopped
        hub.set_status("running", "")
        return ok

    def _play(self, text: str) -> None:
        hub = self.run
        hub.set_status("running", "Planning")
        self._wait(0.6)
        if "error" in text.lower():
            hub.notice("The API said the model is overloaded. Try again in a minute.", "error", in_chat=True)
            return
        a = "shop-a.example/kettle"
        b = "shop-b.example/kettle"
        hub.add("narration", text="I'll open both shops and read the price on each product page.")
        fa = {"image": _frame_svg(a, "Shop A · Steel kettle", ["Steel kettle, 1.7 l", "£34.99", "In stock"]),
              "url": f"https://{a}", "title": "Shop A · Steel kettle", "tab_id": "tab-1"}
        self._step(1, "navigate", a, frame=fa)
        hub.set_tabs([{"tab_id": "tab-1", "title": "Shop A · Steel kettle", "url": f"https://{a}", "active": True}])
        self._step(2, "find", "'price'", frame=fa, result="ref_12: text \"£34.99\"")
        fb = {"image": _frame_svg(b, "Shop B · Steel kettle", ["Steel kettle, 1.7 l", "£29.50", "2 left"], "Add to cart"),
              "url": f"https://{b}", "title": "Shop B · Steel kettle", "tab_id": "tab-2"}
        self._step(3, "navigate", b, frame=fb)
        hub.set_tabs([{"tab_id": "tab-1", "title": "Shop A · Steel kettle", "url": f"https://{a}", "active": False},
                      {"tab_id": "tab-2", "title": "Shop B · Steel kettle", "url": f"https://{b}", "active": True}])
        self._step(4, "find", "'price'", frame=fb, error="No element matched 'price'.")
        hub.add("narration", text="The price has no label here; I'll read the product block instead.")
        self._step(5, "read_page", "ref_30", frame=fb, result="Steel kettle, 1.7 l · £29.50 · 2 left", screenshot=True)
        if "cart" in text.lower() or "buy" in text.lower():
            if self._approve('Click button "Add to cart"?', "This click has a real effect (it changes your cart).",
                             "left_click", 'button "Add to cart"'):
                self._step(6, "left_click", 'button "Add to cart"', frame=fb)
                hub.add("answer", text="Shop B is cheaper (£29.50 vs £34.99), and the kettle is in your cart there.",
                        stopped=False)
            else:
                hub.add("answer", text="Shop B is cheaper (£29.50 vs £34.99). I didn't add it to the cart, "
                        "as you asked.", stopped=False)
            return
        hub.add("answer", text="Shop B is cheaper: **£29.50**, against £34.99 at Shop A. Shop B has only 2 left.",
                stopped=False)
