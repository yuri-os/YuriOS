/** @vitest-environment jsdom */
// The mind page's Blocks section (SPEC §41.7): what a block's buttons open is
// drawn in that block's own card. It used to be a stack of panels under the
// whole list, blocks away from the button and with nothing to say whose it was.
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { element } from '../shared/dom.js';

const row = (name, title, extra = {}) => ({
  name, ok: true, enabled: true, author: 'house', writes_words: ['its own state'],
  spec: { title, trigger: 'nightly', state: [
    { name: 'mood', type: 'choice', values: ['light', 'heavy'] }] },
  state: { values: { mood: 'light' }, history: [
    { var: 'mood', from: 'heavy', to: 'light', by: name, at: 1 }] },
  ...extra,
});
const ROWS = [row('one', 'First'), row('two', 'Second'), row('three', 'Third')];

const json = (body, status = 200) => ({ ok: status < 400, status,
  headers: new Headers({ 'content-type': 'application/json' }), json: async () => body });

let sent;
let kit;
let answer;

async function mount() {
  sent = [];
  answer = {};
  window.YuriOSRuntime = { apiPath: (path) => path };
  window.scrollBy = vi.fn();
  vi.stubGlobal('fetch', vi.fn(async (url, init = {}) => {
    const method = init.method || 'GET';
    const path = String(url).split('?')[0];
    if (method !== 'GET') sent.push({ method, path, body: JSON.parse(init.body || '{}') });
    if (answer[path]) return answer[path];
    if (path.endsWith('/blocks')) return json({ blocks: ROWS, library: [], running: true });
    if (path.endsWith('/run')) return json({ name: 'two', dry_run: true, result: 'held', judgement: {} });
    if (path.endsWith('/state')) return json({ moves: [{ var: 'mood', to: 'heavy' }], state: {} });
    return json({ files: { 'BLOCK.md': 'text', 'overlays/a.md': 'a' } });
  }));
  const { renderBlocks, blocksIdle } = await import('../mind/blocks.js');
  const body = document.body;
  kit = {
    nodes: { body },
    chip: (text) => element('span', { className: 'chip', text }),
    tile: (label) => element('div', { text: label }),
    fold: (title, inner) => element('details', {}, element('summary', { text: title }), inner),
    meter: () => element('span'),
    panel: (title, inner) => element('section', { className: 'panel' }, element('h2', { text: title }), inner),
    placeholder: (text) => element('p', { className: 'placeholder', text }),
    relative: () => 'just now',
    rerender: vi.fn(async () => body.replaceChildren(await renderBlocks(kit))),
    toast: vi.fn(),
  };
  body.append(await renderBlocks(kit));
  return { blocksIdle };
}

const card = (title) => [...document.querySelectorAll('.block-card')]
  .find((node) => node.querySelector('.row-title').textContent === title);
const button = (root, text) => [...root.querySelectorAll('button')].find((b) => b.textContent === text);
const open = () => [...document.querySelectorAll('.block-drawer:not([hidden])')];

beforeEach(() => { document.body.innerHTML = ''; });
afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
  delete window.YuriOSRuntime;
});

it('opens a block\'s state and history inside its own card, one at a time', async () => {
  await mount();
  expect(open()).toEqual([]);
  expect([...document.querySelectorAll('.panel h2')].map((h) => h.textContent)).toEqual(['Blocks']);

  const state = button(card('First'), 'Set state…');
  state.click();
  expect(open()).toHaveLength(1);
  expect(card('First').contains(open()[0])).toBe(true);
  expect(state.getAttribute('aria-expanded')).toBe('true');
  expect(open()[0].querySelector('select').value).toBe('light');

  button(card('Second'), 'History').click();
  expect(open()).toHaveLength(1);
  expect(card('Second').contains(open()[0])).toBe(true);
  expect(open()[0].textContent).toContain('mood: heavy → light');
  expect(state.getAttribute('aria-expanded')).toBe('false');

  button(card('Second'), 'History').click();             // the same button closes it
  expect(open()).toEqual([]);
});

it('sets the state of the block whose form it is, and closes', async () => {
  const { blocksIdle } = await mount();
  button(card('Third'), 'Set state…').click();
  expect(blocksIdle()).toBe(false);                      // no redraw under a form
  open()[0].querySelector('select').value = 'heavy';
  button(open()[0], 'Set it').click();
  await vi.waitFor(() => expect(kit.rerender).toHaveBeenCalled());
  expect(sent[0].path).toContain('/blocks/three/state');
  expect(sent[0].body.values).toEqual({ mood: 'heavy' });
  await vi.waitFor(() => expect(open()).toEqual([]));
  expect(blocksIdle()).toBe(true);
});

it('keeps a refused state on screen as you filled it in', async () => {
  await mount();
  answer['/api/mind/blocks/one/state'] = json({ detail: 'no' }, 422);
  button(card('First'), 'Set state…').click();
  open()[0].querySelector('select').value = 'heavy';
  button(open()[0], 'Set it').click();
  await vi.waitFor(() => expect(kit.toast).toHaveBeenCalled());
  expect(open()[0].querySelector('select').value).toBe('heavy');
});

it('puts a run\'s answer under the block that ran, and brings it back', async () => {
  await mount();
  const last = () => button(card('Second'), 'Last result');
  expect(last().hidden).toBe(true);
  button(card('Second'), 'Dry run').click();
  expect(open()[0].textContent).toContain('Running two…');
  await vi.waitFor(() => expect(open()[0].textContent).toContain('held'));
  expect(card('Second').contains(open()[0])).toBe(true);
  button(open()[0], 'Close').click();
  expect(open()).toEqual([]);
  expect(last().hidden).toBe(false);
  last().click();
  expect(open()[0].textContent).toContain('This was a dry run');
});

it('keeps an unsaved file while you look at something else', async () => {
  await mount();
  button(card('First'), 'Edit files').click();
  await vi.waitFor(() => expect(document.querySelector('textarea')).not.toBeNull());
  const area = document.querySelector('textarea');
  area.value = 'mine';
  area.dispatchEvent(new Event('input'));
  button(card('Second'), 'History').click();
  button(card('First'), 'Edit files (unsaved)').click();
  expect(document.querySelector('textarea').value).toBe('mine');
  button(open()[0], 'Discard changes').click();
  expect(button(card('First'), 'Edit files')).toBeTruthy();
});

it('shows a long history ten runs at a time, and what one run moved as one entry', async () => {
  const mine = card.bind(null, 'First');
  const before = ROWS[0].state.history;
  ROWS[0].state.history = Array.from({ length: 24 }, (_, i) => ['mood', 'why'].map((name) => ({
    var: name, from: 'a', to: `${name}${i}`, by: 'run', run: `c-${i}`, at: i, evidence: ['said once'] }))).flat();
  try {
    await mount();
    button(mine(), 'History').click();
    const entries = () => [...open()[0].querySelectorAll('.rows > .row')];
    expect(entries()).toHaveLength(10);
    expect(entries()[0].textContent).toContain('mood23');
    expect(entries()[0].textContent).toContain('why23');
    expect(entries()[0].querySelectorAll('li')).toHaveLength(1);

    const kept = entries()[0];
    button(open()[0], 'Show 10 older').click();
    expect(entries()).toHaveLength(20);
    expect(entries()[0]).toBe(kept);                     // added to, not redrawn
    await kit.rerender();
    expect(entries()).toHaveLength(20);                  // a redraw keeps your place

    button(open()[0], 'Show 4 older').click();
    expect(entries()).toHaveLength(24);
    expect(document.querySelector('.block-more').hidden).toBe(true);
    expect(document.activeElement).toBe(entries()[20]);

    button(mine(), 'History').click();
    button(mine(), 'History').click();
    expect(entries()).toHaveLength(10);
  } finally {
    ROWS[0].state.history = before;
  }
});
