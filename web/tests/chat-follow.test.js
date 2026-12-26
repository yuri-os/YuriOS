/** @vitest-environment jsdom */
// The column follows the conversation until the reader scrolls up, and only
// then. jsdom lays nothing out, so the geometry here is stated by hand.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const SOURCE = readFileSync(resolve(process.cwd(), 'js/chat.js'), 'utf8');
let es, box, resized, content, view, top, n;

beforeEach(async () => {
  [content, view, top, n] = [1000, 400, 0, 0];
  document.body.innerHTML = '<div id="messages" style="overflow-y:auto"></div>';
  box = document.getElementById('messages');
  Object.defineProperties(box, {
    scrollHeight: { get: () => content },
    clientHeight: { get: () => view },
    scrollTop: { get: () => top, set: (v) => { top = Math.max(0, Math.min(v, content - view)); } },
  });
  window.YuriOSRuntime = { apiPath: (path) => path, httpPath: (path) => path };
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true,
    json: async () => ({ messages: [], entries: [] }) })));
  vi.stubGlobal('EventSource', class { constructor() { es = this; } close() {} });
  vi.stubGlobal('ResizeObserver', class {
    constructor(cb) { resized = cb; } observe() {} unobserve() {} });
  // eslint-disable-next-line no-new-func
  new Function(SOURCE)();
  await window.WorldChat.connect();
  es.onopen();
  await new Promise((r) => { setTimeout(r, 0); });
  say();
});

afterEach(() => {
  vi.unstubAllGlobals();
  delete window.WorldChat;
  delete window.YuriOSRuntime;
  document.body.innerHTML = '';
});

const say = () => {
  n += 1;
  content += 100;
  es.onmessage({ data: JSON.stringify({ type: 'message', id: `m${n}`, role: 'assistant',
    text: 'a line', ts: `2027-01-15T08:00:0${n}` }) });
};
const away = () => content - view - top;
const scrolled = () => box.dispatchEvent(new Event('scroll'));
const readerTo = (v) => { box.scrollTop = v; scrolled(); };

it('keeps following when something other than the reader moved the bottom', () => {
  // the composer opened up, and a scroll event for the last line lands after it
  view = 200;
  scrolled();
  expect(away()).toBe(200);
  say();
  expect(away()).toBe(0);
});

it('catches up by itself when a picture loads or the column gets shorter', () => {
  content += 500;
  resized();
  expect(away()).toBe(0);
  view = 300;
  resized();
  expect(away()).toBe(0);
});

it('stays put once the reader scrolls up, however little, until they come back', () => {
  readerTo(top - 20);
  const at = top;
  say();
  resized();
  expect(top).toBe(at);
  readerTo(content);
  say();
  expect(away()).toBe(0);
});

it('stays where it was sent when asked to show an earlier line', () => {
  window.WorldChat.stopFollowing();
  box.scrollTop = 100;
  resized();
  expect(top).toBe(100);
});
