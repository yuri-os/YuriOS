/** @vitest-environment jsdom */
/* What is waiting on you, in the chat column (SPEC §41.7, §23.2). A block stage
 * parked for your OK, or an edit she queued, is a `role: "ask"` row: a card
 * with the same two answers the inner-life panel has. Answered here, in the
 * panel or in another room, it says what you said instead of asking again —
 * live from `ask_settled`, and after a reload from the row's folded answer. */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const SOURCE = readFileSync(resolve(process.cwd(), 'js/chat.js'), 'utf8');

class FakeEventSource {
  static instances = [];

  constructor(url) {
    this.url = url;
    this.close = vi.fn();
    FakeEventSource.instances.push(this);
  }

  send(event) {
    this.onmessage({ data: JSON.stringify(event) });
  }
}

const STAGE = {
  id: 'a1', role: 'ask', ts: '2026-12-04T09:00:00',
  text: 'Where you two are: she thinks she has reached devoted (from close).',
  ask: { kind: 'block', ref: 'bp-1', block: 'slow-burn', title: 'Where you two are',
         var: 'stage', from: 'close', to: 'devoted',
         evidence: ['you remembered the <lighthouse>'] },
};

const EDIT = {
  id: 'a2', role: 'ask', ts: '2026-12-04T09:01:00',
  text: "She'd like to change PERSONA.md — grown",
  ask: { kind: 'edit', ref: 'e-7', surface: 'soul/PERSONA.md', reason: 'grown',
         diff: ['-old line', '+new line', ' kept'] },
};

let history;
let posts;
let answer;

beforeEach(() => {
  document.body.innerHTML = '<div id="messages"></div>';
  window.YuriOSRuntime = { apiPath: (path) => path, httpPath: (path) => path };
  history = [];
  posts = [];
  answer = { ok: true, status: 200, json: async () => ({}) };
  vi.stubGlobal('fetch', vi.fn(async (url, init) => {
    if (String(url).startsWith('/api/history')) {
      return { ok: true, json: async () => ({ messages: history }) };
    }
    if (url === '/api/inbox') return { ok: true, json: async () => ({ entries: [] }) };
    if (init?.method === 'POST') {
      posts.push({ url, body: JSON.parse(init.body) });
      return answer;
    }
    return { ok: true, json: async () => ({}) };
  }));
  vi.stubGlobal('EventSource', FakeEventSource);
  // eslint-disable-next-line no-new-func
  new Function(SOURCE)();
});

afterEach(() => {
  vi.unstubAllGlobals();
  FakeEventSource.instances = [];
  delete window.WorldChat;
  delete window.YuriOSRuntime;
  document.body.innerHTML = '';
});

async function open() {
  await window.WorldChat.connect();
  const stream = FakeEventSource.instances[0];
  stream.onopen();
  return stream;
}

const card = (id) => document.querySelector(`#messages .msg.ask[data-message-id="${id}"]`);
const click = (id, which) => card(id).querySelector(`[data-ask-answer="${which}"]`).click();

it('draws a parked stage as a question, not a line she said', async () => {
  const stream = await open();
  stream.send({ type: 'message', ...STAGE });
  await vi.waitFor(() => expect(card('a1')).toBeTruthy());
  const el = card('a1');
  expect(el.classList.contains('her')).toBe(false);
  expect(el.textContent).toContain('she thinks she has reached devoted (from close)');
  // her words are quoted, and escaped — a quote is data, never markup
  expect(el.querySelector('.ask-quotes li').textContent).toContain('the <lighthouse>');
  expect(el.querySelector('.ask-quotes lighthouse')).toBeNull();
  expect([...el.querySelectorAll('button')].map((b) => b.textContent))
    .toEqual(['approve', 'not yet']);
});

it('answers a stage through its block, and settles when the host says so', async () => {
  const stream = await open();
  stream.send({ type: 'message', ...STAGE });
  await vi.waitFor(() => expect(card('a1')).toBeTruthy());
  click('a1', 'yes');
  await vi.waitFor(() => expect(posts).toHaveLength(1));
  // the question shown, by its ref: a stage parked since is not this one
  expect(posts[0]).toEqual({ url: '/api/mind/blocks/slow-burn/pending',
                             body: { approve: true, ref: 'bp-1' } });
  stream.send({ type: 'ask_settled', id: 'a1',
                answer: { outcome: 'yes', to: 'devoted', at: '2026-12-04T09:02:00' } });
  expect(card('a1').classList.contains('settled')).toBe(true);
  expect(card('a1').querySelector('button')).toBeNull();
  expect(card('a1').textContent).toContain('you said yes — devoted');
});

it('answers an edit through the edit queue, and says it lands on her tick', async () => {
  const stream = await open();
  stream.send({ type: 'message', ...EDIT });
  await vi.waitFor(() => expect(card('a2')).toBeTruthy());
  expect(card('a2').textContent).toContain('PERSONA.md');
  expect(card('a2').querySelector('.ask-diff .add').textContent).toBe('+new line');
  expect([...card('a2').querySelectorAll('button')].map((b) => b.textContent))
    .toEqual(['approve', 'reject']);
  click('a2', 'no');
  await vi.waitFor(() => expect(card('a2').textContent).toContain('next tick'));
  expect(posts[0]).toEqual({ url: '/api/mind/edits/e-7', body: { approve: false } });
  expect(card('a2').querySelector('button').disabled).toBe(true);
  stream.send({ type: 'ask_settled', id: 'a2', answer: { outcome: 'no' } });
  expect(card('a2').textContent).toContain('you said no');
});

it('settles when you answered somewhere else — the panel, another room', async () => {
  const stream = await open();
  stream.send({ type: 'message', ...STAGE });
  await vi.waitFor(() => expect(card('a1')).toBeTruthy());
  stream.send({ type: 'ask_settled', id: 'a1', answer: { outcome: 'gone' } });
  expect(posts).toEqual([]);
  expect(card('a1').textContent).toContain('no longer waiting');
});

it('a card answered while the room was not listening settles on reconnect', async () => {
  // A laptop asleep while the stage was replaced or answered elsewhere: the
  // catch-up skips rows the page has already drawn, so the card would keep
  // its buttons — and they would answer whatever is waiting in its place.
  const stream = await open();
  stream.send({ type: 'message', ...STAGE });
  await vi.waitFor(() => expect(card('a1')).toBeTruthy());
  history = [{ ...STAGE, answer: { outcome: 'gone' } }];
  stream.onopen();                                   // the stream came back
  await vi.waitFor(() => expect(card('a1').classList.contains('settled')).toBe(true));
  expect(card('a1').querySelector('button')).toBeNull();
  expect(card('a1').textContent).toContain('no longer waiting');
});

it('draws the answer after a reload, not the buttons again', async () => {
  history = [{ ...STAGE, answer: { outcome: 'no' } }];
  await open();
  await vi.waitFor(() => expect(card('a1')).toBeTruthy());
  expect(card('a1').querySelector('button')).toBeNull();
  expect(card('a1').textContent).toContain('you said not yet — still close');
});

it('keeps the question and says why when an answer does not take', async () => {
  answer = { ok: false, status: 409, json: async () => ({ detail: 'slow-burn has nothing waiting for you' }) };
  const stream = await open();
  stream.send({ type: 'message', ...STAGE });
  await vi.waitFor(() => expect(card('a1')).toBeTruthy());
  click('a1', 'yes');
  await vi.waitFor(() => expect(card('a1').querySelector('.ask-note.error')).toBeTruthy());
  expect(card('a1').textContent).toContain('nothing waiting for you');
  expect(card('a1').querySelector('[data-ask-answer="yes"]').disabled).toBe(false);
});
