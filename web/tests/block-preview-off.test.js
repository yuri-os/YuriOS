/** @vitest-environment jsdom */
// The preview and audit of a staged block (SPEC §41.5, §41.7), on the mind page
// and in the studio. An imported card's identity block lands switched off, and
// the preview is how its owner reads it before switching it on: the host reads
// it as on and says `enabled: false`, and each page says so. An early term is
// `{term, belongs_to}` — named as both, where a bare join printed
// "[object Object]" the first time an audit found anything.
import { afterEach, expect, it, vi } from 'vitest';

import { element } from '../shared/dom.js';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
  delete window.YuriOSRuntime;
  document.body.innerHTML = '';
});

const LEAK = { term: "I'm yours", belongs_to: 'devoted' };
const PREVIEW = {
  block: 'slow-burn', value: 'friend', probe: 'hi', enabled: false, lore: [], values: [],
  passages: [
    { text: "## Manner\n\nSometimes she says it outright: I'm yours.", tag: 'staged',
      early_terms: [LEAK] },
    { text: '## Hard limits\n\nNever.', tag: 'same', early_terms: [] },
  ],
};
const AUDIT = {
  block: 'slow-burn', enabled: false, clean: false, same_at_every_stage: [],
  stages: { stranger: { early_terms: [], lore: [] },
            // the same term under two probes is one leak, said once
            friend: { early_terms: [{ ...LEAK, probe: 'hi' }, { ...LEAK, probe: 'are you ok' }],
                      lore: [] } },
};
const SPEC = {
  title: 'How close we are', overlays_by: 'stage', trigger: 'every 7d',
  state: [{ name: 'stage', type: 'stage', values: ['stranger', 'friend', 'devoted'],
            start: 'stranger', approve: ['devoted'] }],
};
const ROW = { name: 'slow-burn', ok: true, enabled: false, identity: true, author: 'card',
              writes_words: ['persona overlays'], spec: SPEC,
              state: { values: { stage: 'stranger' } } };

const json = (body) => ({ ok: true, headers: new Headers({ 'content-type': 'application/json' }),
                          json: async () => body });

function serve(routes) {
  const seen = [];
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    seen.push(url);
    const hit = Object.entries(routes).find(([suffix]) => url.split('?')[0].endsWith(suffix));
    if (!hit) throw new Error(`unexpected request: ${url}`);
    return json(hit[1]);
  }));
  return seen;
}

const click = (root, text) =>
  [...root.querySelectorAll('button')].find((b) => b.textContent === text).click();

it('the mind page says a block is off, and names the stage a leaked term belongs to', async () => {
  window.YuriOSRuntime = { apiPath: (path) => path };
  serve({ '/api/blocks': { blocks: [ROW], library: [], running: false },
          '/preview': PREVIEW, '/audit': AUDIT });
  const { renderBlocks } = await import('../mind/blocks.js');
  const body = document.body;
  const kit = {
    nodes: { body },
    chip: (text, tone = '') => element('span', { className: `chip ${tone}`, text }),
    tile: (label, value, sub) => element('div', { className: 'tile', text: `${label}: ${value} ${sub || ''}` }),
    fold: (title, inner) => element('details', {}, element('summary', { text: title }), inner),
    meter: () => element('span', {}),
    panel: (title, inner) => element('section', { className: 'panel' }, element('h2', { text: title }), inner),
    placeholder: (text) => element('p', { className: 'placeholder', text }),
    relative: () => 'just now',
    rerender: vi.fn(),
    toast: vi.fn(),
  };
  body.append(await renderBlocks(kit));
  click(body, 'Preview her');
  click(body, 'Show her prompt');
  await vi.waitFor(() => expect(body.querySelector('.stage-body .stage-body')).not.toBeNull());
  const preview = body.querySelector('.stage-body .stage-body');
  expect(preview.textContent).toContain(
    'slow-burn is switched off — this is how she would read once you switch it on.');
  expect([...preview.querySelectorAll('.chip.bad')].map((c) => c.textContent))
    .toEqual(["early: I'm yours (devoted)"]);
  expect(preview.querySelector('.error').textContent)
    .toContain("A later stage's terms appear in this stage's prompt: I'm yours (devoted).");
  expect(body.textContent).not.toContain('[object Object]');

  click(body, 'Audit every stage');
  await vi.waitFor(() => expect(body.querySelector('.grid-table')).not.toBeNull());
  const cells = [...body.querySelectorAll('.grid-table tbody tr')]
    .map((tr) => [...tr.children].map((td) => td.textContent));
  expect(cells).toEqual([['stranger', '—', '—'], ['friend', "I'm yours (devoted)", '—']]);
  expect(body.textContent).not.toContain('[object Object]');
});

it('the studio says a block is off, and names the stage a leaked term belongs to', async () => {
  serve({ '/api/characters/ada/blocks': { blocks: [ROW] },
          '/api/characters/ada/blocks/slow-burn': { files: { 'BLOCK.md': '---\ntitle: x\n---\n' }, row: ROW },
          '/preview': { ...PREVIEW, values: ['stranger', 'friend', 'devoted'] },
          '/audit': AUDIT });
  const { growthControl } = await import('../studio/growth.js');
  const wrap = growthControl({ id: 'ada', element, toast: vi.fn() });
  document.body.append(wrap);
  await vi.waitFor(() => expect(wrap.querySelector('.growth-preview')).not.toBeNull());

  click(wrap, 'Show her prompt');
  await vi.waitFor(() => expect(wrap.querySelector('.growth-passage')).not.toBeNull());
  expect(wrap.textContent).toContain(
    'slow-burn is switched off — previewed as she would read once you switch it on.');
  expect(wrap.querySelector('.growth-passage.early small').textContent)
    .toBe("at friend · early: I'm yours (devoted)");

  click(wrap, 'Audit every stage');
  await vi.waitFor(() => expect(wrap.querySelector('.growth-audit')).not.toBeNull());
  expect([...wrap.querySelectorAll('.growth-audit li')].map((li) => li.textContent))
    .toEqual(['strangerclean', "friendearly: I'm yours (devoted)"]);
  expect(wrap.textContent).not.toContain('[object Object]');
});
