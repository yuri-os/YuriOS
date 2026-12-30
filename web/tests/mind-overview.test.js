/** @vitest-environment jsdom */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import page from '../mind/index.html?raw';

/* The overview (SPEC §24.5). What it decides: what to say when she is stopped,
 * when the server is older than the page, whether she cleared her own bar, and
 * which bus events are worth re-reading a day for. */

const T = 1_798_300_800;
const zero = { heard: 0, replied: 0, first: 0, decisions: 0, rest: 0, models: 0, hands: 0, photos: 0 };
const DAY = {
  name: 'Yuri', user: 'Sam', hours: 24, since: T, until: T + 5400, bucket_s: 3600, running: true,
  state: { state: 'IDLE', cadence_s: 60, since: T, reason: 'engaged_timeout', last_tick: T + 5300 },
  ribbon: [{ from: T, to: T + 3600, state: 'IDLE' }, { from: T + 3600, to: T + 5400, state: 'OFF' }],
  buckets: [{ t: T, ...zero, heard: 4, rest: 9 }, { t: T + 3600, ...zero, heard: 1 }],
  totals: { ...zero, heard: 5, rest: 9 },
  said: { you: { id: 'c-1', t: T, text: '<img src=x onerror=alert(1)>' }, her: null },
  acts: [{ id: 't-1', kind: 'reach', t: T, first_t: T, count: 81, failed: false, title: 'reached out', text: '', why: '' }],
  upkeep: 2, goals: [], spend: [], blocks: [], attention: [],
  weighing: { id: 't-9', t: T, gate: 0.4, chose: 'REST', items: [{ what: 'tool_step:write it down', score: 0.3, why: '' }] },
  limits: { reach_outs: { used: 3, cap: 3 }, hands: { used: 1, cap: 8 }, tokens: { used: 40, cap: 100, local: 0, calls: 2, capped: true } },
};
let routes, stream, asked;

const body = () => document.getElementById('stage-body');
const reads = () => asked.filter((url) => url.startsWith('/api/debug/day')).length;

beforeEach(() => {
  vi.resetModules();
  vi.spyOn(window, 'addEventListener');
  document.body.innerHTML = new DOMParser().parseFromString(page, 'text/html').body.innerHTML;
  window.YuriOSRuntime = { characterId: 'test', apiPath: (path) => path };
  vi.stubGlobal('matchMedia', () => ({ matches: false }));
  vi.stubGlobal('EventSource', class {
    constructor() { this.on = {}; stream = this; }
    addEventListener(type, fn) { this.on[type] = fn; }
  });
  history.replaceState(null, '', '#/overview');
  asked = [];
  routes = {
    '/api/debug/day?hours=24': DAY, '/api/debug/day?hours=72': { ...DAY, hours: 72 },
    '/api/debug/overview': { files: [{ name: 'ticks', path: 'traces/ticks.jsonl', bytes: 10 }], counts: { ticks: 7 } },
    '/api/debug/activity?limit=1': { current: { state: 'IDLE' } },
    '/api/mind': { next_tick_at: Date.now() / 1000 + 300, cadence_s: 60, dream_jobs: [], budget: {} },
  };
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    asked.push(url);
    return url in routes ? Response.json(routes[url]) : Response.json({ detail: 'no' }, { status: 503 });
  }));
});

afterEach(() => {
  for (const [type, listener] of window.addEventListener.mock.calls) window.removeEventListener(type, listener);
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  delete window.YuriOSRuntime;
});

const open = async (selector = '.ov-now') => {
  await import('../mind/mind.js');
  await vi.waitFor(() => expect(body().querySelector(selector)).not.toBeNull());
};
const send = (payload) => stream.on.message({ data: JSON.stringify(payload) });

it('reports reuse only for measured calls in the selected range', async () => {
  routes['/api/debug/day?hours=24'] = { ...DAY, spend: [
    { kind: 'chat_turn', calls: 4, tokens: 500, prompt_cache: { input_tokens: 200, reused_tokens: 150, calls: 2 } },
    { kind: 'utility', calls: 1, tokens: 60 },
  ] };
  await open();
  const rows = body().querySelectorAll('.ov-spend');
  expect(rows[0].textContent).toContain('75.0% reused (2 measured)');
  expect(rows[1].textContent).not.toContain('reused');
});

it('says what she is doing, when she next will, and that nothing needs you', async () => {
  await open();
  const text = body().textContent;
  expect(text).toContain('Idle');
  expect(text).toContain('when the conversation went quiet');
  expect(body().querySelector('.ov-beat').textContent).toMatch(/^Next heartbeat in/);
  expect(text).toContain('Nothing is waiting on you');
  expect(text).toContain('Nothing reached the bar, so she rested.');
  expect(body().querySelector('.ov-times').textContent).toBe('81×');
  expect(text).toContain('At the limit.');
  // a message is text, whatever is in it
  expect(body().querySelector('.ov-now img')).toBeNull();
});

it('reads a stopped character off disk and never shows a next heartbeat', async () => {
  routes['/api/debug/day?hours=24'] = { ...DAY, running: false };
  delete routes['/api/mind'];
  await open();
  expect(body().querySelector('.ov-state').textContent).toContain('Stopped');
  expect(body().querySelector('.ov-beat')).toBeNull();
  expect(body().textContent).toContain('only known while she runs');
  expect([...body().querySelectorAll('button')].find((b) => b.textContent === 'Reset').disabled).toBe(true);
});

it('says the server is older than the page, and still lists the logs', async () => {
  const answer = fetch.getMockImplementation();
  fetch.mockImplementation(async (url) => (url.startsWith('/api/debug/day')
    ? Response.json({ detail: 'Not Found' }, { status: 404 }) : answer(url)));
  await open('.notice');
  expect(body().querySelector('.notice').textContent).toContain('Restart YuriOS');
  expect(body().textContent).toContain('traces/ticks.jsonl');
});

it('keeps the range in the link and the focus on its button', async () => {
  await open();
  body().querySelector('[data-hours="72"]').click();
  await vi.waitFor(() => expect(body().querySelector('[data-hours="72"]').getAttribute('aria-pressed')).toBe('true'));
  expect(location.hash).toBe('#/overview?h=72');
  expect(document.activeElement.dataset.hours).toBe('72');
});

it('reads a column out by keyboard, with the numbers the bars stand for', async () => {
  await open();
  const plot = body().querySelector('.ov-plot');
  const press = (key) => plot.dispatchEvent(new KeyboardEvent('keydown', { key, bubbles: true }));
  press('ArrowRight');
  const tip = body().querySelector('.ov-tip');
  expect(tip.hidden).toBe(false);
  expect(tip.textContent).toContain('4 you wrote');
  expect(tip.textContent).toContain('9 quiet heartbeats');
  press('Escape');
  expect(tip.hidden).toBe(true);
});

it('re-reads the day once for a burst of acts, and never for a quiet heartbeat', async () => {
  await open();
  const before = reads();
  vi.useFakeTimers();
  send({ type: 'mind', state: 'IDLE', tick: 't-2', intention: 'REST' });
  await vi.advanceTimersByTimeAsync(5000);
  expect(reads()).toBe(before);
  send({ type: 'mind', state: 'IDLE', tick: 't-3', intention: 'muse' });
  send({ type: 'message' });
  await vi.advanceTimersByTimeAsync(5000);
  expect(reads()).toBe(before + 1);
});

it('shows what a local model used, and no limit it does not have', async () => {
  routes['/api/debug/day?hours=24'] = { ...DAY, limits: { ...DAY.limits,
    tokens: { used: 0, cap: 200000, local: 138461, calls: 28, capped: false } } };
  await open();
  const tile = [...body().querySelectorAll('.ov-limit')].find((t) => t.textContent.startsWith('Thinking today'));
  expect(tile.querySelector('.ov-value').textContent).toBe('138,461');
  expect(tile.querySelector('.meter')).toBeNull();
  expect(tile.querySelector('button')).toBeNull();
  expect(tile.textContent).toContain('there is no daily limit');
  expect(tile.textContent).not.toContain('200');
});

it('keeps the cap where a hosted model can spend it', async () => {
  await open();
  const { thinking } = await import('../shared/thinking.js');
  expect(thinking({ used: 0, local: 0, cap: 100, capped: false })).toMatchObject({ value: 0, cap: 0 });
  expect(thinking({ used: 0, local: 0, cap: 100, capped: true })).toMatchObject({ value: 0, cap: 100 });
  // a hosted model is set up, but only the local one has worked so far
  expect(thinking({ used: 0, local: 900, cap: 100, capped: true })).toMatchObject({ value: 900, cap: 0 });
  // spent before you switched to a local model: the cap still holds today
  expect(thinking({ used: 60, local: 900, cap: 100, capped: false })).toMatchObject({ value: 60, cap: 100 });
});
