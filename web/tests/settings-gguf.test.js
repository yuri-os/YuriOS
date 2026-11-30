/**
 * @vitest-environment jsdom
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

/* The model picker's GGUF row (shared/settings.js, SPEC §2.4).
 *
 * The picker had no GGUF provider, so a GGUF was picked as "Custom": the id was
 * saved without its `gguf/` prefix, LiteLLM sent it to OpenRouter, and every
 * turn and tick failed on "is not a valid model ID". And the quant was one
 * house-wide text box in a folded section, filled from nothing. Now GGUF is a
 * provider, the quant sits beside the repo box filled from the hub's own
 * listing of whatever repo is typed, and both are saved in the one id:
 * `gguf/owner/name:quant`, llama.cpp's own `-hf` spelling.
 *
 * Same harness as settings-multi.test.js: the script is an IIFE, so a case
 * builds the dialog, stubs fetch and loads it as the page would.
 */

const settings = (fields) => ({
  env_path: '/tmp/.env',
  groups: [{ group: 'her models', advanced: false, fields }],
});

const chat = (value) => ({ key: 'CHAT_MODEL', type: 'model', value, help: 'her reply voice' });

let posted;
let asked;
let downloads;      // model → the snapshot its status answers right now
let saveReply;

function page() {
  document.body.innerHTML = `
    <button id="settings-open"></button>
    <dialog id="settings">
      <span id="settings-path"></span>
      <button id="settings-close"></button>
      <div id="settings-body"></div>
      <span id="settings-note"></span>
      <button id="settings-save"></button>
    </dialog>`;
  const dialog = document.getElementById('settings');
  dialog.showModal = () => { dialog.open = true; };
  dialog.close = () => { dialog.open = false; };
}

async function open(value, quants = ['Q4_K_M', 'Q8_0', 'model.gguf'], { states = {}, reply = {} } = {}) {
  posted = [];
  asked = [];
  downloads = states;
  saveReply = reply;
  vi.stubGlobal('fetch', vi.fn(async (url, init) => {
    const path = String(url);
    if (path.includes('/api/brain')) return { ok: false, status: 404, json: async () => ({}) };
    if (path.startsWith('/api/models/gguf/download')) {
      const model = new URL(path, 'http://x').searchParams.get('model');
      const snap = downloads[model] || { model, state: 'missing', detail: 'not downloaded yet' };
      return { ok: true, json: async () => ({ model, ...snap }) };
    }
    if (path.startsWith('/api/models/gguf')) {
      const repo = new URL(path, 'http://x').searchParams.get('repo');
      asked.push(repo);
      return { ok: true, json: async () => ({ repo, quants }) };
    }
    if (init?.method === 'POST') {
      posted.push(JSON.parse(init.body));
      return { ok: true, json: async () => ({ ok: true, written: Object.keys(JSON.parse(init.body)), restart_required: true, ...saveReply }) };
    }
    return { ok: true, json: async () => settings([chat(value)]) };
  }));
  page();
  vi.resetModules();
  await import('../shared/settings.js');
  document.getElementById('settings-open').click();
  await vi.waitFor(() => expect(document.querySelector('.set-model')).toBeTruthy());
}

const provider = () => document.querySelector('.set-model-provider');
const box = () => document.querySelector('.set-model-name');
const quant = () => document.querySelector('.set-model-quant');
const status = () => document.querySelector('.set-model-status').textContent;

async function save() {
  document.getElementById('settings-save').click();
  await vi.waitFor(() => expect(posted.length).toBe(1));
  return posted[0];
}

function choose(id) {
  provider().value = id;
  provider().dispatchEvent(new Event('change', { bubbles: true }));
}

function type(text) {
  box().value = text;
  box().dispatchEvent(new Event('input', { bubbles: true }));
  box().dispatchEvent(new Event('change', { bubbles: true }));
}

beforeEach(() => { vi.resetModules(); });
afterEach(() => { vi.unstubAllGlobals(); document.body.innerHTML = ''; });

describe('a GGUF in the model picker', () => {
  it('is a provider of its own, with the quant beside the repo', async () => {
    await open('gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0');
    expect(provider().value).toBe('gguf');
    expect(box().value).toBe('Yuri-OS/YuriCore-9B-GGUF');
    expect(quant().hidden).toBe(false);
    expect(quant().value).toBe('Q8_0');
  });

  it('hides the quant for a provider that has none', async () => {
    await open('openrouter/some/model');
    expect(quant().hidden).toBe(true);
    choose('gguf');
    expect(quant().hidden).toBe(false);
  });

  it('lists the quants of the repo typed, and saves the one picked in the id', async () => {
    await open('openrouter/some/model');
    choose('gguf');
    type('https://huggingface.co/Yuri-OS/YuriCore-9B-GGUF/tree/main');
    await vi.waitFor(() => expect(asked).toEqual(['Yuri-OS/YuriCore-9B-GGUF']));
    await vi.waitFor(() => expect(quant().options.length).toBe(4));
    // the pasted address settles into the id the hub takes
    expect(box().value).toBe('Yuri-OS/YuriCore-9B-GGUF');
    expect(status()).toMatch(/3 quants/);
    quant().value = 'Q8_0';
    quant().dispatchEvent(new Event('change', { bubbles: true }));
    expect(await save()).toEqual({ CHAT_MODEL: 'gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0' });
  });

  it('keeps a quant typed by hand, and the default leaves it to GGUF_QUANT', async () => {
    await open('');
    choose('gguf');
    box().value = 'owner/Some-GGUF:IQ4_XS';
    expect(await save()).toEqual({ CHAT_MODEL: 'gguf/owner/Some-GGUF:IQ4_XS' });

    await open('');
    choose('gguf');
    box().value = 'owner/Some-GGUF';
    expect(await save()).toEqual({ CHAT_MODEL: 'gguf/owner/Some-GGUF' });
  });

  it('browse asks the hub for quants, not a server for model ids', async () => {
    await open('gguf/owner/Some-GGUF');
    document.querySelector('.set-browse').click();
    await vi.waitFor(() => expect(asked).toEqual(['owner/Some-GGUF']));
    await vi.waitFor(() => expect(quant().options.length).toBe(4));
    expect(document.querySelector('.set-model-list').hidden).toBe(true);
  });

  it('says whether the chosen file is on this machine yet', async () => {
    await open('gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M', undefined, { states: {
      'gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M': { state: 'downloaded', detail: 'downloaded' },
    } });
    const line = () => document.querySelector('.set-model-download');
    await vi.waitFor(() => expect(line().hidden).toBe(false));
    expect(line().textContent).toBe('downloaded');
  });

  it('shows the download a save started, with a bar, until it is done', async () => {
    const model = 'gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0';
    const going = { model, state: 'downloading', done_bytes: 1, total_bytes: 4,
      detail: 'downloading YuriCore-9B-Q8_0.gguf — 1.0 GB / 4.0 GB (25%)' };
    await open('gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M', undefined, {
      reply: { downloads: [going] },
    });
    document.querySelector('.set-browse').click();
    await vi.waitFor(() => expect(quant().options.length).toBe(4));
    quant().value = 'Q8_0';
    quant().dispatchEvent(new Event('change', { bubbles: true }));
    const line = () => document.querySelector('.set-model-download');
    await vi.waitFor(() => expect(line().textContent).toMatch(/not downloaded yet/));

    downloads[model] = going;                     // the save started it
    await save();
    await vi.waitFor(() => expect(line().textContent).toMatch(/\(25%\)/));
    expect(line().querySelector('progress').value).toBe(0.25);
    downloads[model] = { state: 'downloaded', detail: 'downloaded' };
    await vi.waitFor(() => expect(line().textContent).toBe('downloaded'), { timeout: 3000 });
  });
});
