# Web app copy

Every word the web app shows, in one place. The UI reads its strings from
`browser_agent/web/static/copy.js` (owned by browser-agent-8d, keyed by place:
`sidebar.*`, `composer.*`, `status.*` and so on). This is the source for those
strings. Copy owner: browser-agent-56, who edits `copy.js` directly.

Limits from the layout:

- Sidebar status lines fit about 28 characters.
- Buttons are a verb plus an object ("Send task", not "Send").
- The approval card shows the server's question word for word; only its
  reason line and buttons are ours.

Voice: the README's. Plain, short, second person, no exclamation marks, no
"oops". Say what happened, then what to do. Sentence case everywhere,
including buttons. `{curly}` marks a value the UI fills in. `code` marks text
shown in a monospace font.

## Sidebar

| where | text |
|---|---|
| New chat button | Start new chat |
| History heading, runs from today | Today |
| History heading, runs from yesterday | Yesterday |
| History heading, older runs | Earlier |
| Past run, hover hint | Open this run (read only) |
| No past runs yet | Your runs show up here. |
| Settings button | Open settings |
| Status, extension connected | Your Chrome · connected |
| Status, extension waiting | Your Chrome · not connected |
| Status, own browser | Own {browser} window |
| Status, own browser headless | Own {browser} · headless |
| Status, second line | {provider} · {model} |

`{browser}` is Chrome, Chromium or Edge. `{provider}` is Claude or OpenAI.
All fit in 28 characters with the default models; if a model ID is longer,
cut it at the end with an ellipsis.

## Status line (above the composer)

One line, muted. It names the step, never just spins.

| status | text |
|---|---|
| `idle` | (nothing) |
| `starting`, own browser | Opening the browser… |
| `starting`, extension | Waiting for the extension… |
| `running`, before the first step | Thinking… |
| `running`, during a step | Step {n} · {tool} {target} |
| `running`, between steps | Thinking about step {n}… |
| `approval` | Waiting for your OK |
| `stopping` | Stopping after this step… |
| `error` | {detail} |

## Composer

| where | text |
|---|---|
| Placeholder, new chat | What should the agent do? |
| Placeholder, follow-up | Follow-up or new task |
| Placeholder, past run open | (unused: the composer is hidden on past runs; the banner's Back to current chat button takes its place) |
| Send button | Send task |
| Stop button | Stop run |
| Send while a run is going (tooltip) | Wait for this run to finish, or stop it. |
| Hint under the box | Enter to send · Shift+Enter for a new line |

## Empty states

### First chat

> **What should the agent do?**
>
> Describe a task in plain English. The agent works in a browser you can
> watch, and asks before anything risky.

Three example tasks, as clickable cards. A click fills the composer; it
doesn't send.

1. Open news.ycombinator.com and list the top 5 stories
2. Find the latest release of python on github.com and summarize what changed
3. Compare the prices of the top 3 results for "usb-c hub" on amazon.com

### No API key

Shown in place of the first chat when `options` lists no provider.

> **Add an API key to start**
>
> browser-agent needs a key for Claude or OpenAI. Add one line to
> `~/.browser-agent/.env`:
>
> `ANTHROPIC_API_KEY=sk-ant-...`
> or
> `OPENAI_API_KEY=sk-...`
>
> Then stop browser-agent in the terminal (Ctrl+C) and run
> `browser-agent --web` again. The key stays on your computer; this page
> never sees it.
>
> Signed in with `ant auth login`? Run `browser-agent --web --provider anthropic`.

Button: Copy key line (copies `ANTHROPIC_API_KEY=`). After copying: Copied

### Extension not connected

Shown when the browser setting is "Your Chrome" and the extension hasn't
connected.

> **Connect your Chrome**
>
> To work in your own Chrome, where you're already signed in, add the
> browser-agent extension. You do this once.
>
> 1. Open `chrome://extensions` and turn on **Developer mode** (top right).
> 2. Click **Load unpacked** and choose this folder:
>    `{extension_folder}` [Copy folder]
> 3. Click the browser-agent icon in the toolbar, paste this pairing token
>    and click **Save**:
>    `{token}` [Copy token]
>
> This page connects as soon as the extension does.
>
> Already set up? Check that Chrome is open and the extension is turned on,
> or click **Connect** in the extension's popup.

Secondary button: Use own browser (switches the browser setting to
Chromium). Hint next to it: Opens a separate window instead of your Chrome.

Token hint, small: Keep the token private. Anyone with it can pair an
extension with this browser-agent.

If the extension is older than the CLI (`rules.set` fails with "Unknown op"):

> **Reload the extension**
>
> The extension is older than this browser-agent. Open `chrome://extensions`
> and click the reload icon on browser-agent.

## Chat

| where | text |
|---|---|
| Step states (screen readers; the UI shows icons) | running · done · failed · skipped |
| Step, click to expand (tooltip) | Show the result |
| Step, expanded, no text result | No text result. |
| Step, result cut to 2000 characters | (cut to 2,000 characters; the full text is in the run log) |
| Step skipped because you denied it | Skipped: you said no. |
| Step skipped by a stop | Skipped: the run was stopped. |
| Answer, copy button | Copy answer |
| Answer, after copying | Copied |
| Answer when stopped | Stopped. Here's how far it got: |
| Answer when stopped with nothing to say | Stopped before the agent finished. |

The stop wording is the UI's (`answer.stopped`, `answer.stoppedEmpty` in
`copy.js`). The server sends a stopped answer with no text and no notice.
| Past run banner | Past run from {date}. Read only. |

## Approval card

```
!  {why}
   {question}                      <- the server's text, word for word
   {page_title} · {host}
   [Deny action  N]  [Approve action  Y]
```

`{why}` is ours, picked by the action's tool:

| action | why |
|---|---|
| click (risky mode) | This click may post, send, buy or delete something. |
| click whose target couldn't be read | browser-agent can't tell what this click does. |
| type | This types into the page. |
| form_input | This fills in a form. |
| key with Enter | Enter may submit a form or send a message. |
| left_click_drag, left_mouse_down, left_mouse_up | This drags or holds the mouse on the page. |
| javascript_exec | This runs a script on the page. |
| file_upload | This uploads a file from your computer. |
| any action with "Ask before: Every action" | You asked to approve every action. |

The question for `type` has a second line with the text to be typed; show it
in a monospace block under the question.

| where | text |
|---|---|
| Deny button | Deny action |
| Approve button | Approve action |
| Key hint | Y to approve · N to deny |
| After approving | Approved |
| After denying | Denied |
| Denied by Stop | Denied: the run was stopped. |
| Denied by New chat | Denied: you started a new chat. |
| Tab title while waiting | (1) Waiting for your OK · browser-agent |

Footnote under the first approval card of a chat, muted:

> Read what the agent wants to do before you approve. Pages can try to steer
> it, and this is your check.

## Settings

Sheet title: Settings. Footer: Changes apply from the next task.

| setting | label | options | hint |
|---|---|---|---|
| browser | Browser | Your Chrome (extension) · Chromium · Chrome · Edge | Your Chrome uses your own signed-in browser. The others open a separate window with their own profile. |
| headless | Hide the browser window | on / off | Only for Chromium, Chrome and Edge. You won't be able to watch, except in the live view here. |
| provider | AI provider | Claude (Anthropic) · OpenAI | Only providers with a key are listed. |
| model | Model | {models} | |
| effort | Effort | Low · Medium · High · Extra high · Max | How hard the model thinks per step. Higher is slower and costs more. |
| approve | Ask before | Risky actions · Every action · Never | Risky: typing, submitting, posting, deleting, paying and similar. |
| allowed | Allowed sites | (text field, placeholder: `github.com, news.ycombinator.com`) | Leave empty to allow any public site. Subdomains are included. |

Warning shown under "Ask before" when "Never" is picked, and as a notice in
the chat at the start of each run with it:

> **The agent won't ask before anything.** It can type, post and click
> anything without asking. Use this only on sites and tasks you fully trust.

Disabled option tooltips:

| when | text |
|---|---|
| headless with Your Chrome | Your Chrome is always visible. |
| a provider without a key | No key for {provider}. Add {key_var} to `~/.browser-agent/.env` and restart. |
| any setting during a run | Applies after this run. |

## Live view

| where | text |
|---|---|
| Panel title | Browser |
| Toggle (below 1280 wide), closed | Show browser |
| Toggle, open | Hide browser |
| Refresh button (tooltip) | Refresh view |
| Under the frame | Step {n} · {ago} |
| `{ago}` | just now · {s} s ago · {m} min ago |
| No frame yet | The page shows up here after the first step. |
| Headless note | The browser window is hidden. This is what it sees. |
| Frame alt text | Screenshot of {title} |

## Notices and errors

Each is a `notice` item in the chat, or a banner when no run is going. Red
for `error`, amber for `warn`. Where there's an `action`, it's a button.

### API errors

`{api}` is "Claude API" or "OpenAI API". `{key_var}` is `ANTHROPIC_API_KEY` or
`OPENAI_API_KEY`.

| when | level | text | action button |
|---|---|---|---|
| key rejected | error | The {api} rejected the key. Check {key_var} in your environment, `./.env` or `~/.browser-agent/.env`, then restart. | Show key setup (`api-key`) |
| rate limit or quota | error | The {api} is rate limiting you, or you're out of quota. Wait a moment and try again, or check your plan and billing. | |
| timeout | error | The {api} didn't answer in time, even after retries. Try again. If the model needs longer to think, restart with a higher `--timeout`. | |
| can't connect | error | Couldn't reach the {api}. Check your connection and try again. | |
| other status | error | {api} error {status}: {message} | |
| no key at all | error | No API key found. | Show key setup (`api-key`) |

### Browser and extension

| when | level | text | action button |
|---|---|---|---|
| extension didn't connect in time | error | The extension didn't connect. Check that Chrome is open, the browser-agent extension is turned on, it's paired, and it uses port {port}. | Set up extension (`extension-setup`) |
| extension not paired | error | The extension isn't paired yet. | Set up extension (`extension-setup`) |
| extension gone during a run | error | Lost the connection to the extension, so the run stopped. Your tabs are still open in the browser-agent group. Check that Chrome is open, then send the task again. | Set up extension (`extension-setup`) |
| debugging cancelled in Chrome | warn | Stopped: you cancelled debugging in Chrome. | |
| extension too old | error | The extension is older than this browser-agent. Reload it in `chrome://extensions`. | |
| extension port in use | error | Port {port} is in use. Is another browser-agent running? Close it, or restart with `--ext-port` and set the same port in the extension. | |
| own browser closed | error | The browser window was closed, so the run stopped. Send a task to open it again. | |
| own browser failed to start | error | Couldn't open {browser}. {detail} | Open settings (`settings`) |

### URL rules

| when | level | text |
|---|---|---|
| navigation blocked | warn | Blocked {url}: it isn't on your allowed sites. |
| blocked by the always-on rules | warn | Blocked {url}: browser-agent never opens local, private or non-web addresses. |
| popup closed, local, private or non-web address | warn | Closed a pop-up that opened {url}: browser-agent never opens local, private or non-web addresses. |
| popup closed, any other address | warn | Closed a pop-up that opened {url}: it isn't on your allowed sites. |

The always-on rule covers `localhost`, private and link-local IPs, and any
scheme other than `http` and `https`.

For pop-ups closed by Chrome's rules the server can't tell which check failed,
so it picks the wording from the address itself.

### Runs

| when | level | text |
|---|---|---|
| step limit reached | warn | Stopped after {n} steps, the most for one task. Send "continue" to keep going. |
| task sent while a run is going | info | A task is already running. Wait for it to finish, or stop it. |
| new chat while a run is going | info | The run was stopped so a new chat could start. |
| settings changed | info | Settings saved. They apply from the next task. |

### Connection to this page's server

| when | text |
|---|---|
| socket lost | Lost the connection to browser-agent. Reconnecting… |
| reconnected | Reconnected. |
| server gone | browser-agent isn't running. Start it again with `browser-agent --web`. |
| no session cookie (server's page) | Open the link browser-agent printed in the terminal. This page only works from that link. |
| wrong host (server's page) | browser-agent only answers on 127.0.0.1. |

## Terminal output of `--web`

```
browser-agent web app: http://127.0.0.1:{port}/?t={token}
Opening it in your browser. Keep this window open; Ctrl+C stops it.
```

With `--no-open`, the second line is: `Open that link in your browser. Keep this window open; Ctrl+C stops it.`

With `--demo`, add a third line: `Demo mode: scripted runs, no API key or browser needed.`

## --help

```
--web            open browser-agent as a chat in your browser, served on 127.0.0.1
--web-port PORT  port for --web (default: 47670)
--no-open        with --web: print the link but don't open it
--demo           with --web: play scripted runs, with no API key and no browser (for trying the UI)
```
