/** @vitest-environment jsdom */
// Settings → a character → Blocks (SPEC §11.4.5): the library is read before it
// is added from, so each preset has to say what it is, and what it would change.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { changes, choice, groups, plain, setup, splitDescription, standing, steps, when }
  from '../settings/block-library.js';
import { renderBlocks } from '../settings/blocks.js';

const ARC = {
  name: 'slow-burn', title: 'How close we are', enabled: true, identity: true, card: true,
  description: 'Tracks how well she knows {{user}}. The last stage waits.',
  trigger: 'every 12 turns · nightly', writes: ['notes', 'overlays', 'phase', 'state'],
  gate_var: 'stage', overlays_by: 'stage', gates: { devoted: 'trust >= 85' }, inject_label: 'WHERE',
  state: [{ name: 'trust', type: 'meter', start: 10 },
    { name: 'stage', type: 'stage', values: ['stranger', 'devoted'], start: 'stranger',
      approve: ['devoted'], lines: { stranger: '— she does not know {{user}} yet.' } }],
};
const STOCK = { ...ARC, name: 'stock-arc', title: 'From new to long-known', card: false,
  writes: ['phase', 'state'] };
const MOOD = {
  name: 'mood-weather', title: 'The weather between us', enabled: true, identity: false, card: false,
  description: 'How it has felt.', trigger: 'every 6 turns', writes: ['state'], gates: {},
  inject_label: '', state: [{ name: 'weather', type: 'choice', values: ['light', 'raw'], start: 'light' }],
};
const BLANK = { ...MOOD, name: 'periodic-check', title: 'A standing check', enabled: false, state: [] };
const STYLE = {
  name: 'affection-style', title: 'How she shows affection', enabled: true, identity: true, card: false,
  description: 'The way she lets it show.', trigger: 'every 6 turns', min_gap: '20h', pick: 'style',
  writes: ['overlays', 'state'], gate_var: 'style', overlays_by: 'style', gates: {},
  overlays: ['playful'], state: [{ name: 'style', type: 'stage', values: ['as-written', 'playful'],
    start: 'as-written', approve: [], lines: { playful: 'You tease.' } }],
};
const row = (spec, extra = {}) => ({ name: spec.name, ok: true, enabled: true, author: 'house',
  identity: spec.identity, owner: {}, spec, state: { values: { stage: 'stranger' } }, ...extra });

describe('what a block says about itself', () => {
  it('speaks to the reader, not to the template', () => {
    expect(plain("{{char}} knows {{user}}'s name and {{user}}", 'Yuri')).toBe('Yuri knows your name and you');
    expect(splitDescription('One. Two. Three.')).toEqual({ lead: 'One.', rest: 'Two. Three.' });
    expect(splitDescription('No stop')).toEqual({ lead: 'No stop', rest: '' });
  });

  it('puts the weightiest change first and names every declared write', () => {
    expect(changes(ARC)).toHaveLength(5);
    expect(changes(ARC)[0]).toMatch(/persona text/);
    expect(changes(MOOD)).toEqual(['Keeps track of where things stand']);
  });

  it('says when it runs, by hand included', () => {
    expect(when(ARC)).toBe('Every 12 turns, nightly');
    expect(when({ trigger: 'every 1w · every 12h' })).toBe('Every week, every 12 hours');
    expect(when({ trigger: 'by hand only' })).toBe('Only when you run it');
    expect(when(STYLE)).toBe('Every 6 turns, at least 20 hours apart');
    expect(when({ trigger: 'nightly', min_gap: '20h' })).toBe('Nightly');
  });

  it('tells a path from a set of options, and marks what waits for you', () => {
    const arc = steps(ARC);
    expect(arc).toMatchObject({ variable: 'stage', path: true });
    expect(arc.values[0]).toMatchObject({ line: 'she does not know you yet.', start: true, asks: false });
    expect(arc.values[1].asks).toBe(true);
    expect(steps(MOOD).path).toBe(false);
    expect(steps(BLANK)).toBeNull();
  });

  it('reads a choice as hers until it is held, and says what moved her', () => {
    const at = (style, owner, history) => row(STYLE, { owner, overlays: ['playful'],
      state: { values: { style }, history } });
    expect(choice(at('as-written', {}))).toMatchObject({ auto: true, held: false, because: '' });
    expect(choice(at('as-written', {})).values[0].line).toMatch(/as her persona is written/);
    const hers = [{ var: 'style', by: 'run', to: 'playful', evidence: ['you make me laugh'] }];
    expect(choice(at('playful', {}, hers)).because).toBe('you make me laugh');
    expect(choice(at('playful', { hold: true }, hers))).toMatchObject({ held: true, because: '' });
    expect(choice(row(ARC))).toBeNull();
  });

  it('groups by whether it changes who she is, and drops one that does not load', () => {
    expect(groups([MOOD, ARC, { name: 'bad', error: 'x' }]).map((g) => g.presets.map((p) => p.name)))
      .toEqual([['slow-burn'], ['mood-weather']]);
  });

  it('warns of a second block on the phase line only while the first is on', () => {
    expect(standing(STOCK, [row(ARC)]).rival).toBe('How close we are');
    expect(standing(STOCK, [row(ARC, { enabled: false })]).rival).toBe('');
    expect(standing(STOCK, [{ name: 'broken', ok: false, enabled: true }]).rival).toBe('');
    expect(standing(ARC, [row(ARC)])).toEqual({ added: true, rival: '' });
  });

  it('says what is left to do for the ones that do nothing by themselves', () => {
    expect(setup(BLANK).after).toMatch(/off until you fill it in/);
    expect(setup({ ...MOOD, trigger: 'by hand only' }).before).toMatch(/until you run it/);
    expect(setup({ ...STYLE, trigger: 'by hand only' }).before).toMatch(/choose a style/);
    expect(setup(STYLE).after).toMatch(/chooses for herself/);
    expect(setup(MOOD).before).toBe('');
  });
});

describe('the page', () => {
  let hers, calls, root, refuse;
  const press = async (label, scope = root) => {
    [...scope.querySelectorAll('button')].find((b) => b.textContent === label).click();
    await vi.waitFor(() => {});
    await new Promise((r) => setTimeout(r));
  };
  const card = (title) => [...root.querySelectorAll('.block-card')]
    .find((c) => c.querySelector('h4').textContent === title);

  beforeEach(async () => {
    hers = [];
    calls = [];
    refuse = false;
    vi.stubGlobal('fetch', vi.fn(async (url, init = {}) => {
      const body = init.body ? JSON.parse(init.body) : undefined;
      if (init.method && init.method !== 'GET') calls.push([init.method, url, body]);
      let out;
      if (url === '/api/blocks/library') out = { blocks: [ARC, BLANK, MOOD, STOCK, STYLE] };
      else if (url.endsWith('/character')) out = { character: { id: 'yuri-2', name: 'Yuri' } };
      else if (url.endsWith('/install')) {
        const spec = [ARC, BLANK, MOOD, STOCK, STYLE].find((p) => p.name === body.library);
        hers.push(row(spec, { enabled: spec.enabled }));
        out = { name: spec.name };
      } else if (url.endsWith('/state')) {
        if (refuse) return { ok: false, status: 422, json: async () => ({ detail: 'no' }) };
        const it = hers.find((h) => url.includes(`/${h.name}/`));
        if (body.values) it.state = { values: body.values };
        it.owner = { hold: body.hold ?? true };
        out = {};
      } else if (url.endsWith('/blocks')) out = { blocks: hers, running: false };
      else out = { files: { 'BLOCK.md': 'the text' }, row: hers.find((r) => url.endsWith(`/${r.name}`)) };
      return { ok: true, json: async () => out };
    }));
    root = document.createElement('div');
    document.body.append(root);
    await renderBlocks(root, { id: 'yuri', name: 'Yuri' }, []);
  });
  afterEach(() => { vi.unstubAllGlobals(); document.body.innerHTML = ''; });

  it('shows every preset with its explanation, and no empty split', () => {
    expect(root.querySelectorAll('.block-card')).toHaveLength(5);
    expect(card('How close we are').textContent).toContain('Tracks how well she knows you.');
    expect(root.querySelector('.job-split').hidden).toBe(true);
    expect(calls).toEqual([]);
  });

  it('opens the details without adding anything', async () => {
    await press('Details', card('How close we are'));
    expect(card('How close we are').textContent).toContain('asks you first');
    expect(card('How close we are').textContent).toContain('Every 12 turns, nightly');
    expect(calls).toEqual([]);
  });

  it('adds the one whose button was pressed, and opens on what it does, not its file', async () => {
    await press('Add to Yuri', card('The weather between us'));
    expect(calls).toEqual([['POST', '/api/characters/yuri/blocks/install', { library: 'mood-weather' }]]);
    expect(root.querySelector('.job-split').hidden).toBe(false);
    expect(root.querySelector('.job-editor h3').textContent).toBe('The weather between us');
    expect(root.querySelector('.block-files').open).toBe(false);
    expect(card('The weather between us').textContent).toContain('added');
    expect(root.querySelector('[role=status]').textContent).toContain('Added “The weather between us”');
  });

  it('opens a template on its text, because filling it in is the next step', async () => {
    await press('Add to Yuri', card('A standing check'));
    expect(root.querySelector('.block-files').open).toBe(true);
    expect(root.querySelector('[role=status]').textContent).toContain('off until you fill it in');
  });

  it('offers a preset with its own soul a character of its own first', async () => {
    const actions = [...card('How close we are').querySelectorAll('button')].map((b) => b.textContent);
    expect(actions).toEqual(['Make a new character', 'Add to Yuri anyway', 'Details']);
    await press('Make a new character', card('How close we are'));
    expect(calls).toEqual([['POST', '/api/blocks/library/slow-burn/character', { start: false }]]);
    expect(hers).toEqual([]);
  });

  describe('choosing a style', () => {
    const url = '/api/characters/yuri/blocks/affection-style/state';
    const radios = () => [...root.querySelectorAll('.block-pick input')];
    const picked = () => radios().find((r) => r.checked).value;
    const choose = async (value) => {
      radios().find((r) => r.value === value).click();
      await new Promise((r) => setTimeout(r));
      await new Promise((r) => setTimeout(r));
    };
    beforeEach(async () => {
      await press('Add to Yuri', card('How she shows affection'));
      hers[0].state = { values: { style: 'as-written' } };
      calls.length = 0;
    });

    it('starts on Auto, holds the one you press, and gives it back', async () => {
      expect(radios().map((r) => r.value)).toEqual(['', 'as-written', 'playful']);
      expect(picked()).toBe('');
      expect(root.querySelector('.job-editor').textContent).not.toContain('asks you first');
      await choose('playful');
      expect(calls).toEqual([['PUT', url, { values: { style: 'playful' } }]]);
      expect(picked()).toBe('playful');
      expect(root.querySelector('.job-meta').textContent).toContain('playful (your choice)');
      await choose('');
      expect(calls[1]).toEqual(['PUT', url, { hold: false }]);
      expect(picked()).toBe('');
      expect(root.querySelector('.block-pick').textContent).toContain('Right now: playful.');
    });

    it('goes back to what is really set when the save is refused', async () => {
      refuse = true;
      await choose('playful');
      expect(picked()).toBe('');
      expect(root.querySelector('[role=status]').textContent).toBe('no');
    });
  });

  it('marks where she is now, and says a second arc would compete', async () => {
    await press('Add to Yuri anyway', card('How close we are'));
    expect(root.querySelector('.job-editor [aria-current=step]').textContent).toContain('stranger');
    expect(card('From new to long-known').textContent).toContain('already has “How close we are”');
  });
});
