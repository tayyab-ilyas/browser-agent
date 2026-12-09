# browser-agent

Run browser tasks in a real Chrome window by describing them in plain English.

```powershell
browser-agent "star the repo anthropics/anthropic-sdk-python on GitHub"
```

browser-agent passes your prompt to Claude through the Anthropic Python SDK's
browser toolset (beta), or to an OpenAI model if you prefer. A Playwright
driver carries out the model's actions in a visible Chrome window, so you can
watch each step. Before anything consequential, it stops and asks you to
approve.

## Install

You need Python 3.10 or newer. Google Chrome is optional: browser-agent uses
the installed Chrome by default and falls back to Playwright's bundled
Chromium.

```powershell
git clone https://github.com/tayyab-ilyas/browser-agent
cd browser-agent
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -e .
python -m playwright install chromium
```

If something goes wrong on Windows:

- **`python` is missing or opens the Microsoft Store:** create the environment
  with `py -3 -m venv .venv` instead.
- **Activation fails with "running scripts is disabled on this system":** run
  `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` once, then activate
  again. Or skip activation and run `.venv\Scripts\browser-agent` directly.

Activation lasts only for the current terminal. In a new terminal, activate
again or run `.venv\Scripts\browser-agent`.

## Authentication

browser-agent works with Anthropic (Claude) or OpenAI. You need an API key for
at least one of them:

```powershell
$env:ANTHROPIC_API_KEY = "sk-ant-..."     # PowerShell
$env:OPENAI_API_KEY = "sk-..."

export ANTHROPIC_API_KEY="sk-ant-..."     # bash/zsh
export OPENAI_API_KEY="sk-..."
```

Or put these lines in a `.env` file. browser-agent reads `.env` from the
current folder and from `~/.browser-agent/.env`. Never commit a `.env` file.

If you have Anthropic's `ant` CLI installed, you can sign in with
`ant auth login` instead of setting `ANTHROPIC_API_KEY`. Then pass
`--provider anthropic`, because `auto` only looks at the environment variables.

### Choosing a provider

`--provider` picks which AI drives the browser:

- `auto` (default) uses Anthropic if `ANTHROPIC_API_KEY` (or
  `ANTHROPIC_AUTH_TOKEN`) is set, and otherwise OpenAI if `OPENAI_API_KEY` is
  set. If neither is set, it exits with a message saying so.
- `anthropic` always uses Claude. The default model is `claude-opus-5-5`.
- `openai` always uses OpenAI. The default model is `gpt-6.2-astra`.

```powershell
browser-agent --provider openai "open news.ycombinator.com and list the top 5 stories"
```

Both providers use the same browser driver, approval prompts and URL
blocking. At startup, browser-agent prints which provider and model it's
using, and where it's writing logs:
`<provider> · <model> · logging to <dir>`.

## Usage

```powershell
browser-agent "open news.ycombinator.com and summarize the top 5 stories"
browser-agent "star the repo anthropics/anthropic-sdk-python on GitHub"
browser-agent "check my GitHub notifications and list anything that mentions me"
browser-agent --allow github.com "open my most recent pull request"
```

Run `browser-agent` without a task to start an interactive session, where you
type one task after another. `python -m browser_agent` works the same way.

Each run writes its log and screenshots to `~/.browser-agent/runs`.

## Staying logged in

browser-agent opens the browser with its own persistent profile, stored in
`~/.browser-agent/profile`. To log in to a site, run:

```powershell
browser-agent --login https://github.com/login
```

Log in by hand in the window that opens, then close the window to save the
session. Later runs are already logged in.

- The profile holds live login cookies. **Never commit it or share it.**
- To log out of everything, delete the profile folder.
- The profile is separate from your everyday Chrome profile. browser-agent
  never reads your normal browser's cookies or passwords.
- Set `BROWSER_AGENT_HOME` to move `~/.browser-agent` somewhere else, or use
  `--profile` and `--runs-dir` to change each folder on its own.

## Safety and approvals

The model can read pages and navigate on its own. Before a risky action, the
terminal shows what the model wants to do and asks:

```
⚠  <reason>
   <page and action details>
Proceed? [y/N]
```

Pressing Enter or typing anything other than `y` skips the action.

`--approve` controls when it asks:

| Mode | Asks before |
| --- | --- |
| `risky` (default) | typing or filling fields (except search boxes), pressing Enter outside a search box, and clicking buttons or links whose label suggests a real effect: post, submit, send, delete, pay, buy, merge, star, follow, subscribe, vote and similar |
| `all` | every action except reading the page |
| `none` | nothing. Use it only on sites and tasks you fully trust |

Some things are always blocked, whatever the mode:

- any URL that isn't `http` or `https` (`javascript:`, `file:`, `data:` and
  so on)
- `localhost`, private IP addresses and link-local IP addresses

Use `--allow DOMAIN` (repeatable, subdomains included) to limit a run to
specific sites.

Read each prompt before you approve it. Page content can try to steer the
model, and the approval step is your check on that. Don't leave a run
unattended, and don't give it tasks that involve credentials or payment
details you wouldn't type yourself.

## Platform rules for automated actions

Many sites restrict or ban automated activity in their terms of service.
**You are responsible for following the rules of every site you automate.**

- **Reddit** is especially strict. Automated posting, commenting, voting or
  messaging from a normal user account can get the account suspended and
  posts removed. Many subreddits also ban bot-assisted posts. Use Reddit's
  official API with a registered app for automation, and follow its
  developer terms.
- X/Twitter, LinkedIn, Facebook and Instagram all restrict automated posting
  and account activity.
- Don't use browser-agent for spam, mass messaging, fake engagement (votes,
  likes, follows or reviews), or to get around rate limits, CAPTCHAs or bans.

## Options

| Option | What it does |
| --- | --- |
| `task...` | What to do. Leave it out for an interactive session where you keep typing tasks. |
| `--login URL` | Open URL so you can log in by hand. The session is saved. |
| `--allow DOMAIN` | Only allow these domains, subdomains included. Repeatable. |
| `--approve risky\|all\|none` | When to ask before acting. Default `risky`. |
| `--headless` | Run without a visible window. |
| `--browser chrome\|chromium\|msedge` | Which browser to drive. Default `chrome`, which falls back to bundled Chromium. |
| `--provider auto\|anthropic\|openai` | Which AI drives the browser. Default `auto`: Anthropic if its key is set, otherwise OpenAI. |
| `--model MODEL` | Model ID. Default `claude-opus-5-5` for Anthropic, `gpt-6.2-astra` for OpenAI. |
| `--effort low\|medium\|high\|xhigh\|max` | How hard the model thinks per step. Default `medium`. With OpenAI, `max` is sent as `xhigh`. |
| `--max-steps N` | Browser actions per task, 1 or more. Default 60. |
| `--timeout SECONDS` | Seconds to wait for each model response before retrying, 1 or more. Default 120, with 2 retries. |
| `--profile DIR` | Browser profile folder. Default `~/.browser-agent/profile`. |
| `--runs-dir DIR` | Where logs and screenshots go. Default `~/.browser-agent/runs`. |
| `--version` | Show the version. |

| Environment variable | What it does |
| --- | --- |
| `ANTHROPIC_API_KEY` | Your Anthropic API key. |
| `OPENAI_API_KEY` | Your OpenAI API key. |
| `BROWSER_AGENT_HOME` | Base folder for the profile and runs. Default `~/.browser-agent`. |

## License

MIT. See [LICENSE](LICENSE).
