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
  delete window.WorldVoice;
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

const line = (es, body) => es.onmessage({ data: JSON.stringify(body) });

/* Her committed line is the end of the turn for the reader; the request that
 * asked for it is still open behind it, writing her memory (SPEC §10.5). */
it('her committed line releases the composer', async () => {
  const es = await room();
  const arrived = vi.fn();
  window.WorldVoice = { replyArrived: arrived };

  line(es, { type: 'message', id: 'm1', role: 'assistant', text: 'Hello.',
             ts: '2026-11-25T20:00:00', reply_to: 'req-1' });

  expect(arrived).toHaveBeenCalledTimes(1);
  expect(arrived).toHaveBeenCalledWith('req-1');
});

it('her reply to someone else is not the end of this wait', async () => {
  const es = await room();
  const arrived = vi.fn();
  window.WorldVoice = { replyArrived: arrived };

  // a reply to Telegram, or to a turn the host ran for another room: it names
  // no request of this page's, so it must not unlock the composer (SPEC §10.5)
  line(es, { type: 'message', id: 'm1', role: 'assistant', text: 'Got it.',
             ts: '2026-11-25T20:00:00', channel: 'telegram' });

  expect(arrived).not.toHaveBeenCalled();
});

it('a line she spoke unprompted is not the end of a wait', async () => {
  const es = await room();
  const arrived = vi.fn();
  window.WorldVoice = { replyArrived: arrived };

  // a reach-out, a murmur, a finished selfie: nothing was asked, so no request
  // is holding a composer for it
  line(es, { type: 'message', id: 'm1', role: 'assistant', text: 'Still here.',
             ts: '2026-11-25T20:00:00', proactive: true });
  // and a line of yours is the start of the wait, not the end
  line(es, { type: 'message', id: 'm2', role: 'user', text: 'hi',
             ts: '2026-11-25T20:00:01' });

  expect(arrived).not.toHaveBeenCalled();
});

/* A queued line leaving the queue (SPEC §2.6): its receipt stops saying
 * `queued`, and the line is still matched to its echo when that lands. */
it('a queued line reads sending once it leaves the queue', async () => {
  const es = await room();
  window.WorldChat.addPendingUser('later', 'q1', undefined, 'queued');
  const drawn = document.querySelector('[data-client-id="q1"]');
  expect(drawn.querySelector('.receipt').textContent).toBe('queued');

  window.WorldChat.markSending('q1');
  expect(drawn.querySelector('.receipt').textContent).toBe('sending…');

  line(es, { type: 'message', id: 'u9', role: 'user', text: 'later',
             client_id: 'q1', ts: '2026-11-25T20:00:00' });
  expect(document.querySelectorAll('#messages .msg')).toHaveLength(1);   // adopted, not doubled
});
