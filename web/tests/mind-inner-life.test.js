/** @vitest-environment jsdom */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

beforeEach(() => {
  vi.spyOn(window, 'addEventListener');
  vi.spyOn(Date, 'now').mockReturnValue(1_000_000_000);
  document.body.innerHTML = `
    <button id="tab-chat"></button><button id="tab-mind"></button>
    <button id="tab-files"></button><button id="tab-gallery"></button>
    <div id="messages"></div><div id="innerlife" hidden></div>
    <div id="files" hidden></div><div id="gallery" hidden></div>
  `;
  window.YuriOSRuntime = { apiPath: (path) => path };
});

afterEach(() => {
  for (const [type, listener, options] of window.addEventListener.mock.calls) {
    window.removeEventListener(type, listener, options);
  }
  vi.restoreAllMocks();
  vi.resetModules();
  vi.unstubAllGlobals();
  delete window.YuriOSRuntime;
  document.body.innerHTML = '';
});

it('organizes live state, plans, and history into persistent subviews', async () => {
  const state = {
    state: 'IDLE', cadence_s: 60, interrupts_today: 0, dream_backlog: [],
    budget: { spent_tokens: 40, daily_tokens: 1000 }, pending_edits: [],
    goals: [{
      id: 'goal-1', text: 'finish the field notes', kind: 'task', state: 'active',
      provenance: 'strategy:test',
    }],
    goal_filing: { enabled: true, open: 1, max: 3 }, shelf: ['field-notes.md'],
  };
  let timerState = { timers: [
    { id: 'later', label: 'check the oven', due: 1_000_000 + 3600 },
    { id: 'sooner', label: 'tea', due: 1_000_000 + 120 },
  ] };
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    if (url === '/api/mind') return { ok: true, json: async () => state };
    if (url === '/api/mind/journal?days=3') return { ok: true, json: async () => ({
      days: [{ day: '2026-09-22', entries: [
        { time: '09:00', text: 'made a note', hers: true },
      ] }],
    }) };
    if (url === '/api/mind/reading') return {
      ok: true, json: async () => ({ reading: null, runs: [], held: [] }),
    };
    if (url === '/api/timers') return { ok: true, json: async () => timerState };
    throw new Error(`unexpected request: ${url}`);
  }));

  await import('../js/mind.js');
  document.getElementById('tab-mind').click();
  await vi.waitFor(() => expect(document.querySelectorAll('.il-timers li')).toHaveLength(2));

  const tabs = [...document.querySelectorAll('.il-nav button')];
  expect(tabs.map(tab => tab.querySelector('span').textContent)).toEqual([
    'now', 'plans', 'history',
  ]);
  expect(document.querySelector('[data-il-page="now"]').hidden).toBe(false);
  expect(document.querySelector('[data-il-page="plans"]').hidden).toBe(true);
  expect([...document.querySelectorAll('.il-timer-label')].map(el => el.textContent))
    .toEqual(['tea', 'check the oven']);
  expect(document.querySelector('.il-timers strong').textContent).toBe('in 2 minutes');

  document.querySelector('[data-il-view="plans"]').click();
  expect(document.querySelector('[data-il-page="now"]').hidden).toBe(true);
  expect(document.querySelector('[data-il-page="plans"]').hidden).toBe(false);
  expect(document.querySelector('[data-il-page="plans"]').textContent)
    .toContain('finish the field notes');

  document.querySelector('[data-il-view="history"]').click();
  expect(document.querySelector('[data-il-page="history"]').hidden).toBe(false);
  expect(document.querySelector('[data-il-page="history"]').textContent).toContain('made a note');

  timerState = { timers: [] };
  window.dispatchEvent(new CustomEvent('world-ev', { detail: { type: 'timers', timers: [] } }));
  await vi.waitFor(() => expect(document.querySelector('.il-timers')).toBeNull());
  expect(document.querySelector('[data-il-view="history"]').classList).toContain('on');
  expect(document.querySelector('[data-il-page="history"]').hidden).toBe(false);
});

it('cancels a running timer from its own row', async () => {
  const state = {
    state: 'IDLE', cadence_s: 60, interrupts_today: 0, dream_backlog: [],
    budget: { spent_tokens: 0, daily_tokens: 1000 }, pending_edits: [], goals: [],
    goal_filing: { enabled: true, open: 0, max: 3 }, shelf: [],
  };
  let timerState = { timers: [
    { id: 'tea id', label: 'tea', due: 1_000_000 + 120 },
    { id: 'oven', label: 'the oven', due: 1_000_000 + 600 },
  ] };
  const posts = [];
  vi.stubGlobal('fetch', vi.fn(async (url, init) => {
    if (init?.method === 'POST') {
      posts.push(url);
      if (url === '/api/timers/tea%20id/cancel') {
        timerState = { timers: timerState.timers.filter(t => t.id !== 'tea id') };
        return { ok: true, status: 200, json: async () => ({ cancelled: true }) };
      }
      return { ok: false, status: 404, json: async () => ({}) };
    }
    if (url === '/api/mind') return { ok: true, json: async () => state };
    if (url === '/api/mind/journal?days=3') return { ok: true, json: async () => ({ days: [] }) };
    if (url === '/api/mind/reading') return {
      ok: true, json: async () => ({ reading: null, runs: [], held: [] }),
    };
    if (url === '/api/timers') return { ok: true, json: async () => timerState };
    throw new Error(`unexpected request: ${url}`);
  }));

  await import('../js/mind.js');
  document.getElementById('tab-mind').click();
  await vi.waitFor(() => expect(document.querySelectorAll('.il-timers li')).toHaveLength(2));
  const buttons = [...document.querySelectorAll('.il-timers .il-cancel')];
  expect(buttons.map(b => b.getAttribute('aria-label')))
    .toEqual(['cancel timer: tea', 'cancel timer: the oven']);

  buttons[0].click();
  await vi.waitFor(() => expect([...document.querySelectorAll('.il-timer-label')]
    .map(el => el.textContent)).toEqual(['the oven']));
  expect(posts).toEqual(['/api/timers/tea%20id/cancel']);

  // gone already (it went off, or another room cancelled it): say so on the row
  document.querySelector('.il-timers .il-cancel').click();
  await vi.waitFor(() => expect(document.querySelector('.il-timers .il-cancel').textContent)
    .toBe('already gone'));
});

it('lists documents handed to her, newest first, read and not yet', async () => {
  const state = {
    state: 'DORMANT', cadence_s: 900, interrupts_today: 0, dream_backlog: [],
    budget: { spent_tokens: 0, daily_tokens: 1000 }, pending_edits: [], goals: [],
    goal_filing: { enabled: true, open: 0, max: 3 }, shelf: [], inbox_wake: false,
    handed: [
      { path: 'inbox/q2.md', name: 'Q2 numbers.pdf', at: '2026-09-20T09:00:00',
        state: 'read', read_at: '2026-09-20T09:01:00', goal: 'g-1',
        outcome: 'decided to “fold inbox/q2.md into my quarterly report”' },
      { path: 'inbox/old.md', name: 'old.md', at: '2026-09-21T09:00:00', state: 'gone' },
      { path: 'inbox/q3.md', name: 'Q3 numbers.pdf', at: '2026-09-22T09:00:00',
        state: 'waiting' },
    ],
  };
  const fetched = [];
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    fetched.push(url);
    if (url === '/api/mind') return { ok: true, json: async () => state };
    if (url === '/api/mind/journal?days=3') return { ok: true, json: async () => ({ days: [] }) };
    if (url === '/api/mind/reading') {
      return { ok: true, json: async () => ({ reading: null, runs: [], held: [] }) };
    }
    if (url === '/api/timers') return { ok: true, json: async () => ({ timers: [] }) };
    if (url === '/api/mind/workspace/file?path=inbox%2Fq3.md') {
      return { ok: true, json: async () => ({ text: '# Q3\n\nRevenue rose.' }) };
    }
    throw new Error(`unexpected request: ${url}`);
  }));

  await import('../js/mind.js');
  document.getElementById('tab-mind').click();
  await vi.waitFor(() => expect(document.querySelector('.il-handed')).not.toBeNull());

  // an unread document is something on her plate, and counts on the tab
  expect(document.querySelector('[data-il-view="plans"]').textContent).toContain('1');
  const rows = [...document.querySelectorAll('.il-handed li')];
  expect(rows.map(r => r.className)).toEqual(['h-waiting', 'h-gone', 'h-read']);
  expect(rows[0].querySelector('.il-unread')).not.toBeNull();
  expect(rows[0].textContent).toContain("not read yet — she'll read it when you're back");
  expect(rows[1].textContent).toContain('gone from her desk before she read it');
  expect(rows[1].querySelector('.il-look')).toBeNull();
  expect(rows[2].querySelector('.il-unread')).toBeNull();
  expect(rows[2].textContent).toContain('read ');
  expect(rows[2].querySelector('.il-outcome').textContent)
    .toBe('decided to “fold inbox/q2.md into my quarterly report”');
  expect(document.querySelector('.il-handed').previousElementSibling.textContent)
    .toContain('1 not read yet');

  rows[0].querySelector('.il-look').click();
  await vi.waitFor(() => expect(document.querySelector('.il-handed .il-desk')?.textContent)
    .toBe('# Q3\n\nRevenue rose.'));
  expect(fetched).toContain('/api/mind/workspace/file?path=inbox%2Fq3.md');
});

it('says when the next heartbeat is due and counts both kinds of speaking first', async () => {
  const state = {
    state: 'DORMANT', cadence_s: 900, next_tick_at: 1_000_000 + 600,
    spoke_first_today: 1, interrupts_today: 0, interrupts_per_day: 3,
    dream_backlog: [], budget: { spent_tokens: 0, daily_tokens: 1000 },
    pending_edits: [], goals: [], goal_filing: { enabled: true, open: 0, max: 3 },
    shelf: [],
  };
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    if (url === '/api/mind') return { ok: true, json: async () => state };
    if (url === '/api/mind/journal?days=3') return { ok: true, json: async () => ({ days: [] }) };
    if (url === '/api/mind/reading') {
      return { ok: true, json: async () => ({ reading: null, runs: [], held: [] }) };
    }
    if (url === '/api/timers') return { ok: true, json: async () => ({ timers: [] }) };
    throw new Error(`unexpected request: ${url}`);
  }));

  await import('../js/mind.js');
  document.getElementById('tab-mind').click();
  await vi.waitFor(() => expect(document.querySelector('.il-state')).not.toBeNull());

  const line = document.querySelector('.il-state');
  expect(line.textContent).toContain('a heartbeat every 900s, next by ');
  expect(line.querySelector('time').getAttribute('datetime'))
    .toBe(new Date((1_000_000 + 600) * 1000).toISOString());
  expect(line.textContent).toContain('spoke first 1× today');
  expect(line.textContent).toContain('0 of 3 reach-outs today');
});

it('keeps independent timers available when autonomous activity is off', async () => {
  vi.stubGlobal('fetch', vi.fn(async url => url === '/api/timers'
    ? {ok:true,json:async () => ({timers:[{id:'k',label:'Kettle',due:1000045}]})}
    : {ok:false,status:503}));
  await import('../js/mind.js');
  document.querySelector('#tab-mind').click();
  await vi.waitFor(() => expect(document.querySelector('.il-timer-label')?.textContent).toBe('Kettle'));
  expect(document.querySelector('#innerlife [data-memory]')).toBeTruthy();
  expect(document.querySelector('.il-cancel')).toBeTruthy();
});

it('counts a held read on the now tab, and timers not at all', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    if (url === '/api/mind') return { ok: true, json: async () => ({
      state: 'IDLE', cadence_s: 60, interrupts_today: 0, dream_backlog: [],
      budget: { spent_tokens: 0, daily_tokens: 1000 }, pending_edits: [], goals: [],
    }) };
    if (url.startsWith('/api/mind/journal')) return { ok: true, json: async () => ({ days: [] }) };
    if (url === '/api/mind/reading') return { ok: true, json: async () => ({
      reading: null, runs: [], held: [{ doc: 'atlas.md', reason: 'paused', passages: 4, done: 1 }],
    }) };
    if (url === '/api/timers') return { ok: true, json: async () => ({ timers: [
      { id: 'tea', label: 'tea', due: 1_000_000 + 120 },
    ] }) };
    throw new Error(`unexpected request: ${url}`);
  }));

  await import('../js/mind.js');
  document.getElementById('tab-mind').click();
  await vi.waitFor(() => expect(document.querySelector('.il-held-doc')?.textContent).toBe('atlas.md'));
  await vi.waitFor(() => expect(document.querySelectorAll('.il-timers li')).toHaveLength(1));
  expect(document.querySelector('[data-il-view="now"] small')?.textContent).toBe('1');
});

it('gives a local model\'s thinking as the figure, with no limit beside it', async () => {
  const state = {
    state: 'IDLE', cadence_s: 60, interrupts_today: 0, dream_backlog: [], pending_edits: [],
    goals: [], goal_filing: { enabled: true, open: 0, max: 3 }, shelf: [],
    budget: { spent_tokens: 0, local_tokens: 138461, daily_tokens: 200000, capped: false },
  };
  vi.stubGlobal('fetch', vi.fn(async (url) => ({ ok: true, json: async () => ({
    '/api/mind': state, '/api/mind/journal?days=3': { days: [] },
    '/api/mind/reading': { reading: null, runs: [], held: [] }, '/api/timers': { timers: [] },
  }[url] || {}) })));
  await import('../js/mind.js');
  document.getElementById('tab-mind').click();
  await vi.waitFor(() => expect(document.querySelector('.il-budget')?.textContent)
    .toBe('thinking today: 138,461 tokens · On this machine, so there is no daily limit'));
});
