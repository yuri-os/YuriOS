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
      size: '5.8 GB', recommended: true, hardware: 'Fits in the memory of your RTX 4060 (8 GB) graphics card.',
      needs: '6.9 GiB of GPU memory at 32k context',
      note: '4-bit — under two thirds the memory, a little less precise' },
    { id: 'gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0', label: 'YuriCore 9B · Q8_0', quant: 'Q8_0',
      size: '9.8 GB', recommended: false,
      hardware: 'Too large for your RTX 4060 (8 GB) alone. Using the processor as well may slow replies.',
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
const status = () => $('.model-setup-card > .model-setup-status').textContent;

beforeEach(() => {
  document.body.innerHTML = '';
  // jsdom has no top layer. Real-browser checks also cover background inertness.
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  vi.useFakeTimers();
});
afterEach(() => {
  delete HTMLDialogElement.prototype.showModal;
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

it('checks an interrupted save without silently sending the key twice', async () => {
  const offline = () => { throw new TypeError('Failed to fetch'); };
  serve({ 'POST /api/onboarding': offline, 'GET /api/onboarding': offline });
  const { choose, reload } = await mount();
  await choose({ provider: 'openrouter', model: 'my/model', api_key: 'private' });
  expect(status()).toContain('check whether your choice was saved');
  expect($('.model-setup-actions details').textContent).toContain('Failed to fetch');
  const check = $('.model-setup-actions button');
  expect(check).toBe(document.activeElement);
  check.click();
  await vi.advanceTimersByTimeAsync(0);
  expect(reload).not.toHaveBeenCalled();
  expect(check).toBe(document.activeElement);
  routes['GET /api/onboarding'] = { configured: true };
  check.click();
  await vi.advanceTimersByTimeAsync(0);
  expect(reload).toHaveBeenCalledOnce();
  expect(calls.map(c => c.key)).toEqual(['POST /api/onboarding', 'GET /api/onboarding', 'GET /api/onboarding']);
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
  expect(status()).toContain('the download will start over');
  expect(document.activeElement).toBe($('.model-setup-card > .model-setup-status'));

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
    .toEqual(['YuriCore Standard', 'YuriCore Higher Precision']);
  expect(tiles.map((t) => t.classList.contains('is-recommended'))).toEqual([true, false]);
  expect(tiles.map((t) => Boolean(t.querySelector('.model-recommendation-badge'))))
    .toEqual([true, false]);
  expect(tiles[0].textContent).toContain('Fits in the memory of your RTX 4060 (8 GB) graphics card.');
  expect(tiles[0].textContent).toContain('Download 5.8 GB');
  expect(tiles[0].textContent).toContain('Q4_K_M');
  expect(tiles[1].textContent).toContain('Q8_0');
  expect(document.body.textContent).toContain('Hugging Face');
  expect(tiles[1].textContent).toContain('Using the processor as well may slow replies.');
  expect(document.body.textContent).not.toContain('undefined');

  tiles[1].click();                            // the other quant is one click too
  await vi.advanceTimersByTimeAsync(0);
  expect(calls.find((c) => c.key === 'POST /api/onboarding').body)
    .toEqual({ model: 'gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0' });
});

it('uses the recommendation reason from the server without guessing about the GPU', async () => {
  await mount({ ...SETUP, gpu: null, recommendations: [
    { ...SETUP.recommendations[0], hardware: 'Runs on your Mac’s GPU' },
  ] });
  expect($('.model-recommendation').textContent).toContain('Runs on your Mac’s GPU');
  expect(document.body.textContent).not.toContain('No NVIDIA');
});

it('asks again while the card is being tried, and changes the words where they stand', async () => {
  const [small, big] = SETUP.recommendations;
  const waiting = { ...SETUP, checking: true, recommendations: [
    { ...small, hardware: 'YuriOS is still checking whether it can use your RTX 4090.' },
    { ...big, hardware: 'Replies may be slow if it can’t.' }] };
  let answer = waiting;
  serve({ 'GET /api/onboarding': () => answer });
  await mount(waiting);
  const tiles = [...document.querySelectorAll('.model-recommendation')];
  tiles[0].focus();
  await vi.advanceTimersByTimeAsync(1600);
  expect(calls).toHaveLength(1);

  answer = [503, { error: 'busy' }];                        // one dropped answer is not the end
  await vi.advanceTimersByTimeAsync(1600);
  answer = { ...SETUP, checking: false, recommendations: [
    { ...big, recommended: true, hardware: 'Fits in the memory of your RTX 4090.' },
    { ...small, recommended: false, hardware: 'Also fits.' }] };
  await vi.advanceTimersByTimeAsync(1600);

  expect([...document.querySelectorAll('.model-recommendation')]).toEqual(tiles);   // none moved
  expect(tiles.map((t) => t.classList.contains('is-recommended'))).toEqual([false, true]);
  expect(tiles.map((t) => Boolean(t.querySelector('.model-recommendation-badge')))).toEqual([false, true]);
  expect(tiles[1].textContent).toContain('Fits in the memory of your RTX 4090.');
  expect(document.body.textContent).not.toContain('still checking');
  expect(document.activeElement).toBe(tiles[0]);
  await vi.advanceTimersByTimeAsync(60000);
  expect(calls).toHaveLength(3);                            // answered: nothing more to ask
});

const failed = {
  state: 'failed', retryable: true, retry_after: 2, done_bytes: 88000000, attempt_id: 'original',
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
  expect($('.model-setup-actions details').textContent).toContain('Connection lost');         // the real reason, not only a guess
  expect(status()).toContain('from the beginning');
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
    { key: 'POST /api/models/gguf/download', body: { model: failed.model, attempt_id: 'original' } },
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
  expect(document.activeElement).toBe(more);
  more.click();
  expect(document.activeElement).toBe($('.model-setup-card > .model-setup-status'));
  boot = 'new';
  await vi.advanceTimersByTimeAsync(2000);
  expect(calls.filter((c) => c.key.startsWith('POST'))).toHaveLength(1);
  expect(reload).toHaveBeenCalledOnce();
});

const lost = () => { throw new TypeError('Failed to fetch'); };

it('rides out a dropped poll, then says so and keeps checking on its own', async () => {
  const download = { ...failed, state: 'downloading', detail: 'Loading…' };
  serve({ 'GET /api/onboarding': lost });
  await mount({ ...SETUP, download });
  await vi.advanceTimersByTimeAsync(1600);
  expect(status()).toContain('Keep YuriOS running');       // one miss is not a lost server
  await vi.advanceTimersByTimeAsync(6000);
  expect(status()).toContain('Can’t reach YuriOS');
  routes['GET /api/onboarding'] = { ...SETUP, download: { ...failed, error: '403 gated repo' } };
  await vi.advanceTimersByTimeAsync(1600);
  expect(status()).toContain('provider denied access');
  expect(new Set(calls.map((c) => c.key))).toEqual(new Set(['GET /api/onboarding']));
});

it('follows a restart another tab began, however far along it finds it', async () => {
  for (const [house, restart] of [
    [{ restartable: true, boot_id: 'old' }, { restarting: true, boot_id: 'old' }],
    [{ restartable: true, boot_id: 'old' }, lost],       // went down between the two requests
    [lost, lost],                                        // already down
  ]) {
    document.body.innerHTML = '';
    serve({ 'GET /api/house': house, 'POST /api/house/restart': restart });
    const { reload } = await mount({ ...SETUP, download: { state: 'ready', model: 'gguf/a/b' } });
    await vi.advanceTimersByTimeAsync(1600);
    expect(status()).toContain('restarting');
    expect(reload).not.toHaveBeenCalled();
    routes['GET /api/house'] = { restartable: true, boot_id: 'new' };
    await vi.advanceTimersByTimeAsync(2000);
    expect(reload).toHaveBeenCalledOnce();
  }
});

it('shows why a file was refused and never offers the same file again', async () => {
  serve({});
  await mount({ ...SETUP, download: { ...failed, retryable: false, refused: true,
    error: 'its chat template contains a shell command' } });
  expect(status()).toBe('YuriCore.gguf didn’t pass its safety check, so YuriOS hasn’t opened it. '
    + 'Choose another model.');
  expect($('.model-setup-actions details').textContent).toContain('its chat template contains a shell command');
  expect($('.model-setup-actions button')).toBeNull();
});

it('keeps a stopped download and its retry while another server is looked at', async () => {
  serve({ 'POST /api/onboarding/models': { models: ['a'], loaded: [] },
          'POST /api/onboarding': [400, { detail: 'model a is absent' }] });
  const { choose } = await mount({ ...SETUP, download: { ...failed, retry_after: 0 } });
  $('#model-setup-provider').value = 'lmstudio';
  $('#model-setup-provider').dispatchEvent(new Event('change'));
  await vi.advanceTimersByTimeAsync(0);
  expect(document.body.textContent).toContain('LM Studio answered');
  expect(document.body.textContent).toContain('Connection lost');
  expect($('.model-setup-actions button').textContent).toBe('Retry download');
  await choose({ provider: 'lmstudio', model: 'a' });    // choosing another replaces it
  expect($('.model-setup-actions button')).toBeNull();
  expect(document.body.textContent).not.toContain('Connection lost');
});

function press(key, shiftKey = false) {
  const event = new KeyboardEvent('keydown', { key, shiftKey, bubbles: true, cancelable: true });
  document.activeElement.dispatchEvent(event);
  return event.defaultPrevented;
}

it('keeps keys in the picker across collapsed, expanded and busy states', async () => {
  const { panel, busy } = await mount();
  expect(panel.open).toBe(true);
  expect(document.activeElement).toBe($('#model-setup-title'));
  const shortcut = vi.fn();
  document.addEventListener('keydown', shortcut);
  try {
    expect(press('Escape')).toBe(true);
    const first = $('.model-recommendation');
    const other = $('.model-setup-other');
    const submit = $('.model-setup-primary');
    expect(press('Tab')).toBe(true);
    expect(document.activeElement).toBe(first);
    press('/');
    expect(shortcut).not.toHaveBeenCalled();
    press('Tab', true);
    expect(document.activeElement).toBe(other);
    expect($('#model-setup-options').hidden).toBe(true);
    press('Tab');
    expect(document.activeElement).toBe(first);
    other.click();
    expect(press('Escape')).toBe(true);
    expect(press('Escape')).toBe(true);
    expect(other.getAttribute('aria-expanded')).toBe('true');
    expect($('#model-setup-options').hidden).toBe(false);
    press('Tab', true);
    expect(document.activeElement).toBe(submit);
    press('Tab');
    expect(document.activeElement).toBe(first);
    busy(true);
    expect(press('Escape')).toBe(true);
    expect(shortcut).not.toHaveBeenCalled();
    for (const shift of [true, false]) {
      expect(press('Tab', shift)).toBe(true);
      expect(document.activeElement).toBe($('.model-setup-card > .model-setup-status'));
    }
  } finally {
    document.removeEventListener('keydown', shortcut);
  }
});

it('keeps a recovering tab from restarting an already restarted house', async () => {
  for (const boot of ['old', 'new']) {
    document.body.innerHTML = '';
    serve({
      'GET /api/house': { restartable: true, boot_id: boot },
      'POST /api/house/restart': [412, { detail: 'Already restarted' }],
    });
    const { reload } = await mount({ ...SETUP, boot_id: 'old',
      download: { state: 'ready', model: failed.model } });
    await vi.advanceTimersByTimeAsync(1);
    expect(reload).toHaveBeenCalledOnce();
    if (boot === 'new') expect(calls).toHaveLength(1);
    else expect(fetch.mock.calls.at(-1)[1].headers['X-YuriOS-Boot-ID']).toBe('old');
  }
});

it('sends the initial boot with the choice and reloads if it has already changed', async () => {
  serve({ 'POST /api/onboarding': [412, { detail: 'Already restarted' }] });
  const { choose, reload } = await mount({ ...SETUP, boot_id: 'old' });
  await choose({ model: failed.model });
  expect(fetch.mock.calls[0][1].headers).toMatchObject({
    'X-YuriOS-Boot-ID': 'old', 'Content-Type': 'application/json',
  });
  expect(reload).toHaveBeenCalledOnce();
  expect(calls).toHaveLength(1);
});

it('ends the polling loop with sign-in instructions when the session expires', async () => {
  serve({ 'GET /api/onboarding': [401, { detail: 'owner authentication required' }] });
  await mount({ ...SETUP, download: { model: failed.model, state: 'downloading', detail: 'Downloading' } });
  await vi.advanceTimersByTimeAsync(12000);
  expect(calls).toHaveLength(1);
  expect(status()).toContain('sign in');
});

it('offers reuse separately and never starts a download after a refused local file', async () => {
  const model = SETUP.recommendations[0].id;
  serve({ 'POST /api/onboarding': [409, { detail: 'Model changed' }] });
  await mount({ ...SETUP, local_models: [
    { id: 'selection', model, bytes: 5831992864, local: false, source: 'Git checkout' },
  ] });
  const first = $('.model-recommendation');
  expect(first.textContent).toContain('Use existing 5.8 GB file from Git checkout');
  first.click();
  await vi.advanceTimersByTimeAsync(0);
  expect(calls).toEqual([{ key: 'POST /api/onboarding', body: { model, reuse_id: 'selection' } }]);
  expect(status()).toContain('Model changed');
  $('.model-setup-download').click();
  await vi.advanceTimersByTimeAsync(0);
  expect(calls[1].body).toEqual({ model });
});

it('asks before discarding a refused download and binds confirmation to the same failed copy', async () => {
  const download = { ...failed, retryable: false, retry_after: 0, refused: true,
    attempt_id: 'attempt', discard_id: 'copy', error: 'truncated' };
  serve({
    'GET /api/onboarding': { ...SETUP, download },
    'POST /api/models/gguf/download': [409, {detail: 'File changed.'}],
  });
  const confirm = vi.spyOn(window, 'confirm').mockReturnValueOnce(false).mockReturnValueOnce(true);
  try {
    await mount({ ...SETUP, download });
    const button = $('.model-setup-actions button');
    expect(button.textContent).toBe('Discard and download again');
    button.click();
    expect(calls).toHaveLength(0);
    button.click();
    await vi.advanceTimersByTimeAsync(0);
    expect(calls.at(-1)).toEqual({ key: 'POST /api/models/gguf/download',
      body: {model: failed.model, attempt_id: 'attempt', discard_id: 'copy'} });
    expect(status()).toContain('File changed.');
  } finally { confirm.mockRestore(); }
});

it('shows another tab’s newer failure instead of sending what this page last knew', async () => {
  const old = { ...failed, retryable: false, retry_after: 0, refused: true,
    attempt_id: 'first', discard_id: 'copy', error: 'truncated' };
  const latest = { ...old, attempt_id: 'second', discard_id: 'another-copy' };
  serve({
    'GET /api/onboarding': { ...SETUP, download: latest },
    'POST /api/models/gguf/download': { ...latest, state: 'downloading' },
  });
  const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true);
  try {
    await mount({ ...SETUP, download: old });
    $('.model-setup-actions button').click();
    await vi.advanceTimersByTimeAsync(0);
    // Looked, and changed nothing: that copy is not the one that was confirmed.
    expect(calls.map((c) => c.key)).toEqual(['GET /api/onboarding']);
    $('.model-setup-actions button').click();
    await vi.advanceTimersByTimeAsync(0);
    expect(calls.find((c) => c.key.startsWith('POST')).body)
      .toEqual({ model: failed.model, attempt_id: 'second', discard_id: 'another-copy' });
  } finally { confirm.mockRestore(); }
});

it.each([
  ['a discarded copy', { discarded: true, refused: false }, 'Download again', 'You discarded the copy'],
  ['an unreadable copy', { unreadable: true, refused: true },
    'Check for a new copy', 'Check access to the model folder'],
  ['a copy in a folder YuriOS doesn’t manage', { discarded: false, refused: true },
    'Check for a new copy', 'a folder YuriOS doesn’t manage'],
])('offers another download of %s, without a warning about deleting', async (_, state, label, text) => {
  const download = { ...failed, retryable: false, retry_after: 0, ask_again: true,
    attempt_id: 'attempt', discard_id: '', error: 'truncated', ...state };
  serve({
    'GET /api/onboarding': { ...SETUP, download },
    'POST /api/models/gguf/download': { ...download, state: 'downloading' },
  });
  const confirm = vi.spyOn(window, 'confirm');
  try {
    await mount({ ...SETUP, download });
    expect($('.model-setup').textContent).toContain(text);
    const button = $('.model-setup-actions button');
    expect(button.textContent).toBe(label);
    button.click();
    await vi.advanceTimersByTimeAsync(0);
    expect(confirm).not.toHaveBeenCalled();
    expect(calls.filter((c) => c.key.startsWith('POST'))).toEqual([{ key: 'POST /api/models/gguf/download',
      body: { model: failed.model, attempt_id: 'attempt', again: true } }]);
  } finally { confirm.mockRestore(); }
});

it('shows the shortfall and distinguishes unknown space from a cached file', async () => {
  const [small, large] = SETUP.recommendations.map(c => c.id);
  await mount({ ...SETUP, space: { free_bytes: 6e9, required_bytes: { [small]: 6343992864, [large]: 103e8 } } });
  expect($('.model-recommendation').textContent).toContain('6.35 GB needed including spare space · 6.00 GB free. Free up 0.35 GB');
  expect($('.model-setup').textContent).toContain('starts over');
  document.body.innerHTML = '';
  await mount({ ...SETUP, space: { free_bytes: null, required_bytes: { [small]: 0, [large]: 103e8 } } });
  expect($('.model-recommendation').textContent).toContain('No extra download');
  expect($('.model-setup').textContent).toContain('Free space could not be checked');
});

it('waits for consent before provider discovery or hosted chat and keeps local choices separate', async () => {
  serve({});
  await mount({ ...SETUP, activity: { affected: ['Yuri'], overrides: [], revision: 'r1', memory: 'local' } });
  const local = $('select[name=activity-mode]');
  local.value = 'independent';
  local.dispatchEvent(new Event('change'));
  $('#model-setup-provider').value = 'openrouter';
  $('#model-setup-provider').dispatchEvent(new Event('change'));
  await vi.advanceTimersByTimeAsync(0);
  expect(calls).toHaveLength(0);
  expect($('.model-setup-form select[name=activity-mode]').value).toBe('chat');
  $('#model-setup-model').value = 'vendor/model';
  $('.model-setup-form').dispatchEvent(new Event('submit', { cancelable: true }));
  expect(calls).toHaveLength(0);
  expect(status()).toContain('Confirm');
  expect($('.model-setup-card').textContent).toContain('Set up later');
});

const PLAN = { affected: ['Yuri'], overrides: [], memory: 'local' };
const quoted = () => calls.filter(({ key }) => key === 'POST /api/onboarding')
  .map(({ body }) => body.activity.revision);

it('quotes the revision its own save moved on to when the first download fails', async () => {
  const failed = { state: 'failed', detail: 'network down', model: 'gguf/a/b:Q8_0' };
  serve({ 'POST /api/onboarding': () => ({ ok: true, ...failed, activity: { revision: 'r2' } }) });
  await mount({ ...SETUP, activity: { ...PLAN, revision: 'r1' } });
  const [first, second] = document.querySelectorAll('.model-recommendation button, button.model-recommendation');
  first.click();
  await vi.advanceTimersByTimeAsync(0);
  second.click();
  await vi.advanceTimersByTimeAsync(0);
  expect(quoted()).toEqual(['r1', 'r2']);
});

it('says so when another tab chose first, and can then be pressed again', async () => {
  const answers = [[409, { detail: 'Review the latest setup choices before connecting.' }],
    [200, { ok: true, state: 'failed', detail: 'x', model: 'gguf/a/b:Q8_0', activity: { revision: 'r8' } }]];
  serve({
    'POST /api/onboarding': () => answers.shift(),
    'GET /api/onboarding': { ...SETUP, activity: { ...PLAN, revision: 'r7' } },
  });
  await mount({ ...SETUP, activity: { ...PLAN, revision: 'r1' } });
  const pick = $('.model-recommendation button, button.model-recommendation');
  pick.click();
  await vi.advanceTimersByTimeAsync(0);
  expect(status()).toContain('Review the latest setup choices');
  pick.click();
  await vi.advanceTimersByTimeAsync(0);
  expect(quoted()).toEqual(['r1', 'r7']);
});

it('requires a fresh choice for a companion using another server', async () => {
  const review = { name: 'Yuri', house: 'selected.example', chat: 'actual.example',
    utility: 'actual.example', remote: true, utility_remote: true, token: 'reviewed', memory: 'local' };
  const responses = [[409, { detail: { message: 'Review both connections', review } }],
    [400, { detail: 'Offline' }]];
  serve({ 'POST /api/onboarding': () => responses.shift() });
  const { choose } = await mount({ ...SETUP, activity: { ...PLAN, revision: 'r1' } });
  $('.model-setup-form input[name=replies]').click();
  await choose({ provider: 'openrouter', model: 'vendor/model' });
  expect(calls).toHaveLength(1);
  expect($('.model-setup-card').textContent).toContain('actual.example');
  const confirm = [...document.querySelectorAll('button')]
    .find(b => b.textContent === 'Check and save both connections');
  confirm.click();
  expect(calls).toHaveLength(1);
  const box = confirm.parentElement.querySelector('input[name=replies]');
  expect(box.checked).toBe(false);
  box.click();
  confirm.click();
  await vi.advanceTimersByTimeAsync(0);
  expect(calls).toHaveLength(2);
  expect(calls[1].body.activity).toEqual({
    revision: 'r1', mode: 'chat', token: 'reviewed', allow: ['replies'],
  });
});
