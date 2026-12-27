/* First-run model selection (SPEC §11.3.4).
 *
 * A fresh install selects no language model on purpose, and this is where you
 * choose one: the switchboard, the room and the text client all mount it, so
 * whichever page you open first after ./install.sh asks. It covers everything
 * `yurios configure` does in the terminal — a GGUF to download, or a model on
 * LM Studio, Ollama, OpenRouter or another OpenAI-compatible server, with that
 * server's address and key — and then finishes the job: it waits out a GGUF
 * download, restarts the house (§11.3.1) and reloads onto the new boot. A
 * server nobody supervises can't be restarted from here, so the panel says what
 * to do instead.
 *
 * The panel builds its own markup, so a page adds it with two tags (this
 * script and /shared/model-setup.css) and nothing else.
 */
import { detailMessage } from './http.js';
import { failureMessage, retryButton, retryTransfer } from './download-recovery.js';
import { waitForBoot } from './restart.js';

const apiPath = (path) => window.YuriOSRuntime?.apiPath(path) || path;
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const POLL_MS = 1500;

const PLACEHOLDERS = {
  gguf: 'Hugging Face repo, e.g. Yuri-OS/YuriCore-9B-GGUF:Q4_K_M',
  lmstudio: 'the id LM Studio lists, e.g. yuricore-9b',
  ollama: 'the model name, e.g. qwen3',
  openrouter: 'vendor/model, e.g. qwen/qwen3-235b-a22b',
  openai_compatible: 'the id the server lists',
  custom: 'any LiteLLM id, e.g. ollama/qwen3',
};

function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

async function call(path, options = {}) {
  const init = { cache: 'no-store', ...options };
  if (init.body !== undefined) {
    init.method ||= 'POST';
    init.headers = { 'Content-Type': 'application/json' };
    init.body = JSON.stringify(init.body);
  }
  const response = await fetch(path, init);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw Object.assign(new Error(detailMessage(body, `HTTP ${response.status}`)),
                        { status: response.status });
  }
  return body;
}

/** The house's restart state, asked of the house itself rather than through a
 *  character's path; null when this server has no house (a bare runtime). */
async function houseState() {
  try { return await call('/api/house'); } catch { return null; }
}

export function mountModelSetup(setup, { root = document.body,
                                        reload = () => location.reload() } = {}) {
  const status = el('p', { className: 'model-setup-status', role: 'status' });
  const actions = el('div', { className: 'model-setup-actions' });
  const say = (text, tone = '') => {
    status.textContent = text;
    status.dataset.tone = tone;
  };

  const providers = setup.providers || [];
  const select = el('select', { name: 'provider', id: 'model-setup-provider' },
    ...providers.map((p) => el('option', { value: p.id, textContent: p.label })));
  const baseUrl = el('input', { name: 'base_url', id: 'model-setup-url', type: 'url',
    autocomplete: 'off', spellcheck: false });
  const apiKey = el('input', { name: 'api_key', id: 'model-setup-key', type: 'password',
    autocomplete: 'off' });
  const model = el('input', { name: 'model', id: 'model-setup-model', autocomplete: 'off',
    spellcheck: false, required: true });
  const datalist = el('datalist', { id: 'model-setup-models' });
  model.setAttribute('list', datalist.id);
  const listButton = el('button', { type: 'button', className: 'model-setup-secondary',
    textContent: 'List models' });
  const submit = el('button', { type: 'submit', className: 'model-setup-primary',
    textContent: 'Use this model' });

  const field = (label, input, extra) => el('label', { className: 'model-setup-field' },
    el('span', { textContent: label }), extra || input);
  const urlField = field('Server address', baseUrl);
  const keyField = field('API key', apiKey);
  const modelField = field('Model', model,
    el('span', { className: 'model-setup-row' }, model, listButton));

  const form = el('form', { className: 'model-setup-form' },
    field('Connect through', select), urlField, keyField, modelField, datalist, submit);

  // YuriCore, the model made for YuriOS: both quants, the one this machine's
  // card should run first and marked (the server sizes it: models.yuricore_choices)
  const recommendations = el('div', { className: 'model-recommendations' },
    ...(setup.recommendations || []).map((item) => {
      const button = el('button', { type: 'button',
        className: `model-recommendation${item.recommended ? ' is-recommended' : ''}` },
        el('b', { textContent: item.label },
          item.recommended ? el('span', { className: 'model-recommendation-badge',
            textContent: 'Recommended' }) : ''),
        el('small', { textContent: item.hardware }),
        el('small', { textContent: `${item.size} download, once · ${item.note}` }));
      button.addEventListener('click', () => choose({ model: item.id }));
      return button;
    }));
  const gpu = setup.recommendations?.length
    ? el('p', { className: 'model-setup-gpu', textContent: setup.gpu
      ? `This machine: ${setup.gpu.name}, ${setup.gpu.total_gb} GB of GPU memory.`
      : 'No NVIDIA GPU found — YuriCore runs on the CPU (or Apple silicon).' })
    : '';

  const mark = el('span', { className: 'brand-mark' });
  mark.setAttribute('aria-hidden', 'true');
  const panel = el('div', { className: 'model-setup', role: 'dialog' },
    el('div', { className: 'model-setup-card' },
      mark,
      el('p', { className: 'model-setup-eyebrow', textContent: 'First run' }),
      el('h1', { id: 'model-setup-title', textContent: 'Choose her language model' }),
      el('p', { className: 'model-setup-copy', textContent:
        'YuriOS isn’t connected to a language model yet. The easiest start is YuriCore, '
        + 'the model made for YuriOS: one click downloads it and she starts on it — '
        + 'nothing to run in a terminal.' }),
      gpu,
      recommendations,
      el('p', { className: 'model-setup-or', textContent: 'or connect your own' }),
      form, status, actions));
  panel.setAttribute('aria-modal', 'true');
  panel.setAttribute('aria-labelledby', 'model-setup-title');

  const current = () => providers.find((p) => p.id === select.value) || {};
  const lists = () => 'prefix' in current();          // a server with a listing

  function showProvider() {
    listing++;
    actions.replaceChildren();
    const p = current();
    urlField.hidden = !('base_url' in p);
    keyField.hidden = !('key_saved' in p);
    listButton.hidden = !lists();
    baseUrl.value = p.base_url || '';
    apiKey.value = '';
    apiKey.placeholder = p.key_saved ? 'saved — leave blank to keep it'
      : (p.id === 'openrouter' ? 'required' : 'only if the server asks for one');
    model.placeholder = PLACEHOLDERS[p.id] || '';
    datalist.replaceChildren();
    say('');
    if (lists()) listModels();
  }

  function connection() {
    return { provider: select.value, model: model.value.trim(),
             base_url: baseUrl.value.trim(), api_key: apiKey.value };
  }

  let listing = 0;
  async function listModels() {
    const asked = ++listing;
    say(`Asking ${current().label}…`);
    let result;
    try {
      result = await call(apiPath('/api/onboarding/models'), { body: connection() });
    } catch (error) {
      result = { models: [], error: error.message };
    }
    if (asked !== listing) return;                    // a newer ask has the floor
    const loaded = result.loaded || [];
    const names = [...loaded, ...(result.models || []).filter((m) => !loaded.includes(m))];
    datalist.replaceChildren(...names.map((name) => el('option', { value: name,
      label: loaded.includes(name) ? 'loaded now' : '' })));
    if (result.error) { say(result.error, 'error'); return; }
    if (!model.value && loaded.length) model.value = loaded[0];
    say(`${current().label} answered — ${names.length} model${names.length === 1 ? '' : 's'} `
      + 'to choose from.');
  }


  function busy(on) {
    if (on) {
      listing++;                                     // ignore older model list responses
      actions.replaceChildren();
    }
    for (const control of panel.querySelectorAll('button, input, select')) control.disabled = on;
  }

  async function startHer(chosen) {
    const house = await houseState();
    if (!house?.restartable) {
      say(`Saved ${chosen}. ${house?.why_not
        || 'Open YuriOS again on the computer where it’s installed.'}`, 'warn');
      return;
    }
    say(`Starting with ${chosen}…`);
    const response = await call('/api/house/restart', { method: 'POST' });
    await waitForBoot(response.boot_id || house.boot_id, {
      say, actions, reload, buttonClass: 'model-setup-secondary',
    });
  }

  function stopped(download) {
    busy(false);
    say(failureMessage(download), 'error');
    if (!download.retryable) return;
    const retry = retryButton(download, async () => {
      busy(true);
      say('Checking the saved download…');
      try {
        const latest = await call(apiPath('/api/onboarding'));
        if (latest.configured) { reload(); return; }
        if (latest.download?.model !== download.model) {
          throw new Error('The model choice changed. Refresh this page to see the latest setup.');
        }
        if (latest.download.state === 'failed') {
          await retryTransfer(download.model, apiPath('/api/models/gguf/download'));
        }
        await follow(download.model);
      } catch (error) {
        stopped(download);
        say(`Couldn’t check the download. ${error.message}`, 'error');
      }
    }, 'model-setup-secondary');
    actions.replaceChildren(retry);
  }

  async function follow(chosen, initial) {
    let download = initial;
    for (;;) {
      if (!download) {
        let now;
        try {
          now = await call(apiPath('/api/onboarding'));
        } catch {
          say('Can’t reach YuriOS. The download may still be running. Open YuriOS again '
            + 'if it closed, then check progress.', 'warn');
          const check = el('button', { type: 'button', className: 'model-setup-secondary',
            textContent: 'Check progress' });
          check.onclick = async () => {
            busy(true);
            say('Checking progress…');
            try { await follow(chosen); }
            catch (error) { busy(false); say(error.message, 'error'); }
          };
          actions.replaceChildren(check);
          return;
        }
        if (now.configured) { reload(); return; }
        download = now.download || {};
      }
      if (download.model && download.model !== chosen) {
        throw new Error('The model choice changed. Refresh this page to see the latest setup.');
      }
      if (download.state === 'failed') { stopped(download); return; }
      if (download.state === 'ready') { await startHer(chosen); return; }
      if (download.state !== 'downloading') {
        throw new Error('Setup is no longer downloading. Refresh this page to check your model.');
      }
      say(`${download.detail} This is a one-time download. You can close this tab. `
        + 'Keep YuriOS running and reopen it to finish setup.');
      await pause(POLL_MS);
      download = null;
    }
  }

  async function choose(body) {
    busy(true);
    say(body.model?.startsWith('gguf/') || body.provider === 'gguf'
      ? 'Saving…' : 'Checking the connection…');
    try {
      const saved = await call(apiPath('/api/onboarding'), { body });
      await follow(saved.model, saved);
    } catch (error) {
      say(error.message || 'Could not save that model', 'error');
      busy(false);
    }
  }

  select.addEventListener('change', showProvider);
  baseUrl.addEventListener('change', () => { if (lists()) listModels(); });
  listButton.addEventListener('click', listModels);
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    choose(connection());
  });

  root.append(panel);
  showProvider();
  // A reopened panel can find the transfer still running, ready or interrupted.
  const download = setup.download || {};
  if (['downloading', 'ready', 'failed'].includes(download.state)) {
    busy(true);
    follow(download.model, download).catch((error) => {
      say(error.message, 'error');
      busy(false);
    });
  }
  return { panel, choose, busy, say, follow, startHer };
}

async function load() {
  let setup;
  try {
    setup = await call(apiPath('/api/onboarding'));
  } catch {
    return;    // not local, or not up yet — the boot poller already says so
  }
  if (!setup.configured) mountModelSetup(setup);
}

if (!window.__YURIOS_MODEL_SETUP_TEST__) load();
