"""Safety rules: which URLs the browser may open, and which actions need a human's OK."""

from __future__ import annotations

import ipaddress
import json
import re
import sys
from typing import TYPE_CHECKING, Callable
from urllib.parse import urlsplit

from anthropic.tools import ToolError
from anthropic.tools.browser import BetaConfirmContext, BetaURLContext

if TYPE_CHECKING:
    from .driver import PlaywrightBrowser

_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:", re.IGNORECASE)
_LOCAL_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}


def normalize_url(url: str) -> str:
    """Claude may omit the scheme ("github.com"); treat that as https."""
    url = url.strip()
    if url.lower() == "about:blank":
        return url
    if not _SCHEME.match(url) or re.match(r"^[^/:]+:\d+(/|$)", url):  # host:port has no scheme
        url = "https://" + url
    return url


def _parse_ipv4_number(part: str) -> int | None:
    """One dotted part, as browsers read it: 0x.. is hex, a leading 0 is octal, else decimal."""
    try:
        if part[:2] in ("0x", "0X"):
            return int(part[2:] or "0", 16)
        if len(part) > 1 and part.startswith("0"):
            return int(part[1:], 8)
        return int(part, 10)
    except ValueError:
        return None


def _browser_ipv4(host: str) -> ipaddress.IPv4Address | None:
    """Parse the shorthand IPv4 forms Chrome accepts (WHATWG URL host parser):
    2130706433, 0x7f000001, 0177.0.0.1, 127.1, 0x7f.1 all mean 127.0.0.1."""
    parts = host.split(".")
    if parts and parts[-1] == "":
        parts.pop()
    if not parts or len(parts) > 4 or not parts[-1] or not re.fullmatch(r"0[xX][0-9a-fA-F]*|\d+", parts[-1]):
        return None  # the last part isn't a number, so this is a hostname
    nums = [_parse_ipv4_number(p) for p in parts]
    if any(n is None for n in nums) or any(n > 255 for n in nums[:-1]):
        return None
    if nums[-1] >= 256 ** (5 - len(nums)):
        return None
    value = nums[-1]
    for i, n in enumerate(nums[:-1]):
        value += n << (8 * (3 - i))
    return ipaddress.IPv4Address(value)


def _host_ok(host: str, allowed_domains: tuple[str, ...]) -> bool:
    host = host.lower().rstrip(".")
    if not host or host in _LOCAL_NAMES or host.endswith(".localhost") or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        ip = _browser_ipv4(host)
        if ip is None and re.fullmatch(r"[0-9a-fx.]+", host) and re.search(r"\d", host.rsplit(".", 1)[-1]):
            return False  # numeric-looking but unparseable: browsers reject it, so do we
    if ip is not None and not ip.is_global:  # loopback, private, link-local (169.254.x.x), reserved...
        return False
    if allowed_domains:
        return any(host == d or host.endswith("." + d) for d in allowed_domains)
    return True


# ------------------------------------------------- the same policy, for Chrome to enforce

# IPv4 networks that aren't global (ipaddress' is_global is False), as of Python 3.13. Hard-coded
# because the list differs between Python versions; a test keeps it in step with _host_ok.
_NON_GLOBAL_V4 = (
    "0.0.0.0/8", "10.0.0.0/8", "100.64.0.0/10", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12",
    "192.0.0.0/24", "192.0.2.0/24", "192.168.0.0/16", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "240.0.0.0/4",
)
# Non-global IPv6 prefixes, as Chrome writes an IPv6 host (lower case, RFC 5952 compressed):
# ::/x (loopback, unspecified, IPv4-mapped), fc00::/7, fe80::/10 and fec0::/10, 2001::/23,
# 2001:db8::/32, 2002::/16, 64:ff9b:1::/48, 100::/64.
_NON_GLOBAL_V6 = (r"::|f[cd][0-9a-f]{2}:|fe[89a-f][0-9a-f]:|2001:(:|[0-9a-f]{1,2}:|1[0-9a-f]{2}:|db8:)"
                  r"|2002:|64:ff9b:1:|100::")  # the start of the host; its tail is [0-9a-f:.]*
_URL_HEAD = r"^[a-z][a-z0-9+.-]*://([^/?#@]*@)?"
_URL_TAIL = r"\.?(:[0-9]+)?/"


def _digits_range(a: str, b: str) -> list[str]:
    """Regex pieces matching every number from a to b, both written with the same number of digits."""
    if a == b:
        return [a]
    if len(a) == 1:
        return [f"[{a}-{b}]"]
    if a[0] == b[0]:
        return [a[0] + r for r in _digits_range(a[1:], b[1:])]
    n = len(a) - 1
    out = []
    lo_full, hi_full = a[1:] == "0" * n, b[1:] == "9" * n
    if not lo_full:
        out += [a[0] + r for r in _digits_range(a[1:], "9" * n)]
    start = int(a[0]) if lo_full else int(a[0]) + 1
    end = int(b[0]) if hi_full else int(b[0]) - 1
    if start <= end:
        out.append((str(start) if start == end else f"[{start}-{end}]") + "[0-9]" * n)
    if not hi_full:
        out += [b[0] + r for r in _digits_range("0" * n, b[1:])]
    return out


def _number_range(lo: int, hi: int) -> str:
    """A regex group matching the decimal numbers lo..hi (0 <= lo <= hi <= 255), as Chrome writes them."""
    if (lo, hi) == (0, 255):
        return "[0-9]{1,3}"
    pieces = []
    for digits in (1, 2, 3):
        a, b = max(lo, 0 if digits == 1 else 10 ** (digits - 1)), min(hi, 10 ** digits - 1)
        if a <= b:
            pieces += _digits_range(str(a), str(b))
    return pieces[0] if len(pieces) == 1 else "(" + "|".join(pieces) + ")"


def _ipv4_network_regex(cidr: str) -> str:
    net = ipaddress.IPv4Network(cidr)
    lo, hi = net.network_address.packed, net.broadcast_address.packed
    return r"\.".join(_number_range(lo[i], hi[i]) for i in range(4))


def block_conditions(allowed_domains: tuple[str, ...] = ()) -> list[dict]:
    """The URL policy as Chrome declarativeNetRequest conditions: a top-level load matching any of
    them is one is_allowed_url refuses. The extension blocks these in new tabs, so a popup's first
    request can't reach a forbidden host before the debugger is attached to it. Chrome matches
    canonical URLs, so 127.1 or 0x7f.1 arrive here as 127.0.0.1."""
    local = r"(([^/?#:@]+\.)?localhost|[^/?#:@]+\.local|localhost\.localdomain|ip6-localhost|ip6-loopback)"
    conds = [{"regexFilter": _URL_HEAD + local + _URL_TAIL}]
    conds += [{"regexFilter": _URL_HEAD + _ipv4_network_regex(c) + _URL_TAIL} for c in _NON_GLOBAL_V4]
    conds.append({"regexFilter": _URL_HEAD + r"\[(" + _NON_GLOBAL_V6 + r")[0-9a-f:.]*\]" + r"(:[0-9]+)?/"})
    if allowed_domains:
        domains = set()
        for d in allowed_domains:
            try:
                domains.add(d.strip(".").lower().encode("idna").decode("ascii"))
            except UnicodeError:
                pass  # left out: Chrome then blocks that domain too, which is only stricter
        conds.append({"excludedRequestDomains": sorted(d for d in domains if d)})
    return conds


_MALFORMED = re.compile(r"[\s\x00-\x1f\x7f\"<>{}|^`]")


MAX_URL_LENGTH = 2048


def _is_malformed(url: str) -> bool:
    """Spaces, control characters or other characters that can't be in a single URL,
    or a URL so long it's almost certainly a model glitch (runaway repetition)."""
    return len(url) > MAX_URL_LENGTH or bool(_MALFORMED.search(url.strip()))


def is_allowed_url(url: str, allowed_domains: tuple[str, ...] = ()) -> bool:
    """Only http(s) to public hosts (and about:blank). Optionally only allowlisted domains."""
    if url.lower() == "about:blank":
        return True
    if _is_malformed(url):
        return False
    try:
        parts = urlsplit(normalize_url(url).replace("\\", "/"))
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and _host_ok(parts.hostname or "", allowed_domains)


def make_url_policy(allowed_domains: tuple[str, ...]) -> Callable[[BetaURLContext, str], None]:
    def url_policy(context: BetaURLContext, url: str) -> None:
        if not is_allowed_url(url, allowed_domains):
            if _is_malformed(url):
                raise ToolError(f"Blocked: {url!r} is not a valid URL (it contains spaces or "
                                "characters a URL can't have). Check it and try again.")
            if allowed_domains:
                raise ToolError(f"Blocked: {url} is not on the allowed domains ({', '.join(allowed_domains)}).")
            raise ToolError(f"Blocked: {url} is not a public http(s) URL.")

    return url_policy


# ---------------------------------------------------------------- approvals

# Members that only look at the page.
READ_ONLY = {
    "screenshot", "zoom", "read_page", "find", "get_page_text", "list_tabs", "wait",
    "scroll", "scroll_to", "hover", "mouse_move", "switch_tab",
}
CLICKS = {"left_click", "right_click", "middle_click", "double_click", "triple_click"}

# Words on a button/link that suggest the click has real-world effects.
RISKY_WORDS = re.compile(
    r"\b(post|submit|send|publish|share|tweet|reply|comment|save|create|delete|remove|"
    r"discard|archive|close|merge|approve|confirm|accept|agree|buy|purchase|pay|checkout|"
    r"order|subscribe|unsubscribe|follow|unfollow|join|leave|invite|transfer|withdraw|"
    r"upload|sign\s?up|register|log\s?out|sign\s?out|deactivate|ban|block|report|vote|"
    r"upvote|downvote|star|unstar|fork|apply|book|reserve|donate|install|authorize|grant|update)\b",
    re.IGNORECASE,
)


def _is_search_field(focus: dict) -> bool:
    blob = f"{focus.get('kind', '')} {focus.get('name', '')}".lower()
    return "search" in blob or focus.get("kind") == "searchbox"


class Approver:
    """The `confirm` callable. Decides which calls run, and asks the user about risky ones.

    modes:
      risky  - ask before typing/submitting (outside search boxes) and before clicks on
               buttons/links whose label suggests a real effect (post, delete, pay...).
      all    - ask before every action that changes anything (only page reads run freely).
      none   - never ask. For trusted, throwaway tasks only.
    """

    def __init__(self, mode: str = "risky", ask: Callable[[str], bool] | None = None) -> None:
        if mode not in ("risky", "all", "none"):
            raise ValueError(f"unknown approval mode {mode!r}")
        self.mode = mode
        self.ask = ask or ask_terminal
        self.driver: PlaywrightBrowser | None = None
        self._granted: set[tuple[str, str, str]] = set()
        self.current: dict = {}

    def reset(self) -> None:
        """Forget approvals given so far. Call before each new task: a yes covers repeats of the
        same action within one task only, never a later task or chat."""
        self._granted.clear()
        self.current = {}

    def __call__(self, context: BetaConfirmContext) -> bool:
        name = context.member
        if self.mode == "none" or name in READ_ONLY:
            return True
        reason = self._reason(context)
        if reason is None:
            return True
        detail = json.dumps(context.input.to_dict(), ensure_ascii=True)
        key = (name, context.tab_url or "", detail)
        if key in self._granted:
            return True
        where = context.tab_url or "a tab with no URL"
        question, _, rest = reason.partition("\n")
        # The parts of this approval, for a UI that shows them as a card (the web app).
        self.current = {"question": question, "detail": rest.strip(), "tool": name, "input": detail, "page": where}
        if self.ask(f"{reason}\n    page:   {where}\n    action: {name} {detail}"):
            self._granted.add(key)
            return True
        return False

    def _reason(self, context: BetaConfirmContext) -> str | None:
        name, inp = context.member, context.input
        d = self.driver

        if self.mode == "all":
            if name in CLICKS and d is not None:
                return f"Click {d.describe_target(context.tab_id, inp.target)}?"
            return f"Run {name}?"

        # mode == "risky"
        if name in CLICKS:
            desc = d.describe_target(context.tab_id, inp.target) if d else "an unknown element"
            if not desc:  # stale ref; the driver reports it without acting
                return None
            if RISKY_WORDS.search(desc) or desc == "an unknown element":
                return f"Click {desc}?"
            return None
        if name == "type":
            focus = d.focused_element(context.tab_id) if d else {}
            if _is_search_field(focus):
                return None
            preview = inp.text if len(inp.text) <= 300 else inp.text[:300] + "..."
            return f"Type this text into {focus.get('tag', 'the page')} {focus.get('name', '')!r}?\n    text:   {preview!r}"
        if name == "form_input":
            if d and _is_search_field({"name": d.describe_target(context.tab_id, inp.target)}):
                return None
            return "Fill in a form field?"
        if name == "key":
            keys = inp.text.lower()
            if "enter" in keys or "return" in keys:
                focus = d.focused_element(context.tab_id) if d else {}
                if _is_search_field(focus) and "ctrl" not in keys and "meta" not in keys:
                    return None
                return f"Press {inp.text} (this may submit a form or send a message)?"
            return None
        if name in ("left_click_drag", "left_mouse_down", "left_mouse_up"):
            return f"Run {name}?"
        if name in ("javascript_exec", "file_upload"):
            return f"Run {name}?"
        return None  # navigate, new_tab, close_tab, hold_key...


def ask_terminal(question: str) -> bool:
    sys.stdout.write(f"\n\033[33m⚠  {question}\033[0m\n   Proceed? [y/N] ")
    sys.stdout.flush()
    try:
        answer = input().strip().lower()
    except EOFError:
        answer = ""
    return answer in ("y", "yes")
