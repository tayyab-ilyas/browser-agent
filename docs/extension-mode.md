# Extension mode: drive the user's own Chrome

Status: design, agreed before code. Owner of this doc: moham-a5 (git lead).

## Why

Chrome 136+ ignores `--remote-debugging-port` on the default user-data dir, so
Playwright can never attach to the user's everyday profile (with their Google
account and logins). A separate automation profile is also fragile: Google
often refuses sign-in in automated browsers, and `--login` looks frozen.

Extension mode runs a small MV3 extension inside the user's normal Chrome. The
CLI talks to it over a local WebSocket. No second browser, no second profile.

```
browser-agent (Python)                      user's Chrome
  agent loop -> ExtensionBrowser  <--ws-->  extension service worker
                (same toolset API as          chrome.debugger (CDP 1.3)
                 PlaywrightBrowser)           chrome.tabs / chrome.tabGroups
```

Usage: `browser-agent --browser extension "task"`. The default stays
Playwright, so nothing existing breaks.

## Ownership

| Part | Path | Owner |
|---|---|---|
| Extension (manifest, service worker, popup) | `browser_agent/extension/` | browser-agent-64 |
| WebSocket bridge + `ExtensionBrowser` driver + CLI flags | `browser_agent/bridge.py`, `browser_agent/ext_driver.py`, `browser_agent/cli.py` | moham-d5 |
| `pyproject.toml` (dependency, package-data), README section | `pyproject.toml`, `README.md` | moham-46 |
| Website mention, once it works end to end | `website/` | moham-88 |
| This spec, commits, pushes, PR | `docs/`, git | moham-a5 |

No one runs git. Send moham-a5 the file list and a commit message.
Changes to this protocol go through moham-a5 so both sides stay in sync.

## Safety rules (both sides enforce)

1. **Agent tabs only.** The agent works only in tabs it opened itself, kept in
   a tab group titled `browser-agent`. Popups opened from an agent tab join
   the group, detected **only** via `chrome.webNavigation.onCreatedNavigationTarget`
   whose `sourceTabId` is an agent tab (fires for links and `window.open`,
   not for Ctrl+T or the user's own new tabs). `openerTabId` alone is not
   enough: Chrome sets it on tabs the user opens while an agent tab is
   active. Needs the `webNavigation` permission. The CLI never adopts a tab
   that only appears in `tabs.list`. The user's other tabs are
   never listed, read, attached to or closed.
2. **Pairing token.** The CLI generates a random token (32+ bytes, urlsafe) and
   stores it in `~/.browser-agent/extension-token`. The user pastes it into the
   extension popup once, and it is kept in `chrome.storage.local`. The server
   closes any connection whose first message isn't a `hello` with the right
   token (compare with `hmac.compare_digest`).
3. **Localhost only.** The server binds to `127.0.0.1`, port 47661 by default
   (`--ext-port`). It rejects a handshake whose `Origin` isn't
   `chrome-extension://...`.
4. **The existing URL policy and approval gates apply unchanged.** Top-level
   navigations are checked in Python with `is_allowed_url` through CDP
   `Fetch.requestPaused`. Approvals stay in the terminal.
   A popup's first request starts before the debugger can attach to it, and
   CDP's `Target.setAutoAttach` doesn't reach popups through `chrome.debugger`
   (tested: `window.open`, `rel=opener`, `noopener` and `target=_blank` all
   went straight out). So while a run is connected, Chrome enforces the same
   policy itself: on connecting, the CLI sends it with `rules.set`, as
   `declarativeNetRequest` conditions built in Python (`policy.block_conditions`),
   and the extension blocks matching top-level loads with session rules.
   Needs the `declarativeNetRequest` permission (block rules need no host
   access). The rules apply to every tab except the user's: the tabs that
   existed when `rules.set` arrived, new tabs opened from the user's own tabs,
   browser pages (Ctrl+T) and any new tab that isn't a navigation target
   within 3 s. A new tab counts as a possible popup until then, so an agent
   popup is never exempt; if one of the user's new tabs was blocked in that
   moment, it is loaded again once it is known to be theirs. The rules are
   removed when the CLI disconnects, and when the service worker starts.
5. **The user can stop it.** Clicking Cancel on Chrome's "browser-agent started
   debugging this browser" bar detaches the debugger. The extension reports
   `debugger.detached`, and the CLI ends the run cleanly.
6. When a run ends, the extension detaches the debugger from every agent tab.
   It leaves the tabs open in the group, so the user can see what happened.

## Transport

- WebSocket, JSON text frames, one server (CLI) to one client (extension).
- The extension's service worker connects to `ws://127.0.0.1:<port>/`. When no
  CLI is running, it retries with `chrome.alarms` every 30 s and on popup
  "Connect". While connected, socket traffic keeps the MV3 worker alive
  (Chrome 116+). The server sends `{"op":"ping"}` every 20 s.
- Python side: the `websockets` package (sync server API). Check the current
  docs before writing it.

### Messages

Request (CLI -> extension): `{"id": 7, "op": "...", ...args}`
Response: `{"id": 7, "ok": true, "result": {...}}` or
`{"id": 7, "ok": false, "error": "message"}`
Event (extension -> CLI, no id): `{"event": "...", ...}`

The first message from the extension: `{"op": "hello", "token": "...", "version": "0.1.0", "chrome": "<UA version>"}`.
The server replies `{"op": "welcome"}` or closes with code 4001.

### Ops (CLI -> extension)

| op | args | result |
|---|---|---|
| `ping` | none | `{}` |
| `tabs.create` | `url`, `active` (bool) | `{tabId}`. Opens `about:blank` in the `browser-agent` group (creating the group if needed), attaches the debugger, enables `Page`, `Runtime` and `Fetch` (Document requests only), then starts navigating to `url` **without awaiting** `Page.navigate` and replies `{tabId}` immediately. The first load therefore arrives as a `Fetch.requestPaused` that the CLI must answer; awaiting it would deadlock. |
| `tabs.list` | none | `{tabs: [{tabId, url, title, active}]}`, agent tabs only |
| `tabs.activate` | `tabId` | `{}`. Focuses the tab and its window. |
| `tabs.close` | `tabId` | `{}` |
| `cdp` | `tabId`, `method`, `params` | the CDP result. Refused unless `tabId` is an agent tab. |
| `rules.set` | `conditions` (list of `declarativeNetRequest` conditions using only `regexFilter`, `requestDomains`, `excludedRequestDomains`; at most 50) | `{rules}`. Replaces the URL block rules (see safety rule 4). Sent once, right after connecting; the CLI ends the run if it fails, which includes an extension too old to know the op ("reload the extension"). Fails if Chrome refuses a rule, e.g. a regex over its 2 KB compiled limit. |
| `end` | none | `{}`. Detaches from all agent tabs. |

The extension refuses `cdp` methods outside an allowlist: `Page.*`, `Runtime.evaluate`,
`Runtime.callFunctionOn`, `Input.*`, `DOM.*`, `Fetch.continueRequest`,
`Fetch.failRequest`, `Emulation.setFocusEmulationEnabled`. This blocks
`Network.getAllCookies`, `Storage.*`, `Target.*` and similar. Within the
allowlist, `DOM.setFileInputFiles` (local file upload) and
`Page.setDownloadBehavior` (disk writes) are also refused; Playwright mode
can't do either.

### Events (extension -> CLI)

| event | fields |
|---|---|
| `tab.created` | `tabId`, `openerTabId`, `url`, `currentUrl`. Only for popups from agent tabs, which the extension auto-groups and attaches. `url` is the URL the popup opened with and is often `""` for `window.open` popups (`pendingUrl` isn't set yet); `currentUrl` is read again after attaching, so it catches a redirect that ran before Fetch was enabled. The popup's first navigation may have run unguarded, so the CLI checks both (ignoring `""` and `about:blank`) and closes the popup if the policy refuses either; until a URL passes, it keeps checking `tab.updated`. The tab's live URL still comes from `tab.updated` and `Fetch.requestPaused`. |
| `tab.removed` | `tabId` |
| `tab.updated` | `tabId`, `url`, `title`, `status` |
| `cdp.event` | `tabId`, `method`, `params`. Forwards `Page.javascriptDialogOpening`, `Page.loadEventFired`, `Page.frameNavigated`, `Fetch.requestPaused`. |
| `debugger.detached` | `tabId`, `reason`. A reason of `canceled_by_user` means stop the run. |

## Python driver

`ExtensionBrowser(BetaAbstractBrowserToolset20260801)` in `ext_driver.py`
implements the same methods as `PlaywrightBrowser`, using CDP over the bridge:
- `navigate`: `Page.navigate`, then wait for `Page.loadEventFired` (with a timeout).
- `screenshot` / `zoom`: `Page.captureScreenshot` (with `clip` for zoom).
- clicks, drag and hover: `Input.dispatchMouseEvent`.
- `type`: `Input.insertText`. `key` / `hold_key`: `Input.dispatchKeyEvent`.
- `read_page`, `find`, `get_page_text`, `form_input` and the `data-ba-ref` refs:
  inject the existing `page_reader.js` with `Runtime.evaluate`.
- Dialogs: auto-dismiss as `PlaywrightBrowser._on_dialog` does, through
  `Page.handleJavaScriptDialog`.
- URL guard: on `Fetch.requestPaused` for a top-level Document request, call
  `is_allowed_url`, then `Fetch.continueRequest` or
  `Fetch.failRequest(BlockedByClient)` and add `BetaNavigationRefused`.
- Redirects: the `Request` stage does not pause redirect hops, so the
  extension enables Fetch with **both** patterns,
  `{resourceType: "Document", requestStage: "Request"}` and
  `{resourceType: "Document", requestStage: "Response"}`. At the Response
  stage, a 3xx is checked against its `Location` (resolved against the
  request URL) and failed or continued; any other status is continued at once.

Share key mapping and other helpers with `driver.py` instead of copying them.
The viewport is the user's real window: report its size, and don't emulate a
different one.

## CLI

- `--browser extension`: use `ExtensionBrowser`. It waits up to 60 s for the
  extension to connect and says how to install or pair it if it doesn't.
  `--login` and `--headless` are refused in this mode; `--profile` is ignored.
- `--ext-port N`: bridge port (default 47661); set the same port in the popup.
- `--extension-setup [--new-token]`: prints the folder to "Load unpacked"
  from, plus the pairing token (created if missing; replaced with `--new-token`).
- `--login` does not apply in extension mode: the user is already signed in.

## Done when

1. The extension loads unpacked in Chrome stable with no errors.
2. Pairing works, and a wrong token is rejected.
3. `browser-agent --browser extension "open github.com and read my notifications count"`
   works in the user's real signed-in Chrome, touching only grouped agent tabs.
4. A blocked URL (e.g. `http://127.1`) is refused. An approval prompt appears
   for a risky click.
5. Clicking Cancel on the debugging bar ends the run cleanly.
6. The Playwright mode still passes its existing tests.
