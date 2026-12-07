import { readFile, rm, writeFile } from 'node:fs/promises';
import { copyFixture } from '../support/fixture.ts';
import { join, resolve } from 'node:path';
import { EditError, ProjectEditor, formatJson, readPath, unifiedDiff } from '@yuri3d/authoring';
import { createBridgeHandler } from '@yuri3d/agent-bridge';
import { WorldHost } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { EditResult, HostToView, SceneModel, Welcome } from '@yuri3d/schema';
import { startWorldServer } from '@yuri3d/world-host';
import { afterEach, describe, expect, it } from 'vitest';
import { setItemEdit } from '../../apps/preview/src/inspector-model.ts';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');
const cleanups: (() => Promise<void> | void)[] = [];

afterEach(async () => {
  for (const cleanup of cleanups.splice(0)) await cleanup();
});

/** A throwaway copy of the project without its large binaries, which validation does not read. */
async function start(options: { failWrites?: (file: string) => boolean; scene?: string } = {}) {
  const sceneName = options.scene ?? 'farm';
  const dir = await copyFixture('yuri3d-edit-');
  cleanups.push(() => rm(dir, { recursive: true, force: true }));
  const host = await WorldHost.create({ data: await loadProject(dir, sceneName), seed: 1 });
  host.pause();
  cleanups.push(() => host.dispose());
  const messages: HostToView[] = [];
  host.attachView((message) => messages.push(message));
  const editor = new ProjectEditor({
    projectDir: dir,
    sceneName,
    world: host,
    write: async (file, text) => {
      if (options.failWrites?.(file)) throw new Error('disk full');
      await writeFile(file, text);
    },
  });
  const scenePath = join(dir, `scenes/${sceneName}.scene.json`);
  const scene = () => readFile(scenePath, 'utf8');
  const house = () => (host.data.scene.models as SceneModel[]).find((model) => model.id === 'house');
  return { dir, host, messages, editor, scenePath, scene, house };
}

const move = (position: number[]) => [{ ops: [{ op: 'set' as const, path: 'models/#house/position', value: position }] }];
const failure = (promise: Promise<unknown>) => promise.then(() => null, (error: EditError) => error.code);

describe('project files', () => {
  it('are stored in the layout the editor writes, so an edit never reformats them', async () => {
    const project = JSON.parse(await readFile(join(FIXTURE, 'project.json'), 'utf8'));
    for (const path of ['project.json', ...Object.values(project.scenes), ...Object.values(project.artProfiles)] as string[]) {
      const text = await readFile(join(FIXTURE, path), 'utf8');
      expect(formatJson(JSON.parse(text)), path).toBe(text);
    }
  });

  it('keep vectors on one line, and round-trip exactly', () => {
    const value = { a: [1, -2.5, 3], b: [], c: {}, d: [{ e: 'x"y', f: null, g: true }], h: ['p', 'q'] };
    const text = formatJson(value);
    expect(text).toContain('"a": [1, -2.5, 3]');
    expect(JSON.parse(text)).toEqual(value);
  });
});

describe('diffs', () => {
  it('shows only what changed, with line numbers', () => {
    const before = Array.from({ length: 20 }, (_, i) => `line ${i}`).join('\n');
    const after = before.replace('line 10', 'changed');
    expect(unifiedDiff('f', before, after)).toBe(['--- f', '+++ f', '@@ -8,7 +8,7 @@', ' line 7', ' line 8', ' line 9', '-line 10', '+changed', ' line 11', ' line 12', ' line 13'].join('\n'));
    expect(unifiedDiff('f', before, before)).toBe('');
  });

  it('makes separate hunks for changes far apart, and handles added lines', () => {
    const before = Array.from({ length: 40 }, (_, i) => `line ${i}`);
    const after = [...before];
    after[2] = 'early';
    after.splice(30, 0, 'inserted');
    const diff = unifiedDiff('f', before.join('\n'), after.join('\n'));
    expect(diff.match(/^@@/gm)).toHaveLength(2);
    expect(diff).toContain('@@ -28,6 +28,7 @@');
    expect(diff).toContain('+inserted');
  });
});

describe('paths', () => {
  it('find list items by ID or index', () => {
    const root = { models: [{ id: 'a', position: [1, 2, 3] }] };
    expect(readPath(root, 'models/#a/position/1')).toBe(2);
    expect(readPath(root, 'models/0/id')).toBe('a');
    expect(readPath(root, '')).toBe(root);
    expect(() => readPath(root, 'models/#b')).toThrow(/no #b/);
  });

  it('cannot reach an object prototype', async () => {
    const { editor, scene } = await start();
    const before = await scene();
    expect(await failure(editor.run({ action: 'apply', edits: [{ ops: [{ op: 'set', path: '__proto__/polluted', value: 1 }] }] }))).toBe('BAD_PATH');
    expect(({} as Record<string, unknown>)['polluted']).toBeUndefined();
    expect(await scene()).toBe(before);
  });
});

describe('a transaction', () => {
  it('previews without touching the file or the world', async () => {
    const { editor, scene, host, messages } = await start();
    const before = await scene();
    const count = messages.length;
    const outcome = await editor.run({ action: 'preview', edits: move([1, 0, 2]) });
    expect(outcome.changes).toHaveLength(1);
    expect(outcome.changes![0]!.path).toBe('scenes/farm.scene.json');
    expect(outcome.changes![0]!.diff).toContain('+      "position": [1, 0, 2],');
    expect(await scene()).toBe(before);
    expect(messages.length).toBe(count);
    expect(host.data.scene.models![0]!.position).toEqual([-6.5, 0, -6.5]);
    expect(outcome.history.undo).toEqual([]);
  });

  it('changes one line of the file, and the running world, and tells the views', async () => {
    const { editor, scene, house, messages } = await start();
    const before = (await scene()).split('\n');
    await editor.run({ action: 'apply', edits: move([1, 0, 2]) });
    const after = (await scene()).split('\n');
    expect(after.length).toBe(before.length);
    expect(after.filter((line, i) => line !== before[i])).toEqual(['      "position": [1, 0, 2],']);
    expect(house()!.position).toEqual([1, 0, 2]);
    const welcome = messages.at(-1) as Welcome;
    expect(welcome.type).toBe('welcome');
    expect(welcome.scene.models.find((model) => model.id === 'house')!.position).toEqual([1, 0, 2]);
  });

  it('undoes and redoes back to exactly the same bytes and world', async () => {
    const { editor, scene, house } = await start();
    const original = await scene();
    await editor.run({ action: 'apply', edits: move([1, 0, 2]), label: 'move the house' });
    const edited = await scene();

    const undone = await editor.run({ action: 'undo' });
    expect(await scene()).toBe(original);
    expect(house()!.position).toEqual([-6.5, 0, -6.5]);
    expect(undone.history).toEqual({ undo: [], redo: ['move the house'] });
    expect(undone.changes![0]!.diff).toContain('+      "position": [-6.5, 0, -6.5],');

    const redone = await editor.run({ action: 'redo' });
    expect(await scene()).toBe(edited);
    expect(house()!.position).toEqual([1, 0, 2]);
    expect(redone.history).toEqual({ undo: ['move the house'], redo: [] });

    expect(await editor.run({ action: 'read', path: 'models/#house/position' })).toMatchObject({ value: [1, 0, 2] });
  });

  it('forgets the redo after a new edit, and says when there is nothing to do', async () => {
    const { editor } = await start();
    expect(await failure(editor.run({ action: 'undo' }))).toBe('NOTHING_TO_DO');
    await editor.run({ action: 'apply', edits: move([1, 0, 2]) });
    await editor.run({ action: 'undo' });
    await editor.run({ action: 'apply', edits: move([3, 0, 2]) });
    expect(await failure(editor.run({ action: 'redo' }))).toBe('NOTHING_TO_DO');
  });

  it('adds and removes, across files, all together', async () => {
    const { editor, host, dir } = await start();
    const well = host.data.scene.models!.find((model) => model.id === 'well')!;
    await editor.run({ action: 'apply', edits: [
      { ops: [{ op: 'add', path: 'models', value: { ...well, id: 'well-2', position: [9, 0, 9] } }, { op: 'remove', path: 'models/#well' }] },
      { target: 'profile:cozy-painted', ops: [{ op: 'set', path: 'sky', value: '#123456' }] },
    ] });
    expect(host.data.scene.models!.map((model) => model.id)).toContain('well-2');
    expect(host.data.scene.models!.map((model) => model.id)).not.toContain('well');
    expect(host.data.artProfiles.find((profile) => profile.id === 'cozy-painted')!.sky).toBe('#123456');

    await editor.run({ action: 'undo' });
    expect(host.data.scene.models!.map((model) => model.id)).toContain('well');
    expect(JSON.parse(await readFile(join(dir, 'profiles/cozy-painted.json'), 'utf8')).sky).not.toBe('#123456');
  });

  it('records nothing when an edit changes nothing', async () => {
    const { editor, messages } = await start();
    const count = messages.length;
    const outcome = await editor.run({ action: 'apply', edits: move([-6.5, 0, -6.5]) });
    expect(outcome.changes).toEqual([]);
    expect(outcome.history.undo).toEqual([]);
    expect(messages.length).toBe(count);
  });
});

describe('a failed transaction leaves everything as it was', () => {
  const unchanged = async (setup: Awaited<ReturnType<typeof start>>, attempt: () => Promise<unknown>, code: string) => {
    const before = await setup.scene();
    const data = setup.host.data;
    const count = setup.messages.length;
    expect(await failure(attempt())).toBe(code);
    expect(await setup.scene()).toBe(before);
    expect(setup.host.data).toBe(data);
    expect(setup.messages.length).toBe(count);
    expect((await setup.editor.run({ action: 'history' })).history.undo).toEqual([]);
  };

  it.each([
    ['a value of the wrong type', [{ ops: [{ op: 'set' as const, path: 'models/#house/position', value: 'nowhere' }] }]],
    ['an asset that does not exist', [{ ops: [{ op: 'set' as const, path: 'models/#house/asset', value: 'prop.missing' }] }]],
    ['a duplicate ID', [{ ops: [{ op: 'set' as const, path: 'models/#house/id', value: 'well' }] }]],
    ['removing the controlled actor', [{ ops: [{ op: 'remove' as const, path: 'entities/#player' }] }]],
    ['removing the running scene', [{ target: 'project', ops: [{ op: 'remove' as const, path: 'scenes/farm' }] }]],
  ])('%s', async (_name, edits) => {
    const setup = await start();
    await unchanged(setup, () => setup.editor.run({ action: 'apply', edits }), 'INVALID_EDIT');
  });

  it('a path that finds nothing', async () => {
    const setup = await start();
    await unchanged(setup, () => setup.editor.run({ action: 'apply', edits: [{ ops: [{ op: 'set', path: 'models/#nope/position', value: [0, 0, 0] }] }] }), 'BAD_PATH');
  });

  it('a target that is not project data, including the asset manifest', async () => {
    const setup = await start();
    for (const target of ['../../etc/passwd', 'assets/manifest.json', 'profile:nope']) {
      await unchanged(setup, () => setup.editor.run({ action: 'apply', edits: [{ target, ops: [{ op: 'set', path: 'a', value: 1 }] }] }), 'BAD_TARGET');
    }
  });

  it('game content that breaks a reference, or does not exist', async () => {
    const setup = await start({ scene: 'village' });
    const file = join(setup.dir, 'content/village.json');
    const before = await readFile(file, 'utf8');
    const edit = (target: string, path: string, value: unknown) => failure(setup.editor.run({ action: 'apply', edits: [{ target, ops: [{ op: 'set', path, value }] }] }));
    expect(await edit('content:village', 'crops/#radish/produceItem', 'ghost')).not.toBeNull();
    expect(await edit('content:nope', 'id', 'x')).toBe('BAD_TARGET');
    expect(await readFile(file, 'utf8')).toBe(before);

    await setup.editor.run({ action: 'apply', edits: [{ target: 'content:village', ops: [{ op: 'set', path: 'items/#radish/sellPrice', value: 40 }] }] });
    expect(setup.host.data.content!.items!.find((item) => item.id === 'radish')!.sellPrice).toBe(40);
    expect(await readFile(file, 'utf8')).not.toBe(before);
  });

  it('a scene moved outside the project cannot then be written', async () => {
    const setup = await start();
    await writeFile(join(setup.dir, 'project.json'), JSON.stringify({ ...JSON.parse(await readFile(join(setup.dir, 'project.json'), 'utf8')), scenes: { farm: '../outside.scene.json' } }));
    expect(await failure(setup.editor.run({ action: 'read' }))).toBe('BAD_TARGET');
  });

  it('valid data the simulation cannot build', async () => {
    const setup = await start();
    await unchanged(setup, () => setup.editor.run({ action: 'apply', edits: [{ ops: [{ op: 'add', path: 'entities', value: { id: 'bad', components: { transform: { position: 'nowhere' } } } }] }] }), 'BUILD_FAILED');
  });

  it('a write that fails partway restores the earlier files and the world', async () => {
    const setup = await start({ failWrites: (file) => file.endsWith('cozy-painted.json') });
    const data = setup.host.data;
    const before = await setup.scene();
    const code = await failure(setup.editor.run({ action: 'apply', edits: [
      { ops: move([1, 0, 2])[0]!.ops },
      { target: 'profile:cozy-painted', ops: [{ op: 'set', path: 'sky', value: '#123456' }] },
    ] }));
    expect(code).toBe('WRITE_FAILED');
    expect(await setup.scene()).toBe(before);
    expect(setup.house()!.position).toEqual([-6.5, 0, -6.5]);
    expect(setup.host.data).not.toBe(data); // rebuilt from the restored files
    expect((await setup.editor.run({ action: 'history' })).history.undo).toEqual([]);
  });

  it('an undo refuses to overwrite a change made outside the editor', async () => {
    const { editor, scene, scenePath, house } = await start();
    await editor.run({ action: 'apply', edits: move([1, 0, 2]) });
    const outside = `${await scene()}\n`;
    await writeFile(scenePath, outside);
    expect(await failure(editor.run({ action: 'undo' }))).toBe('CONFLICT');
    expect(await scene()).toBe(outside);
    expect(house()!.position).toEqual([1, 0, 2]);
    expect((await editor.run({ action: 'history' })).history.undo).toHaveLength(1);
  });
});

describe('reaching the editor', () => {
  it('runs calls one at a time, so overlapping edits both land and undo in order', async () => {
    const { editor, house } = await start();
    await Promise.all([
      editor.run({ action: 'apply', edits: move([1, 0, 1]) }),
      editor.run({ action: 'apply', edits: [{ ops: [{ op: 'set', path: 'models/#house/yaw', value: 1 }] }] }),
    ]);
    expect(house()).toMatchObject({ position: [1, 0, 1], yaw: 1 });
    await editor.run({ action: 'undo' });
    expect(house()!.yaw).toBeUndefined();
    await editor.run({ action: 'undo' });
    expect(house()!.position).toEqual([-6.5, 0, -6.5]);
  });

  it('works through a view, and reports failures with their code', async () => {
    const dir = await copyFixture('yuri3d-edit-');
    cleanups.push(() => rm(dir, { recursive: true, force: true }));
    const editor = { run: (call: never) => real.run(call) };
    const host = await WorldHost.create({ data: await loadProject(dir, 'farm'), seed: 1, editor });
    cleanups.push(() => host.dispose());
    const real = new ProjectEditor({ projectDir: dir, sceneName: 'farm', world: host });
    const results: EditResult[] = [];
    const view = host.attachView((message) => {
      if (message.type === 'edit.result') results.push(message);
    });
    const settled = (count: number) => expect.poll(() => results.length).toBe(count);

    view.receive({ type: 'edit.request', id: 'a', call: { action: 'read', path: 'models/#house/position' } });
    await settled(1);
    expect(results[0]).toMatchObject({ id: 'a', ok: true, outcome: { value: [-6.5, 0, -6.5] } });

    view.receive({ type: 'edit.request', id: 'b', call: { action: 'apply', edits: setItemEdit('models/#house/position', '[1, 0, 2]') } });
    await settled(2);
    expect(results[1]).toMatchObject({ id: 'b', ok: true });
    expect(host.data.scene.models![0]!.position).toEqual([1, 0, 2]);

    view.receive({ type: 'edit.request', id: 'c', call: { action: 'apply', edits: setItemEdit('models/#house/position', '"x"') } });
    await settled(3);
    expect(results[2]).toMatchObject({ id: 'c', ok: false, code: 'INVALID_EDIT' });
  });

  it('is refused for a host without an editor, as a shipped world has none', async () => {
    const host = await WorldHost.create({ data: await loadProject(FIXTURE, 'farm'), seed: 1, inspection: true });
    cleanups.push(() => host.dispose());
    const messages: HostToView[] = [];
    const view = host.attachView((message) => messages.push(message));
    view.receive({ type: 'edit.request', id: 'a', call: { action: 'history' } });
    expect(messages.at(-1)).toMatchObject({ type: 'edit.result', id: 'a', ok: false, code: 'EDITING_DISABLED' });
  });

  it('works through the bridge, for agents', async () => {
    const { dir, host, editor, house } = await start();
    const server = await startWorldServer({ host, projectDir: dir, viewToken: 'v', port: 0, handlers: [createBridgeHandler({ host, token: 't', artifactDir: join(dir, 'artifacts'), editor })] });
    cleanups.push(() => server.close());
    const call = async (body: unknown) => (await fetch(`http://127.0.0.1:${server.port}/v1/project.edit`, {
      method: 'POST',
      headers: { authorization: 'Bearer t', 'content-type': 'application/json' },
      body: JSON.stringify(body),
    })).json() as Promise<{ status: string; result: { changes: unknown[] }; error: { code: string } }>;

    const applied = await call({ action: 'apply', edits: move([1, 0, 2]) });
    expect(applied.status).toBe('ok');
    expect(applied.result.changes).toHaveLength(1);
    expect(house()!.position).toEqual([1, 0, 2]);
    expect((await call({ action: 'apply', edits: [{ ops: [{ op: 'set', path: 'models/#nope', value: 1 }] }] })).error.code).toBe('BAD_PATH');
    expect((await call({ action: 'sideways' })).error.code).toBe('INVALID_PARAMS');
  });
});

describe('the inspector\'s text box', () => {
  it('sets the whole item, and refuses text that is not JSON', () => {
    expect(setItemEdit('models/#a', '{"id":"a"}')).toEqual([{ ops: [{ op: 'set', path: 'models/#a', value: { id: 'a' } }] }]);
    expect(() => setItemEdit('models/#a', '{ nope')).toThrow();
  });
});
