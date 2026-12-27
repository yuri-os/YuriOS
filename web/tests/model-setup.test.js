/** @vitest-environment jsdom */
/**
 * The first-run panel (SPEC §11.3.4): a fresh install is chosen into a running
 * house from the browser — the model saved, a GGUF waited out, the house
 * restarted and the page reloaded onto the new boot — and a server nobody
 * supervises says what to do instead of pretending.
 */
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const SETUP = {
  configured: false,
  model: 'NONE',
  // what /api/onboarding sends: yurios/models.yuricore_choices, recommended first
  gpu: { name: 'RTX 4060', total_gb: 8.0 },
  recommendations: [
    { id: 'gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M', label: 'YuriCore 9B · Q4_K_M', quant: 'Q4_K_M',
      size: '5.8 GB', recommended: true, hardware: 'fits wholly on your RTX 4060 (8 GB)',
      needs: '6.9 GiB of GPU memory at 32k context',
      note: '4-bit — under two thirds the memory, a little less precise' },
    { id: 'gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0', label: 'YuriCore 9B · Q8_0', quant: 'Q8_0',
      size: '9.8 GB', recommended: false,
      hardware: 'too big for your RTX 4060 (8 GB) to hold wholly — part of it would run on the CPU',
      needs: '10.1 GiB of GPU memory at 32k context',
      note: 'near-lossless — her best tool use and honesty' },
  ],
  providers: [
    { id: 'gguf', label: 'Download a GGUF' },
    { id: 'lmstudio', label: 'LM Studio', prefix: 'lm_studio/',
      base_url: 'http://localhost:1234/v1', key_saved: false },
    { id: 'openrouter', label: 'OpenRouter', prefix: 'openrouter/', key_saved: true },
    { id: 'custom', label: 'Another LiteLLM model id' },
  ],
  download: { state: 'idle', detail: '' },
};

let routes;
let calls;

function serve(table) {
  routes = table;
  calls = [];
  vi.stubGlobal('fetch', vi.fn(async (url, options = {}) => {
    const key = `${options.method || 'GET'} ${url}`;
    calls.push({ key, body: options.body ? JSON.parse(options.body) : undefined });
    const answer = routes[key];
    if (answer === undefined) throw new Error(`unexpected request: ${key}`);
    const value = typeof answer === 'function' ? answer() : answer;
    const [status, body] = Array.isArray(value) ? value : [200, value];
    return new Response(JSON.stringify(body), { status });
  }));
}

async function mount(setup = SETUP) {
  window.__YURIOS_MODEL_SETUP_TEST__ = true;
  vi.resetModules();
  const { mountModelSetup } = await import('../shared/model-setup.js');
  const reload = vi.fn();
  const mounted = mountModelSetup(setup, { reload });
  return { ...mounted, reload };
}

const $ = (selector) => document.querySelector(selector);
const status = () => $('.model-setup-status').textContent;

beforeEach(() => {
  document.body.innerHTML = '';
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  delete window.__YURIOS_MODEL_SETUP_TEST__;
});

it('saves the choice, restarts the house and reloads onto the new boot', async () => {
  let boot = 'old';
  serve({
    'POST /api/onboarding': { ok: true, model: 'openrouter/v/m', state: 'ready', detail: 'ok' },
    'GET /api/house': () => ({ restartable: true, boot_id: boot, why_not: '' }),
    'POST /api/house/restart': () => { boot = 'new'; return { restarting: true }; },
  });
  const { reload } = await mount();
  $('#model-setup-provider').value = 'openrouter';
  $('#model-setup-provider').dispatchEvent(new Event('change'));
  $('#model-setup-model').value = 'v/m';
  $('#model-setup-key').value = 'sk-typed';
  $('.model-setup-form').dispatchEvent(new Event('submit', { cancelable: true }));

  await vi.advanceTimersByTimeAsync(2000);

  const saved = calls.find((c) => c.key === 'POST /api/onboarding');
  expect(saved.body).toMatchObject({ provider: 'openrouter', model: 'v/m', api_key: 'sk-typed' });
  expect(calls.map((c) => c.key)).toContain('POST /api/house/restart');
  expect(reload).toHaveBeenCalledOnce();
});

it('waits for a GGUF download before it restarts anything', async () => {
  let polls = 0;
  let boot = 'old';
  serve({
    'POST /api/onboarding': { ok: true, model: 'gguf/a/B-GGUF', state: 'downloading',
                              detail: 'Downloading gguf/a/B-GGUF…' },
    'GET /api/onboarding': () => ({ ...SETUP, download: polls++ < 2
      ? { state: 'downloading', detail: 'Downloading gguf/a/B-GGUF…' }
      : { state: 'ready', detail: 'Ready' } }),
    'GET /api/house': () => ({ restartable: true, boot_id: boot }),
    'POST /api/house/restart': () => { boot = 'new'; return { restarting: true }; },
  });
  const { reload } = await mount();
  $('.model-recommendation').click();

  await vi.advanceTimersByTimeAsync(1600);
  expect(calls.map((c) => c.key)).not.toContain('POST /api/house/restart');
  expect(status()).toMatch(/one-time download/);

  polls = 5;                                   // the download has finished
  await vi.advanceTimersByTimeAsync(5000);
  expect(calls.map((c) => c.key)).toContain('POST /api/house/restart');
  expect(reload).toHaveBeenCalledOnce();
});

it('says what to do when nothing would start YuriOS again', async () => {
  serve({
    'POST /api/onboarding': { ok: true, model: 'ollama/qwen3', state: 'ready', detail: 'ok' },
    'GET /api/house': { restartable: false, boot_id: 'x',
                        why_not: 'YuriOS is running in the foreground' },
  });
  const { reload, choose } = await mount();
  await choose({ provider: 'custom', model: 'ollama/qwen3' });

  expect(status()).toMatch(/Saved ollama\/qwen3\. YuriOS is running in the foreground/);
  expect(calls.map((c) => c.key)).not.toContain('POST /api/house/restart');
  expect(reload).not.toHaveBeenCalled();
});

it('shows a refused connection and gives the controls back', async () => {
  serve({
    'POST /api/onboarding': [400, { detail: 'reachable, but selected model q is absent' }],
  });
  const { choose } = await mount();
  await choose({ provider: 'custom', model: 'ollama/q' });

  expect(status()).toBe('reachable, but selected model q is absent');
  expect($('.model-setup-primary').disabled).toBe(false);
});

it('offers what a server lists, loaded models first, from the address typed', async () => {
  serve({
    'POST /api/onboarding/models': { models: ['a', 'b'], loaded: ['b'] },
  });
  await mount();
  $('#model-setup-provider').value = 'lmstudio';
  $('#model-setup-provider').dispatchEvent(new Event('change'));
  await vi.advanceTimersByTimeAsync(0);

  const asked = calls.find((c) => c.key === 'POST /api/onboarding/models');
  expect(asked.body).toMatchObject({ provider: 'lmstudio', base_url: 'http://localhost:1234/v1' });
  expect([...document.querySelectorAll('#model-setup-models option')].map((o) => o.value))
    .toEqual(['b', 'a']);
  expect($('#model-setup-model').value).toBe('b');
  expect($('#model-setup-key').closest('label').hidden).toBe(false);
});

it('hides the address and key for a GGUF and leaves the server untouched', async () => {
  serve({});
  await mount();

  expect($('#model-setup-url').closest('label').hidden).toBe(true);
  expect($('#model-setup-key').closest('label').hidden).toBe(true);
  expect(calls).toEqual([]);
});

it('offers both YuriCore quants, the one this card holds first and marked', async () => {
  serve({ 'POST /api/onboarding': { ok: true, model: SETUP.recommendations[0].id,
                                    state: 'downloading', detail: 'Downloading…' },
          'GET /api/onboarding': SETUP });
  await mount();
  const tiles = [...document.querySelectorAll('.model-recommendation')];

  expect(tiles.map((t) => t.querySelector('b').firstChild.textContent))
    .toEqual(['YuriCore 9B · Q4_K_M', 'YuriCore 9B · Q8_0']);
  expect(tiles.map((t) => t.classList.contains('is-recommended'))).toEqual([true, false]);
  expect(tiles.map((t) => Boolean(t.querySelector('.model-recommendation-badge'))))
    .toEqual([true, false]);
  expect(tiles[0].textContent).toContain('fits wholly on your RTX 4060 (8 GB)');
  expect(tiles[0].textContent).toContain('5.8 GB download, once · 4-bit');
  expect(tiles[1].textContent).toContain('part of it would run on the CPU');
  expect(document.body.textContent).not.toContain('undefined');
  expect($('.model-setup-gpu').textContent).toBe('This machine: RTX 4060, 8 GB of GPU memory.');

  tiles[1].click();                            // the other quant is one click too
  await vi.advanceTimersByTimeAsync(0);
  expect(calls.find((c) => c.key === 'POST /api/onboarding').body)
    .toEqual({ model: 'gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0' });
});

it('says so when there is no GPU to size YuriCore for', async () => {
  await mount({ ...SETUP, gpu: null });
  expect($('.model-setup-gpu').textContent).toMatch(/^No NVIDIA GPU found/);
});

const failed = {
  state: 'failed', retryable: true, retry_after: 2, done_bytes: 88000000,
  model: SETUP.recommendations[0].id, filename: 'YuriCore.gguf', error: 'Connection lost',
};

it('never restarts on immediate failure and retries only the download after the rest', async () => {
  let download = failed;
  let boot = 'a';
  serve({
    'POST /api/onboarding': failed,
    'GET /api/onboarding': () => ({ ...SETUP, download }),
    'POST /api/models/gguf/download': () => {
      download = { state: 'ready', model: failed.model };
      return download;
    },
    'GET /api/house': () => ({ restartable: true, boot_id: boot }),
    'POST /api/house/restart': () => { boot = 'b'; return { restarting: true }; },
  });
  const { choose, reload } = await mount();
  await choose({ model: failed.model });
  expect(status()).toContain('88 MB');
  const button = $('.model-setup-actions button');
  expect(button.disabled).toBe(true);
  expect(calls).toHaveLength(1);
  await vi.advanceTimersByTimeAsync(2000);
  expect(button.disabled).toBe(false);
  button.click();
  button.click();
  await vi.advanceTimersByTimeAsync(2000);
  expect(calls.filter((c) => c.key.startsWith('POST'))).toEqual([
    { key: 'POST /api/onboarding', body: { model: failed.model } },
    { key: 'POST /api/models/gguf/download', body: { model: failed.model } },
    { key: 'POST /api/house/restart', body: undefined },
  ]);
  expect(reload).toHaveBeenCalledOnce();
});

it('recovers a failed transfer on reopen without silently retrying an older choice', async () => {
  serve({ 'GET /api/onboarding': { ...SETUP, download: { ...failed, model: 'gguf/b/c' } } });
  await mount({ ...SETUP, download: { ...failed, retry_after: 0 } });
  expect(status()).toContain('stopped');
  expect(calls).toHaveLength(0);
  $('.model-setup-actions button').click();
  await vi.advanceTimersByTimeAsync(0);
  expect(status()).toContain('model choice changed');
  expect(calls.map((c) => c.key)).toEqual(['GET /api/onboarding']);
});

it('offers another model instead of retrying a file that failed to load', async () => {
  serve({});
  await mount({ ...SETUP, download: { ...failed, retryable: false } });
  expect(status()).toContain('Choose another model');
  expect($('.model-setup-actions button')).toBeNull();
  expect($('.model-recommendation').disabled).toBe(false);
});

it('keeps waiting through a slow restart without restarting twice or accepting the old boot', async () => {
  let boot = 'old';
  serve({
    'GET /api/house': () => ({ restartable: true, boot_id: boot }),
    'POST /api/house/restart': { restarting: true, boot_id: 'old' },
  });
  const { reload } = await mount({ ...SETUP, download: { state: 'ready', model: 'gguf/a/b' } });
  await vi.advanceTimersByTimeAsync(32000);
  expect(status()).toContain('several minutes');
  await vi.advanceTimersByTimeAsync(150000);
  expect(reload).not.toHaveBeenCalled();
  const more = $('.model-setup-actions button');
  expect(more.textContent).toBe('Keep waiting');
  more.click();
  boot = 'new';
  await vi.advanceTimersByTimeAsync(2000);
  expect(calls.filter((c) => c.key.startsWith('POST'))).toHaveLength(1);
  expect(reload).toHaveBeenCalledOnce();
});

it('checks a lost progress connection without resubmitting a model or restarting', async () => {
  const download = { ...failed, state: 'downloading', detail: 'Loading…' };
  serve({ 'GET /api/onboarding': () => { throw new TypeError('Failed to fetch'); } });
  await mount({ ...SETUP, download });
  await vi.advanceTimersByTimeAsync(1600);
  const check = $('.model-setup-actions button');
  expect(check.textContent).toBe('Check progress');
  routes['GET /api/onboarding'] = { ...SETUP, download: { ...failed, error: '403 gated repo' } };
  check.click();
  await vi.advanceTimersByTimeAsync(0);
  expect(status()).toContain('provider denied access');
  expect(calls.map((c) => c.key)).toEqual(['GET /api/onboarding', 'GET /api/onboarding']);
});
