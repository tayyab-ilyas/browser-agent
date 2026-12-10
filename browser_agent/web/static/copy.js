// Every word the web UI shows, in one place (source: docs/web-copy.md). Edit freely: app.js reads only
// from here. {name} placeholders are filled in by app.js. Text in `backticks` shows in a monospace font.

export const COPY = {
  app: {
    title: 'browser-agent',
    titleWaiting: '(1) Waiting for your OK · browser-agent',
  },

  sidebar: {
    newChat: 'Start new chat',
    history: 'Past runs',
    historyEmpty: 'Your runs show up here.',
    historyHint: 'Open this run (read only)',
    today: 'Today',
    yesterday: 'Yesterday',
    earlier: 'Earlier',
    steps: '{n} steps',
    step: '1 step',
    settings: 'Open settings',
    openMenu: 'Open menu',
    closeMenu: 'Close menu',
  },

  // the sidebar status block: three short lines (about 28 characters each)
  status: {
    idle: 'Ready',
    starting: 'Getting the browser ready',
    running: 'Running a task',
    approval: 'Waiting for your OK',
    stopping: 'Stopping after this step',
    error: 'Error · details in the chat',
    offline: 'Reconnecting…',
    browserExtension: 'Your Chrome · connected',
    browserExtensionOff: 'Your Chrome · not connected',
    browserOwn: 'Own {browser} window',
    browserOwnHeadless: 'Own {browser} · headless',
    model: '{provider} · {model}',
    modelDefault: 'default model',
  },

  // the one muted line above the composer: it names the step, never just spins
  activity: {
    startingOwn: 'Opening the browser…',
    startingExtension: 'Waiting for the extension…',
    thinkingFirst: 'Thinking…',
    step: 'Step {n} · {tool} {target}',
    thinking: 'Thinking about step {n}…',
    approval: 'Waiting for your OK',
    stopping: 'Stopping after this step…',
  },

  providers: {
    auto: 'Whichever key is set',
    anthropic: 'Claude (Anthropic)',
    openai: 'OpenAI',
    short: { anthropic: 'Claude', openai: 'OpenAI', auto: 'Auto' },
  },

  browsers: {
    extension: 'Your Chrome (extension)',
    chromium: 'Chromium',
    chrome: 'Chrome',
    msedge: 'Edge',
  },

  efforts: {
    low: 'Low',
    medium: 'Medium',
    high: 'High',
    xhigh: 'Extra high',
    max: 'Max',
  },

  composer: {
    placeholder: 'What should the agent do?',
    placeholderFollowUp: 'Ask a follow-up, or give a new task',
    placeholderHistory: 'This is a past run. Start a new chat to run a task.',
    send: 'Send task',
    stop: 'Stop run',
    stopping: 'Stopping',
    busy: 'Wait for this run to finish, or stop it.',
    hint: 'Enter to send · Shift+Enter for a new line',
  },

  step: {
    expand: 'Show the result',
    collapse: 'Hide the result',
    states: { running: 'running', ok: 'done', error: 'failed', skipped: 'skipped' },
    noResult: 'No text result.',
    cut: '(cut to 2,000 characters; the full text is in the run log)',
    skippedDenied: 'Skipped: you said no.',
    skippedStopped: 'Skipped: the run was stopped.',
    screenshot: 'Screenshot after step {n}',
  },

  approval: {
    approve: 'Approve action',
    deny: 'Deny action',
    keys: 'Y to approve · N to deny',
    approved: 'Approved',
    denied: 'Denied',
    deniedStop: 'Denied: the run was stopped.',
    deniedNewChat: 'Denied: you started a new chat.',
    footnote: 'Read what the agent wants to do before you approve. Pages can try to steer it, and this is your check.',
    // the "why" line, picked by the action's tool
    why: {
      click: 'This click may post, send, buy or delete something.',
      clickUnknown: "browser-agent can't tell what this click does.",
      type: 'This types into the page.',
      form_input: 'This fills in a form.',
      key: 'Enter may submit a form or send a message.',
      drag: 'This drags or holds the mouse on the page.',
      javascript_exec: 'This runs a script on the page.',
      file_upload: 'This uploads a file from your computer.',
      all: 'You asked to approve every action.',
      other: 'This action may change something on the page.',
    },
  },

  answer: {
    copy: 'Copy answer',
    copied: 'Copied',
    stopped: "Stopped. Here's how far it got:",
    stoppedEmpty: 'Stopped before the agent finished.',
  },

  live: {
    title: 'Browser',
    show: 'Show browser',
    hide: 'Hide browser',
    refresh: 'Refresh view',
    empty: 'The page shows up here after the first step.',
    headless: 'The browser window is hidden. This is what it sees.',
    meta: 'Step {n} · {ago}',
    metaNoStep: '{ago}',
    justNow: 'just now',
    secondsAgo: '{s} s ago',
    minutesAgo: '{m} min ago',
    tabs: 'Agent tabs',
    noTitle: 'Untitled page',
    alt: 'Screenshot of {title}',
  },

  history: {
    banner: 'Past run from {date}. Read only.',
    back: 'Back to current chat',
    loading: 'Opening the run…',
  },

  settings: {
    title: 'Settings',
    close: 'Close settings',
    footer: 'Changes apply from the next task.',
    browser: 'Browser',
    browserHelp: 'Your Chrome uses your own signed-in browser. The others open a separate window with their own profile.',
    headless: 'Hide the browser window',
    headlessHelp: "Only for Chromium, Chrome and Edge. You won't be able to watch, except in the live view here.",
    headlessOff: 'Your Chrome is always visible.',
    provider: 'AI provider',
    providerHelp: 'Only providers with a key are listed.',
    providerNoKey: 'No key for {provider}. Add {key_var} to `~/.browser-agent/.env` and restart.',
    model: 'Model',
    modelDefault: 'Default',
    effort: 'Effort',
    effortHelp: 'How hard the model thinks per step. Higher is slower and costs more.',
    approve: 'Ask before',
    approveHelp: 'Risky: typing, submitting, posting, deleting, paying and similar.',
    approveRisky: 'Risky actions',
    approveAll: 'Every action',
    approveNone: 'Never',
    approveNoneTitle: "The agent won't ask before anything.",
    approveNoneWarn: 'It can type, post and click anything without asking. Use this only on sites and tasks you fully trust.',
    allow: 'Allowed sites',
    allowHelp: 'Leave empty to allow any public site. Subdomains are included.',
    allowPlaceholder: 'github.com, news.ycombinator.com',
    duringRun: 'Applies after this run.',
    saved: 'Settings saved. They apply from the next task.',
  },

  empty: {
    firstChat: {
      title: 'What should the agent do?',
      lead: 'Describe a task in plain English. The agent works in a browser you can watch, and asks before anything risky.',
      examples: [
        'Open news.ycombinator.com and list the top 5 stories',
        'Find the latest release of python on github.com and summarize what changed',
        'Compare the prices of the top 3 results for "usb-c hub" on amazon.com',
      ],
    },
    apiKey: {
      title: 'Add an API key to start',
      lead: 'browser-agent needs a key for Claude or OpenAI. Add one line to `~/.browser-agent/.env`:',
      or: 'or',
      lineAnthropic: 'ANTHROPIC_API_KEY=sk-ant-...',
      lineOpenai: 'OPENAI_API_KEY=sk-...',
      copyValue: 'ANTHROPIC_API_KEY=',
      after: 'Then stop browser-agent in the terminal (Ctrl+C) and run `browser-agent --web` again. The key stays on your computer; this page never sees it.',
      antAuth: 'Signed in with `ant auth login`? Run `browser-agent --web --provider anthropic`.',
      copy: 'Copy key line',
      copied: 'Copied',
    },
    extension: {
      title: 'Connect your Chrome',
      lead: "To work in your own Chrome, where you're already signed in, add the browser-agent extension. You do this once.",
      step1: 'Open `chrome://extensions` and turn on Developer mode (top right).',
      step2: 'Click Load unpacked and choose this folder:',
      step3: 'Click the browser-agent icon in the toolbar, paste this pairing token and click Save:',
      copyFolder: 'Copy folder',
      copyToken: 'Copy token',
      copied: 'Copied',
      tokenHint: 'Keep the token private. Anyone with it can pair an extension with this browser-agent.',
      waiting: 'This page connects as soon as the extension does.',
      already: "Already set up? Check that Chrome is open and the extension is turned on, or click Connect in the extension's popup.",
      useOwn: 'Use own browser',
      useOwnHint: 'Opens a separate window instead of your Chrome.',
      shotInstalledAlt: 'chrome://extensions with Developer mode on and the browser-agent extension loaded unpacked',
      shotConnectedAlt: 'The browser-agent extension popup showing Status: connected',
      oldTitle: 'Reload the extension',
      oldLead: 'The extension is older than this browser-agent. Open `chrome://extensions` and click the reload icon on browser-agent.',
    },
  },

  connection: {
    lost: 'Lost the connection to browser-agent. Reconnecting…',
    back: 'Reconnected.',
    gone: "browser-agent isn't running. Start it again with `browser-agent --web`.",
  },

  errors: {
    copyFailed: "Couldn't copy. Select the text and copy it by hand.",
  },

  notice: {
    dismiss: 'Dismiss notice',
    actions: {
      'extension-setup': 'Set up extension',
      'api-key': 'Show key setup',
      settings: 'Open settings',
    },
  },
};
