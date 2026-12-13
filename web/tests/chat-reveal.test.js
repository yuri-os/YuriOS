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
  vi.unstubAllGlobals();
  FakeEventSource.instances = [];
  delete window.WorldChat;
  delete window.YuriOSRuntime;
  document.body.innerHTML = '';
});

/* A room with its transcript mounted and the bus attached. */
async function room({ reduced = false } = {}) {
  document.body.innerHTML = '<div id="messages"></div>';
  window.YuriOSRuntime = {
    apiPath: (path) => path,
    httpPath: (path) => path,
  };
  if (reduced) {
    vi.stubGlobal('matchMedia', vi.fn(() => ({ matches: true })));
  }
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    if (String(url).startsWith('/api/history')) {
      return { ok: true, json: async () => ({ messages: [] }) };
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
  const es = FakeEventSource.instances[0];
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

it('shows live provider text safely, collapses and fetches the committed variant on demand', async () => {
  const es = await room();
  await settle(5);
  const thought = { type: 'reasoning', id: 'a', ms: 11000 };
  send(es, { type: 'typing', on: true });
  send(es, { ...thought, active: true, delta: '<img src=x> **a**' });
  const panel = document.querySelector('.msg-thought');
  expect(panel.open).toBe(true);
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
