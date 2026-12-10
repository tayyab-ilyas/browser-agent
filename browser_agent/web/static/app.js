// browser-agent web UI. Plain ES module, no build step. Talks to the server only through the
// WebSocket protocol in docs/web-app.md; every word comes from copy.js.
import { COPY } from './copy.js';

/* ------------------------------------------------------------------ helpers */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const get = (path) => path.split('.').reduce((o, k) => (o == null ? o : o[k]), COPY);
const fmt = (str, vars = {}) => String(str ?? '').replace(/\{(\w+)\}/g, (m, k) => (vars[k] ?? m));
const optId = (o) => (o && typeof o === 'object' ? o.id : o);
const optLabel = (o, fallback) => (o && typeof o === 'object' ? o.label || o.id : fallback || o);
const BUSY = new Set(['starting', 'running', 'approval', 'stopping']);

/** h('div.a.b', {attrs}, ...children): a small element builder. on: {click: fn}; data-*, aria-*, etc. as attributes. */
function h(spec, attrs, ...kids) {
  const [tag, ...classes] = spec.split('.');
  const el = document.createElement(tag || 'div');
  if (classes.length) el.className = classes.join(' ');
  if (attrs && (attrs.constructor !== Object)) { kids.unshift(attrs); attrs = null; }
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'on') for (const [ev, fn] of Object.entries(v)) el.addEventListener(ev, fn);
    else if (k === 'text') el.textContent = v;
    else if (k === 'html') throw new Error('no html');
    else if (k in el && typeof v !== 'string') el[k] = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  return el;
}
const svg = (paths, cls) => {
  const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  s.setAttribute('viewBox', '0 0 20 20'); s.setAttribute('aria-hidden', 'true');
  if (cls) s.setAttribute('class', cls);
  for (const d of [].concat(paths)) { const p = document.createElementNS(s.namespaceURI, 'path'); p.setAttribute('d', d); s.append(p); }
  return s;
};
const ICON = {
  check: 'm4.5 10.4 3.4 3.4 7.6-7.8',
  cross: 'M6 6l8 8M14 6l-8 8',
  dash: 'M6 10h8',
  chev: 'm8 5 5 5-5 5',
  arrow: ['M4 10h11', 'M11 5.5 15.5 10 11 14.5'],
  copy: ['M7 7V4.8A1.8 1.8 0 0 1 8.8 3h6.4A1.8 1.8 0 0 1 17 4.8v6.4a1.8 1.8 0 0 1-1.8 1.8H13', 'M3 8.8A1.8 1.8 0 0 1 4.8 7h6.4A1.8 1.8 0 0 1 13 8.8v6.4a1.8 1.8 0 0 1-1.8 1.8H4.8A1.8 1.8 0 0 1 3 15.2z'],
  close: ['M5 5l10 10', 'M15 5 5 15'],
};

/** Text with `code` spans, as copy.js writes it. */
function rich(str, vars) {
  const frag = document.createDocumentFragment();
  fmt(str, vars).split('`').forEach((part, i) => { if (part) frag.append(i % 2 ? h('code', { text: part }) : part); });
  return frag;
}

/** A small, safe Markdown subset for answers: paragraphs, lists, `code`, **bold**, links. Built as DOM, never as HTML. */
function markdown(text) {
  const root = document.createDocumentFragment();
  const blocks = String(text || '').replace(/\r\n/g, '\n').split(/\n{2,}/);
  for (const block of blocks) {
    const lines = block.split('\n').filter((l) => l.trim());
    if (!lines.length) continue;
    const bullet = lines.every((l) => /^\s*[-*•]\s+/.test(l));
    const numbered = lines.every((l) => /^\s*\d+[.)]\s+/.test(l));
    if (bullet || numbered) {
      const list = h(numbered ? 'ol' : 'ul');
      for (const l of lines) list.append(h('li', null, inline(l.replace(/^\s*([-*•]|\d+[.)])\s+/, ''))));
      root.append(list);
    } else {
      const p = h('p');
      lines.forEach((l, i) => { if (i) p.append(h('br')); p.append(inline(l)); });
      root.append(p);
    }
  }
  return root;
}
function inline(text) {
  const frag = document.createDocumentFragment();
  const re = /`([^`]+)`|\*\*([^*]+)\*\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>()]+[^\s<>().,;:!?'"])/g;
  let at = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > at) frag.append(text.slice(at, m.index));
    if (m[1]) frag.append(h('code', { text: m[1] }));
    else if (m[2]) frag.append(h('strong', { text: m[2] }));
    else if (m[3]) frag.append(link(m[4], m[3]));
    else frag.append(link(m[5], m[5]));
    at = re.lastIndex;
  }
  if (at < text.length) frag.append(text.slice(at));
  return frag;
}
const link = (href, label) => h('a', { href, target: '_blank', rel: 'noopener noreferrer', text: label });

async function copyText(text, btn, doneLabel) {
  try {
    await navigator.clipboard.writeText(text);
    if (btn) {
      const label = btn.querySelector('[data-label]');
      const before = label ? label.textContent : '';
      btn.dataset.done = '';
      if (label) label.textContent = doneLabel || COPY.answer.copied;
      setTimeout(() => { delete btn.dataset.done; if (label) label.textContent = before; }, 1600);
    }
  } catch { toast(COPY.errors.copyFailed); }
}
function copyButton(text, label, done, test) {
  const btn = h('button.copy-btn', { type: 'button', 'data-test': test || null }, svg(ICON.copy), h('span', { 'data-label': '', text: label }));
  btn.addEventListener('click', () => copyText(typeof text === 'function' ? text() : text, btn, done));
  return btn;
}

function toast(text, ms = 2600) {
  const t = h('div.toast', { role: 'status', text });
  $('#toasts').append(t);
  setTimeout(() => { t.dataset.leaving = ''; setTimeout(() => t.remove(), 260); }, ms);
}

/* ------------------------------------------------------------------ state */
const S = {
  connected: false,
  everConnected: false,
  settings: {},
  options: {},
  status: 'idle',
  detail: '',
  extension: null,
  chat: { id: null, items: [] },  // items: array of ids, in order
  byId: new Map(),
  history: [],
  frame: null,
  tabs: [],
  viewing: null,                   // {id, loading, run} while a past run is open
};
const app = $('#app');
const feed = $('#feed');
const inner = $('#feed-inner');
const prompt = $('#prompt');
const els = new Map();             // item id -> element (live chat only)

/* ------------------------------------------------------------------ socket */
let ws = null, retries = 0, lostTimer = null, goneTimer = null, refreshTimer = null;
function connect() {
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  ws = new WebSocket(`${scheme}://${location.host}/ws`);
  ws.addEventListener('open', () => {
    retries = 0;
    clearTimeout(lostTimer); clearTimeout(goneTimer);
    const was = S.everConnected && !S.connected;
    S.connected = true; S.everConnected = true;
    setBanner('connection', null);
    if (was) toast(COPY.connection.back);
    renderStatus();
  });
  ws.addEventListener('message', (e) => {
    let msg; try { msg = JSON.parse(e.data); } catch { return; }
    handle(msg);
  });
  ws.addEventListener('close', () => {
    const wasConnected = S.connected;
    S.connected = false;
    renderStatus();
    // a blip of under a second shows nothing; a longer loss says so, then says the server is gone
    if (wasConnected) lostTimer = setTimeout(() => !S.connected && setBanner('connection', { level: 'warn', text: COPY.connection.lost }), 900);
    if (!goneTimer) goneTimer = setTimeout(() => { goneTimer = null; if (!S.connected) setBanner('connection', { level: 'error', text: COPY.connection.gone }); }, 20000);
    setTimeout(connect, Math.min(6000, 400 * 2 ** retries++));
  });
}
function send(type, data = {}) {
  if (ws && ws.readyState === WebSocket.OPEN) { ws.send(JSON.stringify({ type, ...data })); return true; }
  return false;
}

function handle(msg) {
  switch (msg.type) {
    case 'hello':
      S.settings = msg.settings || {};
      S.options = msg.options || {};
      S.status = msg.status || 'idle';
      S.detail = msg.status_detail || '';
      S.extension = msg.extension || null;
      S.tabs = msg.tabs || [];
      S.history = msg.history || [];
      if (msg.frame) setFrame(msg.frame, false);
      loadChat(msg.chat || { id: null, items: [] });
      renderHistory(); renderTabs(); renderLive(); renderStatus(); renderSettings();
      break;
    case 'status':
      S.status = msg.status; S.detail = msg.detail || '';
      renderStatus();
      break;
    case 'item':
      addItem(msg.item);
      break;
    case 'item.update':
      updateItem(msg.id, msg.patch || {});
      break;
    case 'frame':
      setFrame(msg, true);
      break;
    case 'tabs':
      S.tabs = msg.tabs || []; renderTabs();
      break;
    case 'history':
      S.history = msg.runs || []; renderHistory();
      break;
    case 'history.run':
      if (S.viewing && S.viewing.id === msg.id) { S.viewing = { id: msg.id, run: msg }; renderFeed(); }
      break;
    case 'notice':
      notice(msg);
      break;
    case 'settings':
      S.settings = msg.settings || S.settings;
      if (msg.options) S.options = msg.options;
      renderStatus(); renderSettings(); if (!S.chat.items.length) renderFeed();
      break;
    case 'extension':
      S.extension = { ...(S.extension || {}), ...msg }; delete S.extension.type;
      renderStatus(); if (!S.chat.items.length && !S.viewing) renderFeed();
      break;
  }
}

/* ------------------------------------------------------------------ chat */
function loadChat(chat) {
  S.chat = { id: chat.id, items: [] };
  S.byId.clear();
  for (const it of chat.items || []) { S.byId.set(it.id, it); S.chat.items.push(it.id); }
  if (!S.viewing) renderFeed(true);
}

function addItem(item) {
  if (!item || item.id == null) return;
  if (S.byId.has(item.id)) return updateItem(item.id, item);
  S.byId.set(item.id, item);
  S.chat.items.push(item.id);
  if (S.viewing) return;
  if (S.chat.items.length === 1) return renderFeed(true);
  const stick = nearBottom();
  const el = renderItem(item, false);
  els.set(item.id, el);
  inner.append(el);
  renderTitle();
  if (stick || item.kind === 'user' || item.kind === 'approval') scrollToEnd();
  if (item.kind === 'step' && item.state === 'running') renderActivity();
}

function updateItem(id, patch) {
  const item = S.byId.get(id);
  if (!item) return;
  Object.assign(item, patch);
  const old = els.get(id);
  if (old && !S.viewing) {
    if (item.kind === 'step') patchStep(old, item);
    else if (item.kind === 'approval') patchApproval(old, item);
    else { const el = renderItem(item, false); old.replaceWith(el); els.set(id, el); }
  }
  renderActivity();
}

function renderFeed(jump) {
  inner.replaceChildren();
  els.clear();
  const viewing = S.viewing;
  app.toggleAttribute('data-history', !!viewing);
  renderBanners();
  if (viewing) {
    if (!viewing.run) { inner.append(h('p.empty__lead', { text: COPY.history.loading })); return; }
    const items = viewing.run.items || [];
    items.forEach((it) => inner.append(renderItem(it, true)));
    feed.scrollTop = 0;
    renderTitle();
    return;
  }
  const ids = S.chat.items;
  if (!ids.length) inner.append(emptyState());
  for (const id of ids) { const el = renderItem(S.byId.get(id), false); els.set(id, el); inner.append(el); }
  renderTitle(); renderComposer(); renderActivity();
  if (jump) requestAnimationFrame(() => { feed.style.scrollBehavior = 'auto'; feed.scrollTop = feed.scrollHeight; feed.style.scrollBehavior = ''; });
}

const nearBottom = () => feed.scrollHeight - feed.scrollTop - feed.clientHeight < 140;
const scrollToEnd = () => requestAnimationFrame(() => feed.scrollTo({ top: feed.scrollHeight }));

function renderItem(item, readOnly) {
  switch (item.kind) {
    case 'user': return h('div.item.item--user', { 'data-id': item.id, text: item.text || '' });
    case 'narration': return h('div.item.item--narration', { 'data-id': item.id, text: item.text || '' });
    case 'step': return renderStep(item);
    case 'approval': return renderApproval(item, readOnly);
    case 'answer': return renderAnswer(item);
    case 'notice': return renderNoticeItem(item);
    default: return h('div.item', { 'data-id': item.id, hidden: true });
  }
}

/* steps */
function stateIcon(state) {
  const i = h('i');
  if (state === 'ok') i.append(svg(ICON.check));
  else if (state === 'error') i.append(svg(ICON.cross));
  else if (state === 'skipped') i.append(svg(ICON.dash));
  return i;
}
function renderStep(item) {
  const wrap = h('div.item.item--step', { 'data-id': item.id });
  const step = h('div.step', { 'data-state': item.state || 'running', 'data-test': 'step' });
  const body = h('div.step__body', null, h('div'));
  const row = h('button.step__row', { type: 'button', 'aria-expanded': 'false', title: COPY.step.expand },
    h('span.step__state', null, stateIcon(item.state), h('span.sr-only', { 'data-sr': '', text: COPY.step.states[item.state] || '' })),
    h('span.step__n', { text: item.n ?? '' }),
    h('span.step__tool', { text: item.tool || '' }),
    h('span.step__summary', { text: item.summary || '' }),
    svg(ICON.chev, 'step__chev'));
  row.addEventListener('click', () => {
    const open = !step.hasAttribute('data-open');
    if (open) fillStepDetail(body.firstChild, S.byId.get(item.id) || item);
    step.toggleAttribute('data-open', open);
    row.setAttribute('aria-expanded', String(open));
    row.title = open ? COPY.step.collapse : COPY.step.expand;
  });
  step.append(row, h('p.step__error', { hidden: true }), body);
  wrap.append(step);
  patchStep(wrap, item);
  return wrap;
}
function patchStep(wrap, item) {
  const step = wrap.querySelector('.step');
  const state = item.state || 'running';
  if (step.dataset.state !== state) {
    step.dataset.state = state;
    step.querySelector('.step__state > i').replaceWith(stateIcon(state));
  }
  step.querySelector('[data-sr]').textContent = COPY.step.states[state] || '';
  step.querySelector('.step__tool').textContent = item.tool || '';
  step.querySelector('.step__summary').textContent = item.summary || '';
  const err = step.querySelector('.step__error');
  let errText = item.error || '';
  if (state === 'skipped' && !errText) errText = deniedBefore(item) ? COPY.step.skippedDenied : COPY.step.skippedStopped;
  err.textContent = errText; err.hidden = !errText;
  if (step.hasAttribute('data-open')) fillStepDetail(step.querySelector('.step__body > div'), item);
}
function deniedBefore(item) {
  const ids = S.chat.items, at = ids.indexOf(item.id);
  for (let i = at - 1; i >= 0 && i >= at - 3; i--) { const p = S.byId.get(ids[i]); if (p && p.kind === 'approval') return p.state === 'denied'; }
  return false;
}
function fillStepDetail(box, item) {
  // a failed step's result often repeats its error, which the row already shows: say it once
  const same = (a, b) => String(a || '').trim() === String(b || '').trim();
  const result = item.error && same(item.result, item.error) ? '' : item.result || '';
  const detail = h('div.step__detail', null,
    result ? h('pre.step__result', { text: result })
      : item.error ? null
      : h('p.step__result.step__result--none', { text: item.state === 'running' ? '…' : COPY.step.noResult }),
    result.length >= 2000 ? h('p.set__help', { text: COPY.step.cut }) : null,
    item.frame ? h('img.step__shot', { src: item.frame, alt: fmt(COPY.step.screenshot, { n: item.n }), loading: 'lazy' }) : null);
  box.replaceChildren(detail);
}

/* approvals */
function why(item) {
  if ((S.settings.approve || '') === 'all') return COPY.approval.why.all;
  const tool = (item.tool || '').toLowerCase();
  const W = COPY.approval.why;
  if (tool === 'left_click' || tool === 'click' || tool === 'double_click' || tool === 'right_click') return item.target ? W.click : W.clickUnknown;
  if (tool === 'type') return W.type;
  if (tool === 'form_input') return W.form_input;
  if (tool === 'key') return W.key;
  if (/drag|mouse_down|mouse_up/.test(tool)) return W.drag;
  if (W[tool]) return W[tool];
  return W.other;
}
// the server's reason is "On <page url>": the card shows the page's host
function where(reason) {
  const m = /^\s*on\s+(\S+)/i.exec(reason || '');
  if (!m) return '';
  try { return new URL(m[1]).host || m[1]; } catch { return m[1]; }
}
let firstApprovalShown = false;
function renderApproval(item, readOnly) {
  const [q, ...rest] = String(item.question || '').split('\n');
  const extra = rest.join('\n').replace(/^\s*text:\s*/i, '').trim();
  const card = h('div.item.item--approval', { 'data-id': item.id, 'data-state': item.state || 'pending', role: 'group', 'aria-label': q },
    h('div.approval__label', null, h('i', { 'aria-hidden': 'true', text: '!' }), h('span', { text: why(item) })),
    h('p.approval__q', null, q, h('span.approval__verdict', { 'data-verdict': '' })),
    extra ? h('pre.step__result.approval__text', { text: extra }) : null,
    item.tool ? h('p.approval__action', { text: [item.tool, item.target].filter(Boolean).join('  ') }) : null,
    where(item.reason) ? h('p.approval__reason', { text: where(item.reason), title: item.reason }) : null);
  if (!readOnly) {
    const deny = h('button.btn.btn--ghost', { type: 'button', 'data-test': 'deny', on: { click: () => answer(item.id, false) } }, COPY.approval.deny);
    const approve = h('button.btn.btn--primary', { type: 'button', 'data-test': 'approve', on: { click: () => answer(item.id, true) } }, COPY.approval.approve);
    card.append(h('div.approval__row', null, deny, approve,
      h('span.approval__keys', { text: COPY.approval.keys })));
    if (!firstApprovalShown && (item.state || 'pending') === 'pending') {
      firstApprovalShown = true;
      card.append(h('p.approval__foot', { text: COPY.approval.footnote }));
    }
  }
  patchApproval(card, item);
  return card;
}
function patchApproval(card, item) {
  const state = item.state || 'pending';
  card.dataset.state = state;
  const v = card.querySelector('[data-verdict]');
  v.textContent = state === 'approved' ? COPY.approval.approved : state === 'denied' ? (item.denied_by === 'stop' ? COPY.approval.deniedStop : item.denied_by === 'new_chat' ? COPY.approval.deniedNewChat : COPY.approval.denied) : '';
  if (state === 'pending' && !S.viewing) requestAnimationFrame(() => card.querySelector('[data-test="approve"]')?.focus({ preventScroll: true }));
  renderTitle();
}
function pendingApproval() {
  for (let i = S.chat.items.length - 1; i >= 0; i--) {
    const it = S.byId.get(S.chat.items[i]);
    if (it && it.kind === 'approval' && (it.state || 'pending') === 'pending') return it;
  }
  return null;
}
function answer(id, approve) {
  const item = S.byId.get(id);
  if (!item || (item.state || 'pending') !== 'pending') return;
  if (!send('approval.answer', { id, approve })) return;
  updateItem(id, { state: approve ? 'approved' : 'denied' });   // instant; the server's update confirms it
  prompt.focus({ preventScroll: true });
}

/* answers and notices */
function renderAnswer(item) {
  const body = h('div.answer__body');
  const text = item.text || '';
  // the server's text may already say it stopped: then our line would repeat it
  if (item.stopped && !/^\s*stopped\b/i.test(text)) body.append(h('p.answer__stopped', { text: text ? COPY.answer.stopped : COPY.answer.stoppedEmpty }));
  body.append(markdown(text));
  return h('div.item.item--answer', { 'data-id': item.id, 'data-test': 'answer' }, body,
    text ? h('div.answer__tools', null, copyButton(text, COPY.answer.copy, COPY.answer.copied, 'copy-answer')) : null);
}
function noticeAction(action) {
  if (!action || !COPY.notice.actions[action]) return null;
  return h('button.btn.btn--ghost.btn--sm', { type: 'button', on: { click: () => runAction(action) } }, COPY.notice.actions[action]);
}
function renderNoticeItem(item) {
  return h('div.item.item--notice', { 'data-id': item.id, 'data-level': item.level || 'info', role: item.level === 'error' ? 'alert' : null },
    h('span.notice__dot', { 'aria-hidden': 'true' }), h('span.notice__text', null, rich(item.text || '')), noticeAction(item.action));
}

/* ------------------------------------------------------------------ banners and notices */
const banners = new Map();     // key -> {level, text, action}
function setBanner(key, b) { if (b) banners.set(key, b); else banners.delete(key); renderBanners(); }
function renderBanners() {
  const box = $('#banners');
  box.replaceChildren();
  if (S.viewing) {
    const run = S.viewing.run;
    const date = run && run.started ? when(run.started).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '';
    box.append(h('div.banner.banner--history', null, h('span.banner__text', { text: fmt(COPY.history.banner, { date }) }),
      h('button.btn.btn--ghost.btn--sm', { type: 'button', on: { click: closeHistory } }, COPY.history.back)));
  }
  for (const [key, b] of banners) {
    const dismiss = key === 'connection' ? null : h('button.icon-btn', { type: 'button', 'aria-label': COPY.notice.dismiss, title: COPY.notice.dismiss, on: { click: () => setBanner(key, null) } }, svg(ICON.close));
    box.append(h(`div.banner.banner--${b.level || 'info'}`, { role: b.level === 'error' ? 'alert' : null }, h('span.banner__text', null, rich(b.text)), noticeAction(b.action), dismiss));
  }
}
let noticeN = 0;
function notice(msg) {
  if ((msg.level || 'info') === 'info' && !msg.action) return toast(msg.text);
  setBanner('n' + (++noticeN), { level: msg.level, text: msg.text, action: msg.action });
}
function runAction(action) {
  if (action === 'settings') return openSettings();
  if (action === 'api-key') return openHelp('apiKey');
  if (action === 'extension-setup') return openHelp('extension');
}

/* ------------------------------------------------------------------ empty states */
function emptyState() {
  const providers = S.options.providers;
  if (Array.isArray(providers) && providers.length === 0) return apiKeyState();
  if (S.settings.browser === 'extension' && S.extension && !S.extension.connected) return extensionState();
  return firstChatState();
}
function firstChatState() {
  const E = COPY.empty.firstChat;
  return h('div.empty', null,
    h('h1.empty__title', { text: E.title }),
    h('p.empty__lead', { text: E.lead }),
    h('div.examples', null, E.examples.map((ex) => h('button.example', { type: 'button', 'data-test': 'example', on: { click: () => { prompt.value = ex; autosize(); prompt.focus(); } } }, h('span', { text: ex }), svg(ICON.arrow)))));
}
function apiKeyState() {
  const E = COPY.empty.apiKey;
  return h('div.empty', { 'data-test': 'empty-api-key' },
    h('h1.empty__title', { text: E.title }),
    h('p.empty__lead', null, rich(E.lead)),
    h('div.setup', null,
      h('div.field-copy', null, h('span', { text: E.lineAnthropic }), copyButton(E.copyValue, E.copy, E.copied)),
      h('p.set__help', { text: E.or }),
      h('div.field-copy', null, h('span', { text: E.lineOpenai })),
      h('p.empty__lead', null, rich(E.after)),
      h('p.set__help', null, rich(E.antAuth))));
}
function extensionState() {
  const E = COPY.empty.extension;
  const x = S.extension || {};
  if (x.outdated) return h('div.empty', null, h('h1.empty__title', { text: E.oldTitle }), h('p.empty__lead', null, rich(E.oldLead)));
  const step = (n, ...kids) => h('div.setup__step', null, h('span.setup__n', { text: n }), ...kids);
  return h('div.empty', { 'data-test': 'empty-extension' },
    h('h1.empty__title', { text: E.title }),
    h('p.empty__lead', { text: E.lead }),
    h('div.setup', null,
      step(1, h('p', null, rich(E.step1))),
      step(2, h('p', { text: E.step2 }), x.folder ? h('div.field-copy', null, h('span', { text: x.folder }), copyButton(x.folder, E.copyFolder, E.copied)) : null),
      step(3, h('p', { text: E.step3 }), x.token ? h('div.field-copy', null, h('span', { text: x.token }), copyButton(x.token, E.copyToken, E.copied, 'copy-token')) : null,
        h('p.set__help', { text: E.tokenHint })),
      h('div.shots', null,
        h('img', { src: 'img/ext-installed.png', alt: E.shotInstalledAlt, width: 1100, height: 430, loading: 'lazy' }),
        h('img', { src: 'img/ext-connected.png', alt: E.shotConnectedAlt, width: 328, height: 339, loading: 'lazy' }))),
    h('p.empty__wait', { text: E.waiting }),
    h('p.set__help', { text: E.already }),
    h('div.empty__alt', null,
      h('button.btn.btn--ghost', { type: 'button', title: E.useOwnHint, on: { click: () => setSetting({ browser: 'chromium' }) } }, E.useOwn),
      ' ', h('span.set__help', { text: E.useOwnHint })));
}

/* the same setup pages, opened from a notice's button while a chat is going */
let helpDialog = null;
function openHelp(which) {
  if (!helpDialog) {
    helpDialog = h('dialog.sheet', { 'aria-label': COPY.settings.title });
    helpDialog.addEventListener('click', (e) => { if (e.target === helpDialog) helpDialog.close(); });
    document.body.append(helpDialog);
  }
  const body = which === 'apiKey' ? apiKeyState() : extensionState();
  helpDialog.replaceChildren(h('div.sheet__form', null,
    h('header.sheet__head', null, h('span'), h('button.icon-btn', { type: 'button', 'aria-label': COPY.settings.close, on: { click: () => helpDialog.close() } }, svg(ICON.close))),
    h('div.sheet__body', null, body)));
  helpDialog.showModal();
}

/* ------------------------------------------------------------------ status, activity, title, composer */
function providerShort(p) { return (COPY.providers.short || {})[p] || p || ''; }
function renderStatus() {
  const status = S.connected || !S.everConnected ? S.status : 'offline';
  app.dataset.status = status;
  const main = COPY.status[status] || status;
  $('#status-main').textContent = main;
  $('#status-pill-text').textContent = main;
  const b = S.settings.browser;
  const box = $('#status');
  let browserLine = '';
  if (b === 'extension') browserLine = S.extension && S.extension.connected === false ? COPY.status.browserExtensionOff : COPY.status.browserExtension;
  else if (b) browserLine = fmt(S.settings.headless ? COPY.status.browserOwnHeadless : COPY.status.browserOwn, { browser: COPY.browsers[b] || b });
  box.dataset.browser = b === 'extension' && S.extension && S.extension.connected === false ? 'off' : 'on';
  $('#status-browser').textContent = browserLine;
  const model = S.settings.model || COPY.status.modelDefault;
  const prov = S.settings.provider && S.settings.provider !== 'auto' ? S.settings.provider : optId((S.options.providers || [])[0]);
  $('#status-model').textContent = prov ? fmt(COPY.status.model, { provider: providerShort(prov), model }) : '';
  $('#status-model').title = $('#status-model').textContent;
  renderComposer(); renderActivity(); renderTitle(); renderSettingsNote();
}
function renderActivity() {
  const box = $('#activity');
  const A = COPY.activity;
  let text = '', kind = S.status;
  if (S.viewing || !S.connected) text = '';
  else if (S.status === 'starting') text = S.detail || (S.settings.browser === 'extension' ? A.startingExtension : A.startingOwn);
  else if (S.status === 'approval') text = A.approval;
  else if (S.status === 'stopping') text = A.stopping;
  else if (S.status === 'error') text = S.detail;
  else if (S.status === 'running') {
    const steps = S.chat.items.map((id) => S.byId.get(id)).filter((it) => it && it.kind === 'step');
    const running = steps.filter((s) => s.state === 'running').pop();
    if (running) text = fmt(A.step, { n: running.n, tool: running.tool || '', target: running.summary || '' });
    else if (steps.length) text = fmt(A.thinking, { n: (steps[steps.length - 1].n || steps.length) + 1 });
    else text = A.thinkingFirst;
  }
  box.replaceChildren();
  box.dataset.kind = kind;
  if (text) box.append(BUSY.has(S.status) ? h('span.activity__dot', { 'aria-hidden': 'true' }) : '', h('span', { text: text.trim() }));
}
function renderTitle() {
  document.title = S.status === 'approval' || pendingApproval() ? COPY.app.titleWaiting : COPY.app.title;
  const first = S.viewing ? S.viewing.run && S.viewing.run.title : S.chat.items.map((id) => S.byId.get(id)).find((it) => it && it.kind === 'user');
  $('#chat-title').textContent = typeof first === 'string' ? first : (first && first.text) || COPY.app.title;
}
function renderComposer() {
  const busy = BUSY.has(S.status);
  prompt.placeholder = S.chat.items.length ? COPY.composer.placeholderFollowUp : COPY.composer.placeholder;
  $('#send').title = COPY.composer.send;
  $('#send').setAttribute('aria-label', COPY.composer.send);
  $('#send').disabled = !S.connected;
  $('#stop-label').textContent = S.status === 'stopping' ? COPY.composer.stopping : COPY.composer.stop;
  prompt.setAttribute('aria-describedby', 'composer-hint');
  prompt.dataset.busy = busy ? '1' : '';
}

/* ------------------------------------------------------------------ composer */
function autosize() {
  prompt.style.height = 'auto';
  prompt.style.height = Math.min(prompt.scrollHeight, 220) + 'px';
}
prompt.addEventListener('input', autosize);
prompt.addEventListener('keydown', (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); submit(); }
});
$('#composer-form').addEventListener('submit', (e) => { e.preventDefault(); submit(); });
function submit() {
  const text = prompt.value.trim();
  if (!text || S.viewing) return;
  if (BUSY.has(S.status)) { toast(COPY.composer.busy); return; }
  if (!send('task.send', { text })) return;
  prompt.value = ''; autosize();
  S.status = 'starting'; renderStatus();   // instant; the server's status follows
}
function stop() {
  if (!BUSY.has(S.status) || S.status === 'stopping') return;
  if (send('task.stop')) { S.status = 'stopping'; renderStatus(); }
}

/* ------------------------------------------------------------------ live view */
let frameAt = 0;
function setFrame(f, fresh) {
  S.frame = { image: f.image, url: f.url, title: f.title, tab_id: f.tab_id, step: f.step };
  frameAt = fresh ? Date.now() : (f.at ? when(f.at).getTime() : Date.now());
  clearTimeout(refreshTimer); $('#refresh').removeAttribute('data-busy');
  renderLive();
}
function renderLive() {
  const f = S.frame;
  const img = $('#live-img');
  if (f && f.image) {
    if (img.getAttribute('src') !== f.image) {
      img.src = f.image;
      img.style.animation = 'none'; void img.offsetWidth; img.style.animation = '';
    }
    img.alt = fmt(COPY.live.alt, { title: f.title || COPY.live.noTitle });
    img.hidden = false;
    $('#live-empty').hidden = true;
    $('#live-thumb').style.backgroundImage = `url("${f.image}")`;
  } else {
    img.hidden = true;
    $('#live-empty').hidden = false;
    $('#live-empty').textContent = S.settings.headless && S.settings.browser !== 'extension' ? COPY.live.headless : COPY.live.empty;
  }
  $('#live-url-text').textContent = (f && f.url) || '';
  $('#live-url').hidden = !(f && f.url);
  $('#live-toggle-url').textContent = (f && (f.url || f.title)) || '';
  renderMeta();
}
function ago(ms) {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 5) return COPY.live.justNow;
  if (s < 60) return fmt(COPY.live.secondsAgo, { s });
  return fmt(COPY.live.minutesAgo, { m: Math.round(s / 60) });
}
function renderMeta() {
  const meta = $('#live-meta');
  const f = S.frame;
  if (!f) { meta.replaceChildren(); return; }
  const left = f.title || '';
  const right = f.step != null ? fmt(COPY.live.meta, { n: f.step, ago: ago(Date.now() - frameAt) }) : fmt(COPY.live.metaNoStep, { ago: ago(Date.now() - frameAt) });
  meta.replaceChildren(h('span', { text: left, title: left }), h('span', { text: right }));
}
setInterval(renderMeta, 1000);
function renderTabs() {
  const box = $('#tabs');
  box.replaceChildren(...(S.tabs || []).map((t) => h('div.tab', { role: 'listitem', 'data-active': t.active ? '' : null, title: t.url || '' },
    h('span.tab__fav', { 'aria-hidden': 'true' }), h('span', { text: t.title || t.url || COPY.live.noTitle }))));
}
function refreshFrame() {
  if (!send('frame.request')) return;
  const b = $('#refresh');
  b.dataset.busy = '';
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(() => b.removeAttribute('data-busy'), 4000);
}
function toggleLive(force) {
  const open = force ?? app.dataset.live !== 'open';
  app.dataset.live = open ? 'open' : 'closed';
  const t = $('.live-toggle');
  t.setAttribute('aria-expanded', String(open));
  $('#live-toggle-label').textContent = open ? COPY.live.hide : COPY.live.show;
}
// the folded live view sits just above the composer: keep its height in a variable
new ResizeObserver(() => app.style.setProperty('--composer-h', $('#composer').offsetHeight + 'px')).observe($('#composer'));

/* ------------------------------------------------------------------ history */
function when(v) { return new Date(typeof v === 'number' && v < 1e12 ? v * 1000 : v); }
function renderHistory() {
  const box = $('#history');
  const runs = S.history || [];
  if (!runs.length) { box.replaceChildren(h('p.history__empty', { text: COPY.sidebar.historyEmpty })); return; }
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const yest = new Date(today); yest.setDate(today.getDate() - 1);
  const groups = [[COPY.sidebar.today, []], [COPY.sidebar.yesterday, []], [COPY.sidebar.earlier, []]];
  for (const r of runs) { const d = when(r.started); groups[d >= today ? 0 : d >= yest ? 1 : 2][1].push(r); }
  const out = [];
  for (const [label, list] of groups) {
    if (!list.length) continue;
    out.push(h('h3.history__group', { text: label }));
    for (const r of list) out.push(h('button.history__item', {
      type: 'button', title: COPY.sidebar.historyHint, 'aria-current': S.viewing && S.viewing.id === r.id ? 'true' : null, 'data-test': 'history-item',
      on: { click: () => openHistory(r.id) },
    }, h('span.history__title', { text: r.title || '' }), h('span.history__n', { text: r.steps === 1 ? COPY.sidebar.step : fmt(COPY.sidebar.steps, { n: r.steps ?? 0 }) })));
  }
  box.replaceChildren(...out);
}
function openHistory(id) {
  if (!send('history.get', { id })) return;
  S.viewing = { id };
  renderFeed(); renderHistory(); renderComposer(); renderActivity();
  closeMenu();
}
function closeHistory() {
  S.viewing = null;
  renderFeed(true); renderHistory();
  prompt.focus();
}
function newChat() {
  if (S.viewing) S.viewing = null;
  firstApprovalShown = false;
  if (!send('chat.new')) return;
  loadChat({ id: null, items: [] });   // instant; the server's hello or items follow
  closeMenu();
  prompt.focus();
}

/* ------------------------------------------------------------------ settings */
const dialog = $('#settings');
function openSettings() { renderSettings(); dialog.showModal(); closeMenu(); }
dialog.addEventListener('click', (e) => { if (e.target === dialog) dialog.close(); });
let savedToast = 0;
function setSetting(patch) {
  Object.assign(S.settings, patch);
  send('settings.set', { settings: patch });
  renderStatus();
  if (dialog.open) renderSettings(true);
  if (!S.chat.items.length && !S.viewing) renderFeed();
  if (Date.now() - savedToast > 4000) { savedToast = Date.now(); toast(COPY.settings.saved); }
}
function renderSettingsNote() {
  const n = $('#settings-note');
  if (n) n.textContent = BUSY.has(S.status) ? COPY.settings.duringRun : COPY.settings.footer;
}
function renderSettings(keepFocus) {
  const body = $('#settings-body');
  if (!body) return;
  const focusName = keepFocus && document.activeElement && body.contains(document.activeElement) ? document.activeElement.name + ':' + (document.activeElement.value || '') : null;
  const st = S.settings, O = S.options, C = COPY.settings;
  const set = (label, help, control, disabled) => h('div.set', { 'data-disabled': disabled ? '' : null }, h('span.set__label', { text: label }), help ? h('p.set__help', null, rich(help)) : null, control);

  const browsers = O.browsers && O.browsers.length ? O.browsers : ['extension', 'chromium', 'chrome', 'msedge'];
  const browserSel = h('select.select', { name: 'browser', 'aria-label': C.browser, on: { change: (e) => setSetting({ browser: e.target.value }) } },
    browsers.map((b) => h('option', { value: optId(b), selected: optId(b) === st.browser, text: optLabel(b, COPY.browsers[optId(b)]) })));

  const ext = st.browser === 'extension';
  const head = h('label.toggle', { title: ext ? C.headlessOff : null }, h('span', null, h('span.set__label', { text: C.headless }), h('span.set__help', { text: ext ? C.headlessOff : C.headlessHelp })),
    h('input', { type: 'checkbox', name: 'headless', checked: !!st.headless && !ext, disabled: ext, on: { change: (e) => setSetting({ headless: e.target.checked }) } }));

  const have = new Set((O.providers || []).map(optId));
  const provList = ['auto', 'anthropic', 'openai'];
  const keyVar = { anthropic: 'ANTHROPIC_API_KEY', openai: 'OPENAI_API_KEY' };
  const provSel = h('select.select', { name: 'provider', 'aria-label': C.provider, on: { change: (e) => setSetting({ provider: e.target.value, model: '' }) } },
    provList.map((p) => {
      const off = p !== 'auto' && !have.has(p);
      return h('option', { value: p, selected: (st.provider || 'auto') === p, disabled: off, title: off ? fmt(C.providerNoKey, { provider: COPY.providers[p], key_var: keyVar[p] }).replace(/`/g, '') : null, text: COPY.providers[p] || p });
    }));

  const prov = st.provider && st.provider !== 'auto' ? st.provider : optId((O.providers || [])[0]);
  const models = (O.models && O.models[prov]) || [];
  const modelSel = h('select.select', { name: 'model', 'aria-label': C.model, on: { change: (e) => setSetting({ model: e.target.value }) } },
    h('option', { value: '', selected: !st.model, text: C.modelDefault }),
    models.map((m) => h('option', { value: optId(m), selected: optId(m) === st.model, text: optLabel(m) })));

  const efforts = O.efforts && O.efforts.length ? O.efforts : ['low', 'medium', 'high', 'xhigh', 'max'];
  const effort = h('div.seg', { role: 'radiogroup', 'aria-label': C.effort }, efforts.map((e) => h('label', null,
    h('input', { type: 'radio', name: 'effort', value: optId(e), checked: optId(e) === st.effort, on: { change: () => setSetting({ effort: optId(e) }) } }),
    optLabel(e, COPY.efforts[optId(e)]))));

  const choice = (v, label, danger) => h(`label.choice${danger ? '.choice--danger' : ''}`, null,
    h('input', { type: 'radio', name: 'approve', value: v, checked: (st.approve || 'risky') === v, on: { change: () => setSetting({ approve: v }) } }),
    h('b', { text: label }));
  const approve = h('div', null, h('div.choices', { role: 'radiogroup', 'aria-label': C.approve }, choice('risky', C.approveRisky), choice('all', C.approveAll), choice('none', C.approveNone, true)),
    st.approve === 'none' ? h('div.warn-box', { role: 'alert' }, h('strong', { text: C.approveNoneTitle }), ' ', C.approveNoneWarn) : null);

  const allow = h('textarea.textarea', { name: 'allow', 'aria-label': C.allow, placeholder: C.allowPlaceholder, spellcheck: false,
    on: { change: (e) => setSetting({ allow: e.target.value.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean) }) } });
  allow.value = (st.allow || []).join(', ');

  body.replaceChildren(
    set(C.browser, C.browserHelp, browserSel),
    h('div.set', { 'data-disabled': ext ? '' : null }, head),
    set(C.provider, C.providerHelp, provSel),
    set(C.model, null, modelSel),
    set(C.effort, C.effortHelp, effort),
    set(C.approve, C.approveHelp, approve),
    set(C.allow, C.allowHelp, allow));
  renderSettingsNote();
  if (focusName) {
    const [name, value] = focusName.split(':');
    const el = $$(`[name="${name}"]`, body).find((x) => x.type !== 'radio' || x.value === value);
    el && el.focus();
  }
}

/* ------------------------------------------------------------------ menu, keys, actions */
function closeMenu() { app.dataset.menu = 'closed'; }
document.addEventListener('click', (e) => {
  const a = e.target.closest('[data-action]');
  if (!a) return;
  const act = a.dataset.action;
  if (act === 'new-chat') newChat();
  else if (act === 'settings-open') openSettings();
  else if (act === 'stop') stop();
  else if (act === 'frame-refresh') refreshFrame();
  else if (act === 'live-toggle') toggleLive();
  else if (act === 'menu-open') { app.dataset.menu = 'open'; $('.side__new').focus(); }
  else if (act === 'menu-close') closeMenu();
});
document.addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); newChat(); return; }
  if (e.key === 'Escape') {
    if (app.dataset.menu === 'open') closeMenu();
    else if (app.dataset.live === 'open') toggleLive(false);
    return;
  }
  if (e.ctrlKey || e.metaKey || e.altKey || dialog.open || (helpDialog && helpDialog.open)) return;
  const k = e.key.toLowerCase();
  if (k !== 'y' && k !== 'n') return;
  const t = e.target;
  // typing in the composer (or any field) never answers a card, unless the composer is empty
  if (t && (t.tagName === 'INPUT' || t.tagName === 'SELECT' || (t.tagName === 'TEXTAREA' && (t !== prompt || prompt.value)))) return;
  const p = pendingApproval();
  if (!p || S.viewing) return;
  e.preventDefault();
  answer(p.id, k === 'y');
});

/* ------------------------------------------------------------------ start */
for (const el of $$('[data-copy]')) {
  const v = get(el.dataset.copy);
  if (typeof v !== 'string') continue;
  if (el.dataset.copyAttr) el.setAttribute(el.dataset.copyAttr, v); else el.textContent = v;
}
renderStatus(); renderLive(); renderHistory(); renderFeed();
connect();
prompt.focus({ preventScroll: true });
