# Web app: browser-agent as a local chat app

`browser-agent --web` starts a server on 127.0.0.1 and opens a chat in the
user's browser. It does what the CLI does: you type a task, the model plans
browser steps, the agent carries them out, and risky steps wait for your OK.
It drives either the user's own Chrome (extension mode) or the agent's own
Chromium window; the user picks in settings, as with `--browser`.

Branch: `feat/web-app` (worktree `C:\Users\moham\browser-agent-web`), based on
`fix/ext-popup-autoattach`. Work only in that worktree, never in the shared
`browser-agent` folder.

## What it must feel like

- **Instant.** Each step shows up the moment it starts, then turns to ok or an
  error. The live view shows the page after every step. No spinner without words.
- **In control.** One Stop button that ends the run within a step. Approvals are
  a card in the chat: the action, why it was flagged, Approve / Deny, and the
  keys Y / N. Nothing risky happens while the tab is closed: an approval with no
  one to answer it waits, and a closed page never counts as yes.
- **Honest.** Errors say what happened and what to do (no key, extension not
  connected, page blocked by the URL rules, API errors), in plain words.
- **Good to look at.** The website's look (dark ground, sage accent, the same
  fonts), one system, calm motion. Works from 1024 wide up; usable at 390.

## Layout

```
+------------+-----------------------------------+------------------------+
| sidebar    | chat                              | live browser           |
|            |                                   |                        |
| + New chat | you: compare the price of ...     | [tab][tab]             |
|            |   step 1  navigate  shop-a.com  ✓ | url: shop-a.com/...    |
| Today      |   step 2  find      price      ✓  | +--------------------+ |
|  - Compare | narration in muted text           | |  latest frame      | |
|  - RSVP    | ! Click "Submit"?  [Deny][Approve]| |                    | |
|            | answer, with a copy button        | +--------------------+ |
| Settings   | [ message ................ ][Send]| step 2 · 3 s ago       |
| status     |                     (Stop while running)                   |
+------------+-----------------------------------+------------------------+
```

- Sidebar: new chat, past runs (from `~/.browser-agent/runs`), settings, and a
  status line: browser (extension connected / own Chromium), provider · model.
- Chat: user messages; a run's steps as a compact timeline (number, tool,
  target, state; click to expand the result text and its screenshot);
  narration; approval cards; the final answer.
- Live view: the latest frame of the agent's active tab, its URL and title,
  the agent's tabs. It updates after every step and when asked (a refresh
  button). Below 1280 wide it folds into a toggle above the composer.
- Settings (a sheet): browser (extension, chromium, chrome, msedge), headless
  for own browsers, provider and model, effort, approvals (risky / all /
  none, with the CLI's warning for none), allowed domains.
- Empty states: no API key (where to put it), extension not connected (the
  setup steps, the token with a copy button, the screenshots from the
  website), first chat (three example tasks to click).

## Architecture

```
browser (UI)  <-- WebSocket (JSON) -->  server.py  -->  Session (one worker thread)
                                                         |- Agent / OpenAIAgent (events, stop)
                                                         |- PlaywrightBrowser or ExtensionBrowser
                                                         '- Approver(ask = wait for the UI)
```

- `browser_agent/agent.py`, `openai_agent.py`: report progress as structured
  events through `on_event(dict)` instead of ANSI text. The CLI renders them
  as today. `stop()` ends a run between steps (checked before each API call
  and each tool call).
- `browser_agent/session.py`: owns the browser, agent and approver. One worker
  thread runs everything that touches the browser (Playwright's sync API must
  stay on one thread): tasks, frames, tab lists. The approver's `ask` posts an
  approval and blocks on its answer; Stop or a new chat answers "deny".
  Changing the browser or provider in settings rebuilds the session between runs.
- `browser_agent/web/server.py`: one port (default 47670) on 127.0.0.1, using
  the `websockets` package already in the dependencies (its `process_request`
  serves the static files), so no new dependency.
- `browser_agent/web/static/`: `index.html`, `app.css`, `app.js` (plain ES
  modules, no build step, no framework), shipped as package data.
- `browser_agent/web/demo.py`: a fake session that plays scripted runs (steps,
  frames, an approval, an error) with no API key and no browser, for building
  and testing the UI: `browser-agent --web --demo`.

## Security

The server can drive the user's browser, so only the page it opened may talk
to it.
- Binds 127.0.0.1 only. A random token (32 bytes) is made per start; the
  terminal prints `http://127.0.0.1:47670/?t=<token>` and opens it.
- `GET /?t=<token>` sets `ba_session=<token>` (HttpOnly, SameSite=Strict,
  Path=/) and redirects to `/`, so the token leaves the address bar. Every
  other request needs the cookie; without it the page says to open the link
  the terminal printed.
- Every request must have `Host` equal to `127.0.0.1:<port>` or
  `localhost:<port>` (DNS rebinding). The WebSocket handshake must also have
  `Origin` equal to that origin.
- API keys stay in the server's environment; the page never sees them.
- The URL policy, the Chrome block rules and the approval rules are the CLI's,
  unchanged. `--approve none` shows the same warning, in the chat.

## Protocol (one WebSocket at `/ws`, JSON messages with a `type`)

Every chat item has an `id`. On connect the server sends the whole current
chat, so a reload or a second tab picks up where things are.

Client to server:

| type | fields | meaning |
|---|---|---|
| `task.send` | `text` | Run a task (or a follow-up in the same chat). Refused while a run is going. |
| `task.stop` | | Stop the run after the current step. Pending approvals are denied. |
| `approval.answer` | `id`, `approve` (bool) | Answer an approval card. |
| `settings.set` | `settings` (partial) | Change settings; applied between runs. |
| `chat.new` | | Start a new chat (new agent conversation; the browser stays). |
| `history.get` | `id` | Load a past run (read-only). |
| `frame.request` | | Send a fresh frame of the active tab now. |

Settings (the same keys in `hello.settings`, `settings` and `settings.set`):
`browser` (`extension`, `chromium`, `chrome`, `msedge`), `headless` (bool),
`provider` (`auto`, `anthropic`, `openai`), `model` (string, empty = default),
`effort` (`low` ... `max`), `approve` (`risky`, `all`, `none`), `allow`
(list of domains).

`options`: `{browsers, providers, models: {anthropic: [...], openai: [...]},
efforts}`. Each entry is a string or `{id, label}`. `providers` lists only
providers with a key; empty means no API key (show the API-key state: keys
come from `ANTHROPIC_API_KEY` / `OPENAI_API_KEY`, the environment, `./.env`
or `~/.browser-agent/.env`, as for the CLI).

Server to client:

| type | fields | meaning |
|---|---|---|
| `hello` | `version`, `settings`, `options`, `status`, `status_detail`, `chat` (`{id, items}`), `history`, `tabs`, `frame`, `extension` | Full state, on connect and after `chat.new`. |
| `settings` | `settings`, `options` | Settings changed. |
| `extension` | `connected`, `token`, `folder`, `port` | Extension mode: pairing state for the setup card, sent when it connects or drops. The token is the CLI's pairing token; it never leaves 127.0.0.1. |
| `history.run` | `id`, `title`, `started`, `items` | Reply to `history.get`: a past run as chat items, shown read-only. |
| `status` | `status`, `detail` | `idle`, `starting` (opening the browser / waiting for the extension), `running`, `approval`, `stopping`, `error`. |
| `item` | `item` | A new chat item (below). |
| `item.update` | `id`, `patch` | A change to an item (a step finished, an approval answered). |
| `frame` | `image` (data URL, JPEG; the demo sends SVG), `url`, `title`, `tab_id`, `step` | The active tab after every browser step, and on `frame.request`. |
| `tabs` | `tabs` (`[{tab_id, title, url, active}]`) | The agent's tabs. |
| `history` | `runs` (`[{id, title, started, steps}]`) | Past runs, newest first. |
| `notice` | `level` (`info`, `warn`, `error`), `text`, `action` (optional: `extension-setup`, `api-key`, `settings`) | Something the user should know, not tied to a step. |

Chat items:

| kind | fields |
|---|---|
| `user` | `text` |
| `narration` | `text` (the model's words between steps) |
| `step` | `n`, `tool`, `summary`, `state` (`running`, `ok`, `error`, `skipped`), `error`, `result` (text, cut to 2000), `frame` (data URL, when the step returned a screenshot) |
| `approval` | `question` (for example `Click button "Submit"?`), `reason`, `tool`, `target` (for example `left_click`, `button "Submit"`; may be empty), `state` (`pending`, `approved`, `denied`) |
| `answer` | `text` (the final reply), `stopped` (bool) |
| `notice` | as the `notice` message |

## Backend interface (server side)

`browser_agent.web.server.start(backend, port=0, open_browser=False)` starts
the server in background threads and returns it: `.port`, `.token`, `.url`,
`.hub`, `.stop()`. `run(...)` is the same plus printing the link and serving
until Ctrl+C (the CLI uses it).

A backend (the real `Session`, `web/demo.py`, or a test fake) is any object with:
- `attach(hub)`: called once, before any page connects. Keep the hub.
- `handle(msg)`: every client message, as a dict with a `type`, on the
  socket's thread. Return quickly; long work goes to the backend's own thread.
- `close()`: the server is stopping.

The backend talks back only through the `Hub`: `add(kind, **fields) -> id`,
`update(id, **patch)`, `get(id)`, `set_status(status, detail)`,
`set_frame(frame)`, `set_tabs(tabs)`, `set_history(runs)`,
`set_settings(settings, options)`, `set_extension(info)`,
`notice(text, level, action, in_chat=False)`, `new_chat()`, and
`send(msg)` for anything else (for example `history.run`). The hub keeps the
state for `hello` and sends every change to every open page.

## Who does what

| part | files | owner |
|---|---|---|
| Events, stop, session, server, `--web`, demo backend, this doc | `agent.py`, `openai_agent.py`, `session.py`, `web/server.py`, `web/demo.py`, `cli.py`, `pyproject.toml` | Website extension functionality mention (b8dc71) |
| The UI: layout, components, motion, states, both sizes | `browser_agent/web/static/*` (all words in `static/copy.js`) | browser-agent-8d |
| Words: UI copy, empty states, errors, README section, `--help` | `static/copy.js` (with 8d), `README.md` web section | browser-agent-56 |
| Tests and review: server security, protocol, UI end to end against `--demo` and a fake agent | `tests/` (web tests) | Resume previous session |

Ask the owner before editing someone else's files. Commit on `feat/web-app`
in the worktree; small commits, owner's files only. Nobody pushes until the
user says so.

## Milestones

1. **Contract:** this doc, plus `--web --demo` serving the static folder and
   playing a scripted run. The UI and the tests can start from here.
2. **Real backend:** events and stop in both agents, `Session`, approvals over
   the socket, frames, settings, both browsers. The UI v1 against the demo.
3. **Together:** the UI on the real backend; copy pass; tests for security,
   protocol and a full run against a fake model.
4. **Finish:** the design gate at 1440, 1024 and 390, a real run in extension
   mode and in own-Chromium mode, README, one PR.
