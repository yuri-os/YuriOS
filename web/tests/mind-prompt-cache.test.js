/** @vitest-environment jsdom */
import { afterEach, expect, it, vi } from 'vitest';
import page from '../mind/index.html?raw';

afterEach(() => {
  for (const [type, listener] of window.addEventListener.mock.calls) window.removeEventListener(type, listener);
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  delete window.YuriOSRuntime;
});

it('compares recent chat turns and opens the measured passes from Cost and Context', async () => {
  vi.spyOn(window, 'addEventListener');
  document.body.innerHTML = new DOMParser().parseFromString(page, 'text/html').body.innerHTML;
  window.YuriOSRuntime = { characterId: 'test', apiPath: (path) => path };
  vi.stubGlobal('matchMedia', () => ({ matches: false }));
  const handlers = {};
  vi.stubGlobal('EventSource', class { addEventListener(name, fn) { handlers[name] = fn; } });
  const send = (payload) => handlers.message({ data: JSON.stringify(payload) });
  history.replaceState(null, '', '#/economics');
  const cold = { input_tokens: 100, reused_tokens: 0, restored_tokens: 0, evaluated_tokens: 100 };
  const warm = { input_tokens: 300, reused_tokens: 240, restored_tokens: 240, evaluated_tokens: 60 };
  const cache = { passes: 2, input_tokens: 400, reused_tokens: 240, restored_tokens: 240, evaluated_tokens: 160,
    by_pass: [cold, warm], saved: 1, save_ms: 9, restore_ms: 3.5 };
  const turn = { id: 'pr-1', ts: '2026-08-01T11:00:00', kind: 'chat_turn', tokens_in: 400, prompt_cache: cache };
  const legacy = { ...turn, id: 'pr-0', prompt_cache: null };
  const group = { ...cache, calls: 1 };
  const routes = {
    '/api/debug/economics': { by_kind: { chat_turn: { tokens_in: 800, tokens_out: 20, calls: 2,
      prompt_cache: group } }, recent_chat: [turn, legacy] },
    '/api/debug/prompts/days': { items: [{ day: '2026-08-01', count: 2, prompt_cache: group }], page: 0 },
    '/api/debug/prompts': { items: [turn, legacy], page: 0 },
    '/api/debug/prompts/pr-1': turn, '/api/debug/prompts/pr-0': legacy,
  };
  vi.stubGlobal('fetch', vi.fn(async (url) => Response.json(routes[new URL(url, location.href).pathname] || {})));
  await import('../mind/mind.js');
  const find = (selector) => document.querySelector('#stage-body ' + selector);
  const waitFor = (selector, text) => vi.waitFor(() => expect(find(selector)?.textContent).toContain(text));
  await waitFor('.cache-report', 'chat_turn · 1 of 2 measured');
  expect(find('.cache-report').textContent).toContain('Unmeasured');
  routes['/api/debug/economics'].recent_chat = [turn];
  send({ type: 'rating', thumbs: 0 });
  await vi.waitFor(() => expect(find('.cache-report').textContent).not.toContain('Unmeasured'));
  find('.cache-report a').click();
  await waitFor('.cache-report strong', '60.0% reused · 240 of 400 input tokens');
  expect(find('.cache-table tbody tr:first-child').textContent).toContain('0.0%');
  expect(find('.cache-table tbody tr:nth-child(2)').textContent).toContain('80.0%');
  expect(find('.cache-report').textContent).toContain('3.5 ms restoring');
  expect(find('.cache-report').textContent).toContain('1 snapshot saved');
  const calls = fetch.mock.calls.length;
  send({ type: 'message', rateable: true });
  expect(fetch.mock.calls.length).toBe(calls); // keep an open detail in place
  expect(find('.tiles').textContent).not.toContain('~400');
  expect(find('.filters button').textContent).toContain('Back to Cost');
  find('.filters button').click();
  await waitFor('.cache-report', 'Recent chat turns');
  location.hash = '#/context';
  await waitFor('.row', '60.0% reused · 1 measured');
  find('.row').click();
  await waitFor('a.row', '400 in · 240 reused');
  find('a.row:last-child').click();
  await waitFor('.muted', 'not measured');
  expect(find('.cache-report')).toBeNull();
  expect(find('.tiles').textContent).toContain('~400');
});
