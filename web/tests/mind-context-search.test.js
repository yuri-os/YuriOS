/** @vitest-environment jsdom */
import { afterEach, expect, it, vi } from 'vitest';
import page from '../mind/index.html?raw';

afterEach(() => {
  delete HTMLElement.prototype.scrollIntoView;
  for (const [type, listener] of window.addEventListener.mock.calls) {
    window.removeEventListener(type, listener);
  }
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  delete window.YuriOSRuntime;
});

it('searches across days and keeps the query, scope and page through a detail visit', async () => {
  vi.spyOn(window, 'addEventListener');
  document.body.innerHTML = new DOMParser().parseFromString(page, 'text/html').body.innerHTML;
  window.YuriOSRuntime = { characterId: 'test', apiPath: (path) => path };
  vi.stubGlobal('matchMedia', () => ({ matches: false }));
  vi.stubGlobal('EventSource', class { addEventListener() {} });
  history.replaceState(null, '', '#/context');
  const name = 'notes/a+b [1]&2.md';
  const item = { id: 'pr-1', kind: 'goal_work', preview: '<img> ' + name, matched_in: 'system',
    file_operations: [{ tool: 'read_note', path: name, attribution: 'related' }] };
  const writer = { ...item, matched_in: 'Reply', file_operations: [
    { tool: 'write_note', path: name, attribution: 'inferred' }] };
  const scroll = vi.fn();
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scroll });
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    const { pathname, searchParams } = new URL(url, location.href);
    if (pathname === '/api/debug/overview') return Response.json({});
    if (pathname === '/api/debug/prompts/days') return Response.json({ items: [], page: 0 });
    if (searchParams.get('q') !== name) throw new Error('Lost query');
    const scope = searchParams.get('scope');
    if (pathname === '/api/debug/prompts/pr-1') {
      if (scope === 'writes') return Response.json({ ...writer, completion: 'Saved ' + name });
      return Response.json({ ...item, messages: [{ role: 'system', content: name }] });
    }
    const page = Number(searchParams.get('page'));
    if (scope === 'writes') return Response.json({ page, total: 1, items: [writer] });
    const total = scope === 'related' ? 26 : 40;
    return Response.json({ page, limit: 25, total, has_more: !page, items: [item] });
  }));
  await import('../mind/mind.js');
  const find = (selector) => document.querySelector('#stage-body ' + selector);
  const click = (text) => [...document.querySelectorAll('#stage-body button')]
    .find((b) => b.textContent === text).click();
  await vi.waitFor(() => expect(find('input')).not.toBeNull());
  find('input').value = ' ' + name + ' ';
  click('Search');
  await vi.waitFor(() => expect(find('h2')?.textContent).toContain('40 matches'));
  expect(find('.row mark').textContent).toBe(name);
  expect(find('.row img')).toBeNull();
  expect(find('.row').textContent).toContain('Same turn or tick · read_note');
  find('select').value = 'related';
  find('select').dispatchEvent(new Event('change'));
  await vi.waitFor(() => expect(find('h2')?.textContent).toContain('26 matches'));
  click('Older');
  await vi.waitFor(() => expect(find('.pager-status')?.textContent).toContain('Page 2'));
  const hash = location.hash;
  find('.row').click();
  await vi.waitFor(() => expect(find('details[open] mark')?.textContent).toBe(name));
  click('Back to results');
  await vi.waitFor(() => expect(find('input')?.value).toBe(name));
  expect(location.hash).toBe(hash);
  expect(find('select').value).toBe('related');
  expect(scroll).not.toHaveBeenCalled();
  find('select').value = 'writes';
  find('select').dispatchEvent(new Event('change'));
  await vi.waitFor(() => expect(find('.context-operation .chip')?.textContent).toBe('WRITE'));
  expect(find('.context-operation').textContent).toContain('Inferred');
  expect(find('.pager-status').textContent).toContain('Page 1');
  find('.row').click();
  await vi.waitFor(() => expect(find('.context-reply mark')?.textContent).toBe(name));
  expect(scroll.mock.instances).toEqual([find('.context-reply')]);
  click('Results');
  await vi.waitFor(() => expect(find('select')?.value).toBe('writes'));
  click('Clear');
  await vi.waitFor(() => expect(find('h2')?.textContent).toBe('Days'));
  expect(location.hash).toBe('#/context');
});
