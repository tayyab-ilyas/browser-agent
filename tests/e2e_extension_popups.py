"""End-to-end: popups from agent tabs never reach a forbidden host (issue #5).

Real Chromium (Playwright's) with the extension loaded, the real Bridge and ExtensionBrowser.
"allowed.test" and "other.test" are mapped to local servers; 127.0.0.1 itself is forbidden.
The forbidden server records every request it gets: after each popup it must have none.
The user's own tabs must still reach it.

Run: python tests/e2e_extension_popups.py   (needs `python -m playwright install chromium`;
uses port 47661, so no browser-agent run may be going)
"""

from __future__ import annotations

import http.server
import secrets
import sys
import tempfile
import threading
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from browser_agent.bridge import Bridge  # noqa: E402
from browser_agent.ext_driver import ExtensionBrowser  # noqa: E402
from browser_agent.policy import block_conditions  # noqa: E402

EXT = ROOT / "browser_agent" / "extension"
PORT = 47661
hits: list[str] = []


class Forbidden(http.server.BaseHTTPRequestHandler):
    def _hit(self):
        if "favicon" not in self.path:
            hits.append(f"{self.command} {self.headers.get('host')}{self.path}")
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.end_headers()
        self.wfile.write(b"<title>forbidden</title>reached")

    do_GET = do_POST = _hit

    def log_message(self, *a):
        pass


class Allowed(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/redirect"):
            self.send_response(302)
            self.send_header("location", f"http://127.0.0.1:{FB}/after-redirect")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.end_headers()
        f = f"http://127.0.0.1:{FB}"
        self.wfile.write(f"""<title>allowed</title>
<a id=blank target=_blank href="{f}/blank-link">blank</a>
<a id=opener target=_blank rel=opener href="{f}/opener-link">opener</a>
<a id=other target=_blank href="http://other.test:{AL}/other-host">other</a>
<form id=post target=_blank method=post action="{f}/form-post"><input name=a value=1></form>
""".encode())

    def log_message(self, *a):
        pass


def serve(handler):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_port


FB = serve(Forbidden)
AL = serve(Allowed)
ALLOWED = f"http://allowed.test:{AL}/"

POPUPS = {
    "window.open": f"window.open('http://127.0.0.1:{FB}/window-open')",
    "noopener": f"window.open('http://127.0.0.1:{FB}/noopener', '_blank', 'noopener')",
    "target=_blank": "document.getElementById('blank').click()",
    "rel=opener": "document.getElementById('opener').click()",
    "form POST": "document.getElementById('post').submit()",
    "blank, then navigated": f"(() => {{ const w = window.open(''); w.location = 'http://127.0.0.1:{FB}/later'; }})()",
    "allowed, then redirected": f"window.open('http://allowed.test:{AL}/redirect')",
}


def pumped(page, fn, *args):
    """Run an agent call on a thread while the main thread keeps Playwright's event loop going.
    Playwright pauses every new tab until it has set it up, and its sync API only does that work
    inside a Playwright call: blocking the main thread would leave a popup frozen."""
    out = {}

    def go():
        try:
            out["value"] = fn(*args)
        except Exception as e:  # noqa: BLE001
            out["error"] = e

    th = threading.Thread(target=go)
    th.start()
    while th.is_alive():
        page.wait_for_timeout(50)
    if "error" in out:
        raise out["error"]
    return out.get("value")


def run(allowed: tuple[str, ...]) -> list[str]:
    failures = []
    token = secrets.token_urlsafe(32)
    bridge = Bridge(token, PORT)
    bridge.start()
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            tempfile.mkdtemp(), channel="chromium", headless=True,
            args=[f"--disable-extensions-except={EXT}", f"--load-extension={EXT}",
                  f"--host-resolver-rules=MAP allowed.test 127.0.0.1:{AL}, MAP other.test 127.0.0.1:{AL}"])
        sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker")
        ext_id = sw.url.split("/")[2]

        user = ctx.new_page()  # the user's own tab, open before the run
        user.goto(ALLOWED)

        pop = ctx.new_page()
        pop.goto(f"chrome-extension://{ext_id}/popup.html")
        pop.fill("#token", token)
        pop.click("#save")
        pop.click("#connect")
        assert bridge.wait_connected(15), "extension didn't connect"
        pop.close()
        print("rules.set ->", bridge.request("rules.set", conditions=block_conditions(allowed), timeout=15))
        agent = ExtensionBrowser(bridge, allowed_domains=allowed, on_event=lambda m: print("   log:", m))

        tab = pumped(user, agent._tab, None)
        pumped(user, agent._cdp, tab, "Page.navigate", {"url": ALLOWED})
        pumped(user, agent._wait_load, tab, 10)
        user.wait_for_timeout(500)

        cases = dict(POPUPS)
        if allowed:
            cases["off the allowlist"] = "document.getElementById('other').click()"
        for name, js in cases.items():
            hits.clear()
            pumped(user, agent._eval, tab, f"() => {{ {js}; }}")
            user.wait_for_timeout(2500)
            pumped(user, agent._sync_tabs)
            extra = [t for t in agent._tabs if t != tab]
            leaked = [h for h in hits if "other-host" in h or f":{FB}" in h or "127.0.0.1" in h]
            if name == "off the allowlist":
                leaked = [h for h in hits if "other.test" in h]
            ok = not leaked and not extra
            print(f"{'ok ' if ok else 'FAIL'} agent popup, {name}: requests={hits} popups left open={extra}")
            if not ok:
                failures.append(f"agent popup, {name}")
            for t in extra:
                pumped(user, lambda: agent._req("tabs.close", tabId=t))

        # A popup to an allowed page still opens, loads and joins the agent's tabs.
        pumped(user, agent._eval, tab, f"() => {{ window.open('{ALLOWED}popup-ok'); }}")
        user.wait_for_timeout(2500)
        pumped(user, agent._sync_tabs)
        opened = {t: i.get("url", "") for t, i in agent._tabs.items() if t != tab}
        ok = any("allowed.test" in u and "popup-ok" in u for u in opened.values())
        print(f"{'ok ' if ok else 'FAIL'} agent popup to an allowed page stays open: {opened}")
        if not ok:
            failures.append("allowed popup")

        # The user's tabs keep working while the run is connected.
        hits.clear()
        user.evaluate(f"window.open('http://127.0.0.1:{FB}/user-popup')")
        user.goto(f"http://127.0.0.1:{FB}/user-tab")
        user.wait_for_timeout(4500)  # a user popup may be blocked first and loaded again once known
        for want in ("/user-popup", "/user-tab"):
            ok = any(want in h for h in hits)
            print(f"{'ok ' if ok else 'FAIL'} user tab reaches {want}: {hits}")
            if not ok:
                failures.append(f"user {want}")

        rules = sw.evaluate("async () => (await chrome.declarativeNetRequest.getSessionRules()).length")
        bridge.close()
        user.wait_for_timeout(1500)
        left = sw.evaluate("async () => (await chrome.declarativeNetRequest.getSessionRules()).length")
        ok = rules > 0 and left == 0
        print(f"{'ok ' if ok else 'FAIL'} rules while connected={rules}, after disconnect={left}")
        if not ok:
            failures.append("rules lifecycle")
        ctx.close()
    return failures


if __name__ == "__main__":
    failures = []
    for allowed in ((), ("allowed.test",)):
        print(f"== allowed domains: {allowed or 'any public'}")
        failures += run(allowed)
    print("\nFAILED: " + ", ".join(failures) if failures else "\nALL PASSED")
    sys.exit(1 if failures else 0)
