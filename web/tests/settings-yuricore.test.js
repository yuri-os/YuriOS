/** @vitest-environment jsdom */
/**
 * YuriCore in one click, at the top of House settings → Models (SPEC §11.3.4).
 *
 * The card is a thin view of /api/models/yuricore: the server decides which
 * quant this card should run and why. What the card itself decides is pinned
 * here — what each tile's button offers, what the page says after a click, and
 * that a click never redraws the page over edits the person has not saved.
 */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { gpuLine, pickedLine, tileAction, yuricoreSection } from '../settings/yuricore.js';

const Q4 = 'gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M';
const Q8 = 'gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0';
const choice = (id, over = {}) => ({
  id, quant: id.split(':')[1], label: `YuriCore 9B · ${id.split(':')[1]}`,
  size: '5.8 GB', needs: '6.9 GiB of GPU memory at 32k context', note: 'n',
  hardware: 'fits wholly on your RTX 4060 (8 GB)', recommended: false, downloaded: false, ...over,
});

// ---- the decisions -------------------------------------------------------------

it('offers "Use" for a quant she is not on', () => {
  expect(tileAction(choice(Q8), { chat: Q4, utility: Q4 })).toEqual({ label: 'Use Q8_0', enabled: true });
});

it('a quant chosen for only one of her two models is not selected', () => {
  expect(tileAction(choice(Q4), { chat: Q4, utility: 'NONE' }).label).toBe('Use Q4_K_M');
});

it('a selected quant on disk has nothing to offer', () => {
  expect(tileAction(choice(Q4, { downloaded: true }), { chat: Q4, utility: Q4 }))
    .toEqual({ label: 'Selected', enabled: false });
});

it('a selected quant not on disk yet offers its download again', () => {
  expect(tileAction(choice(Q4), { chat: Q4, utility: Q4 }))
    .toEqual({ label: 'Selected — download', enabled: true });
});

it('says a save and a restart only when the server wrote something', () => {
  const c = choice(Q4);
  const going = { model: Q4, state: 'downloading', detail: 'downloading 25%' };
  expect(pickedLine(c, { model: Q4, restart_required: true, downloads: [going] }))
    .toBe('Saved YuriCore 9B · Q4_K_M for both her models — downloading now');
  expect(pickedLine(c, { model: Q4, restart_required: false, downloads: [going] }))
    .toBe('YuriCore 9B · Q4_K_M is already selected — downloading now');
  expect(pickedLine(c, { model: Q4, restart_required: true, downloads: [{ model: Q4, state: 'ready' }] }))
    .toBe('Saved YuriCore 9B · Q4_K_M for both her models');
});

it('a download that has failed is said as the server says it, not as "downloading"', () => {
  const failed = { model: Q4, state: 'failed', detail: 'her model failed to load (no space)' };
  expect(pickedLine(choice(Q4), { model: Q4, restart_required: false, downloads: [failed] }))
    .toBe('YuriCore 9B · Q4_K_M is already selected — her model failed to load (no space)');
});

it('names the card, or says there is none', () => {
  expect(gpuLine({ name: 'RTX 5070 Ti', total_gb: 15.9 }))
    .toBe('This machine: RTX 5070 Ti, 15.9 GB of GPU memory.');
  expect(gpuLine(null)).toMatch(/^No NVIDIA GPU found/);
});

// ---- the card ------------------------------------------------------------------

let calls;

function serve(table) {
  calls = [];
  vi.stubGlobal('fetch', vi.fn(async (url, options = {}) => {
    const key = `${options.method || 'GET'} ${url}`;
    calls.push({ key, body: options.body ? JSON.parse(options.body) : undefined });
    if (!(key in table)) throw new Error(`unexpected request: ${key}`);
    const [status, body] = table[key];
    return new Response(JSON.stringify(body), { status });
  }));
}

const OFFER = {
  gpu: { name: 'RTX 4060', total_gb: 8 },
  choices: [choice(Q4, { recommended: true }), choice(Q8)],
  chat_model: 'old', utility_model: 'old',
};

async function card(ctx) {
  const node = yuricoreSection(ctx);
  document.body.append(node);
  await vi.waitFor(() => expect(node.querySelectorAll('.yuricore-choice')).toHaveLength(2));
  return node;
}

beforeEach(() => { document.body.innerHTML = ''; });
afterEach(() => { vi.unstubAllGlobals(); });

it('one click saves the quant and hands the page the restart', async () => {
  serve({
    'GET /api/models/yuricore': [200, OFFER],
    'POST /api/models/yuricore': [200, { ok: true, model: Q4, written: ['CHAT_MODEL'],
      restart_required: true, downloads: [{ model: Q4, state: 'downloading' }] }],
  });
  const ctx = { unsaved: () => 0, saved: vi.fn(async () => {}) };
  const node = await card(ctx);
  expect(node.querySelector('.yuricore-gpu').textContent).toBe('This machine: RTX 4060, 8 GB of GPU memory.');

  node.querySelector('.is-recommended button').click();

  await vi.waitFor(() => expect(ctx.saved).toHaveBeenCalledOnce());
  expect(calls.at(-1)).toEqual({ key: 'POST /api/models/yuricore', body: { quant: 'Q4_K_M' } });
  expect(ctx.saved).toHaveBeenCalledWith(
    'Saved YuriCore 9B · Q4_K_M for both her models — downloading now', { restart: true });
});

it('will not redraw the page over edits nobody has saved', async () => {
  serve({ 'GET /api/models/yuricore': [200, OFFER] });
  const ctx = { unsaved: () => 2, saved: vi.fn() };
  const node = await card(ctx);

  node.querySelector('.is-recommended button').click();

  expect(calls.map((c) => c.key)).not.toContain('POST /api/models/yuricore');
  expect(ctx.saved).not.toHaveBeenCalled();
  expect(node.querySelector('.sec-status').textContent)
    .toMatch(/^Save or discard your 2 unsaved changes first/);
});

it('a refused save says why and gives the buttons back as they were', async () => {
  serve({
    'GET /api/models/yuricore': [200, { ...OFFER, chat_model: Q8, utility_model: Q8,
      choices: [choice(Q4, { recommended: true }), choice(Q8, { downloaded: true })] }],
    'POST /api/models/yuricore': [422, { detail: 'CHAT_MODEL: no such provider' }],
  });
  const ctx = { unsaved: () => 0, saved: vi.fn() };
  const node = await card(ctx);
  const pick = node.querySelector('.is-recommended button');

  pick.click();

  await vi.waitFor(() => expect(node.querySelector('.sec-status').textContent)
    .toBe('Could not save YuriCore 9B · Q4_K_M: CHAT_MODEL: no such provider'));
  expect(ctx.saved).not.toHaveBeenCalled();
  expect([...node.querySelectorAll('button')].map((b) => [b.textContent, b.disabled]))
    .toEqual([['Use Q4_K_M', false], ['Selected', true]]);
});
