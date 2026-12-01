import { readFile, rm } from 'node:fs/promises';
import { copyFixture } from '../support/fixture.ts';
import { join, resolve } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { createBridgeHandler } from '@yuri3d/agent-bridge';
import { ProjectEditor } from '@yuri3d/authoring';
import { WorldHost } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import { outfitEdit, type EditOutcome, type EditResult, type HostToView, type Outfit, type PartGroup, type Welcome } from '@yuri3d/schema';
import { startWorldServer } from '@yuri3d/world-host';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');

const cleanups: (() => Promise<void> | void)[] = [];
afterEach(async () => {
  for (const cleanup of cleanups.splice(0).reverse()) await cleanup();
});

/** A throwaway copy of the project running `main`, where the player is Victoria, with a view and a bridge. */
async function dressable() {
  const dir = await copyFixture('yuri3d-outfit-');
  // Model files are large and never written, so the copy reads them from the fixture.
  cleanups.push(() => rm(dir, { recursive: true, force: true }));
  const host = await WorldHost.create({ data: await loadProject(dir, 'main'), seed: 1, editor: { run: (call) => editor.run(call) } });
  host.pause();
  cleanups.push(() => host.dispose());
  const editor = new ProjectEditor({ projectDir: dir, sceneName: 'main', world: host });
  let welcome: Welcome | null = null;
  const replies = new Map<string, (message: EditResult) => void>();
  const view = host.attachView((message: HostToView) => {
    if (message.type === 'welcome') welcome = message;
    if (message.type === 'edit.result') replies.get(message.id)?.(message);
  });
  let counter = 0;
  /** Dresses as the character page does: an edit request over the view connection. */
  const fromPage = (actor: string, asset: string, outfit: Outfit) => new Promise<EditOutcome>((done, fail) => {
    const id = `outfit-${++counter}`;
    replies.set(id, (message) => (message.ok ? done(message.outcome) : fail(new Error(`${message.code}: ${message.message}`))));
    view.receive({ type: 'edit.request', id, call: { action: 'apply', edits: [outfitEdit(actor, asset, outfit)], label: `outfit ${actor}` } });
  });
  const server = await startWorldServer({
    host,
    projectDir: dir,
    viewToken: 'v',
    port: 0,
    handlers: [createBridgeHandler({ host, token: 't', artifactDir: join(dir, 'artifacts'), editor, readAsset: async (uri) => new Uint8Array(await readFile(resolve(FIXTURE, uri))) })],
  });
  cleanups.push(() => server.close());
  const call = async (op: string, body: unknown) => (await fetch(`http://127.0.0.1:${server.port}/v1/${op}`, {
    method: 'POST',
    headers: { authorization: 'Bearer t', 'content-type': 'application/json' },
    body: JSON.stringify(body),
  })).json() as Promise<{ status: string; result: any; error?: { code: string; message: string } }>;
  const sceneText = () => readFile(join(dir, 'scenes/main.scene.json'), 'utf8');
  return { host, editor, call, fromPage, sceneText, welcome: () => welcome! };
}

const VICTORIA_TOP = 'F00_002_01_Tops_01_CLOTH';
const FOX_TAIL = 'Accessory_FoxTail_01_CLOTH (Instance)';

describe('dressing characters', () => {
  it('lists what a character wears and what it could borrow, without the body', async () => {
    const { call } = await dressable();
    const reply = await call('character.parts', { actor: 'player' });
    expect(reply.status).toBe('ok');
    expect(reply.result.asset).toBe('vrm.victoria');
    expect(reply.result.parts.map((part: PartGroup & { worn: boolean }) => [part.id, part.worn])).toEqual([
      ['body', true], ['Tops-002_01', true], ['Shoes-002_01', true], ['hair-back', true], ['hair', true],
    ]);
    const sample = reply.result.others.find((other: { asset: string }) => other.asset === 'vrm.avatar-sample-d');
    expect(sample.parts.map((part: PartGroup) => part.id)).toContain('Accessory-FoxTail');
    expect(sample.parts.some((part: PartGroup) => part.kind === 'body')).toBe(false);
  });

  it('takes a top off and borrows a tail as one readable change, that the world shows and undo takes back', async () => {
    const { call, sceneText, welcome, editor } = await dressable();
    const before = await sceneText();
    const reply = await call('character.outfit', { actor: 'player', hide: [VICTORIA_TOP], wear: [{ asset: 'vrm.avatar-sample-d', part: FOX_TAIL }] });
    expect(reply.status).toBe('ok');
    const diff = reply.result.changes.map((change: { diff: string }) => change.diff).join('\n');
    expect(diff).toContain(`"${VICTORIA_TOP}"`);
    expect(diff).toContain('"asset": "vrm.avatar-sample-d"');
    expect(welcome().scene.outfits).toEqual({ player: { hide: [VICTORIA_TOP], wear: [{ asset: 'vrm.avatar-sample-d', part: FOX_TAIL }] } });
    expect((await call('character.parts', { actor: 'player' })).result.parts.find((part: { id: string }) => part.id === 'Tops-002_01').worn).toBe(false);

    expect((await editor.run({ action: 'history' })).history.undo[0]).toBe('outfit player');
    await editor.run({ action: 'undo' });
    expect(await sceneText()).toBe(before);
    expect(welcome().scene.outfits).toBeUndefined();
  });

  it('writes the same file whether the character page or an agent dresses someone', async () => {
    const page = await dressable();
    const agent = await dressable();
    const outfit = { hide: [VICTORIA_TOP], wear: [{ asset: 'vrm.avatar-sample-d', part: FOX_TAIL }] };
    await page.fromPage('player', 'vrm.victoria', outfit);
    expect((await agent.call('character.outfit', { actor: 'player', ...outfit })).status).toBe('ok');
    expect(await agent.sceneText()).toBe(await page.sceneText());
    // Wearing it as it comes leaves no outfit in the file at all.
    await page.fromPage('player', 'vrm.victoria', {});
    expect(await page.sceneText()).not.toContain('outfit');
  });

  it('refuses parts that do not exist or are the body, and changes nothing', async () => {
    const { call, sceneText } = await dressable();
    const before = await sceneText();
    expect((await call('character.outfit', { actor: 'player', hide: ['no such part'] })).error!.code).toBe('UNKNOWN_PART');
    expect((await call('character.outfit', { actor: 'player', hide: ['F00_002_02_Body_00_SKIN'] })).error!.code).toBe('BODY_PART');
    expect((await call('character.outfit', { actor: 'player', wear: [{ asset: 'vrm.avatar-sample-d', part: 'N00_000_00_Face_00_SKIN (Instance)' }] })).error!.code).toBe('BODY_PART');
    expect((await call('character.outfit', { actor: 'player', wear: [{ asset: 'prop.rock', part: 'x' }] })).error!.code).toBe('NOT_A_CHARACTER');
    expect((await call('character.outfit', { actor: 'nobody', hide: [] })).error!.code).toBe('NOT_A_CHARACTER');
    // The project's own checks refuse a borrowed part from something that is not a character model.
    expect((await call('project.edit', { action: 'apply', edits: [outfitEdit('player', 'vrm.victoria', { wear: [{ asset: 'prop.rock', part: 'x' }] })] })).error!.code).toBe('INVALID_EDIT');
    expect(await sceneText()).toBe(before);
  });
});
