"""The extension's Chrome block rules must refuse at least what is_allowed_url refuses.

Run: python -m unittest discover -s tests
"""

import ipaddress
import random
import re
import unittest

from browser_agent.policy import _number_range, block_conditions, is_allowed_url


def blocked(url: str, conds: list[dict]) -> bool:
    """How Chrome applies the conditions to a canonical URL (regexFilter is case-insensitive)."""
    host = re.match(r"^[a-z]+://(?:[^/@]*@)?(\[[^\]]*\]|[^/:]*)", url).group(1).rstrip(".")
    for c in conds:
        if "regexFilter" in c and re.search(c["regexFilter"], url, re.IGNORECASE):
            return True
        if "excludedRequestDomains" in c and not any(
                host == d or host.endswith("." + d) for d in c["excludedRequestDomains"]):
            return True
    return False


class NumberRange(unittest.TestCase):
    def test_every_range_is_exact(self):
        for lo in range(256):
            for hi in range(lo, 256, 7 if lo % 5 else 1):
                rx = re.compile(_number_range(lo, hi) + r"\Z")
                got = {n for n in range(256) if rx.match(str(n))}
                self.assertEqual(got, set(range(lo, hi + 1)), (lo, hi))


class BlockConditions(unittest.TestCase):
    conds = block_conditions()

    def check(self, url: str, conds=None):
        conds = self.conds if conds is None else conds
        refused = not is_allowed_url(url, tuple(next((c["excludedRequestDomains"] for c in conds
                                                       if "excludedRequestDomains" in c), ())))
        if refused:
            self.assertTrue(blocked(url, conds), f"policy refuses {url} but Chrome would load it")
        return blocked(url, conds)

    def test_every_ipv4_the_policy_refuses_is_blocked(self):
        rnd = random.Random(7)
        samples = [f"{a}.{b}.{c}.{d}" for a in range(256) for b in (0, 1, 63, 64, 127, 128, 168, 254, 255)
                   for c, d in ((0, 0), (255, 255), (rnd.randrange(256), rnd.randrange(256)))]
        stricter = []
        for ip in samples:
            if self.check(f"http://{ip}/") and ipaddress.ip_address(ip).is_global:
                stricter.append(ip)
        # Chrome may only be stricter on Python's tiny global exceptions inside 192.0.0.0/24
        self.assertTrue(all(ip.startswith("192.0.0.") for ip in stricter), stricter[:10])

    def test_public_hosts_load(self):
        for url in ("https://github.com/", "http://8.8.8.8/", "https://1.1.1.1:8443/x",
                    "https://[2606:4700:4700::1111]/", "https://localhost.example.com/",
                    "https://my.localdomain.org/", "http://172.32.0.1/", "http://100.128.0.1/",
                    "http://11.0.0.1/", "http://192.169.0.1/", "https://local.example/"):
            self.assertFalse(self.check(url), url)

    def test_local_names_and_ipv6_are_blocked(self):
        for url in ("http://localhost/", "http://localhost:8000/x", "http://LOCALHOST./",
                    "http://app.localhost/", "http://printer.local/", "http://localhost.localdomain/",
                    "http://ip6-localhost/", "http://user:pw@127.0.0.1:9/", "http://[::1]/",
                    "http://[::]:80/", "http://[::ffff:7f00:1]/", "http://[fd12:3456::1]/",
                    "http://[fe80::1]/", "http://[2001:db8::1]/", "http://[64:ff9b:1::1]/"):
            self.assertTrue(self.check(url), url)

    def test_allowlist(self):
        conds = block_conditions(("github.com", ".Example.org"))
        self.assertIn({"excludedRequestDomains": ["example.org", "github.com"]}, conds)
        for url in ("https://github.com/", "https://api.github.com/x", "https://example.org/"):
            self.assertFalse(self.check(url, conds), url)
        for url in ("https://evil.com/", "https://github.com.evil.com/", "https://notgithub.com/",
                    "http://localhost/", "http://10.0.0.1/"):
            self.assertTrue(self.check(url, conds), url)


if __name__ == "__main__":
    unittest.main()
