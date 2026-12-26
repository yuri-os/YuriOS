/** @vitest-environment jsdom */
// A picture on its way (SPEC §7.6b): the row says what the camera is doing and
// how long is left, is docked under the column, and goes when the picture lands.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const SOURCE = readFileSync(resolve(process.cwd(), 'js/chat.js'), 'utf8');
const NOW = 1_800_000_000_000;
let es;

beforeEach(async () => {
  vi.useFakeTimers({ now: NOW });
  document.body.innerHTML = '<div id="messages"></div><div class="composer"></div>';
  window.YuriOSRuntime = { apiPath: (path) => path, httpPath: (path) => path };
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true,
    json: async () => ({ messages: [], entries: [] }) })));
  vi.stubGlobal('EventSource', class { constructor() { es = this; } close() {} });
  // eslint-disable-next-line no-new-func
  new Function(SOURCE)();
  await window.WorldChat.connect();
  es.onopen();
  await vi.advanceTimersByTimeAsync(0);
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  delete window.WorldChat;
  delete window.YuriOSRuntime;
  document.body.innerHTML = '';
});

const send = (m) => es.onmessage({ data: JSON.stringify(m) });
const progress = (extra) => send({ type: 'selfie_progress', id: 's1', noun: 'selfie',
  started: NOW / 1000 - 42, phase: 'drawing', label: 'drawing', ...extra });
const row = () => document.querySelector('.shot');

it('says the phase, the step and the time left', () => {
  progress({ step: 12, steps: 30, percent: 23, eta_s: 118 });
  expect(row().querySelector('.shot-line').textContent).toMatch(/is taking a selfie: drawing$/);
  expect(row().querySelector('.shot-meta').textContent).toBe('0:42 · step 12 of 30about 2 min left');
  expect(row().querySelector('.shot-bar i').style.width).toBe('23%');
  expect(row().querySelector('[role=progressbar]').getAttribute('aria-valuenow')).toBe('23');
});

it('counts up on its own, with no claim it cannot make', () => {
  progress({ phase: 'loading', label: 'loading the camera' });
  expect(row().querySelector('.shot-bar').classList.contains('unknown')).toBe(true);
  vi.advanceTimersByTime(5000);
  expect(row().querySelector('.shot-meta').textContent).toBe('0:47');
});

it('is one row, docked between the column and the composer', () => {
  progress({ step: 1, steps: 30 });
  send({ type: 'message', id: 'm1', role: 'assistant', text: 'almost', ts: '2027-01-15T08:00:00' });
  progress({ step: 2, steps: 30 });
  send({ type: 'draft', text: 'and then' });
  expect(document.querySelectorAll('.shot')).toHaveLength(1);
  const tray = row().parentElement;
  expect(tray.previousElementSibling.id).toBe('messages');
  expect(tray.nextElementSibling.className).toBe('composer');
});

it('stacks two in one tray, which goes with the last of them', () => {
  progress({});
  progress({ id: 's2', phase: 'queued', label: 'waiting its turn' });
  expect(document.querySelectorAll('.shots')).toHaveLength(1);
  expect(document.querySelectorAll('.shots > .shot')).toHaveLength(2);
  send({ type: 'selfie_status', id: 's1', state: 'failed' });
  expect(document.querySelectorAll('.shots > .shot')).toHaveLength(1);
  send({ type: 'selfie_status', id: 's2', state: 'failed' });
  expect(document.querySelector('.shots')).toBeNull();
});

it('gives its place to the picture', () => {
  progress({ step: 30, steps: 30 });
  send({ type: 'message', id: 'm2', role: 'assistant', text: '', selfie_id: 's1',
    image_url: '/selfies/a.png', ts: '2027-01-15T08:00:00' });
  expect(row()).toBeNull();
  expect(document.querySelector('.msg img')).not.toBeNull();
});

it('goes when the render is stopped, and when the stream comes back without it', () => {
  progress({});
  send({ type: 'selfie_status', id: 's1', state: 'cancelled' });
  expect(row()).toBeNull();
  progress({});
  es.onopen();
  expect(row()).toBeNull();
});
