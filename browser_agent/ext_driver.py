"""Extension-mode driver: the browser toolset over CDP, through the browser-agent Chrome extension.

Works in the user's own signed-in Chrome, but only in tabs the agent opened itself (the
extension keeps them in a "browser-agent" tab group and refuses everything else). The URL
policy, approval prompts and page reading are the same as in Playwright mode.
Protocol: docs/extension-mode.md.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from typing import Any, Callable
from urllib.parse import urljoin

from anthropic.tools import ToolError, ToolsetUsageError
from anthropic.tools.browser import (
    BetaAbstractBrowserToolset20260801,
    BetaBrowserNavigateResult,
    BetaBrowserState,
    BetaDialogDismissed,
    BetaNavigationRefused,
    BetaScreenshotResult,
    BetaToolsetCallContext,
)

from .bridge import Bridge, BridgeClosed, BridgeError
from .driver import (
    DESCRIBE_ELEMENT_JS,
    FOCUSED_ELEMENT_JS,
    PAGE_TEXT_JS,
    READ_PAGE_MAX_CHARS,
    READER_JS,
    _chord,
    _clean,
    _modifier_list,
    describe_info,
    rank_find_results,
    read_page_note,
    truncate_page_text,
)
from .policy import is_allowed_url, normalize_url

MAX_SCREENSHOT_EDGE = 1600  # keeps screenshots inside the API's image limits
NAV_TIMEOUT = 30.0
CDP_TIMEOUT = 30.0

_MOD_BITS = {"Alt": 1, "Control": 2, "Meta": 4, "Shift": 8}
_BUTTON_BITS = {"left": 1, "right": 2, "middle": 4}
# Playwright-style key name -> (windowsVirtualKeyCode, code, text)
_SPECIAL_KEYS = {
    "Enter": (13, "Enter", "\r"), "Tab": (9, "Tab", None), "Backspace": (8, "Backspace", None),
    "Escape": (27, "Escape", None), "Delete": (46, "Delete", None), "Insert": (45, "Insert", None),
    "Space": (32, "Space", " "), " ": (32, "Space", " "), "Home": (36, "Home", None), "End": (35, "End", None),
    "PageUp": (33, "PageUp", None), "PageDown": (34, "PageDown", None),
    "ArrowLeft": (37, "ArrowLeft", None), "ArrowUp": (38, "ArrowUp", None),
    "ArrowRight": (39, "ArrowRight", None), "ArrowDown": (40, "ArrowDown", None),
    "Control": (17, "ControlLeft", None), "Shift": (16, "ShiftLeft", None),
    "Alt": (18, "AltLeft", None), "Meta": (91, "MetaLeft", None),
    **{f"F{n}": (111 + n, f"F{n}", None) for n in range(1, 13)},
}
_PUNCT_CODES = {
    "-": (189, "Minus"), "=": (187, "Equal"), "[": (219, "BracketLeft"), "]": (221, "BracketRight"),
    "\\": (220, "Backslash"), ";": (186, "Semicolon"), "'": (222, "Quote"), ",": (188, "Comma"),
    ".": (190, "Period"), "/": (191, "Slash"), "`": (192, "Backquote"),
}

_ELEMENT_CENTER_JS = """(ref) => {
    const el = document.querySelector(`[data-ba-ref="${ref}"]`);
    if (!el) return null;
    el.scrollIntoView({block: 'center', inline: 'center', behavior: 'instant'});
    const r = el.getBoundingClientRect();
    return {x: r.left + r.width / 2, y: r.top + r.height / 2, w: r.width, h: r.height};
}"""

_DESCRIBE_REF_JS = f"""(ref) => {{
    const el = document.querySelector(`[data-ba-ref="${{ref}}"]`);
    return el ? ({DESCRIBE_ELEMENT_JS})(el) : null;
}}"""

_DESCRIBE_POINT_JS = f"""([x, y]) => {{
    const el = document.elementFromPoint(x, y);
    return el ? ({DESCRIBE_ELEMENT_JS})(el) : null;
}}"""

_FORM_INPUT_JS = """({ref, value}) => {
    const el = document.querySelector(`[data-ba-ref="${ref}"]`);
    if (!el) return {error: 'stale'};
    if (el.disabled || el.readOnly) return {error: 'disabled'};
    const fire = () => {
        el.dispatchEvent(new Event('input', {bubbles: true}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
    };
    const role = el.getAttribute('role');
    if (el.tagName === 'SELECT') {
        const opts = [...el.options];
        const opt = opts.find(o => o.value === String(value)) || opts.find(o => o.text.trim() === String(value).trim());
        if (!opt) return {error: 'no such option'};
        el.value = opt.value; fire(); return {ok: true};
    }
    if (el.type === 'checkbox' || el.type === 'radio' || ['checkbox', 'switch', 'radio'].includes(role)) {
        const want = typeof value === 'string' ? ['true', '1', 'on', 'yes'].includes(value.toLowerCase()) : !!value;
        const cur = el.checked !== undefined ? el.checked : el.getAttribute('aria-checked') === 'true';
        if (cur !== want) el.click();
        return {ok: true};
    }
    el.focus();
    if (el.isContentEditable) { el.textContent = String(value); fire(); return {ok: true}; }
    const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
    setter.call(el, String(value)); fire(); return {ok: true};
}"""

_VIEWPORT_JS = """() => ({w: window.innerWidth, h: window.innerHeight, dpr: window.devicePixelRatio || 1,
                          sx: window.visualViewport ? window.visualViewport.pageLeft : window.scrollX,
                          sy: window.visualViewport ? window.visualViewport.pageTop : window.scrollY})"""


def _key_info(name: str) -> tuple[str, int, str, str | None]:
    """(key, windowsVirtualKeyCode, code, text) for a Playwright-style key name."""
    if name in _SPECIAL_KEYS:
        vk, code, text = _SPECIAL_KEYS[name]
        return (" " if name == "Space" else name), vk, code, text
    if len(name) == 1:
        if name.isalpha():
            return name, ord(name.upper()), f"Key{name.upper()}", name
        if name.isdigit():
            return name, ord(name), f"Digit{name}", name
        vk, code = _PUNCT_CODES.get(name, (0, ""))
        return name, vk, code, name
    raise ToolError(f"Unknown key: {name!r}")


class ExtensionBrowser(BetaAbstractBrowserToolset20260801):
    """Browser toolset driver for the user's own Chrome, via the browser-agent extension."""

    def __init__(
        self,
        bridge: Bridge,
        *,
        allowed_domains: tuple[str, ...] = (),
        on_event: Callable[[str], None] | None = None,
        **options: Any,
    ) -> None:
        super().__init__(**options)
        self.bridge = bridge
        self.allowed_domains = allowed_domains
        self._log = on_event or (lambda _m: None)
        self._lock = threading.RLock()
        self._tabs: dict[int, dict] = {}  # chrome tabId -> {url, title, status, main_frame}
        self._active: int | None = None
        self._changes: list[Any] = []
        self._loaded: dict[int, threading.Event] = {}
        self._scale = 1.0  # screenshot pixels per CSS pixel
        self._view = (0, 0)  # screenshot-space viewport size, for coordinate checks
        self._stop_reason: str | None = None
        self._closed = False
        bridge.on_event = self._on_event

    # ------------------------------------------------------------ plumbing

    def _alive(self) -> None:
        if self._stop_reason:
            raise ToolsetUsageError(self._stop_reason)

    def _cdp(self, tab: int, method: str, params: dict | None = None, timeout: float = CDP_TIMEOUT) -> dict:
        self._alive()
        try:
            return self.bridge.request("cdp", tabId=tab, method=method, params=params or {}, timeout=timeout)
        except BridgeClosed:
            self._stop_reason = "The browser-agent extension disconnected."
            raise ToolsetUsageError(self._stop_reason) from None
        except BridgeError as e:
            raise ToolError(f"{method} failed: {_clean(str(e), 200)}") from None

    def _req(self, op: str, **args: Any) -> dict:
        self._alive()
        try:
            return self.bridge.request(op, **args)
        except BridgeClosed:
            self._stop_reason = "The browser-agent extension disconnected."
            raise ToolsetUsageError(self._stop_reason) from None
        except BridgeError as e:
            raise ToolError(_clean(str(e), 200)) from None

    def _eval(self, tab: int, fn_js: str, arg: Any = None, *, retries: int = 2) -> Any:
        expression = f"({fn_js})({json.dumps(arg)})"
        for attempt in range(retries + 1):
            res = self._cdp(tab, "Runtime.evaluate", {
                "expression": expression, "returnByValue": True, "awaitPromise": True, "userGesture": True,
            })
            exc = res.get("exceptionDetails")
            if not exc:
                return (res.get("result") or {}).get("value")
            text = (exc.get("exception") or {}).get("description") or exc.get("text") or "script error"
            if attempt < retries and ("context" in text.lower() or "navigat" in text.lower()):
                self._wait_load(tab, 8.0)
                continue
            raise ToolError(f"Could not read the page: {_clean(text.splitlines()[0], 150)}")
        return None

    # --------------------------------------------------------------- events

    def _on_event(self, msg: dict) -> None:
        ev = msg.get("event")
        if ev == "bridge.disconnected":
            self._stop_reason = self._stop_reason or "The browser-agent extension disconnected."
            return
        tab = msg.get("tabId")
        if ev == "debugger.detached":
            if msg.get("reason") == "canceled_by_user":
                self._stop_reason = "Stopped: you cancelled debugging in Chrome."
                self._log(self._stop_reason)
            else:
                with self._lock:
                    self._forget(tab)
            return
        if ev == "tab.created":
            with self._lock:
                # A popup's first navigation can start before the extension enables Fetch,
                # so the guard may never see it: check its URL here until it passes once.
                self._tabs[tab] = {"url": msg.get("url") or "", "title": "", "status": "loading",
                                   "main_frame": None, "unchecked": True}
                self._loaded[tab] = threading.Event()
                self._changes.append({"type": "tab_opened", "tab_id": f"tab-{tab}"})
                self._active = tab  # popups and target=_blank links take focus
            self._check_popup(tab, msg.get("url") or "", msg.get("currentUrl") or "")
            return
        if ev == "tab.removed":
            with self._lock:
                self._forget(tab)
            return
        if ev == "tab.updated":
            with self._lock:
                info = self._tabs.get(tab)
                if info is not None:
                    for k in ("url", "title", "status"):
                        if msg.get(k) is not None:
                            info[k] = msg[k]
            self._check_popup(tab, msg.get("url") or "")
            return
        if ev == "cdp.event":
            self._on_cdp_event(tab, msg.get("method"), msg.get("params") or {})

    def _check_popup(self, tab: int, *urls: str) -> None:
        """Close a new popup whose first URL the policy refuses (it may have loaded unguarded).

        tab.created carries the URL the popup was opened with and the one it is at now (an
        unguarded redirect may have moved it); both must pass. about:blank says nothing yet.
        """
        urls = tuple(u for u in urls if u and u.lower() != "about:blank")
        with self._lock:
            info = self._tabs.get(tab)
            if info is None or not info.get("unchecked") or not urls:
                return
            refused = next((u for u in urls if not is_allowed_url(u, self.allowed_domains)), None)
            if refused is None:
                info["unchecked"] = False
                return
            self._forget(tab)
            self._changes.append(BetaNavigationRefused())
        self._log(f"closed a popup that opened {_clean(refused, 200)} (not allowed)")
        try:
            self.bridge.request("tabs.close", tabId=tab, timeout=10)
        except (BridgeError, BridgeClosed):
            pass

    def _forget(self, tab: int | None) -> None:
        self._tabs.pop(tab, None)
        ev = self._loaded.pop(tab, None)
        if ev is not None:
            ev.set()  # wake anyone waiting for this tab to load: it is gone
        if self._active == tab:
            self._active = next(reversed(self._tabs), None) if self._tabs else None

    def _on_cdp_event(self, tab: int, method: str | None, params: dict) -> None:
        if method == "Fetch.requestPaused":
            self._guard(tab, params)
        elif method == "Page.loadEventFired":
            ev = self._loaded.get(tab)
            if ev is not None:
                ev.set()
        elif method == "Page.frameNavigated":
            frame = params.get("frame") or {}
            if not frame.get("parentId"):
                with self._lock:
                    info = self._tabs.get(tab)
                    if info is not None:
                        info["main_frame"] = frame.get("id")
                        info["url"] = frame.get("url") or info["url"]
        elif method == "Page.javascriptDialogOpening":
            with self._lock:
                self._changes.append(BetaDialogDismissed(kind=params.get("type", "alert"),
                                                         message=_clean(params.get("message"), 500)))
            try:
                self.bridge.request("cdp", tabId=tab, method="Page.handleJavaScriptDialog",
                                    params={"accept": False}, timeout=10)
            except (BridgeError, BridgeClosed):
                pass

    def _guard(self, tab: int, params: dict) -> None:
        """URL policy for top-level navigations (Fetch is enabled for Document requests only).

        Request stage: check the URL about to be fetched. Response stage (if the extension
        pauses there too): a 3xx is checked against its Location, so a redirect from an
        allowed page can't take the tab somewhere the policy forbids.
        """
        request_id = params.get("requestId")
        url = (params.get("request") or {}).get("url", "")
        status = params.get("responseStatusCode")
        if status is not None:
            if 300 <= status < 400:
                headers = {h.get("name", "").lower(): h.get("value", "") for h in params.get("responseHeaders") or []}
                if headers.get("location"):
                    url = urljoin(url, headers["location"])
            else:
                url = ""  # a normal response: its request was already checked
        info = self._tabs.get(tab) or {}
        main = info.get("main_frame")
        top_level = bool(url) and (main is None or params.get("frameId") == main)
        try:
            if top_level and not is_allowed_url(url, self.allowed_domains):
                with self._lock:
                    self._changes.append(BetaNavigationRefused())
                self._log(f"blocked navigation to {_clean(url, 200)}")
                self.bridge.request("cdp", tabId=tab, method="Fetch.failRequest",
                                    params={"requestId": request_id, "errorReason": "BlockedByClient"}, timeout=10)
            else:
                self.bridge.request("cdp", tabId=tab, method="Fetch.continueRequest",
                                    params={"requestId": request_id}, timeout=10)
        except (BridgeError, BridgeClosed):
            pass

    # ----------------------------------------------------------------- tabs

    def _register(self, tab: int, url: str = "about:blank") -> None:
        with self._lock:
            self._tabs.setdefault(tab, {"url": url, "title": "", "status": "complete", "main_frame": None})
            self._loaded.setdefault(tab, threading.Event())
        try:
            tree = self._cdp(tab, "Page.getFrameTree")
            frame = (tree.get("frameTree") or {}).get("frame") or {}
            with self._lock:
                if tab in self._tabs:
                    self._tabs[tab]["main_frame"] = frame.get("id")
        except ToolError:
            pass

    def _open_tab(self) -> int:
        res = self._req("tabs.create", url="about:blank", active=True)
        tab = int(res["tabId"])
        self._register(tab)
        self._active = tab
        return tab

    def _tab(self, tab_id: str | None) -> int:
        self._alive()
        if tab_id is not None:
            tab_id = tab_id.strip()
        if not tab_id:
            with self._lock:
                if self._active is not None and self._active in self._tabs:
                    return self._active
            return self._open_tab()  # first action of a run: open the agent's own tab
        raw = tab_id[4:] if tab_id.startswith("tab-") else tab_id
        try:
            tab = int(raw)
        except ValueError:
            raise ToolError(f"No open tab has id {tab_id!r}.") from None
        if tab not in self._tabs:
            raise ToolError(f"No open tab has id {tab_id!r}.")
        return tab

    def _entry(self, tab: int, info: dict) -> dict:
        return {
            "tab_id": f"tab-{tab}",
            "title": _clean(info.get("title"), 300) or "(untitled)",
            "url": _clean(info.get("url"), 2000) or "about:blank",
            "active": tab == self._active,
        }

    def _sync_tabs(self) -> None:
        try:
            res = self.bridge.request("tabs.list", timeout=10)
        except (BridgeError, BridgeClosed):
            return
        with self._lock:
            seen = set()
            for t in res.get("tabs", []):
                tab = int(t["tabId"])
                seen.add(tab)
                info = self._tabs.get(tab)
                if info is None:
                    # Only tabs this run opened (tabs.create) or popups from them (tab.created)
                    # are the agent's. Never adopt anything else, whatever the extension lists.
                    continue
                info["url"], info["title"] = t.get("url") or info["url"], t.get("title") or info["title"]
            for tab in list(self._tabs):
                if tab not in seen:
                    self._forget(tab)

    def _browser_state(self, context: BetaToolsetCallContext) -> BetaBrowserState:
        self._alive()
        self._sync_tabs()
        with self._lock:
            if self._tabs and self._active not in self._tabs:
                self._active = next(reversed(self._tabs))
            changes, self._changes = self._changes, []
            open_ids = {f"tab-{t}" for t in self._tabs}
            changes = [c for c in changes
                       if not (isinstance(c, dict) and c.get("type") == "tab_opened" and c["tab_id"] not in open_ids)]
            tabs = [self._entry(t, i) for t, i in self._tabs.items()][:100]
        return BetaBrowserState(tabs=tabs, state_changes=changes[:200])

    # ------------------------------------------------------------- helpers

    def _wait_load(self, tab: int, timeout: float) -> None:
        ev = self._loaded.get(tab)
        if ev is not None:
            ev.wait(timeout)

    def _settle(self, tab: int) -> None:
        """After a click or key press: give a navigation time to start, then let it load."""
        time.sleep(0.5)
        info = self._tabs.get(tab) or {}
        if info.get("status") == "loading":
            self._wait_load(tab, 8.0)

    def _viewport(self, tab: int) -> dict:
        v = self._eval(tab, _VIEWPORT_JS) or {"w": 1280, "h": 800, "dpr": 1, "sx": 0, "sy": 0}
        self._scale = min(1.0, MAX_SCREENSHOT_EDGE / max(v["w"], v["h"], 1))
        self._view = (int(v["w"] * self._scale), int(v["h"] * self._scale))
        return v

    def _to_css(self, tab: int, x: int, y: int) -> tuple[float, float]:
        """Screenshot coordinates (what the model sees) -> CSS viewport pixels."""
        if self._view == (0, 0):
            self._viewport(tab)
        w, h = self._view
        if not (0 <= x < w and 0 <= y < h):
            raise ToolError(f"Coordinate ({x}, {y}) is outside the {w}x{h} viewport.")
        return x / self._scale, y / self._scale

    def _ref_point(self, tab: int, ref: str) -> tuple[float, float]:
        box = self._eval(tab, _ELEMENT_CENTER_JS, ref)
        if not box:
            raise ToolError(f"{ref} is stale or not found on the current page. Re-read the page to get fresh references.")
        if box["w"] <= 0 or box["h"] <= 0:
            raise ToolError(f"{ref} is not visible. Try scroll_to, a screenshot, or a coordinate click.")
        time.sleep(0.05)  # let scrollIntoView finish
        return box["x"], box["y"]

    def _target_point(self, tab: int, target: Any) -> tuple[float, float]:
        if target.type == "ref":
            return self._ref_point(tab, target.ref)
        return self._to_css(tab, target.x, target.y)

    def _mouse(self, tab: int, kind: str, x: float, y: float, **extra: Any) -> None:
        self._cdp(tab, "Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, **extra})

    def _click(self, input: Any, *, button: str = "left", count: int = 1) -> None:
        tab = self._tab(input.tab_id)
        mods = _modifier_list(getattr(input, "modifiers", None))
        bits = sum(_MOD_BITS[m] for m in mods)
        x, y = self._target_point(tab, input.target)
        self._mouse(tab, "mouseMoved", x, y, modifiers=bits)
        for n in range(1, count + 1):
            common = {"button": button, "clickCount": n, "modifiers": bits}
            self._mouse(tab, "mousePressed", x, y, buttons=_BUTTON_BITS[button], **common)
            self._mouse(tab, "mouseReleased", x, y, buttons=0, **common)
        self._settle(tab)

    def _press(self, tab: int, chord: str) -> None:
        parts = [chord] if chord == "+" else chord.split("+")
        mods, key = parts[:-1], parts[-1]
        bits = 0
        for m in mods:
            if m not in _MOD_BITS:
                raise ToolError(f"Unknown modifier: {m!r}")
            k, vk, code, _ = _key_info(m)
            bits |= _MOD_BITS[m]
            self._cdp(tab, "Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": k, "code": code,
                                                      "windowsVirtualKeyCode": vk, "modifiers": bits})
        k, vk, code, text = _key_info(key)
        typed = text if text and not (bits & (_MOD_BITS["Control"] | _MOD_BITS["Alt"] | _MOD_BITS["Meta"])) else None
        down = {"type": "keyDown" if typed else "rawKeyDown", "key": k, "code": code,
                "windowsVirtualKeyCode": vk, "modifiers": bits}
        if typed:
            down["text"] = down["unmodifiedText"] = typed
        self._cdp(tab, "Input.dispatchKeyEvent", down)
        self._cdp(tab, "Input.dispatchKeyEvent", {"type": "keyUp", "key": k, "code": code,
                                                  "windowsVirtualKeyCode": vk, "modifiers": bits})
        for m in reversed(mods):
            k, vk, code, _ = _key_info(m)
            bits &= ~_MOD_BITS[m]
            self._cdp(tab, "Input.dispatchKeyEvent", {"type": "keyUp", "key": k, "code": code,
                                                      "windowsVirtualKeyCode": vk, "modifiers": bits})

    # ------------------------------------------- used by the approval prompts

    def describe_target(self, tab_id: str | None, target: Any) -> str:
        try:
            tab = self._tab(tab_id)
            if target.type == "ref":
                info = self._eval(tab, _DESCRIBE_REF_JS, target.ref)
                if info is None:
                    return ""  # stale ref: the click itself will fail with a clear error
            else:
                x, y = self._to_css(tab, target.x, target.y)
                info = self._eval(tab, _DESCRIBE_POINT_JS, [x, y])
            return describe_info(info)
        except ToolsetUsageError:
            raise
        except Exception:
            return "an unknown element"

    def focused_element(self, tab_id: str | None) -> dict:
        try:
            return self._eval(self._tab(tab_id), FOCUSED_ELEMENT_JS) or {"tag": "unknown", "kind": "", "name": ""}
        except ToolsetUsageError:
            raise
        except Exception:
            return {"tag": "unknown", "kind": "", "name": ""}

    # ------------------------------------------------- navigation & capture

    def navigate(self, context, input) -> BetaBrowserNavigateResult:
        tab = self._tab(input.tab_id)
        url = input.url.strip()
        ev = self._loaded.setdefault(tab, threading.Event())
        ev.clear()
        if url == "reload":
            self._cdp(tab, "Page.reload")
        elif url in ("back", "forward"):
            hist = self._cdp(tab, "Page.getNavigationHistory")
            idx = hist.get("currentIndex", 0) + (-1 if url == "back" else 1)
            entries = hist.get("entries") or []
            if not 0 <= idx < len(entries):
                raise ToolError(f"There is no page to go {url} to.")
            self._cdp(tab, "Page.navigateToHistoryEntry", {"entryId": entries[idx]["id"]})
        else:
            url = normalize_url(url)
            if not is_allowed_url(url, self.allowed_domains):
                raise ToolError(f"Refused: {url} is not an allowed http(s) URL.")
            res = self._cdp(tab, "Page.navigate", {"url": url}, timeout=NAV_TIMEOUT)
            err = res.get("errorText")
            if err:
                if "BLOCKED_BY_CLIENT" in err:
                    raise ToolError(f"Blocked: {url} redirected to a URL that isn't allowed.")
                raise ToolError(f"Navigation failed: {_clean(err, 200)}")
            if not res.get("loaderId"):  # same-document navigation: no load event follows
                ev.set()
        if not ev.wait(NAV_TIMEOUT):
            raise ToolError("The page took too long to load. Try again or take a screenshot to see its state.")
        info = self._eval(tab, "() => ({url: location.href, title: document.title})") or {}
        with self._lock:
            if tab in self._tabs:
                self._tabs[tab].update(url=info.get("url", url), title=info.get("title", ""), status="complete")
        return BetaBrowserNavigateResult(url=_clean(info.get("url", url), 2000), status=None,
                                         title=_clean(info.get("title"), 300))

    def _capture(self, tab: int, region: tuple[float, float, float, float] | None, upscale: float = 1.0) -> str:
        v = self._viewport(tab)
        if region is None:
            x, y, w, h = 0.0, 0.0, float(v["w"]), float(v["h"])
            scale = self._scale
        else:
            x, y, w, h = region
            scale = upscale
        res = self._cdp(tab, "Page.captureScreenshot", {
            "format": "png",
            "captureBeyondViewport": False,
            # clip is in page coordinates; scale is relative to device pixels, so divide by dpr
            "clip": {"x": v["sx"] + x, "y": v["sy"] + y, "width": w, "height": h, "scale": scale / v["dpr"]},
        })
        return res["data"]

    def view(self, quality: int = 70) -> dict:
        """The active tab for a live view (the web app): a JPEG data URL, its URL and title, and
        the tab list. Leaves the state the model sees (pending tab changes) alone."""
        with self._lock:
            tabs = [self._entry(t, i) for t, i in self._tabs.items()]
            active = self._active if self._active in self._tabs else None
            entry = self._entry(active, self._tabs[active]) if active is not None else None
        if entry is None:
            return {"tabs": tabs}
        try:
            res = self.bridge.request("cdp", tabId=active, method="Page.captureScreenshot",
                                      params={"format": "jpeg", "quality": quality}, timeout=10)
            image = "data:image/jpeg;base64," + res["data"]
        except (BridgeError, BridgeClosed, KeyError, TypeError):
            image = None
        return {"tabs": tabs, "tab_id": entry["tab_id"], "url": entry["url"], "title": entry["title"], "image": image}

    def screenshot(self, context, input) -> BetaScreenshotResult:
        tab = self._tab(input.tab_id)
        return BetaScreenshotResult(data=self._capture(tab, None), media_type="image/png")

    def zoom(self, context, input) -> BetaScreenshotResult:
        tab = self._tab(input.tab_id)
        x0, y0, x1, y1 = input.region
        if x1 <= x0 or y1 <= y0:
            raise ToolError("region must be [x0, y0, x1, y1] with x1 > x0 and y1 > y0.")
        self._viewport(tab)
        w, h = self._view
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(w, x1), min(h, y1)
        s = self._scale
        region = (x0 / s, y0 / s, (x1 - x0) / s, (y1 - y0) / s)
        upscale = min(4.0, MAX_SCREENSHOT_EDGE / max(region[2], region[3], 1))
        return BetaScreenshotResult(data=self._capture(tab, region, upscale), media_type="image/png")

    # -------------------------------------------------------------- pointer

    def left_click(self, context, input):
        self._click(input)

    def right_click(self, context, input):
        self._click(input, button="right")

    def middle_click(self, context, input):
        self._click(input, button="middle")

    def double_click(self, context, input):
        self._click(input, count=2)

    def triple_click(self, context, input):
        self._click(input, count=3)

    def hover(self, context, input):
        tab = self._tab(input.tab_id)
        x, y = self._target_point(tab, input.target)
        self._mouse(tab, "mouseMoved", x, y)

    def mouse_move(self, context, input):
        tab = self._tab(input.tab_id)
        x, y = self._to_css(tab, input.target.x, input.target.y)
        self._mouse(tab, "mouseMoved", x, y)

    def left_mouse_down(self, context, input):
        tab = self._tab(input.tab_id)
        x, y = self._to_css(tab, input.target.x, input.target.y)
        self._mouse(tab, "mouseMoved", x, y)
        self._mouse(tab, "mousePressed", x, y, button="left", buttons=1, clickCount=1)

    def left_mouse_up(self, context, input):
        tab = self._tab(input.tab_id)
        x, y = self._to_css(tab, input.target.x, input.target.y)
        self._mouse(tab, "mouseReleased", x, y, button="left", buttons=0, clickCount=1)

    def left_click_drag(self, context, input):
        tab = self._tab(input.tab_id)
        ax, ay = self._to_css(tab, input.from_.x, input.from_.y)
        bx, by = self._to_css(tab, input.target.x, input.target.y)
        self._mouse(tab, "mouseMoved", ax, ay)
        self._mouse(tab, "mousePressed", ax, ay, button="left", buttons=1, clickCount=1)
        for i in range(1, 13):
            self._mouse(tab, "mouseMoved", ax + (bx - ax) * i / 12, ay + (by - ay) * i / 12, button="left", buttons=1)
        self._mouse(tab, "mouseReleased", bx, by, button="left", buttons=0, clickCount=1)

    def scroll(self, context, input):
        tab = self._tab(input.tab_id)
        x, y = self._to_css(tab, input.target.x, input.target.y)
        delta = 100 * max(1, min(10, input.scroll_amount or 3))
        dx, dy = {"up": (0, -delta), "down": (0, delta), "left": (-delta, 0), "right": (delta, 0)}[input.scroll_direction]
        self._mouse(tab, "mouseWheel", x, y, deltaX=dx, deltaY=dy)
        time.sleep(0.3)

    def scroll_to(self, context, input):
        tab = self._tab(input.tab_id)
        self._ref_point(tab, input.target.ref)  # scrolls it into view

    # ------------------------------------------------------------- keyboard

    def type(self, context, input):
        tab = self._tab(input.tab_id)
        self._cdp(tab, "Input.insertText", {"text": input.text})

    def key(self, context, input):
        tab = self._tab(input.tab_id)
        repeat = max(1, min(100, input.repeat or 1))
        chords = [_chord(c) for c in input.text.split(" ") if c] or ([" "] if input.text == " " else [])
        if not chords:
            raise ToolError("key needs a key name such as 'Enter' or 'ctrl+a'.")
        for _ in range(repeat):
            for c in chords:
                self._press(tab, c)
        self._settle(tab)

    def hold_key(self, context, input):
        tab = self._tab(input.tab_id)
        keys = _chord(input.text).split("+")
        infos = [_key_info(k) for k in keys]
        for k, vk, code, _ in infos:
            self._cdp(tab, "Input.dispatchKeyEvent", {"type": "rawKeyDown", "key": k, "code": code,
                                                      "windowsVirtualKeyCode": vk})
        try:
            time.sleep(max(0.0, min(30.0, input.duration)))
        finally:
            for k, vk, code, _ in reversed(infos):
                self._cdp(tab, "Input.dispatchKeyEvent", {"type": "keyUp", "key": k, "code": code,
                                                          "windowsVirtualKeyCode": vk})

    def wait(self, context, input):
        self._alive()
        time.sleep(max(0.0, min(30.0, input.duration)))

    # --------------------------------------------------------- page reading

    def _read(self, tab: int, *, filter: str | None, depth: int, ref: str | None) -> tuple[str, bool]:
        result = self._eval(tab, READER_JS, {"filter": filter, "maxDepth": depth, "rootRef": ref,
                                              "maxChars": READ_PAGE_MAX_CHARS}) or {}
        if result.get("error"):
            raise ToolError(result["error"])
        return result.get("text", ""), bool(result.get("truncated"))

    def read_page(self, context, input) -> str:
        tab = self._tab(input.tab_id)
        text, truncated = self._read(tab, filter=input.filter, depth=max(1, input.depth or 15), ref=input.ref)
        return read_page_note(text, truncated)

    def find(self, context, input) -> str:
        tab = self._tab(input.tab_id)
        text, _ = self._read(tab, filter="all", depth=40, ref=None)
        return rank_find_results(text, input.query)

    def get_page_text(self, context, input) -> str:
        tab = self._tab(input.tab_id)
        return truncate_page_text(self._eval(tab, PAGE_TEXT_JS) or "")

    def form_input(self, context, input):
        tab = self._tab(input.tab_id)
        ref = input.target.ref
        res = self._eval(tab, _FORM_INPUT_JS, {"ref": ref, "value": input.value}) or {}
        err = res.get("error")
        if err == "stale":
            raise ToolError(f"{ref} is stale or not found on the current page. Re-read the page to get fresh references.")
        if err:
            raise ToolError(f"Could not set {ref}: {err}.")
        return f"Set {ref}."

    # ----------------------------------------------------------------- tabs

    def new_tab(self, context, input):
        tab = self._open_tab()
        return self._entry(tab, self._tabs[tab])

    def switch_tab(self, context, input):
        tab = self._tab(input.tab_id)
        self._req("tabs.activate", tabId=tab)
        self._active = tab
        return self._entry(tab, self._tabs[tab])

    def list_tabs(self, context, input):
        self._sync_tabs()
        return [self._entry(t, i) for t, i in self._tabs.items()]

    def close_tab(self, context, input):
        tab = self._tab(input.tab_id)
        self._req("tabs.close", tabId=tab)
        with self._lock:
            self._forget(tab)

    # ------------------------------------------------------------ lifecycle

    def close(self) -> None:
        super().close()
        if self._closed:
            return
        self._closed = True
        try:
            if self.bridge.connected:
                self.bridge.request("end", timeout=5)  # detach the debugger; tabs stay open in the group
        except (BridgeError, BridgeClosed):
            pass
        finally:
            self.bridge.close()
