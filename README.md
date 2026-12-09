# browser-agent

Run browser tasks in a real Chrome window by describing them in plain English.

```powershell
browser-agent "star the repo anthropics/anthropic-sdk-python on GitHub"
```

browser-agent passes your prompt to Claude through the Anthropic Python SDK's
browser toolset (beta). A Playwright driver carries out Claude's actions in a
visible Chrome window, so you can watch each step. Before anything
consequential, it stops and asks you to approve.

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

## Authentication

browser-agent calls the Anthropic API. Authenticate in one of two ways:

- Sign in with the Anthropic CLI: `ant auth login`
- Set an API key in your environment:

  ```powershell
  $env:ANTHROPIC_API_KEY = "sk-ant-..."     # PowerShell
  export ANTHROPIC_API_KEY="sk-ant-..."     # bash/zsh
  ```

You can also put `ANTHROPIC_API_KEY=...` in a `.env` file in the project
root. `.env` is listed in `.gitignore`, so it won't be committed.

## Usage

```powershell
browser-agent "open news.ycombinator.com and summarize the top 5 stories"
browser-agent "star the repo anthropics/anthropic-sdk-python on GitHub"
browser-agent "find the cheapest nonstop flight from LHR to JFK next Friday"
browser-agent "check my GitHub notifications and list anything that mentions me"
```

Each run writes its log and screenshots to `runs/`.

## Staying logged in

browser-agent opens Chrome with its own persistent profile, kept in the
`profile/` folder. The first time a task needs a site where you aren't signed
in, log in yourself in the browser window. Cookies stay in `profile/`, so
later runs are already logged in.

- `profile/` holds live login cookies. **Never commit it or share it.** It is
  listed in `.gitignore`.
- To log out of everything, delete the `profile/` folder.
- This profile is separate from your everyday Chrome profile. browser-agent
  never reads your normal browser's cookies or passwords.

## Safety and approvals

Claude can read pages and navigate on its own. It asks before any action that
changes something or can't easily be undone, including:

- typing text into a page
- submitting a form
- posting, commenting, sending or messaging
- deleting anything
- purchases and other payments

When it reaches one of these actions, the terminal shows what it wants to do
and asks `Proceed? [y/N]`. Pressing Enter or typing anything other than `y`
skips the action. Read each prompt before you approve it: page content can
try to steer the model, and the approval step is your check on that.

Don't leave a run unattended, and don't give it tasks that involve credentials
or payment details you wouldn't type yourself.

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

<!-- TODO: command-line flags, environment variables, config -->

## License

MIT. See [LICENSE](LICENSE).
