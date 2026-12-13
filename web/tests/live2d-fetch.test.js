/** @vitest-environment jsdom */
// The Live2D room on a house that has never fetched her body (SPEC §6.6): it asks
// the house to fetch it instead of drawing nothing, says what is happening on the
// stage, and never holds the room's voice up while it waits.
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

const VENDOR = ['live2dcubismcore.min.js', 'pixi.min.js', 'cubism4.min.js'];

const load = async () => {
  vi.resetModules();
  await import('../live2d/avatar.js');
  return window.Avatar;
};
const note = () => document.getElementById('stage-note');
const noteText = () => document.getElementById('stage-note-text').textContent;
const retry = () => document.getElementById('stage-note-retry');

// What the vendor scripts define once they really load: just enough of Pixi and
// the Cubism plugin for avatar.js to mount a model on.
function defineRuntime() {
  window.Live2DCubismCore = {};
  window.PIXI = {
    Application: class {
      constructor() {
        this.stage = { addChild: vi.fn() };
        this.renderer = { screen: { width: 0, height: 0 } };
        this.ticker = { add: vi.fn() };
      }
      resize() {}
      destroy() {}
    },
    live2d: {
      Live2DModel: {
        from: vi.fn(async () => ({
          scale: { set() {} }, anchor: { set() {} },
          internalModel: { coreModel: { setParameterValueById() {} } },
        })),
      },
    },
  };
}

function house({ ready, fetch: fetchAnswers = [] }) {
  const calls = [];
  const fetch = vi.fn(async (url, init = {}) => {
    calls.push([init.method || 'GET', url]);
    if (url === '/api/characters/yuri/config') {
      return { ok: true, json: async () => ({ avatar_model: 'hiyori', runtime_ready: ready(),
        avatar_model_url: 'vendor/hiyori/runtime/hiyori_free_t08.model3.json' }) };
    }
    if (url === '/api/live2d/runtime') return fetchAnswers.shift();
    throw new Error(`unexpected ${url}`);
  });
  vi.stubGlobal('fetch', fetch);
  return calls;
}

beforeEach(() => {
  document.head.innerHTML = VENDOR.map(
    (name) => `<script src="vendor/${name}" integrity="sha256-${name}"></script>`).join('');
  document.body.innerHTML = `
    <section id="scene"><canvas id="live2d"></canvas>
      <div id="stage-note" hidden><p id="stage-note-text"></p>
        <button id="stage-note-retry" hidden>Try again</button></div>
    </section>`;
  window.YuriOSRuntime = { characterId: 'yuri',
    apiPath: (p) => p.replace('/api/', '/api/characters/yuri/') };
});
afterEach(() => {
  for (const name of ['YuriOSRuntime', 'Avatar', 'PIXI', 'Live2DCubismCore', '__avatar']) {
    delete window[name];
  }
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

it('mounts her straight away on a house that has her body, and fetches nothing', async () => {
  defineRuntime();
  const calls = house({ ready: () => true });
  const avatar = await load();

  expect(await avatar.init()).toBe(true);
  expect(avatar.ready()).toBe(true);
  expect(calls).toEqual([['GET', '/api/characters/yuri/config']]);
  expect(note().hidden).toBe(true);
});

it('asks the house for her body without holding the room up, then mounts her', async () => {
  let fetched = false;
  const calls = house({
    ready: () => fetched,
    fetch: [{ ok: true, json: async () => ({ fetched: ['hiyori'] }) }],
  });
  // the vendor scripts load for real only once the house has fetched them
  const added = [];
  vi.spyOn(document.head, 'appendChild').mockImplementation((el) => {
    added.push([el.getAttribute('src').split('?')[0], el.integrity]);
    if (!window.PIXI) defineRuntime();
    queueMicrotask(() => el.onload());
    return el;
  });
  const avatar = await load();

  expect(await avatar.init()).toBe(false);          // voice.js goes on without her body
  expect(note().hidden).toBe(false);
  expect(noteText()).toMatch(/^Fetching her Live2D body/);

  fetched = true;
  await vi.waitFor(() => expect(avatar.ready()).toBe(true));
  expect(calls).toContainEqual(['POST', '/api/live2d/runtime']);
  // reloaded in their page order, each still held to its pinned digest
  expect(added[0]).toEqual(['vendor/live2dcubismcore.min.js', 'sha256-live2dcubismcore.min.js']);
  expect(note().hidden).toBe(true);
});

it('says why a fetch failed, and tries again when asked', async () => {
  const calls = house({
    ready: () => false,
    fetch: [
      { ok: false, status: 502,
        json: async () => ({ detail: "Couldn't fetch her Live2D body — hiyori: offline" }) },
      { ok: false, status: 502, json: async () => ({ detail: 'still offline' }) },
    ],
  });
  const avatar = await load();

  expect(await avatar.init()).toBe(false);
  await vi.waitFor(() => expect(noteText()).toBe("Couldn't fetch her Live2D body — hiyori: offline"));
  expect(note().classList.contains('error')).toBe(true);
  expect(retry().hidden).toBe(false);

  retry().click();
  await vi.waitFor(() => expect(noteText()).toBe('still offline'));
  expect(calls.filter(([method]) => method === 'POST')).toHaveLength(2);
});
