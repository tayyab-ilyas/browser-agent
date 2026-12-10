"""`browser-agent --web --demo` as a user starts it: a real process, the link on stdout.

No API key and no browser are needed for the demo. Checks the printed link works,
the page and socket answer, and the process stops cleanly.

Run: python -m unittest discover -s tests -p "test_web_*.py"
"""

from __future__ import annotations

import os
import queue
import re
import subprocess
import sys
import threading
import unittest

from web_support import ROOT, http_get

LINK = re.compile(r"browser-agent web app: (http://127\.0\.0\.1:(\d+)/\?t=([A-Za-z0-9_\-]+))")


class WebCli(unittest.TestCase):
    def setUp(self):
        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY")}
        env["PYTHONUNBUFFERED"] = "1"
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "browser_agent", "--web", "--demo", "--web-port", "0", "--no-open"],
            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
            errors="replace",
        )
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self):
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def tearDown(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.proc.stdout.close()

    def _link(self):
        seen = []
        while True:
            try:
                line = self.lines.get(timeout=20)
            except queue.Empty:
                self.fail(f"no link within 20 s; output so far: {seen}")
            if line is None:
                self.fail(f"process exited ({self.proc.poll()}) before printing the link: {seen}")
            seen.append(line)
            m = LINK.search(line)
            if m:
                self.assertNotIn("\x1b", line, "the link line must have no ANSI codes")
                return m.group(1), int(m.group(2)), m.group(3)

    def test_link_works_without_api_keys(self):
        url, port, token = self._link()
        self.assertGreater(port, 0)
        status, headers, _, cookies = http_get(port, f"/?t={token}")
        self.assertEqual(status, 303)
        cookie = next(c for c in cookies if c.startswith("ba_session=")).split(";")[0]
        status, _, body, _ = http_get(port, "/", headers={"Cookie": cookie})
        self.assertEqual(status, 200)
        self.assertIn(b"<html", body.lower())

    def test_socket_says_hello(self):
        _, port, token = self._link()
        from websockets.sync.client import connect  # noqa: PLC0415
        import json  # noqa: PLC0415
        with connect(f"ws://127.0.0.1:{port}/ws", origin=f"http://127.0.0.1:{port}",
                     additional_headers={"Cookie": f"ba_session={token}"}, proxy=None, open_timeout=10) as ws:
            hello = json.loads(ws.recv(timeout=10))
        self.assertEqual(hello["type"], "hello")

    def test_terminate_stops_it(self):
        self._link()
        self.proc.terminate()
        self.assertIsNotNone(self.proc.wait(timeout=10))


if __name__ == "__main__":
    unittest.main()
