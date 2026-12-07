import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { WorldHost, createSimulation, validateWorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import { SnapshotBuffer } from '@yuri3d/runtime/view';
import type { Transform } from '@yuri3d/gameplay-locomotion';
import type { WorldSnapshot } from '@yuri3d/schema';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');

const position = (sim: { world: { get<T>(id: string, c: string): T | undefined } }, id: string) =>
  sim.world.get<Transform>(id, 'transform')!.position;

describe('project validation', () => {
  it('loads every fixture scene', async () => {
    for (const scene of ['main', 'vrm1', 'scale', 'trio', 'm1']) {
      expect((await loadProject(FIXTURE, scene)).scene.id).toBe(scene);
    }
  });

  it('fails before play on broken references', async () => {
    const good = await loadProject(FIXTURE);
    const withScene = (change: (scene: any) => void) => {
      const scene = structuredClone(good.scene);
      change(scene);
      return () => validateWorldData({ project: good.project, scene, manifest: good.manifest });
    };
    expect(withScene((s) => { s.entities[0].components.avatar.asset = 'vrm.ghost'; })).toThrow(/unknown asset/);
    expect(withScene((s) => { s.entities[0].components.avatar.asset = 'clip.idle'; })).toThrow(/not a VRM/);
    expect(withScene((s) => { s.controlled = 'ghost'; })).toThrow(/unknown entity/);
    expect(withScene((s) => { s.entities.push(s.entities[0]); })).toThrow(/duplicate entity/);
    expect(withScene((s) => { s.schemaVersion = 99; })).toThrow(/This scene is in format 99, from a newer version of the engine/);
    expect(withScene((s) => { s.schemaVersion = 0; })).toThrow(/Invalid scene/);
    await expect(loadProject(FIXTURE, 'ghost')).rejects.toThrow(/no scene named/);
  });

  it('rejects an unknown component', async () => {
    const data = await loadProject(FIXTURE);
    data.scene.entities[0]!.components['mystery'] = {};
    await expect(createSimulation(data, 1)).rejects.toThrow(/unknown component/);
  });
});

describe('locomotion', () => {
  it('derives the capsule from import metrics, without parsing a VRM', async () => {
    const data = await loadProject(FIXTURE);
    const sim = await createSimulation(data, 1);
    const asset = data.manifest.assets.find((a) => a.id === 'vrm.victoria')!;
    const capsule = sim.world.get<{ height: number }>('player', 'capsule')!;
    expect(capsule.height).toBeCloseTo(asset.character!.eyeHeight * 1.08);
    sim.physics!.dispose();
  });

  it('walks at its configured speed', async () => {
    const sim = await createSimulation(await loadProject(FIXTURE), 1);
    sim.submit({ type: 'Move', actor: 'player', x: 0, z: 1 });
    sim.step(120);
    expect(position(sim, 'player')[2]).toBeCloseTo(2.8, 1);
    expect(sim.world.get<{ mode: string }>('player', 'locomotion')!.mode).toBe('walk');
    sim.physics!.dispose();
  });

  it('falls after walking off a ledge, then lands', async () => {
    const data = await loadProject(FIXTURE, 'vrm1');
    data.scene.staticBoxes = [
      { id: 'lower', center: [0, -3.5, 0], halfExtents: [30, 0.5, 30] },
      { id: 'ledge', center: [0, -0.5, 0], halfExtents: [2, 0.5, 2] },
    ];
    const sim = await createSimulation(data, 1);
    sim.submit({ type: 'Move', actor: 'player', x: 1, z: 0 });
    sim.step(60);
    sim.submit({ type: 'Stop', actor: 'player' });
    sim.step(30);
    expect(position(sim, 'player')[1]).toBeGreaterThan(-0.05);
    sim.submit({ type: 'Move', actor: 'player', x: 1, z: 0 });
    sim.step(180);
    expect(position(sim, 'player')[1]).toBeCloseTo(-3, 1);
    expect(sim.world.get<{ grounded: boolean }>('player', 'locomotion')!.grounded).toBe(true);
    sim.physics!.dispose();
  });

  it('reaches a MoveTo goal and reports completion', async () => {
    const sim = await createSimulation(await loadProject(FIXTURE), 1);
    sim.submit({ type: 'MoveTo', actor: 'player', x: 0, z: 2, requestId: 'go' });
    sim.step(240);
    expect(sim.outcome('go')).toMatchObject({ status: 'accepted' });
    const [x, , z] = position(sim, 'player');
    expect(Math.hypot(x, z - 2)).toBeLessThan(0.15);
    expect(sim.eventsSince(0).some((e) => e.type === 'action.completed')).toBe(true);
    sim.physics!.dispose();
  });

  it('walks around a wall instead of into it', async () => {
    const sim = await createSimulation(await loadProject(FIXTURE), 1);
    sim.submit({ type: 'MoveTo', actor: 'player', x: 0, z: -10, requestId: 'go' });
    sim.step(1200);
    expect(sim.outcome('go')).toMatchObject({ status: 'accepted' });
    const [x, , z] = position(sim, 'player');
    expect(Math.hypot(x, z + 10)).toBeLessThan(0.15);
    expect(sim.eventsSince(0).some((e) => e.type === 'action.blocked')).toBe(false);
    sim.physics!.dispose();
  });

  it('rejects commands for unknown actors and out-of-range input', async () => {
    const sim = await createSimulation(await loadProject(FIXTURE), 1);
    sim.submit({ type: 'Move', actor: 'ghost', x: 1, z: 0, requestId: 'a' });
    sim.submit({ type: 'Move', actor: 'player', x: 5, z: 0, requestId: 'b' });
    sim.step();
    expect(sim.outcome('a')).toMatchObject({ code: 'UNKNOWN_ACTOR' });
    expect(sim.outcome('b')).toMatchObject({ code: 'INVALID_COMMAND' });
    sim.physics!.dispose();
  });

  it('cancels a queued goal when direct movement takes over', async () => {
    const sim = await createSimulation(await loadProject(FIXTURE), 1);
    // South-east of the player, clear of the couch and the house placed in the main scene: (5, 0) is inside the house.
    sim.submit({ type: 'MoveTo', actor: 'player', x: 4, z: 4 });
    sim.step(10);
    sim.submit({ type: 'Move', actor: 'player', x: -1, z: 0 });
    sim.step(30);
    expect(sim.eventsSince(0).some((e) => e.type === 'action.cancelled')).toBe(true);
    expect(position(sim, 'player')[0]).toBeLessThan(0.4);
    sim.physics!.dispose();
  });
});

describe('determinism', () => {
  const run = async (seed: number) => {
    const sim = await createSimulation(await loadProject(FIXTURE, 'scale'), seed);
    sim.step(120);
    sim.submit({ type: 'MoveTo', actor: 'player', x: 3, z: 3 });
    sim.step(480);
    const state = JSON.stringify(sim.serialize());
    sim.physics!.dispose();
    return state;
  };

  it('repeats exactly from the same seed and commands', async () => {
    expect(await run(11)).toBe(await run(11));
  });

  it('differs with a different seed', async () => {
    expect(await run(11)).not.toBe(await run(12));
  });
});

describe('WorldHost', () => {
  it('sends a new view the current state, however long the world has been running', async () => {
    const host = await WorldHost.create({ data: await loadProject(FIXTURE) });
    host.pause();
    host.stepTicks(100);
    const messages: unknown[] = [];
    host.attachView((m) => messages.push(m));
    expect(messages[0]).toMatchObject({ type: 'welcome', snapshot: { tick: 100 } });
    host.dispose();
  });

  it('runs the same with and without views, and reports invalid view messages', async () => {
    const host = await WorldHost.create({ data: await loadProject(FIXTURE) });
    const view = host.attachView(() => {});
    view.receive({ type: 'input', keys: ['nope'] });
    view.receive(null);
    expect(host.protocolErrors).toBe(2);
    view.detach();
    host.advance(1000);
    expect(host.tick).toBeGreaterThan(0);
    host.dispose();
  });

  it('maps keyboard input to movement only when it changes', async () => {
    const host = await WorldHost.create({ data: await loadProject(FIXTURE) });
    host.pause();
    host.applyKeys(['forward']);
    host.applyKeys(['forward']);
    host.stepTicks(60);
    const moved = position(host.simulation, 'player')[2];
    expect(moved).toBeLessThan(-1);
    expect(host.eventsSince(0).filter((e) => e.type === 'command.outcome')).toHaveLength(1);
    host.applyKeys([]);
    host.stepTicks(1);
    const stopped = position(host.simulation, 'player')[2];
    host.stepTicks(30);
    expect(position(host.simulation, 'player')[2]).toBeCloseTo(stopped, 2);
    host.dispose();
  });

  it('rejects a capture with no view, and when the view leaves mid-capture', async () => {
    const host = await WorldHost.create({ data: await loadProject(FIXTURE) });
    await expect(host.capture()).rejects.toThrow(/NO_VIEW/);
    const view = host.attachView(() => {});
    const pending = host.capture();
    view.detach();
    await expect(pending).rejects.toThrow(/NO_VIEW/);
    host.dispose();
  });

  it('refuses to step a running world, and reset restores the fixture', async () => {
    const host = await WorldHost.create({ data: await loadProject(FIXTURE) });
    expect(() => host.stepTicks(1)).toThrow(/Pause/);
    host.pause();
    host.applyKeys(['back']);
    host.stepTicks(30);
    await host.reset();
    expect(host.tick).toBe(0);
    expect(position(host.simulation, 'player')[2]).toBeCloseTo(0);
    host.dispose();
  });
});

describe('SnapshotBuffer', () => {
  const snapshot = (tick: number, x: number, yaw = 0): WorldSnapshot => ({
    tick,
    actors: [{ id: 'a', position: [x, 0, 0], yaw, speed: 1, mode: 'walk', grounded: true, avatar: null }],
  });

  it('interpolates between snapshots at the delayed render time', () => {
    const buffer = new SnapshotBuffer(10, 20);
    buffer.push(snapshot(0, 0), 0);
    buffer.push(snapshot(10, 10), 100);
    // At 100 ms the estimate is tick 10; a 20 ms delay renders tick 8.
    expect(buffer.sample(100)[0]!.position[0]).toBeCloseTo(8, 0);
  });

  it('brakes along the observed motion and stops the gait when updates stop', () => {
    const buffer = new SnapshotBuffer(10, 20);
    buffer.push(snapshot(0, 0), 0);
    buffer.push(snapshot(2, -0.02), 20); // moving along -X despite facing +Z
    const late = buffer.sample(90)[0]!;
    expect(late.position[0]).toBeLessThan(-0.02);
    expect(late.speed).toBeGreaterThan(0);
    expect(late.speed).toBeLessThan(1);
    const stopped = buffer.sample(5000)[0]!;
    expect(stopped.position[0]).toBeCloseTo(-0.095);
    expect(stopped).toMatchObject({ mode: 'idle', speed: 0 });
    expect(buffer.latest()!.actors[0]!.position[0]).toBe(-0.02);
  });

  it('rejoins a live walk smoothly after a multi-second gap, including coalesced updates', () => {
    const buffer = new SnapshotBuffer(10, 70);
    buffer.push(snapshot(0, 0), 0);
    buffer.push(snapshot(2, 0.02), 20);
    const held = buffer.sample(2020)[0]!.position[0];
    buffer.push(snapshot(202, 2.02), 2020);
    buffer.push(snapshot(202, 2.02), 2021); // a presentation update on the same tick
    expect(buffer.sample(2021)[0]!.position[0]).toBeCloseTo(held, 1);
    let last = held;
    for (let time = 2040; time <= 2700; time += 20) {
      buffer.push(snapshot(time / 10, time / 1000), time);
      const x = buffer.sample(time)[0]!.position[0];
      expect(x).toBeGreaterThan(last);
      expect(x - last).toBeLessThan(0.25);
      last = x;
    }
    expect(last).toBeCloseTo(2.63);
  });

  it('keeps stopped actors and actors without a motion history in place', () => {
    const buffer = new SnapshotBuffer(10, 0);
    buffer.push(snapshot(0, 1), 0);
    expect(buffer.sample(300)[0]).toMatchObject({ position: [1, 0, 0], mode: 'idle', speed: 0 });
    const stopped = snapshot(2, 1);
    Object.assign(stopped.actors[0]!, { mode: 'idle', speed: 0 });
    buffer.push(stopped, 20);
    expect(buffer.sample(500)[0]).toEqual(stopped.actors[0]);
  });

  it('keeps a deliberate relocation out of prediction and recovery', () => {
    const buffer = new SnapshotBuffer(10, 70);
    buffer.push(snapshot(0, 0), 0);
    buffer.push(snapshot(2, 0.02), 20);
    buffer.sample(1000);
    const arrived = snapshot(100, 8);
    arrived.actors[0]!.teleportSeq = 1;
    buffer.push(arrived, 1000);
    expect(buffer.sample(1000)[0]!.position[0]).toBe(8);
    expect(buffer.sample(1200)[0]!).toMatchObject({ position: [8, 0, 0], speed: 0 });
  });

  it('turns the short way around', () => {
    const buffer = new SnapshotBuffer(10, 0);
    buffer.push(snapshot(0, 0, 3), 0);
    buffer.push(snapshot(10, 0, -3), 100);
    const yaw = buffer.sample(50)[0]!.yaw;
    expect(Math.abs(yaw)).toBeGreaterThan(3);
  });

  it('starts over when a reset moves the tick backward', () => {
    const buffer = new SnapshotBuffer(10, 0);
    buffer.push(snapshot(500, 5), 0);
    buffer.push(snapshot(2, 0), 10);
    expect(buffer.latest()!.tick).toBe(2);
    expect(buffer.sample(10)[0]!.position[0]).toBe(0);
  });
});
