"""OpenAI backend: the same browser driver, approvals and URL policy, driven by an OpenAI model.

OpenAI models call plain function tools. Each call is turned into the same member call the
Claude toolset uses and run through `browser.tool_result(...)`, so the URL policy and the
approval prompts apply exactly as they do with Claude.
"""

from __future__ import annotations

import json
import threading
from typing import Any, Callable

from anthropic.types.beta import BetaToolUseBlock

from .agent import STOPPED, SYSTEM_PROMPT, RunLog, RunStopped, _result_image, _result_text, _summarize_input
from .driver import PlaywrightBrowser

OPENAI_MODEL = "gpt-6.2-astra"
NOT_EXECUTED = "Not executed: an earlier action in this turn failed."

_TARGET = {
    "type": "object",
    "description": "Either {\"ref\": \"ref_N\"} from read_page/find, or viewport pixel coordinates {\"x\": .., \"y\": ..}.",
    "properties": {"ref": {"type": "string"}, "x": {"type": "integer"}, "y": {"type": "integer"}},
}
_XY = {
    "type": "object",
    "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}},
    "required": ["x", "y"],
}
_TAB = {"tab_id": {"type": "string", "description": (
    "Usually omit this: actions go to the active tab. Only set it to an id like 'tab-2' "
    "taken from a tab list you were shown.")}}


def _fn(name: str, description: str, properties: dict | None = None, required: list[str] | None = None) -> dict:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {"type": "object", "properties": {**(properties or {}), **_TAB}, "required": required or []},
    }


TOOLS = [
    _fn("navigate", "Open an http(s) URL, or 'back', 'forward', 'reload'.", {"url": {"type": "string"}}, ["url"]),
    _fn("read_page", "Accessibility tree of the page; each element is tagged [ref_N] for later actions.",
        {"filter": {"type": "string", "enum": ["interactive", "all"],
                    "description": "interactive = only controls; all = include off-screen elements"},
         "depth": {"type": "integer"}, "ref": {"type": "string", "description": "read only this subtree"}}),
    _fn("find", "Find elements matching a description, e.g. 'search box'. Returns up to 20 tagged elements.",
        {"query": {"type": "string"}}, ["query"]),
    _fn("get_page_text", "The page's visible text, for reading articles and docs."),
    _fn("screenshot", "Screenshot of the viewport (1280x800)."),
    _fn("zoom", "Zoomed image of a region [x0, y0, x1, y1] in viewport pixels.",
        {"region": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4}}, ["region"]),
    _fn("left_click", "Click an element ref or a coordinate.",
        {"target": _TARGET, "modifiers": {"type": "string", "description": "e.g. 'ctrl' or 'ctrl+shift'"}}, ["target"]),
    _fn("double_click", "Double-click an element ref or a coordinate.", {"target": _TARGET}, ["target"]),
    _fn("right_click", "Right-click an element ref or a coordinate.", {"target": _TARGET}, ["target"]),
    _fn("hover", "Move the pointer over an element ref or a coordinate.", {"target": _TARGET}, ["target"]),
    _fn("type", "Type text at the current focus (click the field first).", {"text": {"type": "string"}}, ["text"]),
    _fn("key", "Press a key or chord: 'Enter', 'ctrl+a', or a space-separated sequence.",
        {"text": {"type": "string"}, "repeat": {"type": "integer"}}, ["text"]),
    _fn("form_input", "Set a form field's value directly (selects, checkboxes, text fields).",
        {"target": {"type": "object", "properties": {"ref": {"type": "string"}}, "required": ["ref"]},
         "value": {"type": ["string", "number", "boolean"]}}, ["target", "value"]),
    _fn("scroll", "Scroll at a viewport position.",
        {"target": _XY, "scroll_direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
         "scroll_amount": {"type": "integer", "description": "wheel notches 1-10, default 3"}},
        ["target", "scroll_direction"]),
    _fn("scroll_to", "Scroll an element ref into view.",
        {"target": {"type": "object", "properties": {"ref": {"type": "string"}}, "required": ["ref"]}}, ["target"]),
    _fn("wait", "Wait a number of seconds (max 30).", {"duration": {"type": "number"}}, ["duration"]),
    {"type": "function", "name": "new_tab", "description": "Open a new tab and make it active.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "list_tabs", "description": "List open tabs.",
     "parameters": {"type": "object", "properties": {}}},
    {"type": "function", "name": "switch_tab", "description": "Make a tab active.",
     "parameters": {"type": "object", "properties": {"tab_id": {"type": "string"}}, "required": ["tab_id"]}},
    {"type": "function", "name": "close_tab", "description": "Close a tab.",
     "parameters": {"type": "object", "properties": {"tab_id": {"type": "string"}}, "required": ["tab_id"]}},
]

_EFFORT = {"low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh", "max": "xhigh"}


def _to_member_input(args: dict) -> dict:
    """OpenAI-style args -> browser toolset member input (target shapes)."""
    out = {k: v for k, v in args.items() if v is not None and v != ""}
    t = out.get("target")
    if isinstance(t, dict):
        if t.get("ref"):
            out["target"] = {"type": "ref", "ref": t["ref"]}
        elif "x" in t and "y" in t:
            out["target"] = {"type": "coordinate", "x": int(t["x"]), "y": int(t["y"])}
    return out


def _render_state(block: dict) -> str:
    lines = []
    for tab in block.get("tabs", []):
        mark = "*" if tab.get("active") else " "
        lines.append(f"{mark} {tab['tab_id']}: {tab.get('title', '')} — {tab.get('url', '')}")
    for ch in block.get("state_changes", []) or []:
        kind = ch.get("type") if isinstance(ch, dict) else getattr(ch, "type", "")
        if kind == "tab_opened":
            lines.append(f"(new tab opened: {ch.get('tab_id')})")
    return "Tabs (* = active):\n" + "\n".join(lines) if lines else ""


def _to_openai_output(result: dict) -> list[dict] | str:
    content = result.get("content")
    if isinstance(content, str):
        return content
    parts: list[dict] = []
    for block in content or []:
        kind = block.get("type") if isinstance(block, dict) else None
        if kind == "text":
            parts.append({"type": "input_text", "text": block["text"]})
        elif kind == "image":
            src = block["source"]
            parts.append({"type": "input_image", "image_url": f"data:{src['media_type']};base64,{src['data']}"})
        elif kind == "browser_state":
            text = _render_state(block)
            if text:
                parts.append({"type": "input_text", "text": text})
    if not parts:
        return "Done."
    if all(p["type"] == "input_text" for p in parts):
        return "\n".join(p["text"] for p in parts)
    return parts


class OpenAIAgent:
    def __init__(
        self,
        browser: PlaywrightBrowser,
        *,
        client: Any = None,
        model: str = OPENAI_MODEL,
        effort: str = "medium",
        max_steps: int = 60,
        run_log: RunLog | None = None,
        echo: Callable[[str], None] = print,
        on_event: Callable[[dict], None] | None = None,
    ) -> None:
        import openai  # optional dependency

        self.on_event = on_event or (lambda _e: None)  # structured progress, for the web app
        self._stop = threading.Event()
        self.hit_step_limit = False
        # Outputs for calls a stopped run never answered: the next request must send them, since
        # it continues from that response (previous_response_id).
        self._unanswered: list = []

        self.browser = browser
        self.client = client or openai.OpenAI()
        self.model = model
        self.effort = _EFFORT.get(effort, "medium")
        self.max_steps = max_steps
        self.log = run_log
        self.echo = echo
        self.previous_id: str | None = None
        self.steps = 0
        self._ids = 0

    def _create(self, items: list, **extra):
        return self.client.responses.create(
            model=self.model,
            instructions=SYSTEM_PROMPT,
            tools=TOOLS,
            input=items,
            previous_response_id=self.previous_id,
            reasoning={"effort": self.effort},
            **extra,
        )

    def stop(self) -> None:
        """Ask the running request to stop: before its next model call or browser action."""
        self._stop.set()

    def clear_stop(self) -> None:
        """Drop a stop that came too late to stop anything (the run had already finished)."""
        self._stop.clear()

    def _stopped(self, items: list) -> RunStopped:
        self._unanswered = [i for i in items if isinstance(i, dict) and i.get("type") == "function_call_output"]
        self._stop.clear()
        if self.log:
            self.log.write("stopped")
        return RunStopped()

    def run(self, user_text: str) -> str:
        """Run one request to completion. Raises RunStopped if stop() is called meanwhile."""
        # The stop flag is not cleared here: a stop() that comes just before run() must still stop
        # it. It is cleared when the stop takes effect (_stopped) or by clear_stop().
        self.hit_step_limit = False
        if self.log:
            self.log.write("user", text=user_text, provider="openai")
        items: list = [*self._unanswered, {"role": "user", "content": user_text}]
        self._unanswered = []
        start = self.steps

        while True:
            if self._stop.is_set():
                raise self._stopped(items)
            response = self._create(items)
            self.previous_id = response.id
            if self.log and response.usage:
                self.log.write("usage", **response.usage.to_dict())

            calls = [o for o in response.output if o.type == "function_call"]
            text = (response.output_text or "").strip()
            if text and self.log:
                self.log.write("model", text=text)
            if not calls:
                return text or "(done)"
            if text:
                self.echo(f"\033[2m{text}\033[0m")
                self.on_event({"type": "narration", "text": text})

            items = []
            failed = False
            for call in calls:
                if failed or self._stop.is_set():
                    items.append({"type": "function_call_output", "call_id": call.call_id,
                                  "output": STOPPED if self._stop.is_set() else NOT_EXECUTED})
                    continue
                self.steps += 1
                try:
                    args = json.loads(call.arguments or "{}")
                except json.JSONDecodeError:
                    args = None
                if not isinstance(args, dict):
                    failed = True
                    items.append({"type": "function_call_output", "call_id": call.call_id,
                                  "output": "Error: arguments were not valid JSON."})
                    continue
                member_input = _to_member_input(args)
                summary_in = _summarize_input(call.name, member_input)
                self.echo(f"\033[36m[{self.steps:>2}] {call.name:<14}\033[0m {summary_in}")
                self.on_event({"type": "step_start", "n": self.steps, "tool": call.name, "summary": summary_in})
                self._ids += 1
                block = BetaToolUseBlock(id=f"toolu_oa{self._ids:05d}", type="tool_use", name=call.name,
                                         input=member_input, toolset_name=self.browser.toolset_name)
                result = self.browser.tool_result(block)
                failed = bool(result.get("is_error"))
                summary = _result_text(result)
                if failed:
                    self.echo(f"     \033[31m✗ {summary[:200]}\033[0m")
                self.on_event({"type": "step_end", "n": self.steps, "tool": call.name, "ok": not failed,
                               "result": summary[:2000], "image": _result_image(result)})
                if self.log:
                    shot = None
                    for b in result.get("content") or []:
                        if isinstance(b, dict) and b.get("type") == "image":
                            shot = str(self.log.save_image(b["source"]["data"]))
                    self.log.write("action", step=self.steps, name=call.name, input=member_input,
                                   error=failed, result=summary[:2000], screenshot=shot)
                output = _to_openai_output(result)
                if failed and isinstance(output, str) and not output.startswith("Error"):
                    output = "Error: " + output
                items.append({"type": "function_call_output", "call_id": call.call_id, "output": output})

            if self._stop.is_set():
                raise self._stopped(items)
            if self.steps - start >= self.max_steps:
                self.hit_step_limit = True
                items.append({"role": "user", "content": (
                    "You have reached the step limit for this request. Stop now and summarize "
                    "what you completed and what is left.")})
                response = self._create(items, tool_choice="none")
                self.previous_id = response.id
                return (response.output_text or "").strip() or "(step limit reached)"
