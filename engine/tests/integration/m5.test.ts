import { readFile, rm } from 'node:fs/promises';
import { copyFixture } from '../support/fixture.ts';
import { join, resolve } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { createBridgeHandler } from '@yuri3d/agent-bridge';
import { ProjectEditor } from '@yuri3d/authoring';
import type { Simulation } from '@yuri3d/core';
import type { Transform } from '@yuri3d/gameplay-locomotion';
import { WorldHost, createSimulation, validateWorldData, type WorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { AssetResult, BuildOp, EditOutcome, EditResult, HostToView, Welcome } from '@yuri3d/schema';
import { startWorldServer } from '@yuri3d/world-host';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');
const load = () => loadProject(FIXTURE, 'house');

function act(sim: Simulation, command: Record<string, unknown>) {
  const requestId = `r${sim.tick}-${String(command['type'])}`;
  sim.submit({ ...command, type: String(command['type']), requestId });
  sim.step();
  return sim.outcome(requestId);
}
const position = (sim: Simulation) => sim.world.get<Transform>('player', 'transform')!.position;

function standAt(data: WorldData, x: number, z: number): WorldData {
  (data.scene.entities.find((entity) => entity.id === 'player')!.components['transform'] as Transform).position = [x, 0.02, z];
  return data;
}

/** Walks to a point by navigation, as a click does, and says how it ended. */
function walkTo(sim: Simulation, x: number, z: number, maxTicks = 1800): string {
  const since = sim.eventsSince(0).at(-1)?.seq ?? 0;
  const end = () => sim.eventsSince(since).find((event) => event.type === 'queue.completed' || event.type === 'queue.failed');
  expect(act(sim, { type: 'QueueAction', actor: 'player', action: { kind: 'moveTo', x, z } })).toMatchObject({ status: 'accepted' });
  for (let i = 0; i < maxTicks && !end(); i++) sim.step();
  const last = end();
  return last ? (last.type === 'queue.completed' ? 'arrived' : String(last.data['code'])) : 'still walking';
}

/** Validates loaded data again, after a test has changed it. */
const revalidate = (data: WorldData) => validateWorldData({ project: data.project, scene: data.scene, manifest: data.manifest, artProfiles: Object.fromEntries(data.artProfiles.map((profile) => [profile.id, profile])) });

describe('the house built from structures', () => {
  it('walks in through the front door and on into the bedroom', async () => {
    const sim = await createSimulation(await load(), 1);
    expect(walkTo(sim, -2, 0)).toBe('arrived');
    expect(position(sim)[0]).toBeCloseTo(-2, 0);
    expect(walkTo(sim, 2.5, -1.5)).toBe('arrived');
    sim.physics?.dispose();
  });

  it('stops at a wall when walked straight at it, and does not pass through a window', async () => {
    // Outside the south wall, below the west window, walking north into it.
    const sim = await createSimulation(standAt(await load(), -2.7, 4.5), 1);
    expect(act(sim, { type: 'Input', keys: ['forward'] })).toMatchObject({ status: 'accepted' });
    sim.step(240);
    expect(position(sim)[2]).toBeGreaterThan(3.075);
    sim.physics?.dispose();
  });

  it('routes around the house to reach the far side, rather than through its walls', async () => {
    const sim = await createSimulation(await load(), 1);
    expect(walkTo(sim, 0, -6, 3000)).toBe('arrived');
    expect(position(sim)[2]).toBeCloseTo(-6, 0);
    sim.physics?.dispose();
  });

  it('refuses broken structures and unknown materials before the world exists', async () => {
    const data = await load();
    const broken = structuredClone(data);
    broken.scene.structures!.walls[0]!.to = [4, 4];
    expect(() => revalidate(broken)).toThrow(/must run along the x or z axis/);
    const unknown = structuredClone(data);
    unknown.scene.structures!.walls[0]!.materials = { left: 'marble' };
    expect(() => revalidate(unknown)).toThrow(/unknown material marble/);
    const clash = structuredClone(data);
    clash.scene.staticBoxes.push({ id: 'wall-south.0', center: [0, 0, 0], halfExtents: [1, 1, 1] });
    expect(() => revalidate(clash)).toThrow(/duplicate ID wall-south.0/);
  });
});

const cleanups: (() => Promise<void> | void)[] = [];
afterEach(async () => {
  for (const cleanup of cleanups.splice(0).reverse()) await cleanup();
});

/** A throwaway copy of the project, running the house scene, with an editor, a view and a bridge. */
async function editable() {
  const dir = await copyFixture('yuri3d-build-');
  cleanups.push(() => rm(dir, { recursive: true, force: true }));
  const host = await WorldHost.create({ data: await loadProject(dir, 'house'), seed: 1, editor: { run: (call) => editor.run(call) } });
  host.pause();
  cleanups.push(() => host.dispose());
  const editor = new ProjectEditor({ projectDir: dir, sceneName: 'house', world: host });
  const replies = new Map<string, (message: EditResult | AssetResult) => void>();
  let welcome: Welcome | null = null;
  const view = host.attachView((message: HostToView) => {
    if (message.type === 'edit.result' || message.type === 'asset.result') replies.get(message.id)?.(message);
    if (message.type === 'welcome') welcome = message;
  });
  let counter = 0;
  /** Builds as the editor panel does: an edit request over the view connection. */
  const fromView = (build: BuildOp[]) => new Promise<EditOutcome>((done, fail) => {
    const id = `edit-${++counter}`;
    replies.set(id, (message) => (message.ok ? done((message as { outcome: EditOutcome }).outcome) : fail(new Error(`${(message as { code: string }).code}: ${(message as { message: string }).message}`))));
    view.receive({ type: 'edit.request', id, call: { action: 'apply', build } });
  });
  const server = await startWorldServer({ host, projectDir: dir, viewToken: 'v', port: 0, handlers: [createBridgeHandler({ host, token: 't', artifactDir: join(dir, 'artifacts'), editor })] });
  cleanups.push(() => server.close());
  /** Builds as an agent does. */
  const fromBridge = async (body: unknown) => (await fetch(`http://127.0.0.1:${server.port}/v1/world.build`, {
    method: 'POST',
    headers: { authorization: 'Bearer t', 'content-type': 'application/json' },
    body: JSON.stringify(body),
  })).json() as Promise<{ status: string; result: EditOutcome; error?: { code: string; message: string } }>;
  const sceneText = () => readFile(join(dir, 'scenes/house.scene.json'), 'utf8');
  /** Asks for a generation job as the editor panel does. */
  const assetCall = (call: unknown) => new Promise<AssetResult>((done) => {
    const id = `asset-${++counter}`;
    replies.set(id, (message) => done(message as AssetResult));
    view.receive({ type: 'asset.request', id, call });
  });
  return { dir, host, editor, view, fromView, fromBridge, sceneText, assetCall, welcome: () => welcome! };
}

/** A shed west of the house: a room, a door facing the house, and a rock inside at a chosen size. */
const SHED: BuildOp[] = [
  { op: 'room', id: 'shed', min: [-12, -3], max: [-8, 1], outside: 'brick', inside: 'plaster', floor: 'wood-floor' },
  { op: 'opening', wall: 'shed-east', kind: 'door', at: 2 },
  { op: 'opening', wall: 'shed-north', kind: 'window', at: 2 },
  { op: 'place', asset: 'prop.rock', at: [-11, 0.02, -2], size: 1 },
];

describe('building the world by steps', () => {
  it('builds a room with a door and furniture as one change, readable as a diff, that can be walked into and undone', async () => {
    const { host, fromView, editor, sceneText, welcome } = await editable();
    const before = await sceneText();
    const outcome = await fromView(SHED);
    expect(outcome.built).toEqual(['shed', 'shed-east-door-1', 'shed-north-window-1', 'rock-1']);
    const diff = outcome.changes!.map((change) => change.diff).join('\n');
    expect(outcome.changes!.map((change) => change.path)).toEqual(['scenes/house.scene.json']);
    expect(diff).toMatch(/\+\s+"id": "shed-east-door-1",/);
    expect(diff).toMatch(/\+\s+"asset": "prop.rock",/);
    // Only additions: nothing already in the scene was rewritten.
    expect(diff.split('\n').filter((line) => line.startsWith('-') && !line.startsWith('---'))).toEqual([]);

    // The rock's collider is part of the world, standing on the floor.
    const rock = welcome().scene.staticBoxes.find((box) => box.id === 'rock-1')!;
    expect(rock.center[1] - rock.halfExtents[1]).toBeCloseTo(0.02, 2);
    expect(Math.max(rock.halfExtents[0], rock.halfExtents[1], rock.halfExtents[2]) * 2).toBeCloseTo(1, 2);

    // In through the new door, around the house's own walls.
    const sim = await createSimulation(host.data, 1);
    expect(walkTo(sim, -9, -1, 3600)).toBe('arrived');
    expect(position(sim)[0]).toBeLessThan(-8);
    sim.physics?.dispose();

    expect((await editor.run({ action: 'history' })).history.undo[0]).toBe('4 building steps');
    await editor.run({ action: 'undo' });
    expect(await sceneText()).toBe(before);
  });

  it('makes the same change whether the editor or an agent asks for it', async () => {
    const panel = await editable();
    const agent = await editable();
    await panel.fromView(SHED);
    const reply = await agent.fromBridge({ build: SHED });
    expect(reply.status).toBe('ok');
    expect(reply.result.built).toEqual(['shed', 'shed-east-door-1', 'shed-north-window-1', 'rock-1']);
    expect(await agent.sceneText()).toBe(await panel.sceneText());

    // A preview checks and diffs without writing.
    const preview = await agent.fromBridge({ build: [{ op: 'paint', target: 'shed-west', side: 'left', material: 'tiles' }], preview: true });
    expect(preview.result.changes![0]!.diff).toContain('"left": "tiles"');
    expect(await agent.sceneText()).toBe(await panel.sceneText());
  });

  it('refuses a step that cannot be built, and changes nothing', async () => {
    const { fromBridge, fromView, sceneText } = await editable();
    const before = await sceneText();
    expect((await fromBridge({ build: [{ op: 'paint', target: 'wall-south', material: 'marble' }] })).error!.code).toBe('UNKNOWN_MATERIAL');
    expect((await fromBridge({ build: [{ op: 'opening', wall: 'nowhere', kind: 'door', at: 1 }] })).error!.code).toBe('UNKNOWN_TARGET');
    // A door overlapping the front door already in that wall: planned, then refused by the project's own checks.
    expect((await fromBridge({ build: [{ op: 'opening', wall: 'wall-south', kind: 'door', at: 4 }] })).error!.code).toBe('INVALID_EDIT');
    await expect(fromView([{ op: 'place', asset: 'texture.brick', at: [0, 0, 0] }])).rejects.toThrow(/NOT_A_MODEL/);
    expect(await sceneText()).toBe(before);
  });

  it('adds a generated texture to the material library and paints with it in one change', async () => {
    const { fromBridge, dir } = await editable();
    const reply = await fromBridge({ build: [
      { op: 'material', id: 'mossy-stone', material: { name: 'Mossy stone', color: '#ffffff', texture: 'texture.brick', tileSize: 1.5 } },
      { op: 'paint', target: 'wall-west', side: 'both', material: 'mossy-stone' },
    ] });
    expect(reply.status).toBe('ok');
    expect(reply.result.changes!.map((change) => change.path).sort()).toEqual(['project.json', 'scenes/house.scene.json']);
    const project = JSON.parse(await readFile(join(dir, 'project.json'), 'utf8'));
    expect(project.materials['mossy-stone']).toEqual({ name: 'Mossy stone', color: '#ffffff', texture: 'texture.brick', tileSize: 1.5 });
  });

  it('warns when a change leaves a room with no way in, and not when it has one', async () => {
    const { fromView, fromBridge } = await editable();
    // A rock pushed up against the bedroom door, on the bedroom side.
    const blocked = await fromView([{ op: 'place', asset: 'prop.rock', at: [1.8, 0.02, -1.05], size: 1.6 }]);
    expect(blocked.warnings).toEqual([expect.stringMatching(/^Nothing can walk onto floor-bedroom from where player starts/)]);
    // The same warning reaches an agent, and moving the rock clears it.
    const preview = await fromBridge({ build: [{ op: 'move', id: 'rock-1', at: [3, 0.02, 2] }], preview: true });
    expect(preview.result.warnings).toBeUndefined();
    // A room is cut off until it gets a door. The bedroom was already, so only the new room is named.
    const shed = await fromBridge({ build: SHED.slice(0, 1) });
    expect(shed.result.warnings).toEqual([expect.stringMatching(/^Nothing can walk onto shed-floor /)]);
    const door = await fromBridge({ build: SHED.slice(1, 2) });
    expect(door.result.warnings).toBeUndefined();
  });

  it('builds on the empty plot scene, which has no structures yet', async () => {
    const dir = await copyFixture('yuri3d-plot-');
    cleanups.push(() => rm(dir, { recursive: true, force: true }));
    const host = await WorldHost.create({ data: await loadProject(dir, 'plot'), seed: 1 });
    host.pause();
    cleanups.push(() => host.dispose());
    const editor = new ProjectEditor({ projectDir: dir, sceneName: 'plot', world: host });
    const outcome = await editor.run({ action: 'apply', build: SHED });
    expect(outcome.built).toEqual(['shed', 'shed-east-door-1', 'shed-north-window-1', 'rock-1']);
    expect(outcome.warnings).toBeUndefined();
    const sim = await createSimulation(host.data, 1);
    expect(walkTo(sim, -9, -1, 3600)).toBe('arrived');
    sim.physics?.dispose();
  });

  it('tells a view plainly when the world runs no generation jobs', async () => {
    const { assetCall } = await editable();
    expect(await assetCall({ action: 'status' })).toMatchObject({ ok: false, code: 'GENERATION_DISABLED' });
  });
});
