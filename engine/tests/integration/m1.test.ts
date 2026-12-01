import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { SaveError, WorldHost, createSimulation, type WorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { Interactable } from '@yuri3d/gameplay-interaction';
import type { Locomotion, Transform } from '@yuri3d/gameplay-locomotion';
import type { Simulation } from '@yuri3d/core';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');
const load = () => loadProject(FIXTURE, 'm1');
const newSim = async (data?: WorldData) => createSimulation(data ?? (await load()), 7);

const at = (sim: Simulation, id: string) => sim.world.get<Transform>(id, 'transform')!.position;
const uses = (sim: Simulation, id: string) => sim.world.get<Interactable>(id, 'interactable')!.uses;
const events = (sim: Simulation, type: string) => sim.eventsSince(0).filter((e) => e.type === type);
const queueItem = (kind: 'interact', target: string, verb: string) => ({ type: 'QueueAction', actor: 'player', action: { kind, target, verb } });

/** Steps until a condition holds, so tests state what must happen rather than how long it takes. */
function until(sim: Simulation, condition: () => boolean, maxTicks = 3600): void {
  for (let i = 0; i < maxTicks && !condition(); i++) sim.step();
  expect(condition()).toBe(true);
}

describe('interaction', () => {
  it('walks to an object through a doorway and uses it, from a queued action', async () => {
    const sim = await newSim();
    sim.submit({ ...queueItem('interact', 'lever', 'use'), requestId: 'q' });
    until(sim, () => uses(sim, 'lever') === 1);
    expect(sim.outcome('q')).toMatchObject({ status: 'accepted' });
    expect(events(sim, 'queue.completed')).toHaveLength(1);
    // It had to come in through the door, not through the wall.
    expect(at(sim, 'player')[2]).toBeLessThan(-4);
    sim.physics!.dispose();
  });

  it('uses the same object directly, under the same rules, in first person', async () => {
    const sim = await newSim();
    sim.submit({ type: 'SetCamera', camera: 'firstPerson' });
    sim.submit({ type: 'Interact', actor: 'player', target: 'lever', verb: 'use', requestId: 'far' });
    sim.step();
    expect(sim.outcome('far')).toMatchObject({ code: 'OUT_OF_RANGE' });
    expect(uses(sim, 'lever')).toBe(0);

    sim.submit({ type: 'Look', yaw: Math.PI, pitch: 0 }); // +Z is yaw 0, so this faces the room
    sim.submit({ type: 'Input', keys: ['forward'] });
    until(sim, () => at(sim, 'player')[2] < -7);
    sim.submit({ type: 'Input', keys: [] });
    sim.submit({ type: 'Look', yaw: Math.PI / 2, pitch: 0 }); // now toward +X, at the lever
    sim.submit({ type: 'Input', keys: ['forward'] });
    until(sim, () => at(sim, 'player')[0] > 1.2);
    sim.submit({ type: 'Input', keys: [] });
    sim.step(2);
    sim.submit({ type: 'Interact', actor: 'player', target: 'lever', verb: 'use', requestId: 'near' });
    sim.step();
    expect(sim.outcome('near')).toMatchObject({ status: 'accepted' });
    expect(uses(sim, 'lever')).toBe(1);
    expect(events(sim, 'interaction.completed')[0]!.data).toMatchObject({ actor: 'player', target: 'lever', verb: 'use' });
    sim.physics!.dispose();
  });

  it('refuses through a wall even when in range', async () => {
    const data = await load();
    const player = data.scene.entities.find((entity) => entity.id === 'player')!;
    (player.components['transform'] as Transform).position = [2.5, 0.02, -10.8]; // behind the back wall, about 2.5 m away
    (data.scene.entities.find((entity) => entity.id === 'lever')!.components['interactable'] as Interactable).range = 4;
    const sim = await newSim(data);
    sim.submit({ type: 'Interact', actor: 'player', target: 'lever', verb: 'use', requestId: 'r' });
    sim.step();
    expect(sim.outcome('r')).toMatchObject({ code: 'OBSTRUCTED' });
    sim.physics!.dispose();
  });

  it('rejects unknown targets and verbs before queueing them', async () => {
    const sim = await newSim();
    sim.submit({ ...queueItem('interact', 'ghost', 'use'), requestId: 'a' });
    sim.submit({ ...queueItem('interact', 'lever', 'dance'), requestId: 'b' });
    sim.step();
    expect(sim.outcome('a')).toMatchObject({ code: 'UNKNOWN_TARGET' });
    expect(sim.outcome('b')).toMatchObject({ code: 'UNKNOWN_VERB' });
    sim.physics!.dispose();
  });
});

describe('blocked paths fail cleanly', () => {
  it('reports a sealed object as unreachable and moves on to the next action', async () => {
    const sim = await newSim();
    sim.submit(queueItem('interact', 'sealed-chest', 'use'));
    sim.submit(queueItem('interact', 'lever', 'use'));
    until(sim, () => uses(sim, 'lever') === 1);
    expect(events(sim, 'queue.failed')[0]!.data).toMatchObject({ code: 'UNREACHABLE', target: 'sealed-chest' });
    expect(uses(sim, 'sealed-chest')).toBe(0);
    sim.physics!.dispose();
  });

  it('rejects a MoveTo into a sealed space, leaving the current walk alone', async () => {
    const sim = await newSim();
    sim.submit({ type: 'MoveTo', actor: 'player', x: 3, z: 3, requestId: 'ok' });
    sim.step(5);
    sim.submit({ type: 'MoveTo', actor: 'player', x: 10, z: -7.5, requestId: 'sealed' });
    sim.step();
    expect(sim.outcome('sealed')).toMatchObject({ code: 'NO_PATH' });
    expect(sim.world.get<Locomotion>('player', 'locomotion')!.goal).toEqual([3, 3]);
    sim.physics!.dispose();
  });

  it('gives up when another actor stands in the only way through', async () => {
    const data = await load();
    data.scene.staticBoxes.push(
      { id: 'corridor-a', center: [0, 1, 6], halfExtents: [29, 1, 0.2] },
      { id: 'corridor-b', center: [0, 1, 7.3], halfExtents: [29, 1, 0.2] },
      { id: 'end-a', center: [29.5, 1, 6.65], halfExtents: [0.5, 1, 30] },
    );
    const player = data.scene.entities.find((entity) => entity.id === 'player')!;
    (player.components['transform'] as Transform).position = [-2, 0.02, 6.65];
    const npc = data.scene.entities.find((entity) => entity.id === 'npc-darkness')!;
    (npc.components['transform'] as Transform).position = [0, 0.02, 6.65];
    const sim = await newSim(data);
    sim.submit({ type: 'QueueAction', actor: 'player', action: { kind: 'moveTo', x: 3, z: 6.65 } });
    until(sim, () => events(sim, 'queue.failed').length === 1, 1200);
    expect(events(sim, 'queue.failed')[0]!.data).toMatchObject({ code: 'BLOCKED' });
    sim.physics!.dispose();
  });
});

describe('action queue', () => {
  it('runs in order, and can be reordered and cancelled', async () => {
    const sim = await newSim();
    const ids: string[] = [];
    for (const [x, z] of [[1, 1], [2, 2], [3, 3]] as const) {
      const requestId = `m${x}`;
      sim.submit({ type: 'QueueAction', actor: 'player', action: { kind: 'moveTo', x, z }, requestId });
      sim.step();
      ids.push((sim.outcome(requestId) as { actionId: string }).actionId);
    }
    sim.submit({ type: 'ReorderAction', actor: 'player', actionId: ids[2]!, index: 0 });
    sim.submit({ type: 'CancelAction', actor: 'player', actionId: ids[1]! });
    until(sim, () => events(sim, 'queue.completed').length === 2);
    expect(events(sim, 'queue.completed').map((e) => e.data['actionId'])).toEqual([ids[2], ids[0]]);
    expect(events(sim, 'queue.cancelled').map((e) => e.data['actionId'])).toEqual([ids[1]]);
    const [x, , z] = at(sim, 'player');
    expect(Math.hypot(x - 1, z - 1)).toBeLessThan(0.15);
    sim.physics!.dispose();
  });

  it('refuses to grow without limit', async () => {
    const sim = await newSim();
    for (let i = 0; i < 17; i++) sim.submit({ type: 'QueueAction', actor: 'player', action: { kind: 'moveTo', x: 1, z: 1 }, requestId: `r${i}` });
    sim.step();
    expect(sim.outcome('r15')).toMatchObject({ status: 'accepted' });
    expect(sim.outcome('r16')).toMatchObject({ code: 'QUEUE_FULL' });
    sim.physics!.dispose();
  });
});

describe('dialogue', () => {
  it('starts from an interaction and follows choices to the end', async () => {
    const sim = await newSim();
    sim.submit(queueItem('interact', 'npc-darkness', 'talk'));
    until(sim, () => events(sim, 'dialogue.started').length === 1);
    expect(sim.world.get('player', 'conversation')).toEqual({ partner: 'npc-darkness', node: 'hello' });

    sim.submit({ type: 'ChooseDialogue', actor: 'player', choice: 9, requestId: 'bad' });
    sim.submit({ type: 'ChooseDialogue', actor: 'player', choice: 0 });
    sim.step();
    expect(sim.outcome('bad')).toMatchObject({ code: 'INVALID_CHOICE' });
    expect(sim.world.get('player', 'conversation')).toEqual({ partner: 'npc-darkness', node: 'lever' });
    sim.submit({ type: 'ChooseDialogue', actor: 'player', choice: 0 });
    sim.step();
    expect(sim.world.get('player', 'conversation')).toBeNull();
    expect(events(sim, 'dialogue.ended')[0]!.data).toMatchObject({ reason: 'finished' });
    sim.physics!.dispose();
  });

  it('ends when the actor walks away', async () => {
    const sim = await newSim();
    sim.submit(queueItem('interact', 'npc-darkness', 'talk'));
    until(sim, () => events(sim, 'dialogue.started').length === 1);
    sim.submit({ type: 'MoveTo', actor: 'player', x: -8, z: 8 });
    until(sim, () => events(sim, 'dialogue.ended').length === 1);
    expect(events(sim, 'dialogue.ended')[0]!.data).toMatchObject({ reason: 'left' });
    sim.physics!.dispose();
  });
});

describe('switching cameras', () => {
  const control = (sim: Simulation) => sim.world.get<{ camera: string; keys: string[]; lookYaw: number; controlled: string }>('_control', 'control')!;

  it('cancels queued walking and clears held input when taking direct control', async () => {
    const sim = await newSim();
    sim.submit(queueItem('interact', 'lever', 'use'));
    sim.step(60);
    expect(sim.world.get<Locomotion>('player', 'locomotion')!.goal).not.toBeNull();
    sim.submit({ type: 'SetCamera', camera: 'firstPerson' });
    sim.step(2);
    const locomotion = sim.world.get<Locomotion>('player', 'locomotion')!;
    expect(locomotion.goal).toBeNull();
    expect(events(sim, 'queue.cancelled')).toHaveLength(1);
    expect(control(sim).lookYaw).toBeCloseTo(sim.world.get<Transform>('player', 'transform')!.yaw, 1);
    sim.step(60);
    expect(locomotion.mode).toBe('idle');
    expect(uses(sim, 'lever')).toBe(0);
    sim.physics!.dispose();
  });

  it('stops a held key from walking on after leaving first person', async () => {
    const sim = await newSim();
    sim.submit({ type: 'SetCamera', camera: 'firstPerson' });
    sim.submit({ type: 'Input', keys: ['forward'] });
    sim.step(30);
    sim.submit({ type: 'SetCamera', camera: 'lifeSim' });
    sim.step(5);
    const stopped = [...at(sim, 'player')];
    sim.step(60);
    expect(at(sim, 'player')[2]).toBeCloseTo(stopped[2]!, 3);
    expect(control(sim).keys).toEqual([]);
    sim.physics!.dispose();
  });

  it('keeps identity, position, interaction counts and conversation across a switch', async () => {
    const sim = await newSim();
    sim.submit(queueItem('interact', 'npc-darkness', 'talk'));
    until(sim, () => events(sim, 'dialogue.started').length === 1);
    const before = [...at(sim, 'player')];
    sim.submit({ type: 'SetCamera', camera: 'firstPerson' });
    sim.step(2);
    sim.submit({ type: 'SetCamera', camera: 'lifeSim' });
    sim.step(2);
    expect(control(sim).controlled).toBe('player');
    expect(at(sim, 'player')[0]).toBeCloseTo(before[0]!, 2);
    expect(uses(sim, 'npc-darkness')).toBe(1);
    expect(sim.world.get('player', 'conversation')).toEqual({ partner: 'npc-darkness', node: 'hello' });
    sim.physics!.dispose();
  });

  it('ignores movement keys in life-sim, where they belong to the camera', async () => {
    const sim = await newSim();
    sim.submit({ type: 'Input', keys: ['forward'] });
    sim.step(60);
    expect(sim.world.get<Locomotion>('player', 'locomotion')!.mode).toBe('idle');
    sim.physics!.dispose();
  });

  it('selects another actor, whose queue then takes commands', async () => {
    const sim = await newSim();
    sim.submit({ type: 'SelectActor', actor: 'npc-darkness' });
    sim.submit({ type: 'SelectActor', actor: 'lever', requestId: 'bad' });
    sim.step();
    expect(control(sim).controlled).toBe('npc-darkness');
    expect(sim.outcome('bad')).toMatchObject({ code: 'UNKNOWN_ACTOR' });
    sim.physics!.dispose();
  });
});

describe('swapping a VRM', () => {
  it('changes no gameplay', async () => {
    const run = async (asset: string) => {
      const data = await load();
      for (const entity of data.scene.entities) {
        if (entity.components['avatar']) entity.components['avatar'] = { asset };
        // Capsules are authored here, because a default capsule follows the model's measured height.
        if (entity.components['avatar']) entity.components['capsule'] = { radius: 0.25, height: 1.5 };
      }
      const sim = await createSimulation(data, 5);
      sim.submit(queueItem('interact', 'lever', 'use'));
      sim.submit(queueItem('interact', 'npc-darkness', 'talk'));
      sim.step(1500);
      const state = sim.serialize();
      for (const entity of Object.values(state.entities)) delete entity['avatar'];
      sim.physics!.dispose();
      return { state: JSON.stringify(state), events: JSON.stringify(sim.eventsSince(0)) };
    };
    const a = await run('vrm.victoria');
    const b = await run('vrm.seed-san');
    expect(a.state).toBe(b.state);
    expect(a.events).toBe(b.events);
    expect(a.events).toContain('dialogue.started');
  });
});

describe('saves', () => {
  const started = async () => {
    const host = await WorldHost.create({ data: await load(), seed: 9 });
    host.pause();
    host.submit({ type: 'SetCamera', camera: 'lifeSim' });
    host.submit(queueItem('interact', 'lever', 'use'));
    host.submit(queueItem('interact', 'npc-darkness', 'talk'));
    host.stepTicks(200);
    return host;
  };
  const stable = (host: WorldHost) => JSON.stringify(host.simulation.serialize());

  it('continues exactly as an uninterrupted run would', async () => {
    const host = await started();
    const save = JSON.parse(JSON.stringify(host.checkpoint()));
    host.stepTicks(1200);
    const uninterrupted = stable(host);
    await host.restore(save);
    expect(host.tick).toBe(save.tick);
    host.stepTicks(1200);
    expect(stable(host)).toBe(uninterrupted);
    host.dispose();
  });

  it('keeps camera mode, selection, queue and conversation', async () => {
    const host = await started();
    host.submit({ type: 'SetCamera', camera: 'firstPerson' });
    host.submit({ type: 'Look', yaw: 1, pitch: 0.5 });
    host.stepTicks(1);
    const save = host.checkpoint();
    host.submit({ type: 'SetCamera', camera: 'lifeSim' });
    host.submit({ type: 'Look', yaw: 2, pitch: 0 });
    host.stepTicks(1);
    await host.restore(save);
    expect(host.snapshot().session).toMatchObject({ camera: 'firstPerson', controlled: 'player', lookYaw: 1, lookPitch: 0.5 });
    host.dispose();
  });

  it('refuses a bad save and leaves the running world alone', async () => {
    const host = await started();
    const good = host.checkpoint();
    const tick = host.tick;
    const before = stable(host);
    const attempts: [unknown, string][] = [
      ['nonsense', 'INVALID_SAVE'],
      [{ ...good, formatVersion: 99 }, 'FUTURE_SAVE'],
      [{ ...good, projectId: 'other' }, 'WRONG_PROJECT'],
      [{ ...good, sceneId: 'other' }, 'WRONG_SCENE'],
      [{ ...good, packages: { ...good.packages, 'gameplay.control': '9.0.0' } }, 'PACKAGE_MISMATCH'],
      [{ ...good, entities: { ...good.entities, player: { mystery: 1 } } }, 'INVALID_SAVE'],
    ];
    for (const [save, code] of attempts) {
      const error = await host.restore(save).catch((failure: unknown) => failure);
      expect(error).toBeInstanceOf(SaveError);
      expect((error as SaveError).code).toBe(code);
    }
    expect(host.tick).toBe(tick);
    expect(stable(host)).toBe(before);
    host.stepTicks(1);
    host.dispose();
  });
});

describe('views', () => {
  it('may send gameplay commands, but not move actors directly', async () => {
    const host = await WorldHost.create({ data: await load() });
    host.pause();
    const messages: { type: string; code?: string }[] = [];
    const view = host.attachView((message) => messages.push(message));
    view.receive({ type: 'command', command: { type: 'MoveTo', actor: 'npc-darkness', x: 0, z: 0 } });
    expect(messages.at(-1)).toMatchObject({ type: 'error', code: 'COMMAND_NOT_ALLOWED' });
    view.receive({ type: 'command', command: { type: 'SetCamera', camera: 'firstPerson' } });
    host.stepTicks(1);
    expect(host.snapshot().session?.camera).toBe('firstPerson');
    host.dispose();
  });

  it('reports what the controlled actor can do right now', async () => {
    const data = await load();
    (data.scene.entities.find((entity) => entity.id === 'player')!.components['transform'] as Transform).position = [2.5, 0.02, 1.5];
    const host = await WorldHost.create({ data });
    host.pause();
    host.stepTicks(1);
    expect(host.snapshot().session?.available).toEqual([{ target: 'npc-darkness', label: 'Darkness', verbs: ['talk'] }]);
    host.dispose();
  });
});

describe('another actor in the way', () => {
  it('steps back and walks around them when there is room', async () => {
    const data = await load();
    const player = data.scene.entities.find((entity) => entity.id === 'player')!;
    (player.components['transform'] as Transform).position = [-2, 0.02, 6.65];
    const npc = data.scene.entities.find((entity) => entity.id === 'npc-darkness')!;
    (npc.components['transform'] as Transform).position = [0, 0.02, 6.65];
    const sim = await newSim(data);
    sim.submit({ type: 'QueueAction', actor: 'player', action: { kind: 'moveTo', x: 3, z: 6.65 } });
    until(sim, () => events(sim, 'queue.completed').length === 1, 1200);
    expect(events(sim, 'queue.failed')).toHaveLength(0);
    expect(Math.hypot(at(sim, 'player')[0] - 3, at(sim, 'player')[2] - 6.65)).toBeLessThan(0.3);
    sim.physics!.dispose();
  });
});
