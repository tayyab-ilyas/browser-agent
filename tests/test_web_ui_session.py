"""The web UI in Chromium against the REAL Session (scripted fake model, local site, headless agent browser).

No API key, none of the user's browsers. Two Chromiums run: Playwright's for the UI,
and the Session's own headless one for the agent. Real JPEG frames, real step
results, real approvals, shown by the actual UI.

Run: python -m unittest discover -s tests -p "test_web_*.py"
"""

from __future__ import annotations

import http.server
import tempfile
import threading
import types
import unittest
from pathlib import Path

import test_web_session as tws
from web_support import running_server

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

PENDING = '.item--approval[data-state="pending"]'
T = 60_000


@unittest.skipIf(tws.Session is None or sync_playwright is None, "web session or playwright not available")
class UIOnRealSession(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._orig = tws.policy._host_ok
        tws.policy._host_ok = lambda host, allowed: host == "127.0.0.1" or cls._orig(host, allowed)
        cls.site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), tws.Site)
        threading.Thread(target=cls.site.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.site.server_port}/"
        home = Path(tempfile.mkdtemp(prefix="ba-web-ui-"))
        cls.model = tws.Script([])
        fake = types.SimpleNamespace(beta=types.SimpleNamespace(messages=types.SimpleNamespace(
            create=lambda **kw: cls.model.create(**kw))))
        cls.session = tws.Session(defaults={"browser": "chromium", "headless": True}, profile=home / "profile",
                                  runs_dir=home / "runs", token_path=home / "token", ext_port=47663,
                                  max_steps=20, timeout=60, make_client=lambda p, timeout=120: fake,
                                  pick_provider=lambda c: "anthropic")
        cls._srv = running_server(cls.session)
        cls.h = cls._srv.__enter__()
        cls._pw = sync_playwright().start()
        cls.browser = cls._pw.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls._srv.__exit__(None, None, None)
        cls.site.shutdown()
        tws.policy._host_ok = cls._orig

    def setUp(self):
        tws.hits.clear()
        self.page = self.browser.new_page(viewport={"width": 1440, "height": 900})
        self.errors: list[str] = []
        self.page.on("console", lambda m: m.type == "error" and self.errors.append(m.text))
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.goto(self.h.url)
        self.page.wait_for_selector("#app[data-status]", timeout=T)
        self.page.click('[data-test="new-chat"]')
        self.page.wait_for_selector('#app[data-status="idle"]', timeout=T)

    def tearDown(self):
        self.page.close()
        self.assertEqual(self.errors, [], "console errors")

    def go(self, turns, text="submit the test form"):
        type(self).model = tws.Script(turns)
        self.page.fill('[data-test="composer"]', text)
        self.page.click('[data-test="send"]')

    def wait_idle(self):
        """The run's last item (an answer or a notice), then status idle (it was idle before the run too)."""
        self.page.wait_for_selector('[data-test="answer"], .item--notice', timeout=T)
        self.page.wait_for_selector('#app[data-status="idle"]', timeout=T)

    def test_approve_in_the_ui_clicks_the_real_page(self):
        self.go([tws.turn(("text", "I'll open the form."), ("tool", "navigate", {"url": self.url})),
                 tws.turn(("tool", "screenshot", {})),
                 tws.turn(("text", "Now I'll press Submit."), tws.click_submit()),
                 tws.turn(("text", "Done: I **submitted** the form."))])
        card = self.page.locator(PENDING)
        card.wait_for(timeout=T)
        expect(card).to_contain_text("Submit")
        expect(card).to_contain_text("127.0.0.1")  # the page's host on the card
        self.assertFalse(tws.clicked())
        card.locator('[data-test="approve"]').click()
        answer = self.page.locator('[data-test="answer"]')
        expect(answer).to_contain_text("submitted", timeout=T)
        self.wait_idle()
        self.assertTrue(tws.clicked(), "approved in the UI, but the click never reached the page")
        steps = self.page.locator('[data-test="step"]')
        self.assertEqual([steps.nth(i).get_attribute("data-state") for i in range(steps.count())], ["ok"] * 3)
        src = self.page.get_attribute('[data-test="live-frame"]', "src") or ""
        self.assertTrue(src.startswith("data:image/jpeg;base64,"), src[:40])
        self.assertEqual(answer.locator("strong").inner_text(), "submitted")  # markdown rendered, not raw **

    def test_step_shows_its_real_result(self):
        self.go([tws.turn(("tool", "navigate", {"url": self.url})), tws.turn(("text", "ok"))])
        self.wait_idle()
        step = self.page.locator('[data-test="step"]').first
        step.locator(".step__row").click()
        expect(step).to_contain_text("Test form", timeout=T)

    def test_stop_at_an_approval_in_the_ui(self):
        self.go([tws.turn(("tool", "navigate", {"url": self.url})), tws.turn(tws.click_submit())])
        self.page.wait_for_selector(PENDING, timeout=T)
        self.page.click('[data-test="stop"]')
        self.page.wait_for_selector('.item--approval[data-state="denied"]', timeout=T)
        self.wait_idle()
        self.assertFalse(tws.clicked())
        expect(self.page.locator('[data-test="answer"]')).to_have_count(1)
        expect(self.page.locator('[data-test="answer"]')).not_to_have_text("")  # the UI writes the stop wording

    def test_blocked_page_explains_itself(self):
        self.go([tws.turn(("tool", "navigate", {"url": f"http://localhost:{self.site.server_port}/"})),
                 tws.turn(("text", "That page is blocked."))])
        self.wait_idle()
        self.page.wait_for_selector('[data-test="step"][data-state="error"]', timeout=T)
        self.assertFalse([h for h in tws.hits if h.startswith("localhost ")])
        step = self.page.locator('[data-test="step"][data-state="error"]').first
        step.locator(".step__row").click()
        expect(step).to_contain_text("localhost", timeout=T)
        # the reason is shown once, not as both the error and the result
        text = step.inner_text()
        self.assertEqual(text.count("is not a public"), 1, text)
        notice = self.page.locator('.item--notice[data-level="warn"]')
        expect(notice).to_have_count(1)
        expect(notice).to_contain_text("localhost")

    def test_unexpected_error_shows_in_the_chat(self):
        self.go([lambda kw: RuntimeError("something unexpected")])
        self.page.wait_for_selector('.item--notice[data-level="error"]', timeout=T)
        self.wait_idle()
        expect(self.page.locator('[data-test="answer"]')).to_have_count(0)
        expect(self.page.locator('[data-test="send"]')).to_be_visible()


if __name__ == "__main__":
    unittest.main()
