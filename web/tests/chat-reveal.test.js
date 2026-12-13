/** @vitest-environment jsdom */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { afterEach, expect, it, vi } from 'vitest';

const SOURCE = readFileSync(resolve(process.cwd(), 'js/chat.js'), 'utf8');

class FakeEventSource {
  static instances = [];

  constructor(url) {
    this.url = url;
    this.close = vi.fn();
    FakeEventSource.instances.push(this);
  }
}

afterEach(() => {
  localStorage.clear();
  vi.unstubAllGlobals();
  FakeEventSource.instances = [];
  delete window.WorldChat;
  delete window.YuriOSRuntime;
  document.body.innerHTML = '';
});

/* A room with its transcript mounted and the bus attached. */
async function room({ reduced = false, character = 'yuri', history = [] } = {}) {
  document.body.innerHTML = '<div id="messages"></div>';
  window.YuriOSRuntime = {
    apiPath: (path) => path,
    httpPath: (path) => path,
    sessionKey: (key) => key + '.' + character,
  };
  if (reduced) {
    vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: true })));
  }
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    if (String(url).startsWith('/api/history')) {
      return { ok: true, json: async () => ({ messages: history }) };
    }
    if (url === '/api/inbox') {
      return { ok: true, json: async () => ({ entries: [] }) };
    }
    throw new Error(`unexpected request: ${url}`);
  }));
  vi.stubGlobal('EventSource', FakeEventSource);

  // eslint-disable-next-line no-new-func
  new Function(SOURCE)();
  await window.WorldChat.connect();
  const es = FakeEventSource.instances.at(-1);
  es.onopen();
  return es;
}

const bubble = () => document.querySelector('.msg.her.draft');
const draft = (es, text) =>
  es.onmessage({ data: JSON.stringify({ type: 'draft', text }) });
const settle = (ms = 260) => new Promise((resolve) => setTimeout(resolve, ms));

/* Long enough to take more than one frame, with a last word to look for. */
const LONG = `She is here, and she is talking. ${'word '.repeat(40)}zebra`;

it('unfolds a draft into the bubble instead of swapping the sentence in', async () => {
  const es = await room();
  draft(es, LONG);

  // the first frame is the first slice, not the whole sentence
  await settle(48);
  expect(bubble().textContent).not.toContain('zebra');

  await settle();
  expect(bubble().textContent).toContain('zebra');
});

it('never invents or reorders: the bubble always ends as the published text', async () => {
  const es = await room();
  draft(es, 'Hello, Dane.');
  await settle();
  draft(es, 'Hello, Dane. I am here.');
  await settle();

  expect(bubble().textContent.endsWith('Hello, Dane. I am here.')).toBe(true);
  expect(bubble().textContent.match(/Hello, Dane\./g)).toHaveLength(1);
});

it('a reply too long to unfold is simply shown', async () => {
  const es = await room();
  const huge = 'word '.repeat(400);          // past REVEAL_MAX_CHARS
  draft(es, huge);
  expect(bubble().textContent.endsWith(huge)).toBe(true);
});

it('prefers-reduced-motion gets it whole, at once', async () => {
  const es = await room({ reduced: true });
  draft(es, 'Hello, Dane. I am here.');
  expect(bubble().textContent).toContain('I am here.');
});

it('her committed line takes the unfolded draft down', async () => {
  const es = await room();
  draft(es, 'Hello, Dane.');
  await settle(32);
  es.onmessage({
    data: JSON.stringify({
      type: 'message', id: 'm1', role: 'assistant', text: 'Hello, Dane.',
      ts: '2026-11-25T20:00:00',
    }),
  });
  expect(document.querySelector('.msg.her.draft')).toBeNull();
});

const send = (es, data) => es.onmessage({ data: JSON.stringify(data) });

it('shows just the timer by default and fetches the committed variant on demand', async () => {
  const es = await room();
  await settle(5);
  const thought = { type: 'reasoning', id: 'a', ms: 11000 };
  send(es, { type: 'typing', on: true });
  send(es, { ...thought, active: true, delta: '<img src=x> **a**' });
  const panel = document.querySelector('.msg-thought');
  expect(panel.open).toBe(false);
  expect(panel.querySelector('summary').textContent).toContain('Thinking for 11 seconds');
  expect(document.querySelector('.typing')).toBeNull();
  send(es, { ...thought, active: false, delta: ' b' });
  expect(panel.open).toBe(false);
  expect(panel.querySelector('img')).toBeNull();
  expect(panel.textContent).toContain('<img src=x> **a** b');
  send(es, { ...thought, clear: true });
  expect(panel.isConnected).toBe(false);

  const message = { type: 'message', id: 'm', role: 'assistant', text: 'Tea.',
    reasoning: { id: 'a', ms: 11000, tokens: 327 } };
  send(es, message);
  const saved = document.querySelector('.msg-thought');
  expect(saved.open).toBe(false);
  expect(saved.textContent).toBe('Thought for 11 seconds · 327 tokens');
  expect(fetch.mock.calls.some(([url]) => url.includes('reasoning'))).toBe(false);
  fetch.mockResolvedValueOnce({ ok: true, json: async () => ({ text: '<b>tea</b>' }) });
  saved.querySelector('summary').click();
  await settle(20);
  expect(fetch).toHaveBeenCalledWith('/api/reasoning/a', { cache: 'no-store' });
  expect(saved.textContent).toContain('<b>tea</b>');
  expect(saved.querySelector('b')).toBeNull();
  send(es, { ...message, type: 'swipe', regenerable: true });
  expect(document.querySelector('.msg-thought').open).toBe(true);
  send(es, { ...message, type: 'swipe', swipe: 1, swipes: 2, reasoning: null });
  expect(document.querySelector('.msg-thought')).toBeNull();
});

it('keeps the live choice through tools and commit, and uses it for future replies', async () => {
  const es = await room();
  await settle(5);
  const thought = { type: 'reasoning', id: 'a', ms: 1000, active: true, delta: 'Plan' };
  const live = () => document.querySelector('.reasoning details');
  send(es, thought);
  live().querySelector('summary').click();
  expect(live().open).toBe(true);
  send(es, { ...thought, active: false, delta: ' one' });
  expect(live().open).toBe(true);
  send(es, { ...thought, delta: ' two' });
  expect(live().querySelector('.thought-text').textContent).toBe('Plan one two');
  send(es, { ...thought, clear: true });
  fetch.mockResolvedValueOnce({ ok: true, json: async () => ({ text: 'Plan one two' }) });
  send(es, { type: 'message', id: 'm', role: 'assistant', text: 'Tea.',
    reasoning: { id: 'a', ms: 2000 } });
  await settle(20);
  const saved = document.querySelector('details[data-reasoning="a"]');
  expect(saved.open).toBe(true);
  expect(saved.textContent).toContain('Plan one two');
  send(es, { ...thought, id: 'b' });
  expect(live().open).toBe(true);
  live().querySelector('summary').click();
  send(es, { ...thought, id: 'b', active: false });
  expect(live().open).toBe(false);
  send(es, { ...thought, id: 'b', clear: true });
  send(es, { ...thought, id: 'c' });
  expect(live().open).toBe(false);
  expect(saved.open).toBe(true);
  send(es, { ...thought, id: 'c', clear: true });
});

it('remembers the last choice per character on reload without expanding old history', async () => {
  const event = { type: 'reasoning', id: 'next', ms: 2000, active: true, delta: 'Plan' };
  const history = [{ id: 'old', role: 'assistant', text: 'Tea.', reasoning: { id: 'old', ms: 50 } }];
  let es = await room({ history });
  await settle(10);
  fetch.mockResolvedValueOnce({ ok: true, json: async () => ({ text: 'Earlier plan' }) });
  document.querySelector('.msg-thought summary').click();
  await settle(15);
  es = await room({ character: 'other' });
  send(es, event);
  expect(document.querySelector('.reasoning details').open).toBe(false);
  send(es, { ...event, clear: true });
  es = await room({ history });
  await settle(10);
  expect(document.querySelector('.msg-thought').open).toBe(false);
  expect(fetch.mock.calls.some(([url]) => url.includes('reasoning'))).toBe(false);
  send(es, event);
  expect(document.querySelector('.reasoning details').open).toBe(true);
  document.querySelector('.reasoning summary').click();
  send(es, { ...event, clear: true });
  es = await room();
  send(es, event);
  expect(document.querySelector('.reasoning details').open).toBe(false);
  send(es, { ...event, clear: true });
});

it('takes a default another tab saved after this one connected', async () => {
  const event = { type: 'reasoning', id: 'x', ms: 0, active: true, delta: 'Plan' };
  const live = () => document.querySelector('.reasoning details');
  const es = await room();
  await settle(5);
  // Another room on this character opens a disclosure, later closes one.
  localStorage.setItem('yurios.pref.thoughtsOpen.yuri', '1');
  send(es, event);
  expect(live().open).toBe(true);
  send(es, { ...event, clear: true });
  localStorage.setItem('yurios.pref.thoughtsOpen.yuri', '0');
  send(es, { ...event, id: 'y' });
  expect(live().open).toBe(false);
  send(es, { ...event, id: 'y', clear: true });
});

it('keeps the ticking timer and the stream out of what a screen reader hears', async () => {
  const es = await room();
  await settle(5);
  const event = { type: 'reasoning', id: 'q', ms: 3000, active: true, delta: 'Plan' };
  send(es, event);
  const panel = document.querySelector('.reasoning details');
  const label = panel.querySelector('summary');
  expect(panel.getAttribute('aria-live')).toBe('off');
  const first = label.textContent;
  expect(first).toContain('Thinking for 3 seconds');
  await settle(600);
  expect(label.textContent).not.toBe(first);
  expect(label.getAttribute('aria-label')).toBe('Thinking');
  send(es, { ...event, active: false, ms: 4000 });
  expect(label.hasAttribute('aria-label')).toBe(false);
  expect(label.textContent).toBe('Thought for 4 seconds');
  send(es, { ...event, clear: true });
  send(es, { type: 'message', id: 'mq', role: 'assistant', text: 'Tea.',
    reasoning: { id: 'q', ms: 4000 } });
  await settle(5);
  const saved = document.querySelector('details[data-reasoning="q"]');
  expect(saved.getAttribute('aria-live')).toBe('off');
  expect(saved.querySelector('summary').hasAttribute('aria-label')).toBe(false);
});

it('keeps both panels of a reply in step when her line lands before the clear', async () => {
  // The muted voice room posts her line inside the reasoning observer, so the
  // committed panel is drawn while the live one is still up.
  const reasoned = (id) => fetch.mockResolvedValueOnce(
    { ok: true, json: async () => ({ text: 'Plan ' + id }) });
  const land = async (id) => {
    send(es, { type: 'reasoning', id, ms: 100, active: false, delta: 'Plan' });
    send(es, { type: 'message', id: 'm' + id, role: 'assistant', text: 'Tea.',
      reasoning: { id, ms: 100 } });
    await settle(20);
    return [document.querySelector(`details[data-reasoning="${id}"]`),
            document.querySelector('.reasoning details')];
  };
  localStorage.setItem('yurios.pref.thoughtsOpen.yuri', '1');
  const es = await room();
  await settle(5);
  reasoned('v');
  let [saved, live] = await land('v');
  expect([saved.open, live.open]).toEqual([true, true]);
  live.querySelector('summary').click();
  send(es, { type: 'reasoning', id: 'v', clear: true });
  await settle(5);
  expect(saved.open).toBe(false);
  expect(localStorage.getItem('yurios.pref.thoughtsOpen.yuri')).toBe('0');
  // …and the other way: opening the live one opens and fills her line's.
  [saved, live] = await land('w');
  expect([saved.open, live.open]).toEqual([false, false]);
  reasoned('w');
  live.querySelector('summary').click();
  send(es, { type: 'reasoning', id: 'w', clear: true });
  await settle(20);
  expect(saved.open).toBe(true);
  expect(saved.textContent).toContain('Plan w');
});

it('clears live disclosures on a cancelled pass or lost connection', async () => {
  const es = await room();
  const event = { type: 'reasoning', id: 't', ms: 0, active: true, delta: 'a' };
  send(es, event);
  send(es, { ...event, clear: true });
  expect(document.querySelector('.reasoning')).toBeNull();
  send(es, event);
  es.onerror();
  expect(document.querySelector('.reasoning')).toBeNull();
});
