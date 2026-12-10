"""The web app's real backend: one browser, one agent, one chat at a time.

Everything that touches the browser runs on one worker thread (Playwright's sync API must stay
on the thread that started it): tasks, live frames, tab lists. The socket threads only queue
work and answer approvals. Notice texts come from docs/web-copy.md word for word.
"""

from __future__ import annotations

import json
import os
import queue
import re
import threading
from pathlib import Path
from typing import Any

from anthropic.tools import ToolsetUsageError

from ..agent import MODEL, Agent, RunLog, RunStopped
from ..openai_agent import OPENAI_MODEL
from ..policy import Approver, is_allowed_url, make_url_policy
from .server import ChatWriter, Hub

EXT_CONNECT_WAIT = 60
BROWSERS = [{"id": "extension", "label": "Your Chrome (extension)"}, {"id": "chrome", "label": "Chrome"},
            {"id": "chromium", "label": "Chromium"}, {"id": "msedge", "label": "Edge"}]
MODELS = {"anthropic": [MODEL, "claude-sonnet-5-5", "claude-haiku-5-5"], "openai": [OPENAI_MODEL]}
EFFORTS = ["low", "medium", "high", "xhigh", "max"]
APPROVE = ("risky", "all", "none")
BROWSER_KEYS = {"browser", "headless", "allow"}
API = {"anthropic": ("Claude API", "ANTHROPIC_API_KEY"), "openai": ("OpenAI API", "OPENAI_API_KEY")}

# --- docs/web-copy.md, "Notices and errors" ---
T_KEY_REJECTED = ("The {api} rejected the key. Check {key_var} in your environment, `./.env` or "
                  "`~/.browser-agent/.env`, then restart.")
T_RATE = "The {api} is rate limiting you, or you're out of quota. Wait a moment and try again, or check your plan and billing."
T_TIMEOUT = ("The {api} didn't answer in time, even after retries. Try again. If the model needs longer to "
             "think, restart with a higher `--timeout`.")
T_CONNECT = "Couldn't reach the {api}. Check your connection and try again."
T_STATUS = "{api} error {status}: {message}"
T_NO_KEY = "No API key found."
T_EXT_TIMEOUT = ("The extension didn't connect. Check that Chrome is open, the browser-agent extension is "
                 "turned on, it's paired, and it uses port {port}.")
T_EXT_GONE = ("Lost the connection to the extension, so the run stopped. Your tabs are still open in the "
              "browser-agent group. Check that Chrome is open, then send the task again.")
T_EXT_CANCELLED = "Stopped: you cancelled debugging in Chrome."
T_EXT_OLD = "The extension is older than this browser-agent. Reload it in `chrome://extensions`."
T_EXT_PORT = ("Port {port} is in use. Is another browser-agent running? Close it, or restart with "
              "`--ext-port` and set the same port in the extension.")
T_OWN_CLOSED = "The browser window was closed, so the run stopped. Send a task to open it again."
T_OWN_FAILED = "Couldn't open {browser}. {detail}"
T_BLOCKED_ALLOW = "Blocked {url}: it isn't on your allowed sites."
T_BLOCKED_ALWAYS = "Blocked {url}: browser-agent never opens local, private or non-web addresses."
T_POPUP_ALWAYS = "Closed a pop-up that opened {url}: browser-agent never opens local, private or non-web addresses."
T_POPUP_ALLOW = "Closed a pop-up that opened {url}: it isn't on your allowed sites."
T_STEP_LIMIT = 'Stopped after {n} steps, the most for one task. Send "continue" to keep going.'
T_BUSY = "A task is already running. Wait for it to finish, or stop it."
T_NEW_CHAT_STOPPED = "The run was stopped so a new chat could start."
T_SETTINGS_SAVED = "Settings saved. They apply from the next task."


def _providers_with_key() -> list[str]:
    out = []
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        out.append("anthropic")
    if os.environ.get("OPENAI_API_KEY"):
        out.append("openai")
    return out


def api_error_notice(e: Exception, provider: str) -> tuple[str, str | None] | None:
    """(text, action) for an Anthropic or OpenAI SDK error, or None if it isn't one."""
    from ..cli import _is_missing_credentials

    api, key_var = API.get(provider, API["anthropic"])
    if _is_missing_credentials(e):
        return T_NO_KEY, "api-key"
    root = type(e).__module__.split(".")[0]
    if root not in ("anthropic", "openai"):
        return None
    api, key_var = API[root]
    kind = type(e).__name__
    if kind == "AuthenticationError":
        return T_KEY_REJECTED.format(api=api, key_var=key_var), "api-key"
    if kind == "RateLimitError":
        return T_RATE.format(api=api), None
    if kind == "APITimeoutError":
        return T_TIMEOUT.format(api=api), None
    if kind == "APIConnectionError":
        return T_CONNECT.format(api=api), None
    status = getattr(e, "status_code", "?")
    message = getattr(e, "message", None) or str(e)
    return T_STATUS.format(api=api, status=status, message=str(message)[:300]), None


def _blocked_text(url: str, allowed: tuple[str, ...], popup: bool) -> str:
    always = not is_allowed_url(url, ())  # refused even with no allowlist: local, private, non-web
    if popup:
        return (T_POPUP_ALWAYS if always else T_POPUP_ALLOW).format(url=url)
    return (T_BLOCKED_ALWAYS if always else T_BLOCKED_ALLOW).format(url=url)


_REFUSED = re.compile(r"^Blocked: (\S+) (?:is not on the allowed domains|is not a public http\(s\) URL)")


def _refused_url(error: str) -> str | None:
    """The URL a navigation was refused for, from the URL policy's error (policy.make_url_policy)."""
    m = _REFUSED.match(error.removeprefix("Error: ").strip())
    return m.group(1) if m else None


class Session:
    def __init__(self, *, defaults: dict, profile: Path, runs_dir: Path, token_path: Path, ext_port: int,
                 max_steps: int = 60, timeout: float = 120, home: Path | None = None,
                 make_client: Any = None, pick_provider: Any = None) -> None:
        """make_client(provider, timeout=...) -> SDK client or None, and pick_provider(choice) ->
        "anthropic" | "openai" | None default to the CLI's; tests pass fakes (a scripted model)."""
        from ..cli import _make_client, _pick_provider

        self._make_client = make_client or _make_client
        self._pick_provider = pick_provider or _pick_provider
        self.settings = {"browser": "extension", "headless": False, "provider": "auto", "model": "",
                         "effort": "medium", "approve": "risky", "allow": [], **defaults}
        self.profile = profile
        self.runs_dir = runs_dir
        self.token_path = token_path
        self.ext_port = ext_port
        self.max_steps = max_steps
        self.timeout = timeout
        self.hub: Hub | None = None

        self._work: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._running = False
        self._run: ChatWriter | None = None
        self._approvals: dict[str, queue.Queue] = {}
        self._cancel_wait = threading.Event()  # Stop while waiting for the extension
        self._why = ""  # "stop" or "new_chat": why the current run was stopped (approval cards say so)
        self._worker = threading.Thread(target=self._loop, name="web-session", daemon=True)

        # worker-thread state
        self.browser: Any = None
        self.bridge: Any = None
        self.agent: Any = None
        self.approver: Approver | None = None
        self.provider: str | None = None
        self.log: RunLog | None = None
        self._dirty_browser = False
        self._dirty_agent = False
        self._steps: dict[int, str] = {}

    # ================================================================ backend

    def attach(self, hub: Hub) -> None:
        self.hub = hub
        hub.set_settings(dict(self.settings), self._options())
        hub.set_history(self._history())
        hub.set_extension(self._extension_info(connected=False))
        if not _providers_with_key():
            hub.notice(T_NO_KEY, "error", "api-key")
        self._worker.start()

    def handle(self, msg: dict) -> None:
        hub, kind = self.hub, msg.get("type")
        if kind == "task.send":
            text = str(msg.get("text", "")).strip()
            if not text:
                return
            with self._lock:
                if self._running:
                    hub.notice(T_BUSY, "info")
                    return
                self._running = True
                self._run = hub.writer()
            self._cancel_wait.clear()
            self._why = ""
            self._run.add("user", text=text)
            self._run.set_status("starting" if self.browser is None or self._dirty_browser else "running")
            self._work.put(("task", text, self._run))
        elif kind == "task.stop":
            self._stop_run()
        elif kind == "approval.answer":
            box = self._approvals.get(str(msg.get("id")))
            if box is not None:
                box.put(bool(msg.get("approve")))
        elif kind == "settings.set":
            self._set_settings(msg.get("settings") or {})
        elif kind == "chat.new":
            if self._running:
                self._stop_run("new_chat")
                hub.notice(T_NEW_CHAT_STOPPED, "info")
            hub.new_chat()
            self._work.put(("new_chat",))
        elif kind == "history.get":
            self._send_history_run(str(msg.get("id", "")))
        elif kind == "frame.request":
            self._work.put(("frame",))

    def close(self) -> None:
        self._stop_run()
        self._work.put(("close",))
        self._worker.join(timeout=15)

    # ========================================================== socket side

    def _stop_run(self, why: str = "stop") -> None:
        if not self._running:
            return
        self._why = why
        self._cancel_wait.set()
        agent = self.agent
        if agent is not None:
            agent.stop()
        if self._run is not None:
            self._run.set_status("stopping", "Stopping after this step")
        for box in list(self._approvals.values()):
            box.put(False)  # Stop denies whatever is waiting

    def _set_settings(self, given: dict) -> None:
        new = dict(self.settings)
        for k, v in given.items():
            if k == "browser" and v in {b["id"] for b in BROWSERS}:
                new[k] = v
            elif k == "headless":
                new[k] = bool(v)
            elif k == "provider" and v in ("auto", "anthropic", "openai"):
                new[k] = v
            elif k == "model" and isinstance(v, str):
                new[k] = v.strip()
            elif k == "effort" and v in EFFORTS:
                new[k] = v
            elif k == "approve" and v in APPROVE:
                new[k] = v
            elif k == "allow" and isinstance(v, list):
                new[k] = sorted({str(d).lower().strip().lstrip(".") for d in v if str(d).strip()})
        changed = {k for k in new if new[k] != self.settings.get(k)}
        if not changed:
            return
        self.settings = new
        if changed & BROWSER_KEYS:
            self._dirty_browser = True
        if changed & {"provider", "model", "effort"}:
            self._dirty_agent = True
        if "approve" in changed and self.approver is not None:
            self.approver.mode = new["approve"]  # takes effect at the next approval check
        self.hub.set_settings(dict(new), self._options())
        if self._running:
            self.hub.notice(T_SETTINGS_SAVED, "info")

    # ========================================================= worker thread

    def _loop(self) -> None:
        while True:
            job = self._work.get()
            kind = job[0]
            try:
                if kind == "task":
                    self._task(job[1], job[2])
                elif kind == "frame":
                    self._send_view()
                elif kind == "new_chat":
                    self._new_conversation()
                elif kind == "close":
                    self._teardown()
                    return
            except Exception as e:  # noqa: BLE001 - keep the worker alive
                self.hub.notice(f"Something went wrong: {e}", "error")

    def _new_conversation(self) -> None:
        self.agent = None  # the next task starts a fresh conversation in the same browser
        if self.log is not None:
            self.log.close()
            self.log = None
        self.hub.set_history(self._history())

    def _task(self, text: str, run: ChatWriter) -> None:
        self._steps = {}
        if self.agent is not None:
            self.agent.clear_stop()  # a stale stop from the last run; a new one sets _cancel_wait too
        try:
            if not self._ready(run):
                return
            if self.approver is not None:
                self.approver.reset()  # an approval never carries over to the next task or chat
            if self._cancel_wait.is_set():  # Stop pressed while the browser or agent was starting
                self.agent.stop()
            else:
                run.set_status("running", "")
            try:
                answer = self.agent.run(text)
            except RunStopped:
                run.add("answer", text="", stopped=True)  # the UI writes the stop wording
                return
            run.add("answer", text=answer, stopped=False)
            if self.agent.hit_step_limit:
                run.notice(T_STEP_LIMIT.format(n=self.max_steps), "warn", in_chat=True)
        except ToolsetUsageError as e:
            self._browser_lost(run, str(e))
        except Exception as e:  # noqa: BLE001
            notice = api_error_notice(e, self.provider or "anthropic")
            if notice is not None:
                run.notice(notice[0], "error", notice[1], in_chat=True)
            elif "closed" in str(e).lower() and "target" in str(e).lower():
                self._browser_lost(run, str(e))
            else:
                run.notice(f"Something went wrong: {e}", "error", in_chat=True)
        finally:
            for item_id, state in list(self._steps.items()):
                run.update(item_id, state="skipped")
            self._steps = {}
            with self._lock:
                self._running = False
            if self.browser is not None:
                try:
                    self._send_view()
                except Exception:  # noqa: BLE001
                    pass
            run.set_status("idle")
            self.hub.set_history(self._history())

    def _browser_lost(self, run: ChatWriter, why: str) -> None:
        if self.settings["browser"] == "extension":
            cancelled = "cancelled debugging" in why
            run.notice(T_EXT_CANCELLED if cancelled else T_EXT_GONE, "warn" if cancelled else "error",
                       None if cancelled else "extension-setup", in_chat=True)
        else:
            run.notice(T_OWN_CLOSED, "error", in_chat=True)
        self._teardown()

    # ------------------------------------------------- browser and agent

    def _ready(self, run: ChatWriter) -> bool:
        """Open the browser and make the agent, as the settings say. False (with a notice) if not."""
        _make_client, _pick_provider = self._make_client, self._pick_provider
        if self._dirty_browser:
            self._teardown()
            self._dirty_browser = False
        if self.browser is None:
            provider = _pick_provider(self.settings["provider"])
            if provider is None or _make_client(provider, timeout=self.timeout) is None:
                run.notice(T_NO_KEY, "error", "api-key", in_chat=True)
                return False
            if not self._open_browser(run):
                return False
            self.agent = None
        if self.agent is None or self._dirty_agent:
            provider = _pick_provider(self.settings["provider"])
            client = _make_client(provider, timeout=self.timeout) if provider else None
            if client is None:
                run.notice(T_NO_KEY, "error", "api-key", in_chat=True)
                return False
            keep = self.agent if self.agent is not None and provider == self.provider else None
            if keep is not None:  # model or effort only: keep the conversation
                keep.model = self.settings["model"] or keep.model
                if provider == "anthropic":
                    keep.effort = self.settings["effort"]
            else:
                if self.log is None:
                    self.log = RunLog(self.runs_dir)
                common = dict(max_steps=self.max_steps, run_log=self.log, client=client, echo=lambda _m: None,
                              on_event=self._on_agent_event, effort=self.settings["effort"])
                if provider == "openai":
                    from ..openai_agent import OpenAIAgent

                    self.agent = OpenAIAgent(self.browser, model=self.settings["model"] or OPENAI_MODEL, **common)
                else:
                    self.agent = Agent(self.browser, model=self.settings["model"] or MODEL, **common)
            self.provider = provider
            self._dirty_agent = False
        return True

    def _open_browser(self, run: ChatWriter) -> bool:
        allowed = tuple(self.settings["allow"])
        self.approver = Approver(mode=self.settings["approve"], ask=self._ask)
        options = dict(url_policy=make_url_policy(allowed), confirm=self.approver)
        if self.settings["browser"] == "extension":
            browser = self._connect_extension(run, allowed, options)
            if browser is None:
                return False
        else:
            from ..driver import PlaywrightBrowser

            run.set_status("starting", "Opening the browser")
            name = next(b["label"] for b in BROWSERS if b["id"] == self.settings["browser"])
            try:
                channel = None if self.settings["browser"] == "chromium" else self.settings["browser"]
                browser = PlaywrightBrowser(profile_dir=self.profile, headless=self.settings["headless"],
                                            channel=channel, allowed_domains=allowed, on_event=self._driver_log,
                                            **options)
            except Exception as e:  # noqa: BLE001 - Playwright not installed, no such channel ...
                run.notice(T_OWN_FAILED.format(browser=name, detail=str(e).splitlines()[0][:300]), "error",
                           "settings", in_chat=True)
                return False
        self.approver.driver = browser
        self.browser = browser
        return True

    def _connect_extension(self, run: ChatWriter, allowed: tuple[str, ...], options: dict):
        from ..bridge import Bridge, BridgeClosed, BridgeError, load_or_create_token
        from ..ext_driver import ExtensionBrowser
        from ..policy import block_conditions

        token = load_or_create_token(self.token_path)
        self.hub.set_extension(self._extension_info(connected=False))
        bridge = Bridge(token, self.ext_port)
        try:
            bridge.start()
        except OSError:
            run.notice(T_EXT_PORT.format(port=self.ext_port), "error", in_chat=True)
            return None
        run.set_status("starting", "Waiting for the extension")
        waited = 0.0
        while not bridge.wait_connected(0.5):
            waited += 0.5
            if self._cancel_wait.is_set() or waited >= EXT_CONNECT_WAIT:
                bridge.close()
                if not self._cancel_wait.is_set():
                    run.notice(T_EXT_TIMEOUT.format(port=self.ext_port), "error", "extension-setup", in_chat=True)
                else:
                    run.add("answer", text="", stopped=True)
                return None
        try:
            bridge.request("rules.set", conditions=block_conditions(allowed), timeout=15)
        except (BridgeError, BridgeClosed) as e:
            bridge.close()
            if "Unknown op" in str(e):
                self.hub.set_extension({**self._extension_info(connected=False), "outdated": True})
            run.notice(T_EXT_OLD if "Unknown op" in str(e) else str(e), "error", in_chat=True)
            return None
        self.bridge = bridge
        self.hub.set_extension(self._extension_info(connected=True))
        return ExtensionBrowser(bridge, allowed_domains=allowed, on_event=self._driver_log, **options)

    def _teardown(self) -> None:
        for thing in (self.browser,):
            if thing is not None:
                try:
                    thing.close()
                except Exception:  # noqa: BLE001
                    pass
        if self.bridge is not None:
            try:
                self.bridge.close()
            except Exception:  # noqa: BLE001
                pass
            self.bridge = None
            self.hub.set_extension(self._extension_info(connected=False))
        self.browser = None
        self.agent = None
        self.approver = None
        if self.log is not None:
            self.log.close()
            self.log = None

    # ------------------------------------------------------ agent events

    def _on_agent_event(self, ev: dict) -> None:
        run = self._run
        if run is None:
            return
        kind = ev.get("type")
        if kind == "narration":
            run.add("narration", text=ev["text"])
        elif kind == "step_start":
            self._steps[ev["n"]] = run.add("step", n=ev["n"], tool=ev["tool"], summary=ev["summary"],
                                           state="running", error="", result="")
        elif kind == "step_end":
            item_id = self._steps.pop(ev["n"], None)
            patch = {"state": "ok" if ev["ok"] else "error", "error": "" if ev["ok"] else ev["result"][:500],
                     "result": ev["result"]}
            if ev.get("image"):
                patch["frame"] = "data:image/png;base64," + ev["image"]
            if item_id:
                run.update(item_id, **patch)
            blocked = _refused_url(ev["result"]) if not ev["ok"] else None
            if blocked:  # refused up front by the URL policy: say why, in plain words
                run.notice(_blocked_text(blocked, tuple(self.settings["allow"]), popup=False), "warn", in_chat=True)
            self._send_view(step=ev["n"])

    def _driver_log(self, text: str) -> None:
        """The drivers' own messages: turn blocked navigations and closed pop-ups into notices."""
        run = self._run
        if run is None:
            return
        allowed = tuple(self.settings["allow"])
        if text.startswith("blocked navigation to "):
            run.notice(_blocked_text(text[len("blocked navigation to "):], allowed, popup=False), "warn", in_chat=True)
        elif text.startswith("closed a popup that opened "):
            url = text[len("closed a popup that opened "):].removesuffix(" (not allowed)")
            run.notice(_blocked_text(url, allowed, popup=True), "warn", in_chat=True)

    def _ask(self, _question: str) -> bool:
        """The approver's ask: a card in the chat, answered from the page. Blocks the worker."""
        run = self._run
        info = dict(self.approver.current) if self.approver else {}
        if run is None or not run.current:
            return False
        detail = info.get("detail", "")
        question = info.get("question", "")
        if not detail and question.startswith("Click ") and question.endswith("?"):
            detail = question[len("Click "):-1]  # the element, e.g. button "Submit"
        item = run.add("approval", question=info.get("question", "Allow this action?"),
                       reason=f"On {info.get('page', 'this page')}", tool=info.get("tool", ""),
                       target=detail, state="pending")
        box: queue.Queue = queue.Queue()
        self._approvals[item] = box
        run.set_status("approval", info.get("question", ""))
        try:
            ok = box.get()  # no timeout: a closed page never counts as yes
        finally:
            self._approvals.pop(item, None)
        run.update(item, state="approved" if ok else "denied",
                   **({"denied_by": self._why} if not ok and self._why else {}))
        if self._running and run.current and not self._cancel_wait.is_set():
            run.set_status("running", "")
        return ok

    def _send_view(self, step: int | None = None) -> None:
        if self.browser is None:
            return
        view = self.browser.view()
        self.hub.set_tabs(view.get("tabs", []))
        if view.get("image"):
            self.hub.set_frame({"image": view["image"], "url": view.get("url", ""), "title": view.get("title", ""),
                                "tab_id": view.get("tab_id", ""), "step": step})

    # ------------------------------------------------------------ state

    def _options(self) -> dict:
        return {"browsers": BROWSERS, "providers": _providers_with_key(), "models": MODELS, "efforts": EFFORTS}

    def _extension_info(self, connected: bool) -> dict:
        from ..cli import _extension_dir

        token = ""
        try:
            token = self.token_path.read_text(encoding="utf-8").strip()
        except OSError:
            pass
        return {"connected": connected, "token": token, "folder": str(_extension_dir()), "port": self.ext_port}

    def _history(self, limit: int = 50) -> list[dict]:
        runs = []
        try:
            dirs = sorted((d for d in self.runs_dir.iterdir() if (d / "log.jsonl").is_file()), reverse=True)
        except OSError:
            return []
        for d in dirs[:limit]:
            title, steps = "", 0
            try:
                with (d / "log.jsonl").open(encoding="utf-8") as f:
                    for line in f:
                        try:
                            rec = json.loads(line)
                        except ValueError:
                            continue
                        if rec.get("kind") == "user" and not title:
                            title = str(rec.get("text", ""))[:200]
                        elif rec.get("kind") == "action":
                            steps += 1
            except OSError:
                continue
            if title:
                started = f"{d.name[:4]}-{d.name[4:6]}-{d.name[6:8]}T{d.name[9:11]}:{d.name[11:13]}:{d.name[13:15]}"
                runs.append({"id": d.name, "title": title, "started": started, "steps": steps})
        return runs

    def _send_history_run(self, run_id: str) -> None:
        run = next((r for r in self._history(500) if r["id"] == run_id), None)
        path = self.runs_dir / run_id / "log.jsonl"
        if run is None or "/" in run_id or "\\" in run_id or not path.is_file():
            self.hub.notice("That run isn't in the history any more.", "warn")
            return
        items, n, last_text = [], 0, None
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            k = rec.get("kind")
            n += 1
            if k == "user":
                if last_text is not None:
                    items.append({"id": f"h{n}a", "kind": "answer", "text": last_text, "stopped": False})
                    last_text = None
                items.append({"id": f"h{n}", "kind": "user", "text": rec.get("text", "")})
            elif k in ("claude", "model"):
                if last_text is not None:
                    items.append({"id": f"h{n}n", "kind": "narration", "text": last_text})
                last_text = rec.get("text", "")
            elif k == "action":
                if last_text is not None:
                    items.append({"id": f"h{n}n", "kind": "narration", "text": last_text})
                    last_text = None
                items.append({"id": f"h{n}", "kind": "step", "n": rec.get("step"), "tool": rec.get("name", ""),
                              "summary": "", "state": "error" if rec.get("error") else "ok",
                              "error": rec.get("result", "")[:500] if rec.get("error") else "",
                              "result": rec.get("result", "")})
            elif k == "stopped":
                items.append({"id": f"h{n}", "kind": "answer", "text": last_text or "", "stopped": True})
                last_text = None
        if last_text is not None:
            items.append({"id": "hlast", "kind": "answer", "text": last_text, "stopped": False})
        self.hub.send({"type": "history.run", **run, "items": items})
