/** @vitest-environment jsdom */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { afterEach, expect, it, vi } from 'vitest';

const SOURCE = readFileSync(resolve(process.cwd(), 'js/chat.js'), 'utf8');

/* Which stream a room opens is the presence contract (SPEC §16.2): a room
 * attaching *is* you arriving. The one room that is not company on its own is
 * the text room framed in a World's resident panel — there the world page owns
 * presence, spatially, and the frame attaches as a drain (SPEC §40.7). The
 * mind debug page drains too, but from mind.js, not from here (§24.3). */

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
  delete document.documentElement.dataset.room;
  delete document.documentElement.dataset.embed;
  document.body.innerHTML = '';
});

async function streamUrl({ room, embed } = {}) {
  if (room) document.documentElement.dataset.room = room;
  if (embed) document.documentElement.dataset.embed = embed;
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
  expect(FakeEventSource.instances).toHaveLength(1);
  return FakeEventSource.instances[0].url;
}

it('the sanctuary attaches as presence', async () => {
  expect(await streamUrl()).toBe('/api/events');
});

it('the Live2D room attaches as presence', async () => {
  expect(await streamUrl({ room: 'Live2D' })).toBe('/api/events');
});

it('the text room is still presence, only without a body', async () => {
  expect(await streamUrl({ room: 'Text' })).toBe('/api/events?body=0');
});

it('framed in a World, the text room drains and leaves presence to the world', async () => {
  expect(await streamUrl({ room: 'Text', embed: 'world' }))
    .toBe('/api/events?presence=0');
});

it('only the World frame turns presence off', async () => {
  expect(await streamUrl({ room: 'Text', embed: 'elsewhere' }))
    .toBe('/api/events?body=0');
});
