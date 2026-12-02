/** @vitest-environment jsdom */
/* A draft belongs to one turn (SPEC §2.6/§10.5). When that turn ends, or when
 * her committed line lands, the bubble goes — including by a path that never
 * calls `addMsg` (a deduped line, a recovery), because a dim copy of her reply
 * under the real one is what a left-standing draft looks like. */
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
  await new Promise((resolve) => setTimeout(resolve, 20));
  return es;
}

const draft = () => document.querySelector('.msg.her.draft');
const settle = (ms = 60) => new Promise((resolve) => setTimeout(resolve, ms));
const send = (es, body) => es.onmessage({ data: JSON.stringify(body) });

it('a draft does not outlive the turn it belongs to', async () => {
  const es = await room();
  send(es, { type: 'draft', text: 'Half a thou' });
  await settle();
  expect(draft()).not.toBeNull();

  window.WorldChat.setBusy(false);          // the turn is over
  expect(draft()).toBeNull();
});

it('her committed line takes the draft down, even for a line already drawn', async () => {
  const es = await room();
  const line = { type: 'message', id: 'a1', role: 'assistant', text: 'Hello, you.',
                 ts: '2026-12-02T08:00:00' };
  send(es, { type: 'draft', text: 'Hello, you.' });
  await settle();
  send(es, line);                           // drawn; addMsg drops the draft
  expect(draft()).toBeNull();

  send(es, { type: 'draft', text: 'Hello, you.' });   // a stray draft, after the line
  await settle();
  expect(draft()).not.toBeNull();

  send(es, line);                           // same id: addMsg dedups…
  expect(draft()).toBeNull();               // …but the commit still clears it
});
