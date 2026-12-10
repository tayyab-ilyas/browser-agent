"""Command-line entry point: `browser-agent "do something on a website"`."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from anthropic.tools import ToolsetUsageError

from . import __version__
from .agent import MODEL, Agent, RunLog
from .openai_agent import OPENAI_MODEL
from .policy import Approver, make_url_policy

DEFAULT_EXT_PORT = 47661
DEFAULT_WEB_PORT = 47670  # same as web.server.DEFAULT_WEB_PORT (not imported, so --help stays light)
EXT_CONNECT_WAIT = 60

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


def _port(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a port number") from None
    if not 0 <= n <= 65535:
        raise argparse.ArgumentTypeError(f"{n} is not a port number (0-65535; 0 picks a free one)")
    return n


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


def _extension_dir() -> Path:
    return Path(__file__).resolve().parent / "extension"


def _extension_setup(token_path: Path, *, regenerate: bool, port: int) -> int:
    from .bridge import load_or_create_token

    existed = token_path.is_file()
    token = load_or_create_token(token_path, regenerate=regenerate)
    folder = _extension_dir()
    print("Set up the browser-agent Chrome extension (once):")
    print("  1. Open chrome://extensions and turn on Developer mode (top right).")
    print("  2. Click \"Load unpacked\" and choose this folder:")
    print(f"       {folder}")
    if not (folder / "manifest.json").is_file():
        print("     \033[33m(manifest.json is missing there; reinstall browser-agent)\033[0m")
    print("  3. Click the browser-agent icon, paste this pairing token and click Save:")
    print(f"       {token}")
    if regenerate and existed:
        print("     \033[33mThis is a NEW token: paste it into the extension again; the old one no longer works.\033[0m")
    print(f"  4. Run tasks with:  browser-agent --browser extension \"your task\"")
    if port != DEFAULT_EXT_PORT:
        print(f"     (and --ext-port {port}; set the same port in the extension)")
    print(f"Token file: {token_path}  (keep it private; --extension-setup --new-token replaces it)")
    return 0


def _connect_extension(token_path: Path, port: int, allowed: tuple[str, ...], log, **options):
    """Start the local bridge and wait for the extension. Returns an ExtensionBrowser or None."""
    from .bridge import Bridge, BridgeClosed, BridgeError, load_or_create_token
    from .ext_driver import ExtensionBrowser
    from .policy import block_conditions

    if not token_path.is_file():
        print("\033[31mThe extension isn't paired yet. Run `browser-agent --extension-setup` first.\033[0m")
        return None
    bridge = Bridge(load_or_create_token(token_path), port, on_log=log)
    try:
        bridge.start()
    except OSError:
        print(f"\033[31mPort {port} on 127.0.0.1 is in use (is another browser-agent running?). "
              "Close it, or pick another port with --ext-port (and set it in the extension).\033[0m")
        return None
    print(f"Waiting for the browser-agent extension on 127.0.0.1:{port} (up to {EXT_CONNECT_WAIT} s)... "
          "Make sure Chrome is open; click the extension's Connect button to connect right away.")
    try:
        connected = bridge.wait_connected(EXT_CONNECT_WAIT)
    except KeyboardInterrupt:
        connected = False
    if not connected:
        bridge.close()
        print("\033[31mThe extension didn't connect. Check that:\n"
              "  - Chrome is running and the browser-agent extension is installed and enabled\n"
              "  - it's paired: run `browser-agent --extension-setup` and paste the token into the extension\n"
              f"  - the extension uses port {port}\033[0m")
        return None
    # Chrome enforces the URL policy in new tabs itself, so a popup's first request can't reach a
    # forbidden host before the debugger (and its Fetch guard) is attached to it.
    try:
        bridge.request("rules.set", conditions=block_conditions(allowed), timeout=15)
    except (BridgeError, BridgeClosed) as e:
        bridge.close()
        hint = ("Reload the extension in chrome://extensions: it's older than this browser-agent."
                if "Unknown op" in str(e) else str(e))
        print(f"\033[31mThe extension couldn't set up its URL rules. {hint}\033[0m")
        return None
    return ExtensionBrowser(bridge, allowed_domains=allowed, on_event=log, **options)


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="browser-agent",
        description="Tell an AI (Claude or OpenAI) what to do in a web browser, in plain English.",
        epilog='examples:\n'
               '  browser-agent "open news.ycombinator.com and list the top 5 stories"\n'
               '  browser-agent --login https://github.com/login\n'
               '  browser-agent --allow github.com "star the repo anthropics/anthropic-sdk-python"\n'
               '  browser-agent            (interactive: type tasks one after another)\n'
               '  browser-agent --web      (chat in your browser)',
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
    p.add_argument("--browser", choices=["chrome", "chromium", "msedge", "extension"], default="chrome",
                   help="which browser to drive (default: chrome, falls back to chromium). "
                        "extension = your own signed-in Chrome, through the browser-agent extension")
    p.add_argument("--ext-port", type=_positive_int, default=DEFAULT_EXT_PORT,
                   help=f"local port for the extension bridge (default: {DEFAULT_EXT_PORT})")
    p.add_argument("--extension-setup", action="store_true",
                   help="print the folder to load the Chrome extension from and its pairing token, then exit")
    p.add_argument("--new-token", action="store_true",
                   help="with --extension-setup: replace the pairing token (re-pair the extension afterwards)")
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
    p.add_argument("--web", action="store_true",
                   help="open browser-agent as a chat in your browser, served on 127.0.0.1")
    p.add_argument("--web-port", metavar="PORT", type=_port, default=DEFAULT_WEB_PORT,
                   help=f"port for --web (default: {DEFAULT_WEB_PORT})")
    p.add_argument("--no-open", action="store_true", help="with --web: print the link but don't open it")
    p.add_argument("--demo", action="store_true",
                   help="with --web: play scripted runs, with no API key and no browser (for trying the UI)")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _run_web(args, *, token_path: Path, profile: Path, runs_dir: Path, allowed: tuple[str, ...]) -> int:
    from .web import server

    if args.task:
        print("\033[31m--web takes no task: type it in the chat.\033[0m")
        return 1
    if args.demo:
        from .web.demo import DemoBackend

        backend = DemoBackend()
        extra = ["Demo mode: scripted runs, no API key or browser needed."]
    else:
        from .web.session import Session

        backend = Session(
            defaults={"browser": "extension" if args.browser == "extension" else args.browser,
                      "headless": args.headless, "provider": args.provider, "model": args.model or "",
                      "effort": args.effort, "approve": args.approve, "allow": list(allowed)},
            profile=profile, runs_dir=runs_dir, token_path=token_path, ext_port=args.ext_port,
            max_steps=args.max_steps, timeout=args.timeout, home=DEFAULT_HOME,
        )
        extra = []
    return server.run(backend, port=args.web_port, open_page=not args.no_open, version=__version__, extra=extra)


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

    token_path = DEFAULT_HOME / "extension-token"
    if args.web:
        return _run_web(args, token_path=token_path, profile=profile, runs_dir=runs_dir, allowed=allowed)
    if args.demo:
        print("\033[31m--demo only works with --web.\033[0m")
        return 1
    if args.extension_setup:
        return _extension_setup(token_path, regenerate=args.new_token, port=args.ext_port)
    use_extension = args.browser == "extension"
    if use_extension:
        if args.login:
            print("\033[31m--login isn't needed with --browser extension: it uses your own Chrome, "
                  "where you're already signed in.\033[0m")
            return 1
        if args.headless:
            print("\033[31m--headless doesn't apply to --browser extension: it works in your visible Chrome.\033[0m")
            return 1
        if args.profile:
            print("\033[33mNote: --profile is ignored with --browser extension (it uses your own Chrome profile).\033[0m")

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
    dim = lambda m: print(f"\033[2m{m}\033[0m")  # noqa: E731
    if use_extension:
        browser = _connect_extension(token_path, args.ext_port, allowed, dim,
                                     url_policy=make_url_policy(allowed), confirm=approver)
        if browser is None:
            return 1
    else:
        browser = PlaywrightBrowser(
            profile_dir=profile, headless=args.headless, channel=channel, allowed_domains=allowed,
            on_event=dim, url_policy=make_url_policy(allowed), confirm=approver,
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
            approver.reset()  # an approval never carries over to the next task
            try:
                answer = agent.run(task)
            except ToolsetUsageError as e:  # e.g. debugging cancelled in Chrome, extension gone
                print(f"\n\033[33m{e}\033[0m")
                break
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
