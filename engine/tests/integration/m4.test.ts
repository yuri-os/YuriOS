import { readFileSync, readdirSync } from 'node:fs';
import { join, resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { inspectImage } from '@yuri3d/asset-pipeline';
import type { Simulation } from '@yuri3d/core';
import { selectCameraZone, type Control } from '@yuri3d/gameplay-control';
import type { Health } from '@yuri3d/gameplay-horror';
import type { Inventory } from '@yuri3d/gameplay-inventory';
import type { Locomotion, Transform } from '@yuri3d/gameplay-locomotion';
import { WorldHost, createSimulation, playReplay, runScenario, validateWorldData, snapshotOf, type WorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { CameraZone, HostToView, InputKey } from '@yuri3d/schema';

const REPO = resolve(import.meta.dirname, '../..');
const FIXTURE = resolve(REPO, 'examples/m0-fixture');
const SHARED = ['gameplay.control', 'gameplay.dialogue', 'gameplay.interaction', 'gameplay.locomotion'];
const load = (scene: string) => loadProject(FIXTURE, scene);
const scenario = (id: string) => JSON.parse(readFileSync(resolve(FIXTURE, `scenarios/${id}.scenario.json`), 'utf8'));

function act(sim: Simulation, command: Record<string, unknown>) {
  const requestId = `r${sim.tick}-${String(command['type'])}`;
  sim.submit({ ...command, type: String(command['type']), requestId });
  sim.step();
  return sim.outcome(requestId);
}
const rejected = (code: string) => expect.objectContaining({ status: 'rejected', code });
const accepted = expect.objectContaining({ status: 'accepted' });
const position = (sim: Simulation, id: string) => sim.world.get<Transform>(id, 'transform')!.position;
const session = (sim: Simulation) => snapshotOf(sim).session!;
const pack = (sim: Simulation, id: string) => session(sim).packs![id] as any;

function standAt(data: WorldData, x: number, z: number): WorldData {
  const player = data.scene.entities.find((entity) => entity.id === 'player')!;
  (player.components['transform'] as Transform).position = [x, 0.02, z];
  return data;
}

/** Takes something out of a scene, so a test of one rule does not depend on the rest of the room. */
function without(data: WorldData, ...ids: string[]): WorldData {
  data.scene.entities = data.scene.entities.filter((entity) => !ids.includes(entity.id));
  return data;
}

describe.each(['horror-room', 'dating-route', 'cozy-room', 'village-day-loop'])('the %s scenario', (id) => {
  it('passes, and replays to the same state', async () => {
    const raw = scenario(id);
    const data = await load(raw.scene);
    const host = await WorldHost.create({ data });
    const report = await runScenario(host, raw);
    host.dispose();
    expect(report.steps.filter((step) => !step.ok)).toEqual([]);
    expect(await playReplay(data, report.replay)).toBe(report.replay.stateHash);
  }, 60_000);
});

describe('genre portability', () => {
  it.each([
    ['horror-room', ['gameplay.horror', 'gameplay.inventory']],
    ['dating-route', ['gameplay.dating']],
    ['cozy-room', ['gameplay.activities', 'gameplay.building', 'gameplay.inventory']],
    ['village', ['gameplay.farming', 'gameplay.inventory', 'gameplay.quest', 'gameplay.social', 'gameplay.time']],
    ['main', []],
  ])('%s runs only the packs it names', async (scene, packs) => {
    const sim = await createSimulation(await load(scene), 1);
    expect(Object.keys(sim.packageVersions).sort()).toEqual([...SHARED, ...packs].sort());
    sim.physics?.dispose();
  });

  it('keeps every genre out of the core, the schema and the shared packs', () => {
    const genre = /horror|dating|farming|building|activit|enemy|furnish|crop/i;
    for (const dir of ['packages/core/src', 'packages/schema/src', 'packages/camera/src', 'packages/gameplay/locomotion/src', 'packages/gameplay/control/src', 'packages/gameplay/interaction/src']) {
      for (const file of readdirSync(resolve(REPO, dir)).filter((name) => name.endsWith('.ts') && !name.endsWith('.test.ts'))) {
        const imports = readFileSync(join(REPO, dir, file), 'utf8').split('\n').filter((line) => /^\s*(import|export) .*from /.test(line));
        expect(imports.filter((line) => genre.test(line)), `${dir}/${file}`).toEqual([]);
      }
    }
  });

  it('refuses content whose packs and data do not agree', async () => {
    const data = await load('cozy-room');
    const check = (change: (content: any) => void) => () => {
      const content = structuredClone(data.content) as any;
      change(content);
      validateWorldData({ project: data.project, scene: data.scene, manifest: data.manifest, artProfiles: Object.fromEntries(data.artProfiles.map((profile) => [profile.id, profile])), content });
    };
    expect(check((content) => { content.packs = ['building']; })).toThrow(/needs pack inventory/);
    expect(check((content) => { delete content.building; })).toThrow(/needs `building`/);
    expect(check((content) => { content.packs = ['inventory', 'activities']; })).toThrow(/pack building is not on/);
    expect(check((content) => { content.packs.push('nonsense'); })).toThrow(/Invalid content/);
  });
});

describe('camera zones', () => {
  const zone = (id: string, min: number, max: number, extra: Partial<CameraZone> = {}): CameraZone => ({ id, min: [min, -1, -5], max: [max, 4, 5], position: [0, 2, 0], target: [0, 0, 0], ...extra });
  const zones = [zone('a', -10, 0, { hysteresis: 0.5 }), zone('b', 0, 10, { hysteresis: 0.5 }), zone('door', -1, 1, { priority: 1 })];
  const at = (x: number, current: string | null) => selectCameraZone(zones, [x, 0, 0], current);

  it('enters the zone a point is in, and the highest priority where they overlap', () => {
    expect(at(-5, null)).toBe('a');
    expect(at(5, null)).toBe('b');
    expect(at(0.5, 'a')).toBe('door');
  });

  it('holds a zone past its border until the hysteresis runs out, so a border cannot flicker', () => {
    const plain = [zones[0]!, zones[1]!];
    expect(selectCameraZone(plain, [0.4, 0, 0], 'a')).toBe('a');
    expect(selectCameraZone(plain, [0.6, 0, 0], 'a')).toBe('b');
    expect(selectCameraZone(plain, [-0.4, 0, 0], 'b')).toBe('b');
  });

  it('keeps the last zone outside all of them', () => {
    expect(selectCameraZone(zones, [50, 0, 0], 'b')).toBe('b');
    expect(selectCameraZone(zones, [50, 0, 0], null)).toBeNull();
  });

  /** The room with the door already gone, and nobody else in it, so only movement and cuts matter. */
  const openRoom = async (x: number, scheme?: 'tank') => {
    const data = without(standAt(await load('horror-room'), x, 0), 'door', 'stalker');
    if (scheme) data.scene.controlScheme = scheme;
    return createSimulation(data, 1);
  };
  const press = (sim: Simulation, keys: InputKey[]) => act(sim, { type: 'Input', keys });
  const control = (sim: Simulation) => sim.world.get<Control>('_control', 'control')!;

  it('keeps moving the same way across a cut until the keys are released', async () => {
    const sim = await openRoom(-2.2);
    sim.step(2);
    expect(session(sim).cameraZone).toBe('west-room');
    press(sim, ['right']);
    const held = control(sim).frameYaw;
    sim.step(10);
    const direction = () => sim.world.get<Locomotion>('player', 'locomotion')!.input;
    const before = [...direction()];

    const cuts: unknown[] = [];
    sim.subscribe((event) => { if (event.type === 'camera.zone') cuts.push(event.data['zone']); });
    // Whatever the direction is, walking on leaves this zone sooner or later.
    for (let i = 0; i < 1200 && cuts.length === 0; i++) sim.step();
    expect(cuts.length).toBeGreaterThan(0);
    expect(control(sim).frameYaw).toBe(held);
    expect(direction()).toEqual(before);

    press(sim, []);
    expect(control(sim).frameYaw).toBeNull();
    press(sim, ['right']);
    expect(control(sim).frameYaw).not.toBe(held);
    expect(direction()).not.toEqual(before);
    sim.physics?.dispose();
  });

  it('moves away from the camera on forward, whichever camera that is', async () => {
    const sim = await openRoom(-6);
    sim.step(2);
    const start = position(sim, 'player');
    press(sim, ['forward']);
    sim.step(30);
    const end = position(sim, 'player');
    // West room's camera is at -11.2, 7.2 and looks at -5, 0.
    expect(end[0]).toBeGreaterThan(start[0]);
    expect(end[2]).toBeLessThan(start[2]);
    sim.physics?.dispose();
  });

  it('turns on the spot under tank controls, and moves along the body', async () => {
    const sim = await openRoom(-6, 'tank');
    sim.step(2);
    const start = position(sim, 'player');
    const yaw = sim.world.get<Transform>('player', 'transform')!.yaw;
    press(sim, ['right']);
    sim.step(30);
    expect(Math.hypot(position(sim, 'player')[0] - start[0], position(sim, 'player')[2] - start[2])).toBeLessThan(0.01);
    const turned = sim.world.get<Transform>('player', 'transform')!.yaw;
    expect(turned).toBeLessThan(yaw - 0.5);
    press(sim, ['forward']);
    sim.step(30);
    const moved = position(sim, 'player');
    const heading = Math.atan2(moved[0] - start[0], moved[2] - start[2]);
    expect(Math.abs(Math.atan2(Math.sin(heading - turned), Math.cos(heading - turned)))).toBeLessThan(0.05);
    sim.physics?.dispose();
  });

  it('refuses the camera in a scene with no zones', async () => {
    const sim = await createSimulation(await load('village'), 1);
    expect(act(sim, { type: 'SetCamera', camera: 'fixedZone' })).toEqual(rejected('NO_ZONES'));
    expect(act(sim, { type: 'SetCamera', camera: 'thirdPerson' })).toEqual(accepted);
    sim.physics?.dispose();
  });

  it('fails before play on a fixedZone scene with no zones', async () => {
    const data = await load('horror-room');
    delete data.scene.cameraZones;
    expect(() => validateWorldData({ project: data.project, scene: data.scene, manifest: data.manifest, artProfiles: Object.fromEntries(data.artProfiles.map((profile) => [profile.id, profile])), content: data.content })).toThrow(/no zones/);
  });
});

describe('survival horror', () => {
  const room = async (x: number, z = 0, ...gone: string[]) => createSimulation(without(standAt(await load('horror-room'), x, z), ...gone), 1);
  const interact = (sim: Simulation, target: string, verb: string) => act(sim, { type: 'Interact', actor: 'player', target, verb });

  it('a locked door stops bodies, sight and routes until the key opens it', async () => {
    const sim = await room(-0.8, 0);
    const walk = () => act(sim, { type: 'MoveTo', actor: 'player', x: 3, z: 0 });
    expect(walk()).toEqual(rejected('NO_PATH'));
    sim.step(120);
    expect(pack(sim, 'gameplay.horror').enemies[0].state).toBe('idle');

    expect(interact(sim, 'door', 'unlock')).toEqual(rejected('LOCKED'));
    sim.world.get<Inventory>('player', 'inventory')!.items.push({ item: 'brass-key', count: 1 });
    expect(interact(sim, 'door', 'unlock')).toEqual(accepted);
    expect(session(sim).props!.opened).toEqual(['door']);
    sim.step(2);
    expect(pack(sim, 'gameplay.horror').enemies[0].state).not.toBe('idle');
    expect(walk()).toEqual(accepted);
    sim.physics?.dispose();
  });

  it('an open door stays open through a save, for bodies and routes alike', async () => {
    const data = without(standAt(await load('horror-room'), -0.8, 0), 'stalker');
    const host = await WorldHost.create({ data });
    host.pause();
    host.simulation.world.get<Inventory>('player', 'inventory')!.items.push({ item: 'brass-key', count: 1 });
    expect(interact(host.simulation, 'door', 'unlock')).toEqual(accepted);
    const save = host.checkpoint();
    await host.restore(JSON.parse(JSON.stringify(save)));
    const sim = host.simulation;
    expect(session(sim).props!.opened).toEqual(['door']);
    expect(act(sim, { type: 'MoveTo', actor: 'player', x: 3, z: 0 })).toEqual(accepted);
    sim.step(180);
    expect(position(sim, 'player')[0]).toBeGreaterThan(2.5);
    host.dispose();
  });

  it('a spent resource is gone, and the last one cannot be spent twice', async () => {
    const sim = await room(-0.8, 0, 'door');
    expect(act(sim, { type: 'SelectItem', actor: 'player', item: 'pistol' })).toEqual(accepted);
    // It reaches across the room once the stalker has come close enough.
    for (let i = 0; i < 240 && interact(sim, 'stalker', 'shoot')?.status !== 'accepted'; i++) sim.step();
    expect(pack(sim, 'gameplay.horror').enemies[0].health).toBe(2);
    expect(interact(sim, 'stalker', 'shoot')).toEqual(rejected('NO_AMMO'));
    expect(pack(sim, 'gameplay.horror').enemies[0].health).toBe(2);
    sim.physics?.dispose();
  });

  it('takes damage on a cooldown, heals only when hurt, and cannot act once dead', async () => {
    const sim = await room(-0.8, 0, 'door');
    expect(act(sim, { type: 'UseItem', actor: 'player', item: 'herb' })).toEqual(rejected('FULL_HEALTH'));
    const hits: number[] = [];
    sim.subscribe((event) => { if (event.type === 'horror.damaged' && event.data['actor'] === 'player') hits.push(sim.tick); });
    for (let i = 0; i < 1800 && hits.length === 0; i++) sim.step();
    expect(sim.world.get<Health>('player', 'health')!.current).toBe(60);
    expect(act(sim, { type: 'UseItem', actor: 'player', item: 'herb' })).toEqual(accepted);
    expect(sim.world.get<Health>('player', 'health')!.current).toBe(100);
    expect(act(sim, { type: 'UseItem', actor: 'player', item: 'herb' })).toEqual(rejected('FULL_HEALTH'));
    for (let i = 0; i < 1800 && !pack(sim, 'gameplay.horror').dead; i++) sim.step();
    expect(pack(sim, 'gameplay.horror').dead).toBe(true);
    expect(hits[1]! - hits[0]!).toBe(90);
    expect(interact(sim, 'stalker', 'shoot')).toEqual(rejected('INCAPACITATED'));
    act(sim, { type: 'Move', actor: 'player', x: 1, z: 0 });
    const still = position(sim, 'player');
    sim.step(30);
    expect(position(sim, 'player')).toEqual(still);
    sim.physics?.dispose();
  });

  it('dying before resting anywhere goes back to the start of the scene', async () => {
    const sim = await createSimulation(await load('horror-room'), 1);
    sim.step(1);
    const start = [...position(sim, 'player')];
    const pockets = () => sim.world.get<Inventory>('player', 'inventory')!;
    const startingItems = structuredClone(pockets().items);
    pockets().items.length = 0;
    sim.world.get<{ current: number; max: number }>('player', 'health')!.current = 0;
    sim.world.get<Transform>('player', 'transform')!.position[0] += 2;
    expect(act(sim, { type: 'RestoreCheckpoint', actor: 'player' })).toEqual(accepted);
    sim.step(2);
    const health = sim.world.get<{ current: number; max: number }>('player', 'health')!;
    expect(health.current).toBe(health.max);
    expect(pockets().items).toEqual(startingItems);
    expect(position(sim, 'player')[0]).toBeCloseTo(start[0]!, 1);
    sim.physics?.dispose();
  });

  it('a checkpoint puts back bodies, the door, routes and what was picked up, and survives a save', async () => {
    const host = await WorldHost.create({ data: standAt(await load('horror-room'), -9.3, 5) });
    host.pause();
    expect(act(host.simulation, { type: 'RestoreCheckpoint', actor: 'player' })).toEqual(rejected('NO_CHECKPOINT'));
    expect(interact(host.simulation, 'typewriter', 'rest')).toEqual(accepted);
    const start = position(host.simulation, 'player');

    const sim = host.simulation;
    sim.world.get<Inventory>('player', 'inventory')!.items.push({ item: 'brass-key', count: 1 });
    expect(act(sim, { type: 'MoveTo', actor: 'player', x: -4, z: 4.5 })).toEqual(accepted);
    sim.step(420);
    expect(interact(sim, 'ammo-on-floor', 'collect')).toEqual(accepted);
    expect(sim.world.has('ammo-on-floor')).toBe(false);

    await host.restore(JSON.parse(JSON.stringify(host.checkpoint())));
    const loaded = host.simulation;
    expect(act(loaded, { type: 'RestoreCheckpoint', actor: 'player' })).toEqual(accepted);
    loaded.step(2);
    expect(loaded.world.has('ammo-on-floor')).toBe(true);
    expect(loaded.world.get<Inventory>('player', 'inventory')!.items.find(({ item }) => item === 'bullet')!.count).toBe(1);
    expect(position(loaded, 'player')[0]).toBeCloseTo(start[0], 1);
    // The physics body came back with it: walking from here goes from here.
    expect(act(loaded, { type: 'MoveTo', actor: 'player', x: -8, z: 3 })).toEqual(accepted);
    loaded.step(60);
    expect(position(loaded, 'player')[0]).toBeGreaterThan(-9.4);
    expect(position(loaded, 'player')[0]).toBeLessThan(-7.5);
    host.dispose();
  });

  it('refuses a save holding an item the game has since dropped', async () => {
    const data = await load('horror-room');
    const host = await WorldHost.create({ data });
    const save = host.checkpoint();
    (save.entities['player']!['inventory'] as Inventory).items.push({ item: 'ghost', count: 1 });
    await expect(host.restore(save)).rejects.toThrow(/INVALID_SAVE/);
    host.dispose();
  });
});

describe('a story with no 3D', () => {
  const story = async () => {
    const host = await WorldHost.create({ data: await load('dating-route') });
    host.pause();
    return host;
  };
  const view = (host: WorldHost) => pack(host.simulation, 'gameplay.dating');
  const advance = (host: WorldHost) => act(host.simulation, { type: 'StoryAdvance', actor: 'player' });
  const choose = (host: WorldHost, choice: number) => act(host.simulation, { type: 'StoryChoose', actor: 'player', choice });

  it('runs with no physics or navigation at all', async () => {
    const host = await story();
    expect(host.simulation.physics).toBeNull();
    expect(host.simulation.navigation).toBeNull();
    expect(host.snapshot().actors).toEqual([]);
    let welcome: Extract<HostToView, { type: 'welcome' }> | undefined;
    host.attachView((message) => { if (message.type === 'welcome') welcome = message; });
    expect(welcome!.scene.presentation).toBe('story');
    host.dispose();
  });

  it('reaches different endings from the choices made, and offers only what the relationship allows', async () => {
    const play = async (first: number, second: number) => {
      const host = await story();
      advance(host); advance(host); advance(host);
      expect(choose(host, first)).toEqual(accepted);
      advance(host);
      expect(choose(host, second)).toEqual(accepted);
      advance(host);
      const { ending, relationships } = view(host);
      host.dispose();
      return { ending: ending.id, relationships };
    };
    expect((await play(0, 0)).ending).toBe('mika');
    expect((await play(1, 1)).ending).toBe('ren');
    expect((await play(2, 1)).ending).toBe('alone');
    // Ren's option needs two points, which only sitting with Ren gives, so here there is no choice 2.
    const host = await story();
    advance(host); advance(host); advance(host);
    choose(host, 0);
    advance(host);
    expect(view(host).choices.map((choice: { label: string }) => choice.label)).toHaveLength(2);
    expect(choose(host, 2)).toEqual(rejected('INVALID_CHOICE'));
    host.dispose();
  });

  it('saves and reloads part-way through a conversation, keeping relationships and history', async () => {
    const host = await story();
    advance(host); advance(host); advance(host);
    choose(host, 1);
    const save = JSON.parse(JSON.stringify(host.checkpoint()));
    const before = view(host);
    advance(host);
    choose(host, 0);
    await host.restore(save);
    expect(view(host)).toEqual(before);
    expect(view(host).relationships.find((entry: { id: string }) => entry.id === 'ren').points).toBe(2);
    host.dispose();
  });

  it('skips only what has been read, and fast-forward stops at the next choice', async () => {
    const host = await story();
    act(host.simulation, { type: 'StorySkip', actor: 'player' });
    expect(view(host).node).toBe('arrive');
    act(host.simulation, { type: 'StorySkip', actor: 'player', unread: true });
    expect(view(host).node).toBe('first-choice');
    expect(view(host).history.map((entry: { speaker: string | null }) => entry.speaker)).toEqual([null, 'Mika', 'Ren', null]);

    // A later node has been read if an earlier run of this save saw it.
    choose(host, 2);
    act(host.simulation, { type: 'StorySkip', actor: 'player' });
    expect(view(host).node).toBe('to-go');
    host.dispose();
  });

  it('fails before play on a story that leads nowhere', async () => {
    const data = await load('dating-route');
    const check = (change: (story: any, scene: any) => void) => () => {
      const content = structuredClone(data.content) as any;
      const scene = structuredClone(data.scene);
      change(content.story, scene);
      validateWorldData({ project: data.project, scene, manifest: data.manifest, artProfiles: Object.fromEntries(data.artProfiles.map((profile) => [profile.id, profile])), content });
    };
    expect(check((story) => { story.nodes.arrive.next = 'ghost'; })).toThrow(/unknown node ghost/);
    expect(check((story) => { story.nodes['first-choice'].choices[0].effects[0].character = 'ghost'; })).toThrow(/unknown character ghost/);
    expect(check((story) => { story.nodes['end-mika'].ending = 'ghost'; })).toThrow(/unknown ending ghost/);
    expect(check((story) => { story.characters[0].portraits.neutral = 'clip.idle'; })).toThrow(/not an image/);
    expect(check((story) => { delete story.nodes['end-alone'].ending; })).toThrow(/leads nowhere/);
    expect(check((_, scene) => { scene.staticBoxes.push({ id: 'floor', center: [0, 0, 0], halfExtents: [1, 1, 1] }); })).toThrow(/cannot have boxes/);
    expect(check((_, scene) => { scene.entities[0].components.transform = { position: [0, 0, 0], yaw: 0 }; })).toThrow(/in space/);
  });
});

describe('decorating', () => {
  const room = async () => createSimulation(await load('cozy-room'), 1);
  const money = (sim: Simulation) => sim.world.get<Inventory>('player', 'inventory')!.money;
  const place = (sim: Simulation, furnishing: string, x: number, z: number, rotation = 0) => act(sim, { type: 'PlaceObject', actor: 'player', furnishing, x, z, rotation });

  it('a placed thing blocks walking and routes, and undo clears both', async () => {
    const sim = await room();
    const blocked = () => sim.navigation!.findPath([0, 3], [0, -1]);
    const free = blocked()!.length;
    // A row across the room, wide enough that a route has to go around.
    expect(place(sim, 'sofa', 0, 1)).toEqual(accepted);
    const around = blocked()!;
    expect(around.length).toBeGreaterThan(free);
    expect(act(sim, { type: 'UndoPlacement', actor: 'player' })).toEqual(accepted);
    expect(blocked()!.length).toBe(free);
    sim.physics?.dispose();
  });

  it('snaps to the grid, and a quarter turn swaps the footprint', async () => {
    const sim = await room();
    expect(place(sim, 'sofa', -1.12, -3.1, 1)).toEqual(accepted);
    const placed = pack(sim, 'gameplay.building').placed[0];
    expect([placed.x, placed.z]).toEqual([-1, -3]);
    // Turned, it covers x from -1.5 to -0.5. Unturned, it would reach to 0.
    expect(place(sim, 'lamp', -0.5, -3)).toEqual(rejected('OVERLAP'));
    expect(place(sim, 'lamp', 0, -3)).toEqual(accepted);
    sim.physics?.dispose();
  });

  it('refuses a turn that would hit something, and charges nothing for a refused placement', async () => {
    const sim = await room();
    expect(place(sim, 'sofa', 0, -1)).toEqual(accepted);
    expect(place(sim, 'lamp', 0, -2)).toEqual(accepted);
    const before = money(sim);
    expect(act(sim, { type: 'RotateObject', actor: 'player', id: 'placed-1' })).toEqual(rejected('OVERLAP'));
    expect(pack(sim, 'gameplay.building').placed[0].rotation).toBe(0);
    expect(place(sim, 'piano', -3, 2)).toEqual(rejected('NOT_ENOUGH_MONEY'));
    expect(place(sim, 'nothing', -3, 2)).toEqual(rejected('UNKNOWN_FURNISHING'));
    expect(money(sim)).toBe(before);
    sim.physics?.dispose();
  });

  it('a redo checks again, because the room may have changed since', async () => {
    const sim = await room();
    expect(place(sim, 'lamp', 1, 1)).toEqual(accepted);
    expect(act(sim, { type: 'UndoPlacement', actor: 'player' })).toEqual(accepted);
    (position(sim, 'player') as number[]).splice(0, 3, 1, 0.02, 1);
    expect(act(sim, { type: 'RedoPlacement', actor: 'player' })).toEqual(rejected('OVERLAP'));
    expect(pack(sim, 'gameplay.building').canRedo).toBe(true);
    sim.physics?.dispose();
  });

  it('restores the room from a save, including what blocks the way', async () => {
    const host = await WorldHost.create({ data: await load('cozy-room') });
    host.pause();
    expect(place(host.simulation, 'sofa', 0, 1)).toEqual(accepted);
    const route = host.simulation.navigation!.findPath([0, 3], [0, -1]);
    await host.restore(JSON.parse(JSON.stringify(host.checkpoint())));
    const sim = host.simulation;
    expect(pack(sim, 'gameplay.building').placed).toHaveLength(1);
    expect(session(sim).props!.placed.map((box) => box.id)).toEqual(['placed-1']);
    expect(sim.navigation!.findPath([0, 3], [0, -1])).toEqual(route);
    expect(place(sim, 'lamp', 0, 1)).toEqual(rejected('OVERLAP'));
    expect(act(sim, { type: 'UndoPlacement', actor: 'player' })).toEqual(accepted);
    expect(pack(sim, 'gameplay.building').placed).toHaveLength(0);
    host.dispose();
  });

  describe('an activity', () => {
    const start = async () => {
      const data = standAt(await load('cozy-room'), -2.4, -3.5);
      const sim = await createSimulation(data, 1);
      expect(act(sim, { type: 'Interact', actor: 'player', target: 'tea-table', verb: 'play' })).toEqual(accepted);
      return sim;
    };
    const current = (sim: Simulation) => pack(sim, 'gameplay.activities').current;
    const stop = (sim: Simulation) => act(sim, { type: 'ActivityAct', actor: 'player' });

    it('rewards stopping inside the window', async () => {
      const sim = await start();
      for (let i = 0; i < 200 && !current(sim).inWindow; i++) sim.step();
      expect(stop(sim)).toEqual(accepted);
      expect(current(sim)).toBeNull();
      expect(money(sim)).toBe(110);
      sim.physics?.dispose();
    });

    it('fails after the tries run out, with no reward', async () => {
      const sim = await start();
      for (let tries = 3; tries > 0; tries--) {
        for (let i = 0; i < 200 && current(sim).inWindow; i++) sim.step();
        expect(stop(sim)).toEqual(accepted);
      }
      expect(current(sim)).toBeNull();
      expect(money(sim)).toBe(100);
      expect(stop(sim)).toEqual(rejected('NOT_PLAYING'));
      sim.physics?.dispose();
    });

    it('fails when the time runs out', async () => {
      const sim = await start();
      sim.step(1801);
      expect(current(sim)).toBeNull();
      expect(sim.eventsSince(0).some((event) => event.type === 'activity.finished' && event.data['result'] === 'timeout')).toBe(true);
      sim.physics?.dispose();
    });
  });
});

describe('story pictures', () => {
  const bytes = (text: string) => new TextEncoder().encode(text);
  it('accepts plain pictures and refuses SVGs that could run anything', () => {
    expect(() => inspectImage('a.svg', bytes('<svg xmlns="x"><rect/></svg>'))).not.toThrow();
    expect(() => inspectImage('a.png', new Uint8Array([0x89, 0x50, 0x4e, 0x47]))).not.toThrow();
    expect(() => inspectImage('a.svg', bytes('<svg><script>x</script></svg>'))).toThrow(/scripts/);
    expect(() => inspectImage('a.svg', bytes('<svg xmlns="http://www.w3.org/2000/svg" xmlns:s="http://www.w3.org/2000/svg"><s:script>x</s:script></svg>'))).toThrow(/scripts/);
    expect(() => inspectImage('a.svg', bytes('<svg xmlns:s="http://www.w3.org/2000/svg"><s:foreignObject/></svg>'))).toThrow(/scripts/);
    expect(() => inspectImage('a.svg', bytes('<svg onload="x"/>'))).toThrow(/scripts/);
    expect(() => inspectImage('a.svg', bytes('<svg><a xlink:href="javascript:alert(1)"/></svg>'))).toThrow(/scripts or outside/);
    expect(() => inspectImage('a.svg', bytes('<!DOCTYPE svg [<!ENTITY x "y">]><svg/>'))).toThrow(/scripts/);
    expect(() => inspectImage('a.svg', bytes('<svg><image href="http://x/y.png"/></svg>'))).toThrow(/scripts or outside/);
    expect(() => inspectImage('a.txt', bytes('hello'))).toThrow(/not a PNG/);
  });
});
