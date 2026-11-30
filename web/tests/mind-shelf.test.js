/** @vitest-environment jsdom */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

/* The shelf on the Plans view (SPEC §24.3): newest first, 20 to a page, each
 * row its last-modified date and a name that opens the document. */

const PAGE = 20;

beforeEach(() => {
  vi.spyOn(window, 'addEventListener');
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
  delete window.WorldChat;
  document.body.innerHTML = '';
});

function room(docs) {
  const shelfCalls = [];
  const state = {
    state: 'IDLE', cadence_s: 60, interrupts_today: 0, dream_backlog: [],
    budget: { spent_tokens: 0, daily_tokens: 1000 }, pending_edits: [], goals: [],
    goal_filing: null, shelf: docs.map(d => d.name),
  };
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    if (url === '/api/mind') return { ok: true, json: async () => state };
    if (url === '/api/mind/journal?days=3') return { ok: true, json: async () => ({ days: [] }) };
    if (url === '/api/mind/reading') return {
      ok: true, json: async () => ({ reading: null, runs: [], held: [] }),
    };
    if (url === '/api/timers') return { ok: true, json: async () => ({ timers: [] }) };
    if (url.startsWith('/api/mind/research?')) {
      shelfCalls.push(url);
      const q = new URLSearchParams(url.split('?')[1]);
      const offset = Number(q.get('offset'));
      const limit = Number(q.get('limit'));
      return { ok: true, json: async () => ({
        files: docs.slice(offset, offset + limit), total: docs.length, offset, limit,
      }) };
    }
    throw new Error(`unexpected request: ${url}`);
  }));
  return { shelfCalls, docs };
}

const names = () => [...document.querySelectorAll('.il-shelf-open')].map(b => b.textContent);

it('pages the shelf 20 at a time, newest first, with each one\'s date', async () => {
  // newest first is the server's order; the panel keeps it
  const docs = Array.from({ length: 45 }, (_, i) => ({
    name: `doc-${String(44 - i).padStart(2, '0')}.md`, bytes: 10,
    mtime: 1_764_000_000 - i * 3600,
  }));
  const { shelfCalls } = room(docs);
  await import('../js/mind.js');
  document.getElementById('tab-mind').click();
  await vi.waitFor(() => expect(document.querySelectorAll('.il-shelf li')).toHaveLength(PAGE));
  expect(shelfCalls[0]).toBe('/api/mind/research?offset=0&limit=20');

  document.querySelector('[data-il-view="plans"]').click();
  expect(names()[0]).toBe('doc-44.md');
  const when = document.querySelector('.il-shelf li time');
  expect(when.getAttribute('datetime')).toBe(new Date(1_764_000_000 * 1000).toISOString());
  expect(when.textContent).not.toBe('');

  const pager = () => document.querySelector('.il-shelf-pager');
  expect(pager().textContent).toContain('1–20 of 45 · page 1 of 3');
  expect(pager().querySelector('[data-shelf-page="-1"]').disabled).toBe(true);

  pager().querySelector('[data-shelf-page="1"]').click();
  await vi.waitFor(() => expect(names()[0]).toBe('doc-24.md'));
  expect(pager().textContent).toContain('21–40 of 45 · page 2 of 3');

  pager().querySelector('[data-shelf-page="2"]').click();
  await vi.waitFor(() => expect(document.querySelectorAll('.il-shelf li')).toHaveLength(5));
  expect(pager().textContent).toContain('41–45 of 45 · page 3 of 3');
  expect(pager().querySelector('[data-shelf-page="3"]').disabled).toBe(true);

  // the page you are on survives a live refresh
  window.dispatchEvent(new CustomEvent('world-ev', { detail: { type: 'shelf' } }));
  await vi.waitFor(() => expect(shelfCalls.at(-1)).toBe('/api/mind/research?offset=40&limit=20'));
  expect(names()).toHaveLength(5);
});

it('falls back to the last page there is when the one you were on emptied', async () => {
  const docs = Array.from({ length: 25 }, (_, i) => ({ name: `d${i}.md`, mtime: 1_764_000_000 - i }));
  room(docs);
  await import('../js/mind.js');
  document.getElementById('tab-mind').click();
  await vi.waitFor(() => expect(document.querySelector('[data-shelf-page="1"]')).not.toBeNull());
  document.querySelector('[data-il-view="plans"]').click();
  document.querySelector('[data-shelf-page="1"]').click();
  await vi.waitFor(() => expect(names()).toHaveLength(5));

  docs.splice(20);   // five forgotten
  window.dispatchEvent(new CustomEvent('world-ev', { detail: { type: 'shelf' } }));
  await vi.waitFor(() => expect(names()).toHaveLength(20));
  // one page left: no pager, just the count
  expect(document.querySelector('.il-shelf-pager')).toBeNull();
  expect(document.querySelector('[data-il-page="plans"]').textContent).toContain('20 documents');
});

it('shows a pager for 21 documents, and opens a name in the chat\'s reader', async () => {
  const docs = Array.from({ length: 21 }, (_, i) => ({ name: `d${i}.md`, mtime: 1_764_000_000 - i }));
  room(docs);
  const openShelfDoc = vi.fn();
  window.WorldChat = { openShelfDoc };
  await import('../js/mind.js');
  document.getElementById('tab-mind').click();
  await vi.waitFor(() => expect(document.querySelector('.il-shelf-pager')).not.toBeNull());
  expect(document.querySelector('.il-shelf-pager').textContent).toContain('page 1 of 2');

  document.querySelector('[data-il-view="plans"]').click();
  document.querySelector('.il-shelf-open[data-shelf="d3.md"]').click();
  expect(openShelfDoc).toHaveBeenCalledWith('d3.md');
});
