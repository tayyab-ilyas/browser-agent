"""Playwright driver for the Anthropic SDK's browser toolset (browser_toolset_20260801).

The SDK runs the URL policy and the `confirm` callable before each call and builds
the tool_result from what these methods return. This module only operates the
browser: a persistent Chrome/Chromium profile so logins survive between runs.
"""

from __future__ import annotations

import base64
import re
import time
from pathlib import Path
from typing import Any, Callable

from anthropic.tools import ToolError
from anthropic.tools.browser import (
    BetaAbstractBrowserToolset20260801,
    BetaBrowserNavigateResult,
    BetaBrowserState,
    BetaDialogDismissed,
    BetaNavigationRefused,
    BetaScreenshotResult,
    BetaToolsetCallContext,
)
from playwright.sync_api import (
    BrowserContext,
    Error as PlaywrightError,
    Page,
    TimeoutError as PlaywrightTimeout,
    sync_playwright,
)

from .policy import is_allowed_url, normalize_url

VIEWPORT = {"width": 1280, "height": 800}
READ_PAGE_MAX_CHARS = 50_000
PAGE_TEXT_MAX_CHARS = 60_000
NAV_TIMEOUT_MS = 30_000
ACTION_TIMEOUT_MS = 10_000

_READER_JS = (Path(__file__).parent / "page_reader.js").read_text(encoding="utf-8")

# Claude's key names -> Playwright key names.
_KEY_ALIASES = {
    "ctrl": "Control", "control": "Control", "cmd": "Meta", "command": "Meta", "meta": "Meta",
    "super": "Meta", "win": "Meta", "alt": "Alt", "option": "Alt", "shift": "Shift",
    "enter": "Enter", "return": "Enter", "esc": "Escape", "escape": "Escape", "tab": "Tab",
    "space": "Space", "backspace": "Backspace", "delete": "Delete", "del": "Delete",
    "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight",
    "arrowup": "ArrowUp", "arrowdown": "ArrowDown", "arrowleft": "ArrowLeft", "arrowright": "ArrowRight",
    "home": "Home", "end": "End", "pageup": "PageUp", "pagedown": "PageDown", "insert": "Insert",
}
_MODIFIERS = {"Control", "Meta", "Alt", "Shift"}


def _pw_key(name: str) -> str:
    k = _KEY_ALIASES.get(name.lower())
    if k:
        return k
    if re.fullmatch(r"f\d{1,2}", name, re.IGNORECASE):
        return name.upper()
    return name


def _chord(chord: str) -> str:
    # "ctrl+shift+a" -> "Control+Shift+a"; a lone "+" stays a plus key.
    if chord == "+":
        return chord
    return "+".join(_pw_key(p) for p in chord.split("+") if p)


def _modifier_list(modifiers: str | None) -> list[str]:
    if not modifiers:
        return []
    out = []
    for part in modifiers.split("+"):
        k = _pw_key(part.strip())
        if k not in _MODIFIERS:
            raise ToolError(f"Unknown modifier: {part!r}")
        out.append(k)
    return out


def _clean(s: str | None, limit: int = 300) -> str:
    s = re.sub(r"[\x00-\x1f\x7f  ]", " ", s or "").strip()
    return s[:limit]


# ---------------------------------------------------------------------------
# Shared with ext_driver.py (extension mode): page-side snippets and helpers.

READER_JS = _READER_JS

# el -> {tag, role, type, text}: what a click target is, for approval prompts.
DESCRIBE_ELEMENT_JS = """el => {
    const c = el.closest('a,button,[role],input,textarea,select,summary,label') || el;
    const txt = (c.getAttribute('aria-label') || c.innerText || c.value || c.getAttribute('title') || '').replace(/\\s+/g,' ').trim();
    return {tag: c.tagName.toLowerCase(), role: c.getAttribute('role') || '', type: c.getAttribute('type') || '', text: txt.slice(0, 80)};
}"""

FOCUSED_ELEMENT_JS = """() => {
    const el = document.activeElement;
    if (!el || el === document.body) return {tag: 'body', kind: '', name: ''};
    const name = (el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('name') || '').slice(0, 80);
    return {tag: el.tagName.toLowerCase(), kind: el.getAttribute('type') || el.getAttribute('role') || '', name,
            editable: el.isContentEditable};
}"""

PAGE_TEXT_JS = """() => {
    const main = document.querySelector('main, article, [role=main]');
    const t = main && main.innerText.trim().length > 500 ? main.innerText : document.body.innerText;
    return t.replace(/\\n{3,}/g, '\\n\\n').trim();
}"""


def describe_info(info: dict | None) -> str:
    if not info:
        return "an unknown element"
    kind = info["role"] or (f"{info['tag']}[{info['type']}]" if info["type"] else info["tag"])
    return f'{kind} "{info["text"]}"'


def rank_find_results(tree_text: str, query: str) -> str:
    """Score read_page lines against a natural-language query; best 20 matches."""
    words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 1]
    scored = []
    for line in tree_text.splitlines():
        if "[ref_" not in line:
            continue
        low = line.lower()
        score = sum(2 if f'"{w}' in low or f" {w}" in low else 1 for w in words if w in low)
        if score:
            scored.append((score, line.strip()))
    scored.sort(key=lambda s: -s[0])
    if not scored:
        return "No matching elements. Try read_page with filter='interactive', or a screenshot."
    return "\n".join(line for _, line in scored[:20])


def truncate_page_text(text: str) -> str:
    if len(text) > PAGE_TEXT_MAX_CHARS:
        text = text[:PAGE_TEXT_MAX_CHARS] + f"\n[Truncated at {PAGE_TEXT_MAX_CHARS} characters.]"
    return text


def read_page_note(text: str, truncated: bool) -> str:
    if truncated:
        text += (f"\n[Output truncated at {READ_PAGE_MAX_CHARS} characters. Use a smaller depth, "
                 "filter='interactive', or a ref to read a subtree.]")
    return text


class PlaywrightBrowser(BetaAbstractBrowserToolset20260801):
    """A browser toolset driver backed by a persistent Playwright context."""

    def __init__(
        self,
        *,
        profile_dir: Path,
        headless: bool = False,
        channel: str | None = "chrome",
        allowed_domains: tuple[str, ...] = (),
        on_event: Callable[[str], None] | None = None,
        **options: Any,
    ) -> None:
        super().__init__(**options)
        self.allowed_domains = allowed_domains
        self._log = on_event or (lambda _msg: None)
        self._tab_ids: dict[int, str] = {}  # id(page) -> tab id
        self._tab_counter = 0
        self._active: Page | None = None
        self._changes: list[Any] = []
        self._closed = False

        profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        launch = dict(
            user_data_dir=str(profile_dir),
            headless=headless,
            viewport=VIEWPORT,
            accept_downloads=False,
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            self.context: BrowserContext = self._pw.chromium.launch_persistent_context(channel=channel, **launch)
        except PlaywrightError:
            if channel is None:
                raise
            self._log(f"Could not start '{channel}', falling back to Playwright's bundled Chromium.")
            self.context = self._pw.chromium.launch_persistent_context(**launch)

        self.context.set_default_timeout(ACTION_TIMEOUT_MS)
        self.context.set_default_navigation_timeout(NAV_TIMEOUT_MS)
        self.context.route("**/*", self._guard)
        self.context.on("page", self._on_new_page)
        for page in self.context.pages:
            self._register(page, opened=False)
        if not self.context.pages:
            self.context.new_page()  # registered by the "page" handler
        self._changes.clear()  # the startup tab isn't news to Claude
        self._active = self.context.pages[0]

    # ------------------------------------------------------------------ tabs

    def _register(self, page: Page, *, opened: bool) -> str:
        key = id(page)
        if key not in self._tab_ids:
            self._tab_counter += 1
            tab_id = f"tab-{self._tab_counter}"
            self._tab_ids[key] = tab_id
            page.on("dialog", self._on_dialog)
            page.on("close", lambda p: self._on_close(p))
            if opened:
                self._changes.append({"type": "tab_opened", "tab_id": tab_id})
        return self._tab_ids[key]

    def _on_new_page(self, page: Page) -> None:
        self._register(page, opened=True)
        self._active = page  # popups and target=_blank links take focus

    def _on_close(self, page: Page) -> None:
        self._tab_ids.pop(id(page), None)
        if self._active is page:
            pages = self._pages()
            self._active = pages[-1] if pages else None

    def _on_dialog(self, dialog) -> None:
        self._changes.append(BetaDialogDismissed(kind=dialog.type, message=_clean(dialog.message, 500)))
        try:
            dialog.dismiss()
        except PlaywrightError:
            pass

    def _pages(self) -> list[Page]:
        return [p for p in self.context.pages if not p.is_closed() and id(p) in self._tab_ids]

    def _page(self, tab_id: str | None) -> Page:
        if tab_id is not None:
            tab_id = tab_id.strip()
        if not tab_id:  # None, "" or " ": models sometimes send a blank id for "the current tab"
            if self._active is None or self._active.is_closed():
                pages = self._pages()
                if not pages:
                    raise ToolError("No tab is open. Use new_tab first.")
                self._active = pages[-1]
            return self._active
        if tab_id.isdigit():  # models sometimes write "2" for "tab-2"
            tab_id = f"tab-{tab_id}"
        for p in self._pages():
            if self._tab_ids[id(p)] == tab_id:
                return p
        raise ToolError(f"No open tab has id {tab_id!r}.")

    def _tab_entry(self, page: Page) -> dict:
        try:
            title = page.title()
        except PlaywrightError:
            title = ""
        return {
            "tab_id": self._tab_ids[id(page)],
            "title": _clean(title, 300) or "(untitled)",
            "url": _clean(page.url, 2000) or "about:blank",
            "active": page is self._active,
        }

    def _browser_state(self, context: BetaToolsetCallContext) -> BetaBrowserState:
        pages = self._pages()
        if pages and (self._active is None or self._active not in pages):
            self._active = pages[-1]
        changes, self._changes = self._changes, []
        open_ids = {self._tab_ids[id(p)] for p in pages}
        changes = [c for c in changes if not (isinstance(c, dict) and c.get("type") == "tab_opened" and c["tab_id"] not in open_ids)]
        return BetaBrowserState(tabs=[self._tab_entry(p) for p in pages][:100], state_changes=changes[:200])

    # -------------------------------------------------------- request guard

    def _guard(self, route) -> None:
        req = route.request
        # Only top-level navigations are checked; subresources go through.
        top_level = False
        if req.is_navigation_request():
            try:
                top_level = req.frame.parent_frame is None
            except PlaywrightError:  # a popup's first navigation has no frame yet: it's top-level
                top_level = True
        if top_level:
            if not is_allowed_url(req.url, self.allowed_domains):
                self._changes.append(BetaNavigationRefused())
                self._log(f"blocked navigation to {req.url}")
                route.abort("blockedbyclient")
                return
        route.continue_()

    # ------------------------------------------------------------- helpers

    def _settle(self, page: Page) -> None:
        # Give a click/Enter a moment to start a navigation, then let it load.
        page.wait_for_timeout(500)
        try:
            page.wait_for_load_state("domcontentloaded", timeout=8_000)
        except PlaywrightError:
            pass

    def _eval(self, page: Page, js: str, arg: Any = None) -> Any:
        """page.evaluate, retried once if a navigation replaced the page mid-call."""
        for attempt in range(3):
            try:
                return page.evaluate(js, arg)
            except PlaywrightError as e:
                if "context was destroyed" not in str(e) and "navigat" not in str(e).lower() or attempt == 2:
                    raise
                try:
                    page.wait_for_load_state("domcontentloaded", timeout=10_000)
                except PlaywrightError:
                    pass

    def _locator(self, page: Page, ref: str):
        loc = page.locator(f'[data-ba-ref="{ref}"]')
        if loc.count() == 0:
            raise ToolError(f"{ref} is stale or not found on the current page. Re-read the page to get fresh references.")
        return loc.first

    def _click(self, input: Any, *, button: str = "left", count: int = 1) -> str:
        page = self._page(input.tab_id)
        mods = _modifier_list(getattr(input, "modifiers", None))
        target = input.target
        try:
            if target.type == "ref":
                self._locator(page, target.ref).click(button=button, click_count=count, modifiers=mods)
                what = None
            else:
                self._check_xy(target.x, target.y)
                for m in mods:
                    page.keyboard.down(m)
                try:
                    page.mouse.click(target.x, target.y, button=button, click_count=count)
                finally:
                    for m in reversed(mods):
                        page.keyboard.up(m)
                what = f"({target.x}, {target.y})"
        except PlaywrightTimeout:
            raise ToolError("The element could not be clicked (it may be covered, disabled or off-screen). Try scroll_to, a screenshot, or a coordinate click.")
        self._settle(page)
        return f"At {what}." if what else None

    @staticmethod
    def _check_xy(x: int, y: int) -> None:
        if not (0 <= x < VIEWPORT["width"] and 0 <= y < VIEWPORT["height"]):
            raise ToolError(f"Coordinate ({x}, {y}) is outside the {VIEWPORT['width']}x{VIEWPORT['height']} viewport.")

    def describe_target(self, tab_id: str | None, target: Any) -> str:
        """A short human description of what a click target points at (for approval prompts)."""
        try:
            page = self._page(tab_id)
            if target.type == "ref":
                loc = page.locator(f'[data-ba-ref="{target.ref}"]')
                if loc.count() == 0:
                    return ""  # stale ref: the click itself will fail with a clear error
                handle = loc.first.element_handle(timeout=1_000)
            else:
                handle = page.evaluate_handle("([x, y]) => document.elementFromPoint(x, y)", [target.x, target.y]).as_element()
            if handle is None:
                return "an unknown element"
            return describe_info(handle.evaluate(DESCRIBE_ELEMENT_JS))
        except Exception:
            return "an unknown element"

    def focused_element(self, tab_id: str | None) -> dict:
        try:
            return self._page(tab_id).evaluate(FOCUSED_ELEMENT_JS)
        except Exception:
            return {"tag": "unknown", "kind": "", "name": ""}

    # ------------------------------------------------- navigation & capture

    def navigate(self, context, input) -> BetaBrowserNavigateResult:
        page = self._page(input.tab_id)
        url = input.url.strip()
        response = None
        try:
            if url in ("back", "forward", "reload"):
                response = {"back": page.go_back, "forward": page.go_forward, "reload": page.reload}[url]()
            else:
                url = normalize_url(url)
                if not is_allowed_url(url, self.allowed_domains):
                    raise ToolError(f"Refused: {url} is not an allowed http(s) URL.")
                response = page.goto(url, wait_until="domcontentloaded")
        except PlaywrightTimeout:
            raise ToolError("The page took too long to load. Try again or take a screenshot to see its state.")
        except PlaywrightError as e:
            msg = str(e).splitlines()[0]
            raise ToolError(f"Navigation failed: {_clean(msg, 200)}")
        try:
            page.wait_for_load_state("load", timeout=5_000)
        except PlaywrightError:
            pass
        return BetaBrowserNavigateResult(
            url=_clean(page.url, 2000), status=response.status if response else None, title=_clean(page.title(), 300)
        )

    def view(self, quality: int = 70) -> dict:
        """The active tab for a live view (the web app): a JPEG data URL, its URL and title, and
        the tab list. Leaves the state the model sees (pending tab changes) alone."""
        pages = self._pages()
        active = self._active if self._active in pages else (pages[-1] if pages else None)
        tabs = [self._tab_entry(p) for p in pages]
        if active is None:
            return {"tabs": tabs}
        try:
            jpg = active.screenshot(type="jpeg", quality=quality, scale="css")
        except PlaywrightError:
            jpg = None
        entry = self._tab_entry(active)
        return {"tabs": tabs, "tab_id": entry["tab_id"], "url": entry["url"], "title": entry["title"],
                "image": "data:image/jpeg;base64," + base64.b64encode(jpg).decode() if jpg else None}

    def screenshot(self, context, input) -> BetaScreenshotResult:
        png = self._page(input.tab_id).screenshot(scale="css", type="png")
        return BetaScreenshotResult(data=base64.b64encode(png).decode(), media_type="image/png")

    def zoom(self, context, input) -> BetaScreenshotResult:
        x0, y0, x1, y1 = input.region
        if x1 <= x0 or y1 <= y0:
            raise ToolError("region must be [x0, y0, x1, y1] with x1 > x0 and y1 > y0.")
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(VIEWPORT["width"], x1), min(VIEWPORT["height"], y1)
        png = self._page(input.tab_id).screenshot(
            clip={"x": x0, "y": y0, "width": x1 - x0, "height": y1 - y0}, scale="device", type="png"
        )
        return BetaScreenshotResult(data=base64.b64encode(png).decode(), media_type="image/png")

    # -------------------------------------------------------------- pointer

    def left_click(self, context, input):
        return self._click(input)

    def right_click(self, context, input):
        return self._click(input, button="right")

    def middle_click(self, context, input):
        return self._click(input, button="middle")

    def double_click(self, context, input):
        return self._click(input, count=2)

    def triple_click(self, context, input):
        return self._click(input, count=3)

    def hover(self, context, input):
        page = self._page(input.tab_id)
        t = input.target
        if t.type == "ref":
            self._locator(page, t.ref).hover()
        else:
            self._check_xy(t.x, t.y)
            page.mouse.move(t.x, t.y)
        return None

    def mouse_move(self, context, input):
        self._check_xy(input.target.x, input.target.y)
        self._page(input.tab_id).mouse.move(input.target.x, input.target.y)
        return None

    def left_mouse_down(self, context, input):
        page = self._page(input.tab_id)
        page.mouse.move(input.target.x, input.target.y)
        page.mouse.down()
        return None

    def left_mouse_up(self, context, input):
        page = self._page(input.tab_id)
        page.mouse.move(input.target.x, input.target.y)
        page.mouse.up()
        return None

    def left_click_drag(self, context, input):
        page = self._page(input.tab_id)
        a, b = input.from_, input.target
        self._check_xy(a.x, a.y)
        self._check_xy(b.x, b.y)
        page.mouse.move(a.x, a.y)
        page.mouse.down()
        page.mouse.move(b.x, b.y, steps=12)
        page.mouse.up()
        return None

    def scroll(self, context, input):
        page = self._page(input.tab_id)
        t = input.target
        self._check_xy(t.x, t.y)
        notches = max(1, min(10, input.scroll_amount or 3))
        delta = 100 * notches
        dx, dy = {"up": (0, -delta), "down": (0, delta), "left": (-delta, 0), "right": (delta, 0)}[input.scroll_direction]
        page.mouse.move(t.x, t.y)
        page.mouse.wheel(dx, dy)
        page.wait_for_timeout(300)
        return None

    def scroll_to(self, context, input):
        page = self._page(input.tab_id)
        self._locator(page, input.target.ref).scroll_into_view_if_needed()
        return None

    # ------------------------------------------------------------- keyboard

    def type(self, context, input):
        self._page(input.tab_id).keyboard.type(input.text, delay=15)
        return None

    def key(self, context, input):
        page = self._page(input.tab_id)
        repeat = max(1, min(100, input.repeat or 1))
        chords = [_chord(c) for c in input.text.split(" ") if c] or ([" "] if input.text == " " else [])
        if not chords:
            raise ToolError("key needs a key name such as 'Enter' or 'ctrl+a'.")
        try:
            for _ in range(repeat):
                for c in chords:
                    page.keyboard.press(c)
        except PlaywrightError as e:
            raise ToolError(f"Unknown key: {_clean(str(e).splitlines()[0], 150)}")
        self._settle(page)
        return None

    def hold_key(self, context, input):
        page = self._page(input.tab_id)
        keys = _chord(input.text).split("+")
        duration = max(0.0, min(30.0, input.duration))
        for k in keys:
            page.keyboard.down(k)
        try:
            page.wait_for_timeout(duration * 1000)
        finally:
            for k in reversed(keys):
                page.keyboard.up(k)
        return None

    def wait(self, context, input):
        self._page(input.tab_id).wait_for_timeout(max(0.0, min(30.0, input.duration)) * 1000)
        return None

    # --------------------------------------------------------- page reading

    def _read(self, page: Page, *, filter: str | None, depth: int, ref: str | None) -> tuple[str, bool]:
        try:
            result = self._eval(
                page, _READER_JS, {"filter": filter, "maxDepth": depth, "rootRef": ref, "maxChars": READ_PAGE_MAX_CHARS}
            )
        except PlaywrightError as e:
            raise ToolError(f"Could not read the page: {_clean(str(e).splitlines()[0], 150)}")
        if result.get("error"):
            raise ToolError(result["error"])
        return result["text"], result["truncated"]

    def read_page(self, context, input) -> str:
        page = self._page(input.tab_id)
        depth = max(1, input.depth or 15)
        text, truncated = self._read(page, filter=input.filter, depth=depth, ref=input.ref)
        return read_page_note(text, truncated)

    def find(self, context, input) -> str:
        page = self._page(input.tab_id)
        text, _ = self._read(page, filter="all", depth=40, ref=None)
        return rank_find_results(text, input.query)

    def get_page_text(self, context, input) -> str:
        page = self._page(input.tab_id)
        return truncate_page_text(self._eval(page, PAGE_TEXT_JS))

    # ---------------------------------------------------------------- forms

    def form_input(self, context, input):
        page = self._page(input.tab_id)
        loc = self._locator(page, input.target.ref)
        value = input.value
        tag = loc.evaluate("el => el.tagName.toLowerCase()")
        kind = (loc.get_attribute("type") or "").lower()
        role = (loc.get_attribute("role") or "").lower()
        try:
            if tag == "select":
                try:
                    loc.select_option(value=str(value))
                except PlaywrightError:
                    loc.select_option(label=str(value))
            elif kind in ("checkbox", "radio") or role in ("checkbox", "switch", "radio"):
                loc.set_checked(bool(value) if not isinstance(value, str) else value.lower() in ("true", "1", "on", "yes"))
            else:
                loc.fill(str(value))
        except PlaywrightTimeout:
            raise ToolError(f"Could not set {input.target.ref}; it may be disabled or read-only.")
        return f"Set {input.target.ref}."

    # ----------------------------------------------------------------- tabs

    def new_tab(self, context, input):
        page = self.context.new_page()
        self._register(page, opened=False)
        self._active = page
        return self._tab_entry(page)

    def switch_tab(self, context, input):
        page = self._page(input.tab_id)
        self._active = page
        page.bring_to_front()
        return self._tab_entry(page)

    def list_tabs(self, context, input):
        return [self._tab_entry(p) for p in self._pages()]

    def close_tab(self, context, input):
        page = self._page(input.tab_id)
        page.close()
        return None

    # ------------------------------------------------------------ lifecycle

    def close(self) -> None:
        super().close()
        if self._closed:
            return
        self._closed = True
        try:
            self.context.close()
        finally:
            self._pw.stop()

    def wait_for_user(self) -> None:
        """Keep the browser open until the user closes every tab (used by --login)."""
        while self._pages():
            time.sleep(0.5)
