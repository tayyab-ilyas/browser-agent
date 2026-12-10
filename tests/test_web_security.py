"""Web app server security (docs/web-app.md, "Security").

Only the page the server opened may talk to it: loopback only, a per-start token
turned into an HttpOnly cookie, Host checked on every request, Origin on /ws.

Run: python -m unittest discover -s tests -p "test_web_*.py"
"""

from __future__ import annotations

import socket
import unittest

from web_support import NullBackend, http_get, running_server, session_cookie, ws_handshake_status

REFUSED = {400, 401, 403, 404, 421}


def _lan_ip() -> str | None:
    """A non-loopback address of this machine, if it has one (no packet is sent)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))  # TEST-NET-1: routing lookup only
        ip = s.getsockname()[0]
    except OSError:
        return None
    finally:
        s.close()
    return None if ip.startswith("127.") or ip == "0.0.0.0" else ip


class WebSecurity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._cm = running_server(NullBackend())
        cls.h = cls._cm.__enter__()
        cls.port = cls.h.port
        cls.cookie = {"Cookie": session_cookie(cls.h)}

    @classmethod
    def tearDownClass(cls):
        cls._cm.__exit__(None, None, None)

    # --- binding and the token ---

    def test_url_is_loopback_with_token(self):
        self.assertTrue(self.h.url.startswith(f"http://127.0.0.1:{self.port}/?t="), self.h.url)
        self.assertIn(self.h.token, self.h.url)

    def test_token_is_long_and_random_per_start(self):
        self.assertGreaterEqual(len(self.h.token), 43)  # 32 random bytes, base64url
        with running_server(NullBackend()) as other:
            self.assertNotEqual(other.token, self.h.token)

    def test_not_reachable_on_lan_address(self):
        ip = _lan_ip()
        if ip is None:
            self.skipTest("no non-loopback address on this machine")
        with self.assertRaises(OSError):
            socket.create_connection((ip, self.port), timeout=2).close()

    # --- the token link and the cookie ---

    def test_token_link_sets_cookie_and_redirects_to_bare_root(self):
        status, headers, _, cookies = http_get(self.port, f"/?t={self.h.token}")
        self.assertIn(status, {302, 303, 307})
        loc = headers.get("location", "")
        self.assertIn(loc, {"/", f"http://127.0.0.1:{self.port}/"})
        self.assertNotIn(self.h.token, loc)
        mine = [c for c in cookies if c.startswith("ba_session=")]
        self.assertEqual(len(mine), 1, cookies)
        attrs = [a.strip().lower() for a in mine[0].split(";")]
        self.assertEqual(mine[0].split(";")[0], f"ba_session={self.h.token}")
        self.assertIn("httponly", attrs)
        self.assertIn("samesite=strict", attrs)
        self.assertIn("path=/", attrs)

    def test_wrong_token_link_is_refused_and_sets_no_cookie(self):
        status, _, body, cookies = http_get(self.port, "/?t=" + "A" * 43)
        self.assertIn(status, REFUSED)
        self.assertFalse([c for c in cookies if c.startswith("ba_session=")])

    def test_empty_token_link_is_refused(self):
        status, _, _, cookies = http_get(self.port, "/?t=")
        self.assertIn(status, REFUSED)
        self.assertFalse([c for c in cookies if c.startswith("ba_session=")])

    # --- every page needs the cookie ---

    def test_pages_need_the_cookie(self):
        for path in ("/", "/index.html", "/app.js", "/app.css"):
            with self.subTest(path=path):
                status, _, body, _ = http_get(self.port, path)
                self.assertIn(status, REFUSED)
                self.assertNotIn(b"<script", body.lower())

    def test_wrong_cookie_is_refused(self):
        for c in ("ba_session=nope", f"ba_session={self.h.token}x", f"ba_session={self.h.token[:-1]}",
                  f"other={self.h.token}"):
            with self.subTest(cookie=c):
                status, _, _, _ = http_get(self.port, "/", headers={"Cookie": c})
                self.assertIn(status, REFUSED)

    def test_exact_refusal_codes(self):
        self.assertEqual(http_get(self.port, "/")[0], 401)                       # no cookie
        self.assertEqual(http_get(self.port, "/?t=" + "A" * 43)[0], 403)          # bad token
        self.assertEqual(http_get(self.port, "/", host="evil.example", headers=self.cookie)[0], 403)
        self.assertEqual(http_get(self.port, "/%2e%2e/pyproject.toml", headers=self.cookie)[0], 404)
        self.assertEqual(http_get(self.port, f"/?t={self.h.token}")[0], 303)

    def test_refusal_page_does_not_leak_the_token(self):
        for path, host in (("/", None), ("/?t=wrong", None), ("/", "evil.example")):
            _, _, body, _ = http_get(self.port, path, host=host)
            self.assertNotIn(self.h.token.encode(), body)

    def test_security_headers_on_static_files(self):
        for path in ("/", "/app.js", "/app.css"):
            with self.subTest(path=path):
                status, headers, _, _ = http_get(self.port, path, headers=self.cookie)
                if status == 404 and path != "/":
                    self.skipTest(f"{path} not shipped yet")
                self.assertEqual(status, 200)
                self.assertIn("content-security-policy", headers)
                self.assertEqual(headers.get("x-content-type-options", "").lower(), "nosniff")
                self.assertEqual(headers.get("x-frame-options", "").upper(), "DENY")
                self.assertIn("no-store", headers.get("cache-control", ""))

    def test_csp_blocks_framing_and_foreign_scripts(self):
        _, headers, _, _ = http_get(self.port, "/", headers=self.cookie)
        csp = headers.get("content-security-policy", "")
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertNotIn("unsafe-eval", csp)
        self.assertRegex(csp, r"script-src[^;]*'self'")

    def test_page_served_with_cookie(self):
        status, headers, body, _ = http_get(self.port, "/", headers=self.cookie)
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("content-type", ""))

    def test_no_path_traversal(self):
        for path in ("/../pyproject.toml", "/%2e%2e/%2e%2e/pyproject.toml", "/..%2f..%2fpyproject.toml",
                     "/static/../../cli.py", "/..\\..\\cli.py"):
            with self.subTest(path=path):
                status, _, body, _ = http_get(self.port, path, headers=self.cookie)
                self.assertNotIn(b"[project]", body)
                self.assertNotIn(b"def main", body)

    # --- Host header (DNS rebinding) ---

    def test_bad_host_refused_even_with_cookie(self):
        for host in ("evil.example", f"evil.example:{self.port}", f"127.0.0.1:{self.port + 1}",
                     f"127.0.0.1.evil.example:{self.port}", f"[::1]:{self.port}", "127.0.0.1", ""):
            with self.subTest(host=host):
                status, _, _, _ = http_get(self.port, "/", host=host, headers=self.cookie)
                self.assertIn(status, REFUSED)

    def test_bad_host_refused_on_token_link(self):
        status, _, _, cookies = http_get(self.port, f"/?t={self.h.token}", host=f"evil.example:{self.port}")
        self.assertIn(status, REFUSED)
        self.assertFalse([c for c in cookies if c.startswith("ba_session=")])

    def test_localhost_host_allowed(self):
        status, _, _, _ = http_get(self.port, "/", host=f"localhost:{self.port}", headers=self.cookie)
        self.assertEqual(status, 200)

    # --- the WebSocket ---

    def test_ws_accepted_with_cookie_and_origin(self):
        self.assertEqual(ws_handshake_status(self.port, cookie=session_cookie(self.h)), 101)

    def test_ws_needs_cookie(self):
        self.assertNotEqual(ws_handshake_status(self.port, cookie=None), 101)
        self.assertNotEqual(ws_handshake_status(self.port, cookie="ba_session=nope"), 101)

    def test_ws_bad_origin_refused(self):
        for origin in (None, "null", "http://evil.example", f"http://evil.example:{self.port}",
                       f"http://127.0.0.1:{self.port + 1}", f"https://127.0.0.1:{self.port}"):
            with self.subTest(origin=origin):
                self.assertNotEqual(ws_handshake_status(self.port, cookie=session_cookie(self.h), origin=origin), 101)

    def test_ws_bad_host_refused(self):
        self.assertNotEqual(
            ws_handshake_status(self.port, cookie=session_cookie(self.h), host=f"evil.example:{self.port}",
                                origin=f"http://evil.example:{self.port}"), 101)


if __name__ == "__main__":
    unittest.main()
