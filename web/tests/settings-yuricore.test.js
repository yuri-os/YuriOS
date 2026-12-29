/** @vitest-environment jsdom */
/**
 * YuriCore in one click, at the top of House settings → Models (SPEC §11.3.4).
 *
 * The card is a thin view of /api/models/yuricore: the server decides which
 * quant this card should run and why. What the card itself decides is pinned
 * here — what each tile says and does, what the page says after a click, and
 * that a click never redraws the page over edits the person has not saved.
 */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { gpuLine, nowLine, pickedLine, tileAction, yuricoreSection } from '../settings/yuricore.js';

const Q4 = 'gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M';
const Q8 = 'gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0';
const choice = (id, over = {}) => ({
  id, quant: id.split(':')[1], label: `YuriCore 9B · ${id.split(':')[1]}`,
  size: '5.8 GB', needs: '6.9 GiB of GPU memory at 32k context', note: 'n',
  hardware: 'Fits in the memory of your RTX 4060 (8 GB) graphics card.', recommended: false, downloaded: false, ...over,
});

// ---- the decisions -------------------------------------------------------------

it('offers a quant she is not on for both her models', () => {
  expect(tileAction(choice(Q8), { chat: Q4, utility: Q4 }))
    .toEqual({ label: 'Click to use for chat and utility', selected: false, enabled: true });
});

it('a quant chosen for only one of her two models is not selected, and says which', () => {
  expect(tileAction(choice(Q4), { chat: Q4, utility: 'NONE' }))
    .toEqual({ label: 'Only her chat model is on this. Click to use for chat and utility',
      selected: false, enabled: true });
  expect(tileAction(choice(Q4), { chat: Q8, utility: Q4 }).label).toMatch(/^Only her utility model/);
});

it('a selected quant on disk has nothing to offer', () => {
  expect(tileAction(choice(Q4, { downloaded: true }), { chat: Q4, utility: Q4 }))
    .toEqual({ label: 'Selected for chat and utility', selected: true, enabled: false });
});

it('a selected quant not on disk yet offers its download, or shows the one running', () => {
  const on = { chat: Q4, utility: Q4 };
  expect(tileAction(choice(Q4), on)).toEqual({ selected: true, enabled: true,
    label: 'Selected for chat and utility — not downloaded yet. Click to download' });
  expect(tileAction(choice(Q4, { download: { detail: 'downloading 25%' } }), on)).toEqual({
    label: 'Selected for chat and utility — downloading 25%', selected: true, enabled: false });
});

it('names what both her models are on, and a restart still to come', () => {
  const offer = { choices: [choice(Q4), choice(Q8)], chat_model: Q4, utility_model: Q4 };
  expect(nowLine(offer)).toBe('Chat and utility model: YuriCore 9B · Q4_K_M.');
  expect(nowLine({ ...offer, chat_model: 'openrouter/a/b', utility_model: 'NONE', restart_pending: true }))
    .toBe('Chat model: openrouter/a/b. Utility model: none chosen. Saved — takes effect when YuriOS restarts.');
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
  expect(gpuLine(null, true)).toBe('This machine: a Mac with Apple silicon. YuriCore runs on its GPU.');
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

const tile = (node, quant) => node.querySelector(`button.yuricore-choice[data-quant="${quant}"]`);

it('the whole tile is the button, and "recommended" is not drawn as chosen', async () => {
  serve({ 'GET /api/models/yuricore': [200, OFFER] });
  const node = await card({ unsaved: () => 0, saved: vi.fn() });
  expect([...node.querySelectorAll('button')]).toEqual([tile(node, 'Q4_K_M'), tile(node, 'Q8_0')]);
  expect(tile(node, 'Q4_K_M').textContent).toContain('Recommended for this machine');
  expect(node.querySelector('.is-selected, [aria-pressed="true"]')).toBeNull();
});

it('asks again while the card is being tried, and a tile stays where it is', async () => {
  const table = { 'GET /api/models/yuricore': [200, { ...OFFER, checking: true }] };
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    serve(table);
    const node = await card({ unsaved: () => 0, saved: vi.fn() });
    table['GET /api/models/yuricore'] = [200, { ...OFFER, checking: false,
      choices: [choice(Q8, { recommended: true }), choice(Q4)] }];
    await vi.advanceTimersByTimeAsync(2100);
    expect([...node.querySelectorAll('.yuricore-choice')].map((t) => t.dataset.quant))
      .toEqual(['Q4_K_M', 'Q8_0']);
    expect(tile(node, 'Q8_0').textContent).toContain('Recommended for this machine');
    expect(tile(node, 'Q4_K_M').textContent).not.toContain('Recommended for this machine');
    await vi.advanceTimersByTimeAsync(20000);
    expect(calls).toHaveLength(2);
  } finally {
    vi.useRealTimers();
  }
});

it('keeps checking after a temporary failure and stops when the card answers', async () => {
  const key = 'GET /api/models/yuricore';
  const table = { [key]: [200, { ...OFFER, checking: true }] };
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    serve(table);
    const node = await card({ unsaved: () => 0, saved: vi.fn() });
    table[key] = [503, { detail: 'busy' }];
    await vi.advanceTimersByTimeAsync(2100);
    expect(calls).toHaveLength(2);
    table[key] = [200, { ...OFFER, checking: false,
      choices: [choice(Q8, { recommended: true }), choice(Q4)] }];
    await vi.advanceTimersByTimeAsync(20000);
    expect(calls).toHaveLength(3);
    expect(tile(node, 'Q8_0').textContent).toContain('Recommended for this machine');
  } finally {
    vi.useRealTimers();
  }
});

it('stops polling when access to the card is denied', async () => {
  const key = 'GET /api/models/yuricore';
  const table = { [key]: [200, { ...OFFER, checking: true }] };
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    serve(table);
    const node = await card({ unsaved: () => 0, saved: vi.fn() });
    table[key] = [403, { detail: 'Access denied' }];
    await vi.advanceTimersByTimeAsync(20000);
    expect(calls).toHaveLength(2);
    expect(node.querySelector('.sec-status').textContent).toContain('Access denied');
  } finally {
    vi.useRealTimers();
  }
});

it('keeps separate downloads in place and focused when the recommendation changes', async () => {
  const key = 'GET /api/models/yuricore';
  const local = (id, recommended) => choice(id, { recommended, reuse: { id, source: 'Git' } });
  const table = {
    [key]: [200, { ...OFFER, checking: true, choices: [local(Q4, true), local(Q8, false)] }],
    'POST /api/models/yuricore': [200, { model: Q4 }],
  };
  vi.useFakeTimers({ shouldAdvanceTime: true });
  try {
    serve(table);
    const node = await card({ unsaved: () => 0, saved: vi.fn() });
    const buttons = () => [...node.querySelectorAll('.model-actions button')];
    const labels = buttons().map(b => b.textContent);
    buttons()[0].focus();
    table[key] = [200, { ...OFFER, checking: false, choices: [local(Q8, true), local(Q4, false)] }];
    await vi.advanceTimersByTimeAsync(2100);
    expect(buttons().map(b => b.textContent)).toEqual(labels);
    expect(document.activeElement).toBe(buttons()[0]);
    buttons()[0].click();
    expect(calls.at(-1)).toEqual({ key: 'POST /api/models/yuricore', body: { quant: 'Q4_K_M' } });
  } finally {
    vi.useRealTimers();
  }
});

it('only the quant both her models are on is drawn as chosen, and pressing it does nothing', async () => {
  serve({ 'GET /api/models/yuricore': [200, { ...OFFER, chat_model: Q8, utility_model: Q8,
    choices: [choice(Q4, { recommended: true }), choice(Q8, { downloaded: true })] }] });
  const node = await card({ unsaved: () => 0, saved: vi.fn() });
  expect([...node.querySelectorAll('[aria-pressed="true"]')]).toEqual([tile(node, 'Q8_0')]);
  tile(node, 'Q8_0').click();
  expect(calls).toHaveLength(1);
});

it('one click saves the quant and hands the page the restart', async () => {
  serve({
    'GET /api/models/yuricore': [200, OFFER],
    'POST /api/models/yuricore': [200, { ok: true, model: Q4, written: ['CHAT_MODEL'],
      restart_required: true, downloads: [{ model: Q4, state: 'downloading' }] }],
  });
  const ctx = { unsaved: () => 0, saved: vi.fn(async () => {}) };
  const node = await card(ctx);
  expect(node.querySelector('.yuricore-gpu').textContent).toBe('This machine: RTX 4060, 8 GB of GPU memory.');

  tile(node, 'Q4_K_M').querySelector('.yuricore-facts').click();     // anywhere on it

  await vi.waitFor(() => expect(ctx.saved).toHaveBeenCalledOnce());
  expect(calls.at(-1)).toEqual({ key: 'POST /api/models/yuricore', body: { quant: 'Q4_K_M' } });
  expect(ctx.saved).toHaveBeenCalledWith(
    'Saved YuriCore 9B · Q4_K_M for both her models — downloading now', { restart: true });
});

it('will not redraw the page over edits nobody has saved', async () => {
  serve({ 'GET /api/models/yuricore': [200, OFFER] });
  const ctx = { unsaved: vi.fn(() => 2), saved: vi.fn() };
  const node = await card(ctx);

  tile(node, 'Q4_K_M').click();

  expect(calls.map((c) => c.key)).not.toContain('POST /api/models/yuricore');
  expect(ctx.saved).not.toHaveBeenCalled();
  expect(node.querySelector('.sec-status').textContent)
    .toMatch(/^Save or discard your 2 other unsaved changes first/);
  // an edit to the two rows it replaces is not in the way
  expect(ctx.unsaved).toHaveBeenCalledWith(['CHAT_MODEL', 'UTILITY_MODEL']);
});

it('a refused save says why and leaves the tiles as they were', async () => {
  serve({
    'GET /api/models/yuricore': [200, { ...OFFER, chat_model: Q8, utility_model: Q8,
      choices: [choice(Q4, { recommended: true }), choice(Q8, { downloaded: true })] }],
    'POST /api/models/yuricore': [422, { detail: 'CHAT_MODEL: no such provider' }],
  });
  const ctx = { unsaved: () => 0, saved: vi.fn() };
  const node = await card(ctx);
  const pick = tile(node, 'Q4_K_M');

  pick.click();

  await vi.waitFor(() => expect(node.querySelector('.sec-status').textContent)
    .toBe('Could not save YuriCore 9B · Q4_K_M: CHAT_MODEL: no such provider'));
  expect(ctx.saved).not.toHaveBeenCalled();
  expect([...node.querySelectorAll('.yuricore-action')].map((a) => a.textContent))
    .toEqual(['Click to use for chat and utility', 'Selected for chat and utility']);
});

it('offers the local file and a separate download as distinct actions', async () => {
  const reuse = { id: 'found', source: 'Git checkout' };
  serve({
    'GET /api/models/yuricore': [200, { ...OFFER, choices: [choice(Q4, { reuse }), choice(Q8)] }],
    'POST /api/models/yuricore': [409, { detail: 'File changed' }],
  });
  const node = await card({ unsaved: () => 0, saved: vi.fn() });
  expect(tile(node, 'Q4_K_M').textContent).toContain('Reuse from Git checkout');
  tile(node, 'Q4_K_M').click();
  await vi.waitFor(() => expect(node.textContent).toContain('File changed'));
  expect(calls.at(-1).body).toEqual({quant: 'Q4_K_M', reuse_id: 'found'});
  node.querySelector('.model-actions button').click();
  expect(calls.at(-1).body).toEqual({quant: 'Q4_K_M'});
});

it('distinguishes reuse from a separate copy on a short drive', async () => {
  const reuse = { id: 'other', source: 'Git' };
  serve({ 'GET /api/models/yuricore': [200, { ...OFFER,
    choices: [choice(Q4, { reuse }), choice(Q8)],
    space: { free_bytes: 5e9, required_bytes: { [Q4]: 6.35e9, [Q8]: 10.30e9 } } }] });
  const node = await card({ unsaved: () => 0, saved: vi.fn() });
  expect(tile(node, 'Q4_K_M').textContent).toContain('No extra download space');
  expect(node.querySelector('.model-actions').textContent).toContain('Free up 1.35 GB');
  expect(tile(node, 'Q8_0').textContent).toContain('Free up 5.30 GB');
});
