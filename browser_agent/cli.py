"""Command-line entry point: `browser-agent "do something on a website"`."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import __version__
from .agent import MODEL, Agent, RunLog
from .openai_agent import OPENAI_MODEL
from .policy import Approver, make_url_policy

# One home for the login profile and run logs, so logins work from any folder.
DEFAULT_HOME = Path(os.environ.get("BROWSER_AGENT_HOME", Path.home() / ".browser-agent"))


def _load_dotenv(path: Path) -> None:
    """Minimal .env support: KEY=VALUE lines; existing environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().removeprefix("export ").strip()
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _pick_provider(choice: str) -> str | None:
    if choice != "auto":
        return choice
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return "anthropic"
    if os.environ.get("OPENAI_API_KEY"):
        return "openai"
    return None


_NO_KEY = {
    "anthropic": "No Anthropic credentials found. Set ANTHROPIC_API_KEY (in your environment, "
                 "./.env or ~/.browser-agent/.env), or run `ant auth login`.",
    "openai": "No OpenAI API key found. Set OPENAI_API_KEY (in your environment, "
              "./.env or ~/.browser-agent/.env).",
}


def _make_client(provider: str, timeout: float = 120.0):
    """Build the API client before the browser opens, so missing keys fail fast and cleanly.

    `timeout` is per request, in seconds. Both SDKs default to 10 minutes, so a stalled call
    could sit silently for half an hour across retries; this keeps a stall visible.
    """
    if provider == "openai":
        import openai

        try:
            return openai.OpenAI(timeout=timeout, max_retries=2)
        except openai.OpenAIError:
            return None
    import anthropic

    # The client only resolves credentials on its first request, which is after Chrome has
    # opened. Run the SDK's own lookup (env vars, ANTHROPIC_PROFILE, workload identity, the
    # `ant auth login` profile on disk) now instead; it reads files only, no network.
    if not os.environ.get("ANTHROPIC_API_KEY"):
        from anthropic.lib.credentials import default_credentials

        try:
            if default_credentials() is None:
                return None
        except anthropic.AnthropicError as e:  # a profile the user set up is broken
            print(f"\033[31mCould not load Anthropic credentials: {e}\033[0m")
            return None
    return anthropic.Anthropic(timeout=timeout, max_retries=2)


def _is_missing_credentials(e: Exception) -> bool:
    return isinstance(e, TypeError) and "Could not resolve authentication method" in str(e)


def _stdin_is_terminal() -> bool:
    """True only for a real console. On Windows, isatty() is also True for NUL (`< /dev/null`)."""
    if not sys.stdin.isatty():
        return False
    if sys.platform != "win32":
        return True
    import ctypes
    import msvcrt

    try:
        handle = msvcrt.get_osfhandle(sys.stdin.fileno())
        return bool(ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(ctypes.c_ulong())))
    except (OSError, ValueError):
        return False


def _positive_int(value: str) -> int:
    n = int(value)
    if n < 1:
        raise argparse.ArgumentTypeError(f"must be 1 or more, not {n}")
    return n


def _report_api_error(e: Exception, provider: str) -> bool:
    """Print a friendly message for API errors from the Anthropic or OpenAI SDK."""
    if _is_missing_credentials(e):
        print(f"\033[31m{_NO_KEY[provider]}\033[0m")
        return True
    root = type(e).__module__.split(".")[0]
    if root not in ("anthropic", "openai"):
        return False
    name = "Claude API" if root == "anthropic" else "OpenAI API"
    key = "ANTHROPIC_API_KEY" if root == "anthropic" else "OPENAI_API_KEY"
    kind = type(e).__name__
    if kind == "AuthenticationError":
        msg = f"The {name} rejected the key. Check {key} (env var, ./.env or ~/.browser-agent/.env)."
    elif kind == "RateLimitError":
        msg = f"Rate limited or out of quota on the {name}. Wait a moment, or check your plan and billing."
    elif kind == "APITimeoutError":
        msg = (f"The {name} did not answer in time (after retries). Try again, or raise --timeout "
               "if the model needs longer to think.")
    elif kind == "APIConnectionError":
        msg = f"Could not reach the {name}. Check your connection."
    elif hasattr(e, "status_code"):
        msg = f"{name} error {getattr(e, 'status_code', '')}: {getattr(e, 'message', e)}"
    else:
        return False
    print(f"\033[31m{msg}\033[0m")
    return True


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="browser-agent",
        description="Tell an AI (Claude or OpenAI) what to do in a web browser, in plain English.",
        epilog='examples:\n'
               '  browser-agent "open news.ycombinator.com and list the top 5 stories"\n'
               '  browser-agent --login https://github.com/login\n'
               '  browser-agent --allow github.com "star the repo anthropics/anthropic-sdk-python"\n'
               '  browser-agent            (interactive: type tasks one after another)',
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("task", nargs="*", help="what to do; omit for an interactive session")
    p.add_argument("--login", metavar="URL",
                   help="open URL so you can log in by hand; the session is saved to the profile")
    p.add_argument("--profile", type=Path, default=None,
                   help="browser profile folder that keeps logins (default: ~/.browser-agent/profile)")
    p.add_argument("--allow", metavar="DOMAIN", action="append", default=[],
                   help="only allow these domains (repeatable; subdomains included)")
    p.add_argument("--approve", choices=["risky", "all", "none"], default="risky",
                   help="when to ask before acting: risky (default) = typing, submitting, "
                        "posting, deleting, paying; all = every action; none = never ask")
    p.add_argument("--headless", action="store_true", help="run without a visible window")
    p.add_argument("--browser", choices=["chrome", "chromium", "msedge"], default="chrome",
                   help="which browser to drive (default: chrome, falls back to chromium)")
    p.add_argument("--provider", choices=["auto", "anthropic", "openai"], default="auto",
                   help="which AI drives the browser (default: auto = Anthropic if ANTHROPIC_API_KEY "
                        "is set, otherwise OpenAI if OPENAI_API_KEY is set)")
    p.add_argument("--model", default=None,
                   help=f"model id (default: {MODEL} for anthropic, {OPENAI_MODEL} for openai)")
    p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], default="medium",
                   help="how hard the model thinks per step (default: medium)")
    p.add_argument("--max-steps", type=_positive_int, default=60, help="browser actions per task (default: 60)")
    p.add_argument("--timeout", type=_positive_int, default=120,
                   help="seconds to wait for each model response before retrying (default: 120; 2 retries)")
    p.add_argument("--runs-dir", type=Path, default=None, help="where logs and screenshots go (default: ~/.browser-agent/runs)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # Windows consoles: allow ✓ ⚠ etc.
    args = _parser().parse_args(argv)
    _load_dotenv(Path.cwd() / ".env")
    _load_dotenv(DEFAULT_HOME / ".env")

    profile = (args.profile or DEFAULT_HOME / "profile").resolve()
    runs_dir = (args.runs_dir or DEFAULT_HOME / "runs").resolve()
    allowed = tuple(d.lower().strip().lstrip(".") for d in args.allow if d.strip())
    channel = None if args.browser == "chromium" else args.browser

    # Imported late so --help works even if Playwright isn't set up yet.
    from .driver import PlaywrightBrowser

    if args.login:
        print(f"Opening {args.login}. Log in, then close the browser window to save the session.")
        browser = PlaywrightBrowser(profile_dir=profile, headless=False, channel=channel,
                                    allowed_domains=allowed, on_event=print)
        try:
            browser.context.pages[0].goto(args.login)
            browser.wait_for_user()
        except KeyboardInterrupt:
            pass
        finally:
            browser.close()
        print(f"Saved. Profile: {profile}")
        return 0

    provider = _pick_provider(args.provider)
    if provider is None:
        print("\033[31mNo API key found. Set ANTHROPIC_API_KEY or OPENAI_API_KEY "
              "(in your environment, ./.env or ~/.browser-agent/.env). If you signed in with "
              "`ant auth login`, add --provider anthropic.\033[0m")
        return 1
    client = _make_client(provider, timeout=args.timeout)
    if client is None:
        print(f"\033[31m{_NO_KEY[provider]}\033[0m")
        return 1

    approver = Approver(mode=args.approve)
    if args.approve == "none":
        print("\033[33mWarning: --approve none lets the agent type, post and click anything without asking.\033[0m")
    browser = PlaywrightBrowser(
        profile_dir=profile, headless=args.headless, channel=channel, allowed_domains=allowed,
        on_event=lambda m: print(f"\033[2m{m}\033[0m"),
        url_policy=make_url_policy(allowed), confirm=approver,
    )
    approver.driver = browser
    log = RunLog(runs_dir)
    if provider == "openai":
        from .openai_agent import OpenAIAgent

        agent = OpenAIAgent(browser, model=args.model or OPENAI_MODEL, effort=args.effort,
                            max_steps=args.max_steps, run_log=log, client=client)
    else:
        agent = Agent(browser, model=args.model or MODEL, effort=args.effort,
                      max_steps=args.max_steps, run_log=log, client=client)
    print(f"\033[2m{provider} · {agent.model} · logging to {log.dir}\033[0m")

    task = " ".join(args.task).strip()
    try:
        while True:
            if not task:
                try:
                    task = input("\n\033[1mbrowser-agent>\033[0m ").strip()
                except EOFError:
                    break
                if task.lower() in ("", "exit", "quit", "q"):
                    break
            try:
                answer = agent.run(task)
            except Exception as e:  # noqa: BLE001 - API errors from either SDK
                if not _report_api_error(e, provider):
                    raise
                if type(e).__name__ == "AuthenticationError" or _is_missing_credentials(e):
                    return 1
            else:
                print(f"\n\033[32m✓\033[0m {answer}")
            if args.task:  # one-shot mode: ask for follow-ups only if run interactively
                if not _stdin_is_terminal():
                    break
                args.task = []
            task = ""
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        log.close()
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
