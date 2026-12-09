"""Command-line entry point: `browser-agent "do something on a website"`."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import anthropic

from . import __version__
from .agent import MODEL, Agent, RunLog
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


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="browser-agent",
        description="Tell Claude what to do in a web browser, in plain English.",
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
    p.add_argument("--model", default=MODEL, help=f"Claude model (default: {MODEL})")
    p.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"], default="medium",
                   help="how hard Claude thinks per step (default: medium)")
    p.add_argument("--max-steps", type=int, default=60, help="browser actions per task (default: 60)")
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

    approver = Approver(mode=args.approve)
    if args.approve == "none":
        print("\033[33mWarning: --approve none lets Claude type, post and click anything without asking.\033[0m")
    browser = PlaywrightBrowser(
        profile_dir=profile, headless=args.headless, channel=channel, allowed_domains=allowed,
        on_event=lambda m: print(f"\033[2m{m}\033[0m"),
        url_policy=make_url_policy(allowed), confirm=approver,
    )
    approver.driver = browser
    log = RunLog(runs_dir)
    agent = Agent(browser, model=args.model, effort=args.effort, max_steps=args.max_steps, run_log=log)
    print(f"\033[2mLogging to {log.dir}\033[0m")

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
            except anthropic.AuthenticationError:
                print("\033[31mNot signed in to the Claude API. Run `ant auth login`, or set ANTHROPIC_API_KEY (a .env file works too).\033[0m")
                return 1
            except anthropic.RateLimitError:
                print("\033[31mRate limited by the Claude API. Wait a moment and try again.\033[0m")
            except anthropic.APIStatusError as e:
                print(f"\033[31mClaude API error {e.status_code}: {e.message}\033[0m")
            except anthropic.APIConnectionError:
                print("\033[31mCould not reach the Claude API. Check your connection.\033[0m")
            else:
                print(f"\n\033[32m✓\033[0m {answer}")
            if args.task:  # one-shot mode: ask for follow-ups only if run interactively
                if not sys.stdin.isatty():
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
