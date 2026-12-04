/** @vitest-environment jsdom */
// The inner-life panel's block rows (SPEC §41.7): a stage shows only when the
// host says the panel may show it, a parked stage asks with its evidence, and
// your answer goes to the runtime and clears the row.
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

const MIND = {
  state: 'IDLE', cadence_s: 60, interrupts_today: 0, dream_backlog: [],
  budget: { spent_tokens: 0, daily_tokens: 1000 }, pending_edits: [], goals: [],
};

function serve(panel, answers = []) {
  vi.stubGlobal('fetch', vi.fn(async (url, init) => {
    if (url === '/api/mind') return { ok: true, json: async () => MIND };
    if (url === '/api/mind/journal?days=3') return { ok: true, json: async () => ({ days: [] }) };
    if (url === '/api/mind/reading') {
      return { ok: true, json: async () => ({ reading: null, runs: [], held: [] }) };
    }
    if (url === '/api/timers') return { ok: true, json: async () => ({ timers: [] }) };
    if (url.startsWith('/api/mind/research')) {
      return { ok: true, json: async () => ({ files: [], total: 0 }) };
    }
    if (url === '/api/mind/blocks/panel') return { ok: true, json: async () => panel() };
    if (url.startsWith('/api/mind/blocks/') && init?.method === 'POST') {
      answers.push({ url, body: JSON.parse(init.body) });
      return { ok: true, json: async () => ({}) };
    }
    throw new Error(`unexpected request: ${url}`);
  }));
}

it('shows where you two are only for a row the host lets it show', async () => {
  serve(() => ({ rows: [
    { name: 'slow-burn', title: 'How close we are', label: 'Where you two are',
      value: 'friend', line: 'friend — easy with them now.', pending: null },
  ] }));
  await import('../js/mind.js');
  document.getElementById('tab-mind').click();
  await vi.waitFor(() => expect(document.querySelector('.il-block')).not.toBeNull());
  expect(document.querySelector('.il-block').textContent)
    .toBe('Where you two are: friend — friend — easy with them now.');
  // under her state, inside "right now" — not loose between two sections
  expect(document.querySelector('.il-block').closest('.il-sec')?.querySelector('h3')?.textContent)
    .toBe('right now');
});

it('asks about a parked stage with its evidence, and your answer clears it', async () => {
  const answers = [];
  let parked = true;
  serve(() => ({ rows: parked ? [
    { name: 'slow-burn', title: 'How close we are', label: 'Where you two are',
      value: null, line: '',
      pending: { id: 'bp-panel1', var: 'stage', from: 'close', to: 'devoted',
                 evidence: ['you remembered my sister', '<b>not markup</b>'] } },
  ] : [] }), answers);
  await import('../js/mind.js');
  document.getElementById('tab-mind').click();
  await vi.waitFor(() => expect(document.querySelector('.il-block-ask')).not.toBeNull());

  const ask = document.querySelector('.il-block-ask');
  expect(ask.textContent).toContain('she thinks she has reached devoted (from close)');
  // the evidence is their own words, escaped — a quote is never markup
  expect([...ask.querySelectorAll('.il-quotes li')].map(li => li.textContent))
    .toEqual(['“you remembered my sister”', '“<b>not markup</b>”']);
  expect(document.querySelector('.il-quotes b')).toBeNull();
  // the stage is not shown: the row carries no value, only the question
  expect(document.querySelector('.il-block')).toBeNull();

  parked = false;
  ask.querySelector('[data-block-answer="yes"]').click();
  await vi.waitFor(() => expect(answers).toHaveLength(1));
  // named by the question shown, so a stage parked since is not what it decides
  expect(answers[0]).toEqual({ url: '/api/mind/blocks/slow-burn/pending',
                               body: { approve: true, ref: 'bp-panel1' } });
  await vi.waitFor(() => expect(document.querySelector('.il-block-ask')).toBeNull());
});

it('keeps buttons clickable and shows the reason when answering a parked stage fails', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url, init) => {
    if (url === '/api/mind') return { ok: true, json: async () => MIND };
    if (url === '/api/mind/journal?days=3') return { ok: true, json: async () => ({ days: [] }) };
    if (url === '/api/mind/reading') {
      return { ok: true, json: async () => ({ reading: null, runs: [], held: [] }) };
    }
    if (url === '/api/timers') return { ok: true, json: async () => ({ timers: [] }) };
    if (url.startsWith('/api/mind/research')) {
      return { ok: true, json: async () => ({ files: [], total: 0 }) };
    }
    if (url === '/api/mind/blocks/panel') {
      return { ok: true, json: async () => ({ rows: [
        { name: 'slow-burn', title: 'How close we are', label: 'Where you two are',
          value: null, line: '',
          pending: { id: 'bp-old', var: 'stage', from: 'close', to: 'devoted', evidence: [] } },
      ] }) };
    }
    if (url === '/api/mind/blocks/slow-burn/pending' && init?.method === 'POST') {
      return { ok: false, status: 409, json: async () => ({ detail: 'that question was replaced' }) };
    }
    throw new Error(`unexpected request: ${url}`);
  }));
  await import('../js/mind.js');
  document.getElementById('tab-mind').click();
  await vi.waitFor(() => expect(document.querySelector('.il-block-ask')).not.toBeNull());

  document.querySelector('[data-block-answer="yes"]').click();
  await vi.waitFor(() => expect(document.querySelector('.il-block-ask .il-off')?.textContent)
    .toContain('that question was replaced'));
  expect(document.querySelector('[data-block-answer="yes"]')).not.toBeNull();
});

it('a host with no blocks route still renders the panel', async () => {
  serve(() => { throw new Error('no route'); });
  await import('../js/mind.js');
  document.getElementById('tab-mind').click();
  await vi.waitFor(() => expect(document.querySelector('.il-state')).not.toBeNull());
  expect(document.querySelector('.il-block')).toBeNull();
});
