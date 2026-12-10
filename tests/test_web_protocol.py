"""Web app protocol over /ws (docs/web-app.md, "Protocol"), against `--web --demo`.

Checks the rules that hold for any scripted run: hello comes first with the full
state, every item.update follows its item, a task.send during a run is refused,
approvals resolve once and only by an answer, Stop denies pending approvals, and
a closed page never counts as yes.

Run: python -m unittest discover -s tests -p "test_web_*.py"
"""

from __future__ import annotations

import unittest

from web_support import WS, is_item, is_type, running_server

ITEM_KINDS = {"user", "narration", "step", "approval", "answer", "notice"}
APPROVAL_TASK = "compare the kettle price and add the cheaper one to the cart"  # the demo asks before the click
STATUSES = {"idle", "starting", "running", "approval", "stopping", "error"}


class Protocol(unittest.TestCase):
    def setUp(self):
        self._cm = running_server()
        self.h = self._cm.__enter__()

    def tearDown(self):
        self._cm.__exit__(None, None, None)

    def _run_until_answer(self, ws: WS, text="demo", answer_approvals=True, timeout=60):
        """Send a task and answer every approval (approve) until the answer item."""
        ws.send({"type": "task.send", "text": text})
        while True:
            m = ws.wait_for(lambda m: is_item("approval")(m) or is_item("answer")(m), timeout=timeout)
            if is_item("answer")(m):
                return m
            if answer_approvals:
                ws.send({"type": "approval.answer", "id": m["item"]["id"], "approve": True})

    # --- hello ---

    def test_hello_first_with_full_state(self):
        with WS(self.h) as ws:
            hello = ws.recv()
            self.assertEqual(hello["type"], "hello")
            for k in ("version", "settings", "options", "status", "chat", "history"):
                self.assertIn(k, hello)
            self.assertIn("id", hello["chat"])
            self.assertIsInstance(hello["chat"]["items"], list)
            self.assertIn(hello["status"] if isinstance(hello["status"], str) else hello["status"].get("status"),
                          STATUSES)

    def test_hello_replays_chat_for_a_second_tab(self):
        with WS(self.h) as a:
            a.recv()
            self._run_until_answer(a)
            ids = [m["item"]["id"] for m in a.seen if m.get("type") == "item"]
        with WS(self.h) as b:
            hello = b.recv()
            self.assertEqual([it["id"] for it in hello["chat"]["items"]], ids)
            # replayed items carry their updates already applied
            steps = [it for it in hello["chat"]["items"] if it["kind"] == "step"]
            self.assertTrue(steps)
            for s in steps:
                self.assertNotEqual(s["state"], "running", s)

    # --- items and updates ---

    def test_items_well_formed_and_updates_follow_their_item(self):
        with WS(self.h) as ws:
            ws.recv()
            self._run_until_answer(ws)
            seen_ids: set = set()
            for m in ws.seen:
                if m.get("type") == "item":
                    it = m["item"]
                    self.assertIn(it.get("kind"), ITEM_KINDS, it)
                    self.assertNotIn(it["id"], seen_ids, "item id sent twice")
                    seen_ids.add(it["id"])
                    if it["kind"] == "step":
                        for k in ("n", "tool", "summary", "state"):
                            self.assertIn(k, it)
                elif m.get("type") == "item.update":
                    self.assertIn(m["id"], seen_ids, f"item.update before its item: {m}")
                    self.assertIsInstance(m["patch"], dict)
            kinds = [m["item"]["kind"] for m in ws.seen if m.get("type") == "item"]
            self.assertEqual(kinds[0], "user")
            self.assertEqual(kinds[-1], "answer")

    def test_step_numbers_increase(self):
        with WS(self.h) as ws:
            ws.recv()
            self._run_until_answer(ws)
            ns = [m["item"]["n"] for m in ws.seen if is_item("step")(m)]
            self.assertEqual(ns, sorted(ns))
            self.assertEqual(len(ns), len(set(ns)))

    def test_frames_are_image_data_urls(self):
        with WS(self.h) as ws:
            ws.recv()
            self._run_until_answer(ws)
            frames = [m for m in ws.seen if m.get("type") == "frame"]
            if not frames:
                self.skipTest("the demo run sent no frames")
            for f in frames:
                self.assertRegex(f["image"], r"^data:image/(jpeg|png|svg\+xml);base64,")  # real runs send JPEG

    # --- one run at a time ---

    def test_task_send_refused_while_running(self):
        with WS(self.h) as ws:
            ws.recv()
            ws.send({"type": "task.send", "text": "first"})
            ws.wait_for(is_item("user", text="first"))
            ws.send({"type": "task.send", "text": "second"})
            # the refusal is a notice; no user item for "second" may appear before the first run ends
            ws.wait_for(lambda m: (m.get("type") == "notice" or is_item("notice")(m)), timeout=10)
            ws.send({"type": "task.stop"})
            ws.wait_for(is_item("answer"), timeout=30)
            self.assertFalse([m for m in ws.seen if is_item("user", text="second")(m)])

    # --- approvals ---

    def _first_approval(self, ws: WS) -> dict:
        ws.send({"type": "task.send", "text": APPROVAL_TASK})
        m = ws.wait_for(lambda m: is_item("approval")(m) or is_item("answer")(m), timeout=60)
        if is_item("answer")(m):
            self.skipTest("the demo run asks for no approval")
        self.assertEqual(m["item"]["state"], "pending")
        for k in ("question", "reason"):
            self.assertIn(k, m["item"])
        return m["item"]

    def _approval_state(self, ws: WS, aid) -> dict:
        return ws.wait_for(lambda m: m.get("type") == "item.update" and m.get("id") == aid
                           and "state" in m.get("patch", {}), timeout=15)["patch"]["state"]

    def test_approve(self):
        with WS(self.h) as ws:
            ws.recv()
            a = self._first_approval(ws)
            ws.send({"type": "approval.answer", "id": a["id"], "approve": True})
            self.assertEqual(self._approval_state(ws, a["id"]), "approved")

    def test_deny(self):
        with WS(self.h) as ws:
            ws.recv()
            a = self._first_approval(ws)
            ws.send({"type": "approval.answer", "id": a["id"], "approve": False})
            self.assertEqual(self._approval_state(ws, a["id"]), "denied")

    def test_second_answer_does_not_flip_the_first(self):
        with WS(self.h) as ws:
            ws.recv()
            a = self._first_approval(ws)
            ws.send({"type": "approval.answer", "id": a["id"], "approve": False})
            self.assertEqual(self._approval_state(ws, a["id"]), "denied")
            ws.send({"type": "approval.answer", "id": a["id"], "approve": True})
            ws.send({"type": "task.stop"})
            ws.wait_for(is_item("answer"), timeout=30)
            states = [m["patch"]["state"] for m in ws.seen
                      if m.get("type") == "item.update" and m.get("id") == a["id"] and "state" in m["patch"]]
            self.assertEqual(states, ["denied"])

    def test_unknown_approval_id_ignored(self):
        with WS(self.h) as ws:
            ws.recv()
            a = self._first_approval(ws)
            ws.send({"type": "approval.answer", "id": "no-such-id", "approve": True})
            ws.send({"type": "approval.answer", "id": a["id"], "approve": False})
            self.assertEqual(self._approval_state(ws, a["id"]), "denied")

    def test_stop_denies_pending_approval(self):
        with WS(self.h) as ws:
            ws.recv()
            a = self._first_approval(ws)
            ws.send({"type": "task.stop"})
            self.assertEqual(self._approval_state(ws, a["id"]), "denied")
            ans = ws.wait_for(is_item("answer"), timeout=30)
            self.assertTrue(ans["item"].get("stopped"))

    def test_closed_page_never_counts_as_yes(self):
        with WS(self.h) as ws:
            ws.recv()
            a = self._first_approval(ws)
        # the only page is gone: the approval must still be pending, not approved
        with WS(self.h) as ws2:
            hello = ws2.recv()
            item = next(it for it in hello["chat"]["items"] if it["id"] == a["id"])
            self.assertEqual(item["state"], "pending")
            ws2.send({"type": "approval.answer", "id": a["id"], "approve": False})
            self.assertEqual(self._approval_state(ws2, a["id"]), "denied")

    def test_new_chat_ends_the_run_and_starts_clean(self):
        with WS(self.h) as ws:
            ws.recv()
            self._first_approval(ws)
            ws.send({"type": "chat.new"})
            fresh = ws.wait_for(is_type("hello"))
            self.assertEqual(fresh["chat"]["items"], [])
            ws.wait_for(is_type("status", status="idle"), timeout=15)
            # nothing from the old run may land in the new chat
            after = ws.seen[ws.seen.index(fresh) + 1:]
            self.assertFalse([m for m in after if m.get("type") == "item"],
                             f"old run wrote into the new chat: {[m['item'] for m in after if m.get('type') == 'item']}")
            # and a new task can start
            ws.send({"type": "task.send", "text": "demo"})
            ws.wait_for(is_item("user", text="demo"), timeout=10)
            ws.send({"type": "task.stop"})

    # --- robustness ---

    def test_garbage_does_not_kill_the_socket(self):
        with WS(self.h) as ws:
            ws.recv()
            ws.conn.send("not json")
            ws.send({"type": "no.such.type"})
            ws.send({"type": "approval.answer"})  # missing fields
            ws.send({"type": "frame.request"})
            ws.send({"type": "task.send", "text": "demo"})
            ws.wait_for(is_item("user", text="demo"), timeout=15)
            ws.send({"type": "task.stop"})


if __name__ == "__main__":
    unittest.main()
