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

async function room() {
  document.body.innerHTML = '<div id="messages"></div>';
  window.YuriOSRuntime = { apiPath: (path) => path, httpPath: (path) => path };
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    if (String(url).startsWith('/api/history')) {
      return { ok: true, json: async () => ({ messages: [] }) };
    }
    if (url === '/api/inbox') return { ok: true, json: async () => ({ entries: [] }) };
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

const send = (es, body) => es.onmessage({ data: JSON.stringify(body) });
const wait = () => document.querySelector('.msg.her.typing');

it('says what her own work is, instead of dots that would be a lie', async () => {
  const es = await room();
  send(es, { type: 'hello', character: 'Yuri' });
  send(es, { type: 'typing', on: true });
  expect(wait().querySelectorAll('.typing-dots span')).toHaveLength(3);

  // the memory write takes the one model; a turn of yours is now waiting on it
  send(es, { type: 'busy', on: true, label: 'writing in her journal' });

  const note = wait().querySelector('.typing-note');
  expect(note).not.toBeNull();
  expect(note.textContent).toBe('Yuri is writing in her journal — just a sec.');
  expect(wait().querySelector('.typing-dots')).toBeNull();
  expect(wait().getAttribute('aria-label')).toBe('Yuri is writing in her journal');
});

it('goes back to dots when the model is free again', async () => {
  const es = await room();
  send(es, { type: 'typing', on: true });
  send(es, { type: 'busy', on: true, label: 'writing in her journal' });
  send(es, { type: 'busy', on: false, label: '' });

  expect(wait().querySelector('.typing-note')).toBeNull();
  expect(wait().querySelectorAll('.typing-dots span')).toHaveLength(3);
});

it('a busy label is text, never markup', async () => {
  const es = await room();
  send(es, { type: 'typing', on: true });
  send(es, { type: 'busy', on: true, label: '<img src=x onerror="window.pwned=1">' });

  expect(window.pwned).toBeUndefined();
  expect(wait().querySelector('img')).toBeNull();
  expect(wait().querySelector('.typing-note').textContent).toContain('<img');
});

it('her first word takes the whole line down, busy label or not', async () => {
  const es = await room();
  send(es, { type: 'typing', on: true });
  send(es, { type: 'busy', on: true, label: 'writing in her journal' });
  send(es, { type: 'draft', text: 'Here I am.' });

  expect(wait()).toBeNull();
});

it('a long wait says what it is waiting on instead of "just a sec"', async () => {
  // her model loading after a restart (SPEC §2.4): minutes, not a sec
  const es = await room();
  send(es, { type: 'hello', character: 'Yuri' });
  send(es, { type: 'typing', on: true });
  send(es, { type: 'busy', on: true, label: 'waking up',
             detail: 'loading YuriCore-9B-Q8_0.gguf into memory…' });

  const note = wait().querySelector('.typing-note');
  expect(note.textContent)
    .toBe('Yuri is waking up — loading YuriCore-9B-Q8_0.gguf into memory…');
  expect(wait().getAttribute('aria-label'))
    .toBe('Yuri is waking up — loading YuriCore-9B-Q8_0.gguf into memory…');

  // repainted as the load moves; text, never markup
  send(es, { type: 'busy', on: true, label: 'waking up', detail: '<b>42%</b>' });
  expect(wait().querySelector('b')).toBeNull();
  expect(wait().querySelector('.typing-note').textContent)
    .toBe('Yuri is waking up — <b>42%</b>');

  // and a hold with no detail is a sec again
  send(es, { type: 'busy', on: true, label: 'writing in her journal' });
  expect(wait().querySelector('.typing-note').textContent)
    .toBe('Yuri is writing in her journal — just a sec.');
});
