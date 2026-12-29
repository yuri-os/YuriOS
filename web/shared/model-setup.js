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
import { beginWelcome } from './first-chat.js';
import { choices } from './activity.js';
import { interruptionNote, spaceNote } from './model-space.js';
import { detailMessage } from './http.js';
import { canRetry, failureMessage, retryButton, retryTransfer, technicalDetails } from './download-recovery.js';
import { waitForBoot } from './restart.js';

const apiPath = (path) => window.YuriOSRuntime?.apiPath(path) || path;
const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const POLL_MS = 1500;
/** Polls that may fail in a row before the panel says so: one dropped request
 *  in a download that takes an hour is not a server that has gone. It keeps
 *  asking after that, since a restart ends with the server answering again. */
const POLL_MISSES = 4;

// The browser makes the rest of the document inert. Also keep Tab inside the
// dialog at its edges and keep page shortcuts (including search) out of setup.
function openSetup(panel, title, status) {
  // Chromium can make a repeated close request non-cancelable.
  panel.setAttribute('closedby', 'none');
  panel.addEventListener('cancel', event => event.preventDefault());
  panel.addEventListener('keydown', event => {
    event.stopPropagation();
    if (event.key === 'Escape') {
      event.preventDefault();
      return;
    }
    if (event.key !== 'Tab' || event.altKey || event.ctrlKey || event.metaKey) return;
    const controls = [...panel.querySelectorAll('button, input, select, summary')]
      .filter(node => !node.disabled && !node.closest('[hidden]'));
    const first = controls[0], last = controls.at(-1);
    const at = document.activeElement;
    if (!first || !controls.includes(at) || at === (event.shiftKey ? first : last)) {
      event.preventDefault();
      ((event.shiftKey ? last : first) || status).focus();
    }
  });
  panel.showModal();
  title.focus();
}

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
    init.headers = { ...init.headers, 'Content-Type': 'application/json' };
    init.body = JSON.stringify(init.body);
  }
  const response = await fetch(path, init);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw Object.assign(new Error(detailMessage(body, `HTTP ${response.status}`)),
                        { status: response.status, review: body?.detail?.review });
  }
  return body;
}

export function mountModelSetup(setup, { root = document.body,
                                        reload = () => location.reload() } = {}) {
  const status = el('p', { className: 'model-setup-status', role: 'status', tabIndex: -1 });
  const actions = el('div', { className: 'model-setup-actions' });
  const say = (text, tone = '') => {
    if (status.textContent !== text) status.textContent = text;
    status.dataset.tone = tone;
  };
  // What a server lists has a line of its own, so looking around never writes
  // over what happened to the model already chosen.
  const listStatus = el('p', { className: 'model-setup-status', role: 'status' });
  const sayList = (text, tone = '') => {
    listStatus.textContent = text;
    listStatus.dataset.tone = tone;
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

  const localActivity = setup.activity && choices(setup.activity, true);
  let onlineActivity;
  const consent = el('div', { hidden: true });
  const form = el('form', { className: 'model-setup-form' },
    field('Connect through', select), urlField, keyField, modelField, datalist, listStatus, consent, submit);
  const other = el('button', { type: 'button', className: 'model-setup-other',
    textContent: 'Other models and services' });
  const alternatives = el('div', { id: 'model-setup-options', hidden: !!setup.recommendations?.length },
    el('p', { className: 'model-setup-copy', textContent:
      'List models and Use this model contact the chosen server with your connection details. Online services can receive prompts, history and attachments and charge for use.' }),
    form);
  other.hidden = !alternatives.hidden;
  other.setAttribute('aria-controls', alternatives.id);
  other.setAttribute('aria-expanded', 'false');
  other.onclick = () => {
    alternatives.hidden = !alternatives.hidden;
    other.setAttribute('aria-expanded', String(!alternatives.hidden));
  };

  // YuriCore, the model made for YuriOS: both quants, the one this machine's
  // card should run first and marked (the server sizes it: models.yuricore_choices)
  const local = setup.local_models || [];
  const redraw = new Map();                          // model id → what the card's answer changes
  const recommendations = el('div', { className: 'model-recommendations' },
    ...(setup.recommendations || []).flatMap((item) => {
      const found = local.find(file => file.model === item.id);
      const space = spaceNote(setup.space, item.id);
      const cached = setup.space?.required_bytes?.[item.id] === 0;
      const name = { Q4_K_M: 'YuriCore Standard', Q8_0: 'YuriCore Higher Precision' }[item.quant];
      const head = el('b');
      const why = el('small');
      const button = el('button', { type: 'button', className: 'model-recommendation' }, head,
        el('span', { textContent: found
          ? `Use existing ${item.size} file from ${found.source}`
          : cached ? `Use cached ${item.size} file` : `Download ${item.size}` }),
        found ? el('small', { textContent: 'No extra download space needed.' })
          : space ? el('small', { className: 'model-space', textContent: space }) : '',
        why, el('small', { textContent: name ? item.label : item.note || '' }));
      const draw = ({ recommended, hardware }) => {
        button.classList.toggle('is-recommended', !!recommended);
        head.replaceChildren(name || item.label, recommended ? el('span', {
          className: 'model-recommendation-badge', textContent: 'Recommended' }) : '');
        why.textContent = hardware || '';
      };
      draw(item);
      redraw.set(item.id, draw);
      button.addEventListener('click', () => choose(found
        ? { model: item.id, reuse_id: found.id } : { model: item.id }));
      if (!found || found.local) return [button];
      return [button, el('button', { type: 'button', className: 'model-setup-download',
        textContent: `Download a separate copy of ${name || item.label} (${item.size})`
          + (space ? ` · ${space}` : ''),
        onclick: () => choose({ model: item.id }) })];
    }));
  for (const file of local) {
    if (setup.recommendations?.some(item => item.id === file.model)) continue;
    recommendations.append(el('button', { type: 'button', className: 'model-recommendation',
      onclick: () => choose({ model: file.model, reuse_id: file.id }) },
    el('b', { textContent: file.model.slice(5) }),
    el('span', { textContent: `Use existing file from ${file.source} · ${(file.bytes / 1e9).toFixed(2)} GB` })));
  }
  const mark = el('span', { className: 'brand-mark' });
  mark.setAttribute('aria-hidden', 'true');
  const title = el('h1', { id: 'model-setup-title', tabIndex: -1, textContent: 'Choose a model for chat' });
  const panel = el('dialog', { className: 'model-setup' },
    el('div', { className: 'model-setup-card' },
      mark,
      el('p', { className: 'model-setup-eyebrow', textContent: 'Set up YuriOS' }),
      title,
      setup.recommendations?.length ? el('p', { className: 'model-setup-copy', textContent:
        'YuriCore runs on your computer. New downloads come from Hugging Face. '
        + 'No account needed. Standard uses less memory. Higher Precision keeps finer details. '
        + interruptionNote }) : '',
      local.some(file => !file.local) ? el('p', { className: 'model-setup-copy',
        textContent: 'We found models on this computer. Reuse shares the model file to save space. '
          + 'Your settings and conversations stay separate.' }) : '',
      setup.activity ? el('p', { className: 'model-setup-copy', textContent:
        'YuriOS stays open. Pause work or quit on the switchboard. For local YuriCore we recommend Independent companion. '
        + 'Chat model applies to ' + (setup.activity.affected.join(', ') || 'new companions') + '. '
        + (setup.activity.overrides.length ? 'Keeping their own model · ' + setup.activity.overrides.join(', ') + '. ' : '')
        + 'Permissions apply only to this companion.' }) : '',
      localActivity?.node || '', recommendations, other, alternatives, status, actions,
      setup.activity ? el('button', { type: 'button', className: 'model-setup-secondary',
        textContent: 'Set up later', onclick: () => panel.close() }) : ''));

  panel.setAttribute('aria-modal', 'true');
  panel.setAttribute('aria-labelledby', 'model-setup-title');

  const current = () => providers.find((p) => p.id === select.value) || {};
  const lists = () => 'prefix' in current();          // a server with a listing

  /** A stopped download keeps its message and its button while other models
   *  are looked at. Choosing one is what replaces it (`busy`). */
  let downloadStopped = false;

  function showProvider() {
    listing++;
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
    sayList('');
    if (!downloadStopped) say('');
    if (setup.activity) {
      consent.hidden = p.id === 'gguf';
      onlineActivity = choices({ ...setup.activity, remote: true, utility_remote: true }, true);
      consent.replaceChildren(el('strong', { textContent: 'Permissions for ' + p.label }), onlineActivity.node);
    } else if (lists()) listModels();
  }

  function connection() {
    return { provider: select.value, model: model.value.trim(),
             base_url: baseUrl.value.trim(), api_key: apiKey.value };
  }

  let listing = 0;
  async function listModels() {
    const asked = ++listing;
    sayList(`Asking ${current().label}…`);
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
    if (result.error) { sayList(result.error, 'error'); return; }
    if (!model.value && loaded.length) model.value = loaded[0];
    sayList(`${current().label} answered — ${names.length} model${names.length === 1 ? '' : 's'} `
      + 'to choose from.');
  }

  function busy(on) {
    if (on) {
      status.focus();
      listing++;                                     // ignore older model list responses
      sayList('');
      actions.replaceChildren();
      downloadStopped = false;
    }
    for (const control of panel.querySelectorAll('button, input, select')) control.disabled = on;
  }

  function changedBoot(now) {
    return setup.boot_id && now.boot_id && now.boot_id !== setup.boot_id;
  }

  async function startHer(chosen) {
    const waiting = { say, actions, reload, buttonClass: 'model-setup-secondary', status };
    // Asked of the house itself rather than through a character's path. A bare
    // runtime has no house and answers 404. No answer at all means the restart
    // has begun: another tab followed the same download and asked first.
    let house = null;
    try {
      house = await call('/api/house', { signal: AbortSignal.timeout?.(5000) });
    } catch (error) {
      if (!error.status) { await waitForBoot(undefined, waiting); return; }
      if (error.status !== 404) throw error;
    }
    if (house && changedBoot(house)) { reload(); return; }
    if (!house?.restartable) {
      say(`Saved ${chosen}. ${house?.why_not
        || 'Open YuriOS again on the computer where it’s installed.'}`, 'warn');
      return;
    }
    say(`Starting with ${chosen}…`);
    try {
      await call('/api/house/restart', { method: 'POST',
        headers: { 'X-YuriOS-Boot-ID': house.boot_id } });
    } catch (error) {
      if (error.status === 412) { reload(); return; }
      if (error.status) throw error;                 // refused; no answer is as above
    }
    await waitForBoot(house.boot_id, waiting);
  }

  function stopped(download) {
    busy(false);
    downloadStopped = true;
    say(failureMessage(download), 'error');
    actions.replaceChildren();
    const reason = download.error || download.detail;
    if (reason) actions.append(technicalDetails(reason));
    if (!canRetry(download)) return;
    const retry = retryButton(download, async () => {
      busy(true);
      say('Checking the saved download…');
      try {
        const latest = await call(apiPath('/api/onboarding'));
        if (latest.configured || changedBoot(latest)) { reload(); return; }
        if (latest.download?.model !== download.model) {
          throw new Error('The model choice changed. Refresh this page to see the latest setup.');
        }
        if (latest.download.state === 'failed' && latest.download.attempt_id !== download.attempt_id) {
          // Another tab already tried again and that failed too. Show that
          // attempt: this button named a copy that is gone, so pressing it
          // could only be refused, and discarding a different one unasked is
          // not what was confirmed.
          stopped(latest.download);
          return;
        }
        if (latest.download.state === 'failed') {
          await retryTransfer(download, apiPath('/api/models/gguf/download'));
        }
        await follow(download.model);
      } catch (error) {
        stopped(download);
        say(`Couldn’t check the download. ${error.message}`, 'error');
      }
    }, 'model-setup-secondary');
    actions.prepend(retry);
    if (!retry.disabled) retry.focus();
  }

  async function follow(chosen, initial) {
    let download = initial;
    let missed = 0;
    for (;;) {
      if (!download) {
        let now;
        try {
          now = await call(apiPath('/api/onboarding'), { signal: AbortSignal.timeout?.(10000) });
          missed = 0;
        } catch (error) {
          if ([401, 403].includes(error.status)) {
            throw new Error('Open YuriOS again on this computer to sign in and check the download.');
          }
          if (++missed === POLL_MISSES) {
            say('Can’t reach YuriOS. The download may still be running. Open YuriOS again '
              + 'if it closed. This page keeps checking.', 'warn');
          }
          await pause(POLL_MS);
          continue;
        }
        if (now.configured || changedBoot(now)) { reload(); return; }
        reviewed(now);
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
      say(`${download.detail} You can close this tab. Keep YuriOS running and reopen the page to finish setup. `
        + 'If you quit YuriOS now, the download will start over when you open it again.');
      await pause(POLL_MS);
      download = null;
    }
  }

  /** Saving a choice moves the revision on. The next one from this page, after
   *  a failed download say, has to quote the new one or it is refused. */
  function reviewed(answer) {
    if (setup.activity && answer?.activity?.revision) {
      setup.activity.revision = answer.activity.revision;
    }
  }

  async function choose(body, reviewedPlan = null) {
    if (reviewedPlan) {
      body.activity = reviewedPlan;
    } else if (setup.activity) {
      const local = !body.provider || body.provider === 'gguf';
      const plan = (local ? localActivity : onlineActivity).read();
      if (!local && !plan.allow.includes('replies')) {
        say('Confirm requested replies to this server first.', 'warn');
        consent.querySelector('input[name=replies]').focus();
        return;
      }
      body.activity = { revision: setup.activity.revision, ...plan };
    }
    busy(true);
    say(body.reuse_id ? 'Checking the local model…' : body.model?.startsWith('gguf/') || body.provider === 'gguf'
      ? 'Saving…' : 'Checking the connection…');
    try {
      const headers = setup.boot_id ? { 'X-YuriOS-Boot-ID': setup.boot_id } : {};
      const saved = await call(apiPath('/api/onboarding'), { body, headers });
      reviewed(saved);
      await follow(saved.model, saved);
    } catch (error) {
      if (error.status === 412) { reload(); return; }
      if (error.status === 409 && error.review && setup.activity) {
        // Keep the submitted house choice fixed. A different route gets a new
        // form with no permissions checked, including for a key-only change.
        const row = error.review;
        const fields = choices(row, true);
        const confirm = el('button', { type: 'button', textContent: 'Check and save both connections',
          onclick: () => {
            const plan = fields.read();
            if (row.remote && !plan.allow.includes('replies')) {
              say('Confirm requested replies for this companion first.', 'warn');
              fields.node.querySelector('input[name=replies]').focus();
              return;
            }
            choose(body, { ...plan, token: row.token, revision: body.activity.revision });
          } });
        const back = el('button', { type: 'button', className: 'model-setup-secondary',
          textContent: 'Back to model selection', onclick: () => {
            actions.replaceChildren();
            busy(false);
            say('');
            title.focus();
          } });
        say(error.message, 'warn');
        actions.replaceChildren(el('div', {},
          el('p', { textContent: 'House selection · ' + row.house }),
          el('p', { textContent: row.name + ' · Chat · ' + row.chat }),
          el('p', { textContent: row.name + ' · Utility · ' + row.utility }),
          el('p', { textContent: 'The companion uses the account on the connection profile. '
            + 'Checking can contact both servers. These permissions apply only to ' + row.name + '.' }),
          fields.node, confirm, back));
        fields.node.querySelector('select').focus();
        return;
      }
      if (error.status === 409 && setup.activity) {
        // Somebody else's choice landed first. Read where setup stands, so
        // that pressing again answers what is there now.
        const latest = await call(apiPath('/api/onboarding')).catch(() => null);
        if (latest?.configured || (latest && changedBoot(latest))) { reload(); return; }
        reviewed(latest);
      }
      busy(false);
      if (error instanceof TypeError || [401, 403].includes(error.status)) {
        // A lost response doesn't tell us whether the choice was saved.
        // Re-read setup without silently sending a key or a second choice.
        say(error.status
          ? 'Open YuriOS again on this computer to sign in, then check setup.'
          : 'Lost contact with YuriOS. Make sure it’s running, then check whether your choice was saved.', 'error');
        const check = el('button', { type: 'button', textContent: 'Check setup',
          className: 'model-setup-secondary' });
        check.onclick = async () => {
          check.disabled = true;
          say('Checking setup…');
          try {
            const latest = await call(apiPath('/api/onboarding'), { signal: AbortSignal.timeout?.(10000) });
            if (!check.isConnected) return;
            if (latest.configured || changedBoot(latest) ||
                ['downloading', 'ready', 'failed'].includes(latest.download?.state)) {
              reload();
              return;
            }
            actions.replaceChildren();
            say('Setup is still waiting for a choice. Check your model, then try again.', 'warn');
            status.focus();
          } catch (problem) {
            if (!check.isConnected) return;
            say(problem.status === 401 || problem.status === 403
              ? 'Open YuriOS again on this computer to sign in, then check setup.'
              : 'Still can’t reach YuriOS. Reopen it on this computer, then check setup.', 'error');
            actions.replaceChildren(check, technicalDetails(problem.message));
            check.disabled = false;
            check.focus();
          }
        };
        actions.replaceChildren(check, technicalDetails(error.message));
        check.focus();
        return;
      }
      say(error.message || 'Could not save that model', 'error');
    }
  }

  /** The server answers before a slow card has been tried, and says so. Ask
   *  until it knows. The words change where they stand: a tile that moved or was
   *  replaced could take a click meant for the other one. */
  async function awaitCard() {
    for (let checking = setup.checking; checking;) {
      await pause(POLL_MS);
      if (!panel.isConnected) return;
      try {
        const latest = await call(apiPath('/api/onboarding'));
        for (const item of latest.recommendations || []) redraw.get(item.id)?.(item);
        checking = latest.checking;
      } catch (error) {
        if ([401, 403].includes(error.status)) return;
      }
    }
  }

  select.addEventListener('change', showProvider);
  baseUrl.addEventListener('change', () => { if (lists() && !setup.activity) listModels(); });
  listButton.addEventListener('click', listModels);
  form.addEventListener('submit', (event) => {
    event.preventDefault();
    choose(connection());
  });

  root.append(panel);
  showProvider();
  openSetup(panel, title, status);
  awaitCard();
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
  if (!setup.configured) {
    beginWelcome(setup);
    mountModelSetup(setup);
  }
}

if (!window.__YURIOS_MODEL_SETUP_TEST__) load();
