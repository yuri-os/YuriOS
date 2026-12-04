/** @vitest-environment jsdom */
// The studio's Growth bookkeeping (SPEC §28.1, §41.4): which fields a block's
// overlays replace — the marker an author editing the base Manner needs — and
// which blocks the card will carry.
import { afterEach, expect, it, vi } from 'vitest';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
});

const json = (body) => ({ ok: true, headers: new Headers({ 'content-type': 'application/json' }),
                          json: async () => body });

function serve(rows, files) {
  vi.stubGlobal('fetch', vi.fn(async (url) => {
    if (url === '/api/characters/ada/blocks') return json({ blocks: rows });
    const name = decodeURIComponent(url.split('/').pop());
    if (files[name]) return json({ name, files: files[name] });
    throw new Error(`unexpected request: ${url}`);
  }));
}

const ROW = (name, extra = {}) => ({
  name, ok: true, enabled: true, identity: true, overlays: ['friend', 'close'],
  writes_words: ['persona overlays', 'phase line'], spec: { title: name }, ...extra,
});

it('marks a field only at the stages whose overlay replaces it', async () => {
  serve([ROW('slow-burn')], { 'slow-burn': {
    'BLOCK.md': '---\ntitle: x\n---\n',
    'overlays/friend.md': '---\npersonality: "warm"\n---\n\n## Manner\n\nShe teases.\n',
    'overlays/close.md': '## Inner life\n\nShe is afraid.\n\n## SCENARIO.md#Scenario\n\nRain.\n',
  } });
  const growth = await import('../studio/growth.js');
  await growth.loadGrowth('ada');
  expect(growth.overlaidNote('manner'))
    .toBe('Overlaid by slow-burn at friend — this is her first stage');
  expect(growth.overlaidNote('personality')).toContain('slow-burn at friend');
  // close replaces Inner life and the scenario, never the Manner
  expect(growth.overlaidNote('manner')).not.toContain('close');
  expect(growth.overlaidNote('appearance')).toBe('');
});

it('a switched-off block marks nothing, and the card lists what it carries', async () => {
  serve([ROW('slow-burn', { enabled: false }), ROW('notes-only',
    { identity: false, overlays: [], writes_words: ['notes'] })],
  { 'slow-burn': { 'overlays/friend.md': '## Manner\n\nShe teases.\n' } });
  const growth = await import('../studio/growth.js');
  await growth.loadGrowth('ada');
  expect(growth.overlaidNote('manner')).toBe('');
  expect(growth.carried()).toEqual([
    { name: 'slow-burn', writes: ['persona overlays', 'phase line'], identity: true },
    { name: 'notes-only', writes: ['notes'], identity: false },
  ]);
});

it('a host without blocks leaves the studio as it was', async () => {
  vi.stubGlobal('fetch', vi.fn(async () => { throw new Error('no route'); }));
  const growth = await import('../studio/growth.js');
  await growth.loadGrowth('ada');
  expect(growth.overlaidNote('manner')).toBe('');
  expect(growth.carried()).toEqual([]);
});
