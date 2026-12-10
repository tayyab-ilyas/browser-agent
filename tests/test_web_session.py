"""The real Session end to end: a scripted fake Claude client, headless Chromium, a local page.

Nothing here talks to an API. The fake model returns fixed tool calls; the browser,
the approvals, the URL policy and the server are the real ones. 127.0.0.1 is let
through the URL policy for the test page only; "localhost" stays forbidden, and a
test checks no request ever reaches it.

Rules both backends must keep (docs/web-app.md): every run ends with status idle;
steps still running at the end become "skipped"; a stopped run's answer is
{text: "", stopped: true}; a denial caused by Stop or New chat carries denied_by;
errors end with an in-chat notice and no answer; task.send during a run is refused.

Run: python -m unittest discover -s tests -p "test_web_*.py"
(needs `python -m playwright install chromium`)
"""

from __future__ import annotations

import http.server
import tempfile
import threading
import types
import unittest
from pathlib import Path

from web_support import WS, is_item, is_type, running_server

try:
    from anthropic.types.beta import BetaTextBlock, BetaToolUseBlock

    import browser_agent.policy as policy
    from browser_agent.web.session import Session
except ImportError as e:  # pragma: no cover
    Session = None
    _why = str(e)

T = 60  # s: a real browser start can be slow on a cold machine

# ---------- the local site ----------

hits: list[str] = []  # "host path" of every request the site gets


class Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        hits.append(f"{self.headers.get('host', '').split(':')[0]} {self.path}")
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.end_headers()
        self.wfile.write(b"<title>Test form</title><body style='margin:0'>"
                         b"<button style='position:absolute;left:10px;top:10px;width:200px;height:60px' "
                         b"onclick=\"fetch('/clicked')\">Submit</button></body>")

    def log_message(self, *a):
        pass


def clicked() -> bool:
    return any(h.endswith(" /clicked") for h in hits)


# ---------- the fake model ----------

class Script:
    """turns: a list of callables (turn_kw) -> list of ("text", str) | ("tool", name, input) | Exception."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.calls = 0
        self.lock = threading.Lock()

    def create(self, **kw):
        with self.lock:
            i = self.calls
            self.calls += 1
        spec = self.turns[i](kw) if i < len(self.turns) else [("text", "Done.")]
        if isinstance(spec, Exception):
            raise spec
        ts = kw["tools"][0].toolset_name
        content = []
        for j, part in enumerate(spec):
            if part[0] == "text":
                content.append(BetaTextBlock(type="text", text=part[1]))
            else:
                content.append(BetaToolUseBlock(id=f"toolu_{i}_{j}", type="tool_use", name=part[1], input=part[2],
                                                toolset_name=ts))
        stop = "tool_use" if any(p[0] == "tool" for p in spec) else "end_turn"
        return types.SimpleNamespace(content=content, stop_reason=stop, usage=types.SimpleNamespace(to_dict=dict))


def turn(*parts):
    return lambda kw: list(parts)


_x = iter(range(30, 200))


def click_submit(x=None):
    """A click on Submit. Each call clicks a slightly different spot (the button is 200 px wide), so one
    test's approval can't stand in for another's; test_approval_does_not_carry_over checks that on purpose."""
    return ("tool", "left_click", {"target": {"type": "coordinate", "x": x if x is not None else next(_x), "y": 40}})


@unittest.skipIf(Session is None, f"web session not available: {globals().get('_why')}")
class RealSession(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig_host_ok = policy._host_ok
        policy._host_ok = lambda host, allowed: host == "127.0.0.1" or cls._orig_host_ok(host, allowed)
        cls.site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=cls.site.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.site.server_port}/"
        cls.home = Path(tempfile.mkdtemp(prefix="ba-web-test-"))
        cls.model = Script([])
        fake = types.SimpleNamespace(beta=types.SimpleNamespace(messages=types.SimpleNamespace(
            create=lambda **kw: cls.model.create(**kw))))
        cls.session = Session(defaults={"browser": "chromium", "headless": True}, profile=cls.home / "profile",
                              runs_dir=cls.home / "runs", token_path=cls.home / "token", ext_port=47662,
                              max_steps=20, timeout=60, make_client=lambda provider, timeout=120: fake,
                              pick_provider=lambda choice: "anthropic")
        cls._srv = running_server(cls.session)
        cls.h = cls._srv.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls._srv.__exit__(None, None, None)
        cls.site.shutdown()
        policy._host_ok = cls._orig_host_ok

    def setUp(self):
        hits.clear()
        self.ws = WS(self.h)
        self.ws.conn.max_size = None
        self.ws.recv()  # hello
        self.ws.send({"type": "chat.new"})
        self.ws.wait_for(is_type("hello"), timeout=T)
        self.ws.seen.clear()

    def tearDown(self):
        self.ws.close()

    # helpers

    def run_task(self, turns, text="submit the test form", on_approval=None):
        """Run a scripted task until status idle; answer approvals with on_approval(item) -> bool|None."""
        type(self).model = Script(turns)
        self.ws.send({"type": "task.send", "text": text})
        while True:
            m = self.ws.wait_for(lambda m: is_item("approval")(m) or is_type("status", status="idle")(m)
                                 and any(is_item("user")(x) for x in self.ws.seen), timeout=T)
            if is_item("approval")(m):
                if on_approval is not None:
                    ans = on_approval(m["item"])
                    if ans is not None:
                        self.ws.send({"type": "approval.answer", "id": m["item"]["id"], "approve": ans})
                continue
            self.drain()
            return self.ws.seen

    def drain(self, quiet: float = 0.8):
        """Keep reading until the socket has been quiet for `quiet` s (history and late notices follow idle)."""
        try:
            while True:
                self.ws.recv(timeout=quiet)
        except TimeoutError:
            pass

    def items(self, kind=None):
        return [m["item"] for m in self.ws.seen if m.get("type") == "item"
                and (kind is None or m["item"]["kind"] == kind)]

    def final(self, item_id):
        """The item as it ended up, with its updates applied."""
        it = next(dict(i) for i in self.items() if i["id"] == item_id)
        for m in self.ws.seen:
            if m.get("type") == "item.update" and m["id"] == item_id:
                it.update(m["patch"])
        return it

    def assert_ended_clean(self):
        for s in self.items("step"):
            self.assertNotEqual(self.final(s["id"])["state"], "running", f"step left running: {s}")
        self.assertFalse([a for a in self.items("approval") if self.final(a["id"])["state"] == "pending"])

    # tests

    def test_full_run_with_approval(self):
        self.run_task([turn(("text", "I'll open the form."), ("tool", "navigate", {"url": self.url})),
                       turn(("tool", "screenshot", {})),
                       turn(("text", "Now I'll press Submit."), click_submit()),
                       turn(("text", "Done: I submitted the form."))],
                      on_approval=lambda it: True)
        self.assertTrue(clicked(), "the approved click never reached the page")
        kinds = [i["kind"] for i in self.items()]
        self.assertEqual(kinds[0], "user")
        self.assertEqual(kinds[-1], "answer")
        tools = [self.final(s["id"]) for s in self.items("step")]
        self.assertEqual([s["tool"] for s in tools], ["navigate", "screenshot", "left_click"])
        self.assertEqual([s["state"] for s in tools], ["ok", "ok", "ok"])
        self.assertTrue(tools[1].get("frame", "").startswith("data:image/"))
        appr = self.final(self.items("approval")[0]["id"])
        self.assertEqual(appr["state"], "approved")
        self.assertEqual(appr["tool"], "left_click")
        self.assertIn("Submit", appr["question"])
        frames = [m for m in self.ws.seen if m.get("type") == "frame"]
        self.assertTrue(frames)
        self.assertTrue(frames[-1]["image"].startswith("data:image/jpeg;base64,"))
        self.assertEqual(frames[-1]["url"], self.url)
        self.assertEqual(self.items("answer")[0]["text"], "Done: I submitted the form.")
        self.assert_ended_clean()

    def test_approval_does_not_carry_over_to_the_next_chat(self):
        same = click_submit(x=15)
        self.run_task([turn(("tool", "navigate", {"url": self.url})), turn(same), turn(("text", "ok"))],
                      on_approval=lambda it: True)
        self.assertTrue(clicked())
        self.ws.send({"type": "chat.new"})
        self.ws.wait_for(is_type("hello"), timeout=T)
        self.ws.seen.clear()
        hits.clear()
        asked = []
        self.run_task([turn(("tool", "navigate", {"url": self.url})), turn(same), turn(("text", "ok"))],
                      text="a new task, same click", on_approval=lambda it: asked.append(it) or False)
        self.assertTrue(asked, "the same click in a new chat ran without asking (an old approval was reused)")
        self.assertFalse(clicked())

    def test_approval_does_not_carry_over_to_the_next_task(self):
        same = click_submit(x=12)
        self.run_task([turn(("tool", "navigate", {"url": self.url})), turn(same), turn(("text", "ok"))],
                      on_approval=lambda it: True)
        self.ws.seen.clear()
        hits.clear()
        asked = []
        self.run_task([turn(same), turn(("text", "ok"))], text="follow-up, same click",
                      on_approval=lambda it: asked.append(it) or False)
        self.assertTrue(asked, "a follow-up task repeated an approved click without asking")
        self.assertFalse(clicked())

    def test_denied_click_never_happens(self):
        self.run_task([turn(("tool", "navigate", {"url": self.url})), turn(click_submit()),
                       turn(("text", "You said no, so I left it."))],
                      on_approval=lambda it: False)
        self.assertFalse(clicked())
        appr = self.final(self.items("approval")[0]["id"])
        self.assertEqual(appr["state"], "denied")
        self.assertNotIn(appr.get("denied_by"), ("stop", "new_chat"))
        self.assertTrue(self.items("answer"))
        self.assert_ended_clean()

    def test_stop_at_approval(self):
        def stop(_item):
            self.ws.send({"type": "task.stop"})
        self.run_task([turn(("tool", "navigate", {"url": self.url})), turn(click_submit())], on_approval=stop)
        self.assertFalse(clicked())
        appr = self.final(self.items("approval")[0]["id"])
        self.assertEqual((appr["state"], appr.get("denied_by")), ("denied", "stop"))
        ans = self.items("answer")
        self.assertEqual(len(ans), 1)
        self.assertEqual((ans[0]["text"], ans[0]["stopped"]), ("", True))
        self.assert_ended_clean()

    def test_new_chat_at_approval(self):
        type(self).model = Script([turn(("tool", "navigate", {"url": self.url})), turn(click_submit())])
        self.ws.send({"type": "task.send", "text": "submit"})
        a = self.ws.wait_for(is_item("approval"), timeout=T)["item"]
        self.ws.send({"type": "chat.new"})
        fresh = self.ws.wait_for(is_type("hello"), timeout=T)
        self.assertEqual(fresh["chat"]["items"], [])
        self.ws.wait_for(is_type("status", status="idle"), timeout=T)
        self.drain()
        after = self.ws.seen[self.ws.seen.index(fresh) + 1:]
        self.assertFalse([m for m in after if m.get("type") in ("item", "item.update")],
                         "the old run wrote into the new chat")
        self.assertFalse(clicked())
        self.assertIsNotNone(a)

    def test_forbidden_host_is_never_reached(self):
        bad = f"http://localhost:{self.site.server_port}/"
        self.run_task([turn(("tool", "navigate", {"url": bad})), turn(("text", "That page is blocked."))])
        step = self.final(self.items("step")[0]["id"])
        self.assertEqual(step["state"], "error", step)
        self.assertFalse([h for h in hits if h.startswith("localhost ")], hits)
        # plain words in the chat, once (the step keeps the raw line as detail)
        warns = [n for n in self.items("notice") if n.get("level") == "warn"]
        self.assertEqual(len(warns), 1, warns)
        self.assertIn("localhost", warns[0]["text"])
        self.assertNotEqual(warns[0]["text"].strip(), step["error"].strip())
        self.assert_ended_clean()

    def test_allowlist_refusal_says_so(self):
        self.ws.send({"type": "settings.set", "settings": {"allow": ["example.com"]}})
        self.drain()
        try:
            self.run_task([turn(("tool", "navigate", {"url": "https://wikipedia.org/"})), turn(("text", "blocked"))])
            warns = [n for n in self.items("notice") if n.get("level") == "warn"]
            self.assertEqual(len(warns), 1, warns)
            self.assertIn("wikipedia.org", warns[0]["text"])
        finally:
            self.ws.send({"type": "settings.set", "settings": {"allow": []}})
            self.drain()

    def _api_error(self):
        """An SDK-shaped error (the session recognises them by module and class name)."""
        cls = type("RateLimitError", (Exception,), {"__module__": "anthropic._exceptions"})
        return cls("rate limited")

    def test_api_error_ends_with_notice_not_answer(self):
        self.run_task([lambda kw: self._api_error()])
        self.assertFalse(self.items("answer"))
        notes = self.items("notice")
        self.assertTrue(notes, "no in-chat notice for the API error")
        self.assertEqual(notes[-1].get("level"), "error")

    def test_unexpected_error_ends_with_in_chat_notice(self):
        self.run_task([lambda kw: RuntimeError("something unexpected")])
        self.assertFalse(self.items("answer"))
        notes = self.items("notice")
        self.assertTrue(notes, "an unexpected error gave no in-chat notice (only a global one, after idle)")
        self.assertEqual(notes[-1].get("level"), "error")
        statuses = [m for m in self.ws.seen if m.get("type") in ("status", "notice", "item")]
        last_idle = max(i for i, m in enumerate(statuses) if m.get("status") == "idle")
        self.assertFalse([m for m in statuses[last_idle + 1:] if m.get("type") == "notice"],
                         "an error notice arrived after the run said idle")

    def test_two_chats_in_one_second_get_separate_history(self):
        self.run_task([turn(("text", "first"))], text="run A")
        self.ws.send({"type": "chat.new"})
        self.ws.wait_for(is_type("hello"), timeout=T)
        self.run_task([turn(("text", "second"))], text="run B")
        hist = [m for m in self.ws.seen if m.get("type") == "history"][-1]["runs"]
        titles = [r["title"] for r in hist]
        self.assertIn("run A", titles)
        self.assertIn("run B", titles)

    def test_task_send_refused_while_running(self):
        gate = threading.Event()

        def slow(kw):
            gate.wait(20)
            return [("text", "finished")]
        type(self).model = Script([slow])
        self.ws.send({"type": "task.send", "text": "first"})
        self.ws.wait_for(is_item("user", text="first"), timeout=T)
        self.ws.wait_for(is_type("status", status="running"), timeout=T)
        self.ws.send({"type": "task.send", "text": "second"})
        self.ws.wait_for(lambda m: m.get("type") == "notice" or is_item("notice")(m), timeout=T)
        gate.set()
        self.ws.wait_for(is_type("status", status="idle"), timeout=T)
        self.drain()
        self.assertFalse([i for i in self.items("user") if i["text"] == "second"])

    def test_stop_during_model_call(self):
        gate = threading.Event()

        def slow(kw):
            gate.wait(20)
            return [("tool", "navigate", {"url": self.url})]
        type(self).model = Script([slow])
        self.ws.send({"type": "task.send", "text": "go"})
        self.ws.wait_for(is_type("status", status="running"), timeout=T)
        self.ws.send({"type": "task.stop"})
        gate.set()
        self.ws.wait_for(is_type("status", status="idle"), timeout=T)
        self.drain()
        ans = self.items("answer")
        self.assertEqual(len(ans), 1)
        self.assertTrue(ans[0]["stopped"])
        self.assertFalse([h for h in hits if h.endswith(" /")], "a step ran after Stop")
        self.assert_ended_clean()

    def test_run_lands_in_history(self):
        self.run_task([turn(("tool", "navigate", {"url": self.url})), turn(("text", "ok"))],
                      text="history check")
        hist = [m for m in self.ws.seen if m.get("type") == "history"]
        self.assertTrue(hist, "no history message after the run")
        self.assertTrue(any("history check" in r.get("title", "") for r in hist[-1]["runs"]), hist[-1]["runs"][:3])


class RunLogDirs(unittest.TestCase):
    def test_two_logs_started_together_get_separate_folders(self):
        from browser_agent.agent import RunLog  # noqa: PLC0415
        root = Path(tempfile.mkdtemp(prefix="ba-runlog-"))
        a, b = RunLog(root), RunLog(root)  # same second: a New chat right after a run
        try:
            self.assertNotEqual(a.dir, b.dir, "two runs share one log folder (and overwrite each other's shots)")
        finally:
            a.close()
            b.close()


if __name__ == "__main__":
    unittest.main()
