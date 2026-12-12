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

[![browser-agent's launch video: a task typed in the terminal, Chrome reading a bug list, and an approval prompt before Post](docs/media/launch-video.gif)](https://tayyab-ilyas.github.io/browser-agent/media/browser-agent-launch.mp4)

<sub>The launch video, made with <a href="https://github.com/tayyab-ilyas/trailerkit">trailerkit</a>. The issue tracker in it is sample data. Click for the full video with sound.</sub>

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

Each run writes its log and screenshots to its own folder in
`~/.browser-agent/runs`, named by the time it started, such as
`20261211-101500`. A second run started in the same second gets
`20261211-101500-2`.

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

## Use your own Chrome (extension mode)

By default, browser-agent drives a separate browser profile. Extension mode
drives your everyday Chrome instead, where you're already signed in to your
Google account and other sites.

**Why it's needed:** since Chrome 136, Chrome refuses outside automation of
your default profile. Google sign-in also often refuses to work in automated
browsers. Extension mode avoids both problems with a small extension inside
your normal Chrome. browser-agent talks to it over a local connection, so
there's no second browser and no second profile.

### Set it up (once)

1. Run the setup command:

   ```powershell
   browser-agent --extension-setup
   ```

   It prints the folder to load the extension from (inside your
   browser-agent install, ending in `browser_agent\extension`) and a pairing
   token. The token is created the first time you run it and saved in
   `~/.browser-agent/extension-token`. Keep it private.
2. In Chrome, open `chrome://extensions`, turn on **Developer mode**, click
   **Load unpacked**, and choose the folder the setup command printed.
3. Click the browser-agent extension icon, paste the pairing token, and click
   **Save**. Chrome remembers it, so you only do this once.

To replace the token, run `browser-agent --extension-setup --new-token`, then
paste the new token into the extension. The old token stops working.

After updating browser-agent, reload the extension in `chrome://extensions`
(version 0.2.0 adds the `declarativeNetRequest` permission). Until you do,
extension-mode runs stop with a message saying so.

### Run a task

```powershell
browser-agent --browser extension "open github.com and read my notifications count"
```

Chrome must be running with the extension installed and paired. browser-agent
waits up to 60 seconds for the extension to connect. To connect right away,
click **Connect** in the extension's popup.

- You don't need `--login` in this mode: the agent uses the sites you're
  already signed in to. `--login` and `--headless` don't work with
  `--browser extension` and exit with an error.
- `--profile` is ignored, because the agent uses your own Chrome profile.
- The extension connects on local port 47661. If something else uses that
  port, pick another one with `--ext-port PORT` and set the same port in the
  extension's popup.

If the extension doesn't connect within 60 seconds, browser-agent lists what
to check: Chrome is running, the extension is installed and enabled, it's
paired, and it's using the same port.

### What the agent can and can't touch

- **Only its own tabs.** The agent works only in tabs it opens itself, kept in
  a tab group named `browser-agent`. Pop-ups opened from those tabs join the
  group. While a run is going, Chrome blocks any page the URL rules forbid
  before it loads, including a pop-up's first page, and a pop-up that lands
  on a blocked address is closed. Your other tabs are never listed, read or
  closed.
- **You'll see a debugging bar.** While the agent is working, Chrome shows
  "browser-agent started debugging this browser" at the top of the window.
  Click **Cancel** on that bar to stop the run immediately. The terminal shows
  "Stopped: you cancelled debugging in Chrome."
- **The same safety rules apply.** Approval prompts still appear in the
  terminal, and the same addresses are blocked as in the default mode.
- **No access to your cookies or storage.** The extension blocks the
  browser commands that read cookies or site storage.
- **No file uploads or downloads.** The extension refuses to upload local
  files or to change where downloads are saved.
- **Local only.** The connection accepts only your own machine and only the
  paired extension. Anything without the right token is refused.
- When a run ends, the agent lets go of its tabs but leaves them open in the
  group, so you can see what it did.

Because the agent acts as you on sites where you're signed in, read each
approval prompt carefully in this mode.

## Web app

browser-agent can also run as a chat in your browser:

```powershell
browser-agent --web
```

The terminal prints a link like `http://127.0.0.1:47670/?t=...` and opens
it. Keep the terminal open while you use the app; Ctrl+C stops it.

### What you see

- **Chat:** type a task as you would on the command line. Each step shows up
  as the agent takes it, with what it did and whether it worked. Click a step
  to see its result and screenshot. Follow-ups continue the same chat.
- **Approvals:** a risky step appears as a card with the action and why it
  was flagged. Click **Approve action** or **Deny action**, or press Y or N.
  Nothing risky happens while no one is there to answer: the card waits, and
  closing the page never counts as a yes. A follow-up asks again, as on the
  command line.
- **Blocked pages:** if the agent tries to open a page the URL rules refuse,
  the chat says so in plain words, and whether browser-agent always blocks
  that address or it just isn't on your allowed sites.
- **Live view:** the page the agent is on, its address and its tabs, updated
  after every step.
- **Stop run:** ends the run after the current step and denies any approval
  that's waiting. Steps it didn't get to show as skipped, and the chat says
  "Stopped before the agent finished."
- **Sidebar:** past runs from `~/.browser-agent/runs`, settings, and which
  browser and model are in use.

Settings work like the command-line options: browser, provider and model,
effort, when to ask, and allowed sites. Changes apply from the next task. The
API key isn't a setting: it comes from your environment or `.env`, as
described in [Authentication](#authentication), and the page never sees it.
browser-agent reads `.env` only when it starts, so after adding or changing a
key, stop it with Ctrl+C and run `browser-agent --web` again.

### Two browser choices

- **Your Chrome (extension):** the agent works in your everyday Chrome, where
  you're already signed in, in its own tab group. This needs the extension;
  until it's connected, the app shows the setup steps and your pairing token.
  See [extension mode](#use-your-own-chrome-extension-mode) for what the agent
  can and can't touch.
- **Its own browser (Chromium, Chrome or Edge):** a separate window with
  browser-agent's own profile, as on the command line. You can hide the
  window; the live view still shows what it sees.

### Security

The web app can drive your browser, so only the page browser-agent opened
can talk to it:

- It listens on 127.0.0.1 only, so other computers can't reach it.
- Each start makes a new random token, which is part of the link in the
  terminal. Opening the link stores the token in a cookie for that page and
  removes it from the address bar. Requests without that cookie are refused,
  so don't share the link while the app is running.
- Requests must come from `127.0.0.1` or `localhost` on that port, which
  stops other websites from reaching the app through DNS tricks.
- The URL blocking and approval rules are the same as on the command line.
  With **Ask before: Never** (`--approve none`), the app shows the same
  warning in the chat.

To try the interface without an API key or a browser, run
`browser-agent --web --demo`. It plays scripted runs, including an approval
and an error.

## Safety and approvals

The model can read pages and navigate on its own. Before a risky action, the
terminal shows what the model wants to do and asks:

```
⚠  <reason>
   <page and action details>
Proceed? [y/N]
```

Pressing Enter or typing anything other than `y` skips the action.

A yes covers only that action: if the agent repeats exactly the same action
on the same page later in the same task, it doesn't ask again. The next task
always asks again, including a follow-up in an interactive session or in the
web app.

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
| `--browser chrome\|chromium\|msedge\|extension` | Which browser to drive. Default `chrome`, which falls back to bundled Chromium. `extension` drives your own signed-in Chrome; see [extension mode](#use-your-own-chrome-extension-mode). |
| `--extension-setup` | Print the folder to load the Chrome extension from and its pairing token, then exit. |
| `--new-token` | With `--extension-setup`: replace the pairing token. Paste the new one into the extension. |
| `--ext-port PORT` | Local port for the extension connection. Default 47661. |
| `--provider auto\|anthropic\|openai` | Which AI drives the browser. Default `auto`: Anthropic if its key is set, otherwise OpenAI. |
| `--model MODEL` | Model ID. Default `claude-opus-5-5` for Anthropic, `gpt-6.2-astra` for OpenAI. |
| `--effort low\|medium\|high\|xhigh\|max` | How hard the model thinks per step. Default `medium`. With OpenAI, `max` is sent as `xhigh`. |
| `--max-steps N` | Browser actions per task, 1 or more. Default 60. |
| `--timeout SECONDS` | Seconds to wait for each model response before retrying, 1 or more. Default 120, with 2 retries. |
| `--profile DIR` | Browser profile folder. Default `~/.browser-agent/profile`. |
| `--runs-dir DIR` | Where logs and screenshots go. Default `~/.browser-agent/runs`. |
| `--web` | Open browser-agent as a chat in your browser, served on 127.0.0.1. See [Web app](#web-app). |
| `--web-port PORT` | Port for `--web`. Default 47670. |
| `--no-open` | With `--web`: print the link but don't open it. |
| `--demo` | With `--web`: play scripted runs with no API key and no browser, to try the interface. |
| `--version` | Show the version. |

| Environment variable | What it does |
| --- | --- |
| `ANTHROPIC_API_KEY` | Your Anthropic API key. |
| `OPENAI_API_KEY` | Your OpenAI API key. |
| `BROWSER_AGENT_HOME` | Base folder for the profile and runs. Default `~/.browser-agent`. |

## License

MIT. See [LICENSE](LICENSE).
