/**
 * @vitest-environment jsdom
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  changedFromDefault, glance, indexFields, matchingPreset, mergeBooks, parseRoute, pendingRestart,
  serversFromJson, textToArgs, textToEnv,
} from '../settings/model.js';

/* House settings as a page (web/settings/, SPEC §11.2).
 *
 * The server sends the table already laid out — `pages`, each a few sections of
 * fields — and the rows are /shared/settings.js's, the same ones every room's
 * gear draws. What the page itself decides is pinned here: where a URL lands,
 * what the overview says about the house, that a search answers from every page
 * at once, and that a save sends only what changed.
 */

const field = (key, extra = {}) => ({ key, label: key.toLowerCase(), help: `about ${key}`,
  type: 'text', value: '', default: '', ...extra });

const DATA = {
  env_path: '/home/me/yurios/.env',
  overview: [field('USER_NAME', { value: 'Sam', default: 'you' })],
  pages: [
    { id: 'models', title: 'Models', icon: 'chip', note: 'which model',
      sections: [{ title: 'Her models', advanced: false, fields: [
        field('CHAT_MODEL', { value: 'lm_studio/gemma', default: 'NONE' }),
        field('TEMPERATURE', { type: 'number', value: 0.9, default: 0.9 }),
      ] }] },
    { id: 'web', title: 'Web', icon: 'globe', note: 'the web',
      sections: [
        { title: 'Search', advanced: false, fields: [
          field('SEARCH_BACKEND', { type: 'select', options: ['off', 'searxng'],
            value: 'off', default: 'off' }),
          field('SEARXNG_URL', { value: 'http://localhost:8080', default: 'http://localhost:8080',
            relevant_if: { SEARCH_BACKEND: ['searxng'] } }),
        ] },
        { title: 'Limits', advanced: true, fields: [
          field('FETCH_TIMEOUT_S', { type: 'number', value: 8, default: 8, pending: true }),
        ] },
      ] },
  ],
};

describe('the page model', () => {
  const index = indexFields(DATA);

  it('routes to a known page and a row on it, and anything else to the overview', () => {
    expect(parseRoute('#/web/SEARXNG_URL', DATA.pages)).toEqual({ page: 'web', key: 'SEARXNG_URL' });
    expect(parseRoute('#/models', DATA.pages)).toEqual({ page: 'models', key: '' });
    expect(parseRoute('#/nowhere/X', DATA.pages)).toEqual({ page: 'overview', key: '' });
    expect(parseRoute('', DATA.pages).page).toBe('overview');
    expect(parseRoute('#/mcp', DATA.pages).page).toBe('mcp');
  });

  it('routes to a character and her tab, and never to a character that is not there', () => {
    const cast = [{ id: 'mia' }];
    expect(parseRoute('#/character/mia/jobs', DATA.pages, cast))
      .toMatchObject({ page: 'character', character: 'mia', tab: 'jobs' });
    expect(parseRoute('#/character/mia', DATA.pages, cast).tab).toBe('settings');
    expect(parseRoute('#/character/mia/nonsense', DATA.pages, cast).tab).toBe('settings');
    expect(parseRoute('#/character/ghost', DATA.pages, cast).page).toBe('overview');
  });

  it('merges a scene library into hers, the incoming row winning a shared name', () => {
    const hers = { tool_hint: 'mine', slots: { scenes: [{ key: 'room', prompt: 'her room' },
      { key: 'roof', prompt: 'old roof' }], moods: [] } };
    const theirs = { tool_hint: '', slots: { scenes: [{ key: 'roof', prompt: 'new roof' },
      { key: 'beach', prompt: 'a beach' }] } };
    const merged = mergeBooks(hers, theirs);
    expect(merged.slots.scenes.map((r) => `${r.key}:${r.prompt}`))
      .toEqual(['room:her room', 'roof:new roof', 'beach:a beach']);
    expect(merged.tool_hint).toBe('mine');
  });

  it('reads an MCP config in the shapes people paste it in', () => {
    expect(Object.keys(serversFromJson('{"mcpServers": {"a": {"command": "x"}}}'))).toEqual(['a']);
    expect(Object.keys(serversFromJson('{"b": {"command": "y"}}'))).toEqual(['b']);
    expect(() => serversFromJson('[1, 2]')).toThrow();
    expect(textToArgs('one\n  two words \n\n')).toEqual(['one', 'two words']);
    expect(textToEnv('A=1\nB = x=y\nnot a pair')).toEqual({ A: '1', B: 'x=y' });
  });

  it('says what moved off its default, and what waits for a restart', () => {
    expect(changedFromDefault(index).map((e) => e.key)).toEqual(['USER_NAME', 'CHAT_MODEL']);
    expect(pendingRestart(index).map((e) => e.key)).toEqual(['FETCH_TIMEOUT_S']);
  });

  it('matches a preset only when every value it sets is the one on the form', () => {
    const presets = [{ id: 'a', values: { X: 0, Y: 5 } }, { id: 'b', values: { X: 1, Y: 5 } }];
    const held = (form) => matchingPreset(presets, (key) => form[key])?.id;
    expect(held({ X: 0, Y: 5 })).toBe('a');
    expect(held({ X: 1, Y: 6 })).toBeUndefined();
    expect(held({ X: '', Y: 5 })).toBeUndefined();      // an emptied box is not zero
  });

  it('draws a tile only for the knobs this build has', () => {
    const tiles = glance(index);
    expect(tiles.map((t) => t.label)).toEqual(['Her model', 'Web search']);
    expect(tiles[0]).toMatchObject({ value: 'lm_studio/gemma', page: 'models', key: 'CHAT_MODEL' });
  });

  it('warns when she has no model, or is open to the network with no token', () => {
    const bare = indexFields({ overview: [], pages: [{ id: 'x', sections: [{ fields: [
      field('CHAT_MODEL', { value: 'NONE' }), field('HOST', { value: '0.0.0.0' }),
      field('PORT', { value: 8768 }), field('OWNER_TOKEN', { type: 'password', configured: false }),
    ] }] }] });
    const tiles = Object.fromEntries(glance(bare).map((t) => [t.label, t]));
    expect(tiles['Her model']).toMatchObject({ value: 'none chosen', tone: 'warn' });
    expect(tiles.Access).toMatchObject({ value: 'your network', tone: 'warn' });
  });
});

/* ---- the page itself, over a stubbed /api/settings ------------------------ */

let posted;

function markup() {
  document.body.innerHTML = `
    <button id="restart" disabled><span>Restart</span></button>
    <nav id="rail"><input id="search"><a class="rail-item" href="#/overview" data-page="overview"></a>
      <span>House</span><div id="rail-pages"></div>
      <span>Add-ons</span><div id="rail-addons"></div>
      <span hidden>Characters</span><div id="rail-characters"></div></nav>
    <h1><span id="page-title"></span></h1><p id="page-note"></p>
    <div id="stage-body"></div><div id="stage-extra" hidden></div><span id="env-path"></span>
    <footer id="savebar" hidden><span id="save-note"></span>
      <button id="savebar-restart" hidden></button>
      <button id="discard"></button><button id="save"></button></footer>
    <div id="restarting" hidden role="status"><div class="restarting-card">
      <span class="restarting-spin"></span><strong>Restarting YuriOS</strong><p></p>
    </div></div>`;
  window.scrollTo = () => {};       // jsdom has no layout to scroll
}

const CAST = [{ id: 'mia', name: 'Mia', state: 'idle', portrait_url: '/p.png', model: '' }];
const BRAIN = { running: true, fields: [
  { key: 'temperature', type: 'number', value: '0.4', inherited: 0.9, help: 'wander' },
  { key: 'reach_out', type: 'select', value: '', inherited: 'balanced', help: 'how often',
    options: ['', 'balanced', 'yandere'],
    option_detail: { balanced: { help: 'Three a day.' }, yandere: { help: 'Day and night.' } } }],
  effective: {}, key_configured: true };
const PROFILE = { settings: { name: 'Mia', voice: '', connection_profile: 'default',
  body_backend: '', body_model: '', enabled: true, mind: true, utility: true, dream: true,
  hands: true, notify: false, hands_available: true, notify_available: false,
  review_required: false } };
let calls;
const json = (data, ok = true) => ({ ok, status: ok ? 200 : 409, json: async () => structuredClone(data) });

const FETCH = { command: 'uvx', args: ['mcp-server-fetch'], env: {} };

async function open(hash = '', { house = { boot_id: 'a', restartable: true, why_not: '' },
  servers = { fetch: FETCH }, data = DATA, locked = null } = {}) {
  posted = [];
  calls = [];
  let skillText = null;
  vi.stubGlobal('fetch', vi.fn(async (url, init) => {
    const path = String(url);
    const method = init?.method || 'GET';
    calls.push(`${method} ${path}`);
    if (method !== 'GET') {
      const body = init.body && typeof init.body === 'string' ? JSON.parse(init.body) : {};
      posted.push({ path, method, body });
      if (path === '/api/house/restart') return json({ restarting: true });
      if (path === '/api/characters/mia/skills/tea-timer') {
        skillText = method === 'DELETE' ? null : body.text;
        return json({ folder: 'tea-timer' });
      }
      return json({ ok: true, written: Object.keys(body), restart_required: true, applied: [] });
    }
    if (path === '/api/characters') return json({ characters: CAST });
    if (path === '/api/house') return json(house);
    if (path.endsWith('/profile')) return json(PROFILE);
    if (path.endsWith('/brain')) return json(BRAIN);
    if (path === '/api/connections') return json({ profiles: [{ name: 'default', backend: 'local' }] });
    if (path.endsWith('/mia/settings')) return json({ groups: [] });
    if (path === '/api/characters/mia/skills') return json({
      skills: skillText ? [{ folder: 'tea-timer', description: 'When making tea', enabled: true }] : [],
    });
    if (path === '/api/characters/mia/skills/tea-timer') return json({ text: skillText });
    if (path === '/api/house/mcp-servers')
      return json({ path: '/x/mcp-servers.json', configured: true, servers, locked });
    return json(data);
  }));
  history.replaceState(null, '', '/settings/' + hash);
  markup();
  vi.resetModules();
  await import('../shared/settings.js');
  await import('../settings/settings.js');
  await vi.waitFor(() => expect(document.querySelector('.page[data-page="models"]')).toBeTruthy());
}

const visible = (page) => !document.querySelector(`.page[data-page="${page}"]`).hidden;

beforeEach(() => { vi.resetModules(); });
afterEach(() => { vi.unstubAllGlobals(); document.body.innerHTML = ''; });

describe('the page', () => {
  it('draws a rail item per page and shows one page at a time', async () => {
    await open('#/models');
    const items = [...document.querySelectorAll('#rail-pages .rail-item')].map((a) => a.dataset.page);
    expect(items).toEqual(['models', 'web']);
    expect(visible('models')).toBe(true);
    expect(visible('web')).toBe(false);
    expect(visible('overview')).toBe(false);
    expect(document.getElementById('page-title').textContent).toBe('Models');
    expect(document.getElementById('env-path').textContent).toBe('/home/me/yurios/.env');
  });

  it('hides a row that only matters under another setting, until it does', async () => {
    await open('#/web');
    const url = document.querySelector('.set-row[data-key="SEARXNG_URL"]');
    expect(url.hidden).toBe(true);
    const backend = document.getElementById('set-SEARCH_BACKEND');
    backend.value = 'searxng';
    backend.dispatchEvent(new Event('change', { bubbles: true }));
    expect(url.hidden).toBe(false);
  });

  const LOCK = { why: 'It picks a program.', instead: 'Open it there.',
    unlock: ['yurios settings REMOTE_HOST_COMMANDS=true', 'yurios restart'], risk: 'Less secure.' };
  const saysWhy = (note) => {
    for (const part of [LOCK.why, LOCK.instead, ...LOCK.unlock, LOCK.risk])
      expect(note.textContent).toContain(part);
  };

  it('shows a locked setting with why, and saves the ones beside it', async () => {
    const data = structuredClone(DATA);
    const fields = data.pages[0].sections[0].fields;
    fields.push({ key: 'YURIOS_NODE_BIN', label: 'Node', type: 'text', value: '/n', default: '',
      help: '', locked: LOCK });
    await open('#/models', { data });
    const node = document.getElementById('set-YURIOS_NODE_BIN');
    expect(node.disabled).toBe(true);
    saysWhy(node.closest('.set-row').querySelector('.set-lock'));
    expect(document.querySelectorAll('.set-lock')).toHaveLength(1);

    node.value = '/tampered';
    const temp = document.getElementById('set-TEMPERATURE');
    temp.value = '1.1';
    temp.dispatchEvent(new Event('input', { bubbles: true }));
    document.getElementById('save').click();
    await vi.waitFor(() => expect(posted.map((p) => p.body)).toEqual([{ TEMPERATURE: 1.1 }]));
  });

  it('shows the MCP servers to a device that may not change them, and says why', async () => {
    await open('#/mcp', { locked: LOCK });
    await vi.waitFor(() => expect(document.querySelector('.mcp-card')).toBeTruthy());
    const page = document.querySelector('.mcp-card').closest('.sec').parentElement;
    const note = page.querySelector('.set-lock');
    expect(note.open).toBe(true);
    saysWhy(note);
    expect([...page.querySelectorAll('.mcp-card input, .mcp-card textarea')].every((i) => i.disabled))
      .toBe(true);
    expect(page.querySelectorAll('button')).toHaveLength(0);
  });

  it('fills in a section from a preset, unsaved, and says when it is a mix', async () => {
    const preset = (id, temperature) => ({ id, label: id, help: `${id} help`,
      values: { TEMPERATURE: temperature } });
    const data = structuredClone(DATA);
    data.pages[0].sections[0].presets = [preset('calm', 0.9), preset('wild', 1.5)];
    await open('#/models', { data });
    const lit = () => document.querySelector('.preset.on')?.dataset.preset;
    const note = document.querySelector('.preset-note');
    expect(lit()).toBe('calm');

    document.querySelector('[data-preset="wild"]').click();
    expect(lit()).toBe('wild');
    expect(note.textContent).toBe('wild help');
    expect(document.getElementById('savebar').hidden).toBe(false);
    expect(posted).toEqual([]);

    const temp = document.getElementById('set-TEMPERATURE');
    temp.value = '1.1';
    temp.dispatchEvent(new Event('input', { bubbles: true }));
    expect(lit()).toBeUndefined();
    expect(note.textContent).toMatch(/^Custom/);

    document.querySelector('[data-preset="wild"]').click();
    document.getElementById('save').click();
    await vi.waitFor(() => expect(posted.map((p) => p.body)).toEqual([{ TEMPERATURE: 1.5 }]));
  });

  it('answers a search from every page at once', async () => {
    await open('#/models');
    const search = document.getElementById('search');
    search.value = 'timeout';
    search.dispatchEvent(new Event('input'));
    expect(visible('web')).toBe(true);
    expect(visible('models')).toBe(false);
    expect(document.querySelector('.set-row[data-key="FETCH_TIMEOUT_S"]').hidden).toBe(false);
    expect(document.querySelector('.set-row[data-key="FETCH_TIMEOUT_S"]').closest('details').open).toBe(true);
    expect(document.querySelector('.rail-item[data-page="web"]').dataset.hits).toBe('1');
  });

  it('marks what is unsaved, and saves only that', async () => {
    await open('#/models');
    const temp = document.getElementById('set-TEMPERATURE');
    temp.value = '0.5';
    temp.dispatchEvent(new Event('input', { bubbles: true }));
    expect(document.querySelector('.set-row[data-key="TEMPERATURE"]').classList.contains('is-dirty')).toBe(true);
    expect(document.querySelector('.rail-item[data-page="models"]').classList.contains('is-dirty')).toBe(true);
    expect(document.getElementById('savebar').hidden).toBe(false);

    document.getElementById('save').click();
    await vi.waitFor(() => expect(posted.map((p) => p.body)).toEqual([{ TEMPERATURE: 0.5 }]));
    await vi.waitFor(() => expect(document.getElementById('save-note').textContent)
      .toMatch(/restart/));
  });

  it('says on the overview what waits for a restart, and what moved off its default', async () => {
    await open('');
    expect(visible('overview')).toBe(true);
    const overview = document.querySelector('.page[data-page="overview"]');
    expect(overview.querySelector('.notice').textContent).toMatch(/1 saved setting waiting/);
    const changed = [...overview.querySelectorAll('tbody code')].map((c) => c.textContent);
    expect(changed).toEqual(['USER_NAME', 'CHAT_MODEL']);
  });

  it('puts a moved setting back to its default with one press', async () => {
    await open('#/models');
    const row = document.querySelector('.set-row[data-key="CHAT_MODEL"]');
    const note = row.querySelector('.set-default');
    expect(note.hidden).toBe(false);
    expect(note.textContent).toMatch(/default NONE/);
    note.querySelector('.set-reset').click();
    expect(note.hidden).toBe(true);
    expect(row.classList.contains('is-dirty')).toBe(true);
    // and a field at its default offers nothing to go back to
    expect(document.querySelector('.set-row[data-key="TEMPERATURE"] .set-default').hidden).toBe(true);
  });

  it('restarts only on the second press, and waits for a new boot', async () => {
    await open('');
    const restart = document.getElementById('restart');
    expect(restart.disabled).toBe(false);
    restart.click();
    expect(restart.textContent).toMatch(/Restart now\?/);
    expect(posted).toEqual([]);
    restart.click();
    await vi.waitFor(() => expect(posted.map((p) => p.path)).toEqual(['/api/house/restart']));
    await vi.waitFor(() => expect(document.getElementById('restarting').hidden).toBe(false));
    expect(document.querySelector('#restarting p').textContent).toContain('reload');
  });

  it('quits this boot only, then explains how to come back', async () => {
    await open('', { house: { boot_id: 'current', restartable: true,
      folders: { root: '/app', data: '/app/data' } } });
    const quit = [...document.querySelectorAll('button')].find((b) => b.textContent === 'Quit YuriOS');
    quit.click();
    expect(posted).toEqual([]);
    quit.click();
    await vi.waitFor(() => expect(document.getElementById('restarting').hidden).toBe(false));
    expect(posted).toEqual([{ path: '/api/house/quit', method: 'POST', body: { boot_id: 'current' } }]);
    expect(document.querySelector('#restarting strong').textContent).toBe('Quit requested');
    expect(document.querySelector('#restarting p').textContent).toContain('open YuriOS again');
    expect(document.querySelector('.restarting-spin').hidden).toBe(true);
  });

  it('cannot restart a server nobody supervises, and says how instead', async () => {
    await open('', { house: { boot_id: 'a', restartable: false, why_not: 'run yurios restart' } });
    const restart = document.getElementById('restart');
    expect(restart.disabled).toBe(true);
    expect(restart.title).toBe('run yurios restart');
  });

  it('lists the characters and saves her own model with the house edits', async () => {
    await open('#/character/mia');
    expect(document.querySelector('#rail-characters .rail-item').dataset.character).toBe('mia');
    await vi.waitFor(() => expect(document.querySelector('.char-settings')).toBeTruthy());
    expect(document.getElementById('page-title').textContent).toBe('Mia');
    // her override, with the way back to the house value beside it
    const temp = document.getElementById('brain-temperature');
    expect(temp.value).toBe('0.4');
    temp.value = '0.6';
    temp.dispatchEvent(new Event('input', { bubbles: true }));
    expect(document.querySelector('.rail-item[data-character="mia"]').classList.contains('is-dirty')).toBe(true);
    document.getElementById('save').click();
    await vi.waitFor(() => expect(posted).toContainEqual(
      { path: '/api/characters/mia/brain', method: 'PATCH', body: { temperature: '0.6' } }));
  });

  it('gives her a reach-out level of her own, and says what each one does', async () => {
    await open('#/character/mia');
    const level = await vi.waitFor(() => {
      const select = document.getElementById('brain-reach_out');
      expect(select).toBeTruthy();
      return select;
    });
    expect([...level.options].map((o) => o.textContent))
      .toEqual(['inherit (balanced)', 'balanced', 'yandere']);
    const row = level.closest('.set-row');
    expect(row.textContent).toContain('Three a day.');       // the house's, inherited
    level.value = 'yandere';
    level.dispatchEvent(new Event('change', { bubbles: true }));
    expect(row.textContent).toContain('Day and night.');
    document.getElementById('save').click();
    await vi.waitFor(() => expect(posted).toContainEqual(
      { path: '/api/characters/mia/brain', method: 'PATCH', body: { reach_out: 'yandere' } }));
  });

  it('keeps her doorbell switch live while the house has notifications off', async () => {
    // SPEC §18.4.6: never locked behind the house switch — her answer is saved
    // and applies once the house rings again, and the row says so meanwhile.
    await open('#/character/mia');
    await vi.waitFor(() => expect(document.querySelector('.char-settings')).toBeTruthy());
    const row = document.querySelector('.set-row[data-key="notify"]');
    const box = row.querySelector('input[type="checkbox"]');
    expect(box.disabled).toBe(false);
    expect(row.querySelector('.set-pending').textContent).toMatch(/house has notifications off/);
    box.checked = true;
    box.dispatchEvent(new Event('change', { bubbles: true }));
    document.getElementById('save').click();
    await vi.waitFor(() => expect(posted).toContainEqual(
      { path: '/api/characters/mia/profile', method: 'PATCH', body: { notify: true } }));
  });

  it('creates, edits and deletes a skill on the selected character', async () => {
    await open('#/character/mia/skills');
    const controls = await vi.waitFor(() => {
      const fieldset = document.querySelector('.skill-controls');
      expect(fieldset?.disabled).toBe(false);
      return fieldset;
    });
    const action = (name) => [...controls.querySelectorAll('button')]
      .find((button) => button.textContent === name);
    controls.querySelector('input').value = 'tea-timer';
    action('New skill').click();
    const box = controls.querySelector('textarea');
    const text = box.value.replace('description: ""', 'description: When making tea') + 'Time a steep.\n';
    box.value = text;
    action('Create skill').click();
    await vi.waitFor(() => expect(action('Save skill')).toBeTruthy());
    expect(posted[0]).toEqual({
      path: '/api/characters/mia/skills/tea-timer', method: 'PUT', body: { text, create: true },
    });

    const changed = text.replace('true', 'false');
    controls.querySelector('textarea').value = changed;
    action('Save skill').click();
    await vi.waitFor(() => expect(controls.disabled).toBe(false));
    expect(posted[1].body).toEqual({ text: changed, create: false });

    action('Delete skill').click();
    expect(posted).toHaveLength(2);
    action('Delete folder and files?').click();
    await vi.waitFor(() => expect(controls.textContent).toContain('No skills yet.'));
    expect(posted[2]).toMatchObject({ path: '/api/characters/mia/skills/tea-timer', method: 'DELETE' });
  });

  it('draws the MCP servers file as editable cards', async () => {
    await open('#/mcp');
    await vi.waitFor(() => expect(document.querySelector('.mcp-card')).toBeTruthy());
    expect(document.getElementById('stage-extra').hidden).toBe(false);
    expect(document.querySelector('.mcp-card input.set-input').value).toBe('fetch');
  });

  const press = (name) => [...document.querySelectorAll('#stage-extra button')]
    .find((button) => button.textContent === name).click();
  const savedServers = async () => {
    press('Save servers');
    await vi.waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toMatchObject({ path: '/api/house/mcp-servers', method: 'PUT' });
    return posted[0].body.servers;
  };

  it('keeps every field of a server file it only opened and saved', async () => {
    // Save rewrites the whole file, so a field the card does not carry is deleted.
    const servers = { fetch: { ...FETCH, trusted: false },
      desk: { command: 'node', args: ['x.js'], env: { A: '1' }, rate: 4, disabled: true } };
    await open('#/mcp', { servers });
    await vi.waitFor(() => expect(document.querySelectorAll('.mcp-card')).toHaveLength(2));
    expect([...document.querySelectorAll('.mcp-outside')].map((box) => box.checked))
      .toEqual([true, false]);
    expect(await savedServers()).toEqual(servers);
  });

  it('marks a server as outside text only when the box is ticked', async () => {
    await open('#/mcp');
    const box = await vi.waitFor(() => {
      const found = document.querySelector('.mcp-outside');
      expect(found).toBeTruthy();
      return found;
    });
    expect(box.checked).toBe(false);
    box.checked = true;
    expect((await savedServers()).fetch.trusted).toBe(false);
  });

  it('carries the outside-text mark through an imported config', async () => {
    await open('#/mcp', { servers: {} });
    const box = await vi.waitFor(() => {
      const found = document.querySelector('#stage-extra textarea');
      expect(found).toBeTruthy();
      return found;
    });
    box.value = JSON.stringify({ mcpServers: { mail: { command: 'x', trusted: false },
      sloppy: { command: 'y', trusted: 'false' }, mine: { command: 'z', trusted: true } } });
    press('Add from text');
    const saved = await savedServers();
    expect(saved.mail.trusted).toBe(false);
    expect(saved.sloppy.trusted).toBe(false);
    expect(saved.mine).not.toHaveProperty('trusted');
  });
});
