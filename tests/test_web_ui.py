"""The web UI end to end: real Chromium (Playwright) against the demo backend.

The server runs in this process with a fast demo; the page is opened through the
token link like a user would. Waits use selectors only: the CSP forbids eval, so
page.wait_for_function can't run.

Run: python -m unittest discover -s tests -p "test_web_*.py"
(needs `python -m playwright install chromium`)
"""

from __future__ import annotations

import unittest

from web_support import NullBackend, demo_session, running_server

try:
    from playwright.sync_api import expect, sync_playwright
except ImportError:  # pragma: no cover
    sync_playwright = None

CART = "compare the kettle price and add the cheaper one to the cart"
PENDING = '.item--approval[data-state="pending"]'
T = 15_000  # ms


@unittest.skipIf(sync_playwright is None, "playwright not installed")
class WebUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._srv = running_server(demo_session())
        cls.h = cls._srv.__enter__()
        cls._pw = sync_playwright().start()
        try:
            cls.browser = cls._pw.chromium.launch()
        except Exception as e:  # noqa: BLE001
            cls._pw.stop()
            cls._srv.__exit__(None, None, None)
            raise unittest.SkipTest(f"no Playwright Chromium: {e}") from e

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls._pw.stop()
        cls._srv.__exit__(None, None, None)

    def setUp(self):
        self.ctx = self.browser.new_context(viewport={"width": 1440, "height": 900})
        self.page = self.ctx.new_page()
        self.errors: list[str] = []
        self.page.on("console", lambda m: m.type == "error" and self.errors.append(m.text))
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.open()
        self.page.click('[data-test="new-chat"]')  # the demo keeps one chat across connections
        self.wait_status("idle")
        self.assertEqual(self.page.locator(".item").count(), 0)

    def tearDown(self):
        self.ctx.close()
        self.assertEqual(self.errors, [], "console errors (CSP violations show up here)")

    # helpers

    def open(self):
        self.page.goto(self.h.url)
        self.page.wait_for_selector("#app[data-status]", timeout=T)

    def wait_status(self, *states):
        sel = ", ".join(f'#app[data-status="{s}"]' for s in states)
        self.page.wait_for_selector(sel, timeout=T)

    def send(self, text):
        self.page.fill('[data-test="composer"]', text)
        self.page.click('[data-test="send"]')

    # tests

    def test_token_leaves_the_address_bar(self):
        self.assertNotIn("t=", self.page.url)
        self.assertNotIn(self.h.token, self.page.url)
        cookie = next(c for c in self.ctx.cookies() if c["name"] == "ba_session")
        self.assertTrue(cookie["httpOnly"])
        self.assertEqual(cookie["sameSite"], "Strict")
        # the page's script can't read the token
        self.assertNotIn(self.h.token, self.page.evaluate("document.cookie"))

    def test_a_run_from_prompt_to_answer(self):
        self.send("compare the kettle price at both shops")
        expect(self.page.locator(".item--user")).to_have_text("compare the kettle price at both shops")
        self.page.wait_for_selector('[data-test="answer"]', timeout=T)
        self.wait_status("idle")
        steps = self.page.locator('[data-test="step"]')
        self.assertEqual(steps.count(), 5)
        states = [steps.nth(i).get_attribute("data-state") for i in range(steps.count())]
        self.assertEqual(states, ["ok", "ok", "ok", "error", "ok"])
        expect(self.page.locator('[data-test="answer"]')).to_contain_text("29.50")
        src = self.page.get_attribute('[data-test="live-frame"]', "src") or ""
        self.assertTrue(src.startswith("data:image/"), src[:40])

    def test_step_expands_to_its_result(self):
        self.send("compare the kettle price at both shops")
        self.page.wait_for_selector('[data-test="answer"]', timeout=T)
        err = self.page.locator('[data-test="step"][data-state="error"]').first
        err.locator(".step__row").click()
        expect(err).to_contain_text("No element matched")

    def test_approve_by_click(self):
        self.send(CART)
        card = self.page.locator(PENDING)
        card.wait_for(timeout=T)
        self.wait_status("approval")
        card.locator('[data-test="approve"]').click()
        self.page.wait_for_selector('.item--approval[data-state="approved"]', timeout=T)
        expect(self.page.locator('[data-test="answer"]')).to_contain_text("in your cart", timeout=T)

    def test_deny_by_key(self):
        self.send(CART)
        self.page.wait_for_selector(PENDING, timeout=T)
        self.page.locator("body").click()  # focus out of the composer
        self.page.keyboard.press("n")
        self.page.wait_for_selector('.item--approval[data-state="denied"]', timeout=T)
        expect(self.page.locator('[data-test="answer"]')).to_contain_text("didn't add it", timeout=T)

    def test_typing_n_in_the_composer_is_not_an_answer(self):
        self.send(CART)
        self.page.wait_for_selector(PENDING, timeout=T)
        self.page.fill('[data-test="composer"]', "no")
        self.page.focus('[data-test="composer"]')
        self.page.keyboard.press("y")
        self.page.wait_for_timeout(500)
        self.assertEqual(self.page.locator(PENDING).count(), 1)
        self.page.locator(PENDING).locator('[data-test="deny"]').click()

    def test_stop_denies_and_ends_the_run(self):
        self.send(CART)
        self.page.wait_for_selector(PENDING, timeout=T)
        self.page.click('[data-test="stop"]')
        self.page.wait_for_selector('.item--approval[data-state="denied"]', timeout=T)
        self.wait_status("idle")
        self.assertEqual(self.page.locator(PENDING).count(), 0)

    def test_reload_keeps_a_pending_approval_pending(self):
        self.send(CART)
        self.page.wait_for_selector(PENDING, timeout=T)
        self.page.reload()
        self.page.wait_for_selector(PENDING, timeout=T)  # a closed page never counts as yes
        self.wait_status("approval")
        self.page.locator(PENDING).locator('[data-test="deny"]').click()
        self.wait_status("idle")

    def test_one_run_at_a_time(self):
        self.send(CART)
        self.page.wait_for_selector(PENDING, timeout=T)
        expect(self.page.locator('[data-test="send"]')).to_be_hidden()   # Stop takes its place
        expect(self.page.locator('[data-test="stop"]')).to_be_visible()
        self.page.fill('[data-test="composer"]', "a second task")
        self.page.focus('[data-test="composer"]')
        self.page.keyboard.press("Enter")
        self.page.wait_for_timeout(500)
        self.assertEqual(self.page.locator(".item--user").count(), 1)
        self.page.click('[data-test="stop"]')
        self.wait_status("idle")

    def test_new_chat_mid_run_starts_clean(self):
        self.send(CART)
        self.page.wait_for_selector(PENDING, timeout=T)
        self.page.keyboard.press("Control+k")
        self.wait_status("idle")
        self.page.wait_for_timeout(500)
        self.assertEqual(self.page.locator(".item").count(), 0)

    def test_example_fills_without_sending(self):
        ex = self.page.locator('[data-test="example"]')
        self.assertEqual(ex.count(), 3)
        ex.first.click()
        self.assertTrue(self.page.input_value('[data-test="composer"]'))
        self.page.wait_for_timeout(300)
        self.assertEqual(self.page.locator(".item--user").count(), 0)

    def test_error_run_shows_a_notice_and_ends(self):
        self.send("show me an error")
        self.page.wait_for_selector('.item--notice[data-level="error"]', timeout=T)
        self.wait_status("idle")

    def test_settings_sheet_opens_and_closes(self):
        self.page.click('[data-test="settings"]')
        dlg = self.page.locator("dialog[open]")
        dlg.wait_for(timeout=T)
        self.page.keyboard.press("Escape")
        expect(self.page.locator("dialog[open]")).to_have_count(0)

    def test_phone_width_is_usable(self):
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.send("compare the kettle price at both shops")
        self.page.wait_for_selector('[data-test="answer"]', timeout=T)
        overflow = self.page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
        self.assertLessEqual(overflow, 0, "the page scrolls sideways at 390")
        self.page.click('[data-action="menu-open"]')
        expect(self.page.locator('[data-test="new-chat"]')).to_be_visible()


class _ApprovalRace(NullBackend):
    """Asks one approval per task and never answers it itself: the test plays the server's side."""

    approval_id = None

    def handle(self, msg):
        super().handle(msg)
        if msg.get("type") == "task.send":
            self.hub.add("user", text=msg.get("text", ""))
            self.hub.set_status("approval", "")
            self.approval_id = self.hub.add("approval", question='Click button "Buy"?', reason="It spends money.",
                                            tool="left_click", target='button "Buy"', state="pending")


@unittest.skipIf(sync_playwright is None, "playwright not installed")
class WebUIRace(unittest.TestCase):
    def test_late_denial_flips_an_optimistic_approve(self):
        backend = _ApprovalRace()
        with running_server(backend) as h, sync_playwright() as pw:
            try:
                browser = pw.chromium.launch()
            except Exception as e:  # noqa: BLE001
                self.skipTest(f"no Playwright Chromium: {e}")
            page = browser.new_page()
            page.goto(h.url)
            page.wait_for_selector("#app[data-status]", timeout=T)
            page.fill('[data-test="composer"]', "buy it")
            page.click('[data-test="send"]')
            page.locator(PENDING).locator('[data-test="approve"]').click()
            card = page.locator(".item--approval")
            expect(card).to_have_attribute("data-state", "approved")  # optimistic
            approved_text = card.locator(".approval__verdict").inner_text()
            # Stop won the race on the server: the approval was denied
            h.hub.update(backend.approval_id, state="denied", denied_by="stop")
            expect(card).to_have_attribute("data-state", "denied", timeout=T)
            verdict = card.locator(".approval__verdict")
            expect(verdict).not_to_have_text(approved_text)
            expect(verdict).not_to_have_text("")
            expect(card.locator('[data-test="approve"]')).to_be_hidden()
            browser.close()


@unittest.skipIf(sync_playwright is None, "playwright not installed")
class WebUIOffline(unittest.TestCase):
    def test_server_gone_shows_offline(self):
        srv = running_server(NullBackend())
        h = srv.__enter__()
        with sync_playwright() as pw:
            try:
                browser = pw.chromium.launch()
            except Exception as e:  # noqa: BLE001
                srv.__exit__(None, None, None)
                self.skipTest(f"no Playwright Chromium: {e}")
            page = browser.new_page()
            page.goto(h.url)
            page.wait_for_selector("#app[data-status]", timeout=T)
            srv.__exit__(None, None, None)
            page.wait_for_selector('#app[data-status="offline"]', timeout=T)
            browser.close()


if __name__ == "__main__":
    unittest.main()
