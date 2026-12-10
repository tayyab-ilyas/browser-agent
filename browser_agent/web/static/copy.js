// Every word the web UI shows, in one place. Edit freely: app.js reads only from here.
// {name} placeholders are filled in by app.js (see fmt in app.js).

export const COPY = {
  app: {
    title: 'browser-agent',
  },

  sidebar: {
    newChat: 'New chat',
    history: 'Past runs',
    historyEmpty: 'Runs you finish show up here.',
    today: 'Today',
    yesterday: 'Yesterday',
    earlier: 'Earlier',
    steps: '{n} steps',
    step: '1 step',
    settings: 'Settings',
    openMenu: 'Open the menu',
    closeMenu: 'Close the menu',
  },

  status: {
    idle: 'Ready',
    starting: 'Starting the browser',
    running: 'Working',
    approval: 'Waiting for your OK',
    stopping: 'Stopping',
    error: 'Something went wrong',
    offline: 'Reconnecting',
    browserExtension: 'Your Chrome, via the extension',
    browserExtensionOff: 'Extension not connected',
    browserOwn: 'Own {browser} window',
    browserOwnHeadless: 'Own {browser}, headless',
  },

  browsers: {
    extension: 'Your Chrome (extension)',
    chromium: 'Chromium',
    chrome: 'Chrome',
    msedge: 'Microsoft Edge',
  },

  composer: {
    placeholder: 'Type a task, like: compare the price of a Kindle on amazon.com and bestbuy.com',
    placeholderFollowUp: 'Ask a follow-up',
    send: 'Send',
    stop: 'Stop',
    stopping: 'Stopping',
    hint: 'Enter to send, Shift+Enter for a new line',
    busy: 'A run is going. Stop it to send a new task.',
  },

  step: {
    expand: 'Show the result',
    collapse: 'Hide the result',
    running: 'running',
    ok: 'done',
    error: 'failed',
    skipped: 'skipped',
    noResult: 'This step returned no text.',
    screenshot: 'Screenshot after step {n}',
  },

  approval: {
    label: 'Needs your OK',
    approve: 'Approve',
    deny: 'Deny',
    keys: 'Y to approve, N to deny',
    approved: 'Approved',
    denied: 'Denied',
  },

  answer: {
    copy: 'Copy the answer',
    copied: 'Copied',
    stopped: 'Stopped before the task was done.',
  },

  live: {
    title: 'Live browser',
    show: 'Show the browser',
    hide: 'Hide the browser',
    refresh: 'Refresh the view',
    empty: 'The page the agent works on shows up here, after every step.',
    afterStep: 'after step {n}',
    justNow: 'just now',
    secondsAgo: '{n} s ago',
    minutesAgo: '{n} min ago',
    tabs: 'Agent tabs',
    noTitle: 'Untitled page',
  },

  history: {
    viewing: 'A past run, read only.',
    back: 'Back to the current chat',
    loading: 'Loading the run',
  },

  settings: {
    title: 'Settings',
    close: 'Close settings',
    appliedBetweenRuns: 'Changes apply from the next task.',
    browser: 'Browser',
    browserHelp: 'Your Chrome keeps your logins. An own browser starts clean, with its own profile.',
    headless: 'Run without a window',
    headlessHelp: 'Only for an own browser. The live view still shows each page.',
    provider: 'Provider',
    providerAuto: 'Whichever key is set',
    model: 'Model',
    effort: 'Effort',
    effortHelp: 'More effort thinks longer before each step.',
    approvals: 'Ask before',
    approveRisky: 'Risky actions',
    approveRiskyHelp: 'Typing outside a search box, submitting, posting, deleting, paying.',
    approveAll: 'Every action',
    approveAllHelp: 'Every click, keypress and page change.',
    approveNone: 'Nothing',
    approveNoneHelp: 'The agent acts without asking.',
    approveNoneWarn: 'With approvals off, the agent can submit forms, post, delete and pay without asking you first.',
    allow: 'Allowed sites',
    allowHelp: 'One domain per line, like github.com. Leave it empty to allow any http and https site.',
    allowPlaceholder: 'github.com',
  },

  empty: {
    firstChat: {
      title: 'What should the browser do?',
      lead: 'Describe a task in plain words. You see every step, and anything risky waits for your OK.',
      examples: [
        'Summarize the top 5 stories on news.ycombinator.com',
        'Compare the price of a Kindle Paperwhite on amazon.com and bestbuy.com',
        'Find the opening hours of the British Museum',
      ],
    },
    apiKey: {
      title: 'Add an API key to start',
      lead: 'browser-agent plans each step with Claude or OpenAI. Set one key in the terminal you start it from, then start it again.',
      anthropic: 'For Claude',
      openai: 'For OpenAI',
      after: 'Then run browser-agent --web again.',
      copy: 'Copy',
      copied: 'Copied',
    },
    extension: {
      title: 'Connect the extension',
      lead: 'To work in the Chrome you are signed in to, load the browser-agent extension once and paste its pairing token.',
      step1: 'Open chrome://extensions, turn on Developer mode and click Load unpacked.',
      step1Folder: 'Pick this folder:',
      step2: 'Click the extension icon, paste the token and click Save.',
      token: 'Pairing token',
      copy: 'Copy',
      copied: 'Copied',
      waiting: 'Waiting for the extension to connect',
      useOwn: 'Use an own Chromium window instead',
      shotInstalledAlt: 'chrome://extensions with Developer mode on and the browser-agent bridge loaded',
      shotConnectedAlt: 'The extension popup showing Status: connected',
    },
  },

  errors: {
    offline: 'Lost the connection to browser-agent. Reconnecting.',
    offlineLong: 'Still no connection. Is browser-agent --web running? If you restarted it, open the link it printed.',
    refused: 'A run is already going. Stop it first.',
    copyFailed: 'Could not copy. Select the text and copy it by hand.',
  },

  notice: {
    dismiss: 'Dismiss',
    actions: {
      'extension-setup': 'Set up the extension',
      'api-key': 'Add an API key',
      settings: 'Open settings',
    },
  },
};
