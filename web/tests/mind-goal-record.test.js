/** @vitest-environment jsdom */
import { afterEach, expect, it, vi } from 'vitest';
import page from '../mind/index.html?raw';

afterEach(() => {
  for (const [type, listener] of window.addEventListener.mock.calls) {
    window.removeEventListener(type, listener);
  }
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  delete window.YuriOSRuntime;
});

it('opens the stored reach-out from a filtered Goals link and returns to the selection', async () => {
  vi.spyOn(window, 'addEventListener');
  document.body.innerHTML = new DOMParser().parseFromString(page, 'text/html').body.innerHTML;
  window.YuriOSRuntime = { characterId: 'test', apiPath: (path) => path };
  vi.stubGlobal('matchMedia', () => ({ matches: false }));
  vi.stubGlobal('EventSource', class { addEventListener() {} });
  const id = 'g-reach';
  const goal = { id, kind: 'reach_out', state: 'done', text: 'Tell them the decision',
    meta: { say: 'The complete message.', decisions: [{ outcome: 'sent' }] } };
  const hash = `#/goals?w=7&r=1000-2000&goals=done&sel=${id}`;
  history.replaceState(null, '', hash);
  const routes = {
    '/api/debug/overview': {},
    '/api/debug/graph?days=7': {
      meta: { range: [1000, 2000] },
      goals: [{ id, title: goal.text, state: 'done', kind: 'reach_out', t: 1500 }],
      events: [{ id, goal: id, kind: 'goal', title: goal.text, t: 1500, ref: '#/goals' }],
    },
    '/api/debug/goals/g-reach': {
      goal, writer: { id: 'pr-writer', kind: 'goal_work' }, writer_inferred: true,
      decisions: [{ id: 't-sent', result: 'told them', outcome: 'SUGGEST', inferred: true }],
      calls: [], parent: { id: 'g-parent' }, parent_calls: [{ id: 'pr-filed', kind: 'muse' }],
      filed: { corr_id: 'c-tick', origin: 'goal_work', tick_id: 't-filed',
        calls: [{ id: 'pr-after', kind: 'utility' }] },
    },
    '/api/debug/prompts/pr-writer': { id: 'pr-writer', completion: 'Saved completion', goal_id: 'g-parent' },
  };
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    if (!(url in routes)) throw new Error(`Unexpected URL ${url}`);
    return Response.json(routes[url]);
  }));
  await import('../mind/mind.js');
  await vi.waitFor(() => expect(document.querySelector('.gx-open')).not.toBeNull());
  document.querySelector('.gx-open').click();
  await vi.waitFor(() => expect(document.querySelector('#stage-body pre')?.textContent)
    .toBe(JSON.stringify(goal, null, 2)));
  expect(location.hash).toBe(`#/goals/detail/${id}`);
  expect(document.querySelector('.msg-body').textContent).toBe(goal.meta.say);
  expect(document.querySelector('a[href="#/ticks/detail/t-sent"]').textContent).toContain('SUGGEST');
  expect(document.querySelector('a[href="#/context/prompt/pr-filed"]')).not.toBeNull();
  expect(document.querySelector('a[href="#/goals/detail/g-parent"]')).not.toBeNull();
  expect(document.body.textContent).toContain('Inferred from the parent step');
  expect(document.body.textContent).toContain('Where it was filed · goal_work');
  expect(document.querySelector('a[href="#/context/prompt/pr-after"]')).not.toBeNull();
  expect([...document.querySelectorAll('button')].some((b) => b.textContent === 'Tick t-filed')).toBe(true);
  document.querySelector('a[href="#/context/prompt/pr-writer"]').click();
  await vi.waitFor(() => expect(document.getElementById('stage-body').textContent)
    .toContain('Saved completion'));
  // …and the call links back to the goal it served (§24.4).
  expect([...document.querySelectorAll('#stage-body button')]
    .some((b) => b.textContent === 'Goal g-parent')).toBe(true);
  history.back();
  await vi.waitFor(() => expect(document.querySelector('a[href="#/ticks/detail/t-sent"]')).not.toBeNull());

  history.back();
  await vi.waitFor(() => expect(document.querySelector('.gx-goal.on')?.dataset.id).toBe(id));
  expect(location.hash).toBe(hash);
});
