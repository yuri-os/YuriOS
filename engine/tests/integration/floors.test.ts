import { resolve } from 'node:path';
import { beforeAll, describe, expect, it } from 'vitest';
import { WorldHost, validateWorldData, type WorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import { structureParts, structureRamps } from '@yuri3d/structures';
import type { SceneFile, Vec3 } from '@yuri3d/schema';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');

let base: WorldData;
beforeAll(async () => {
  base = await loadProject(FIXTURE, 'main');
});

const withScene = (change: (scene: SceneFile) => void): WorldData => {
  const scene = structuredClone(base.scene);
  change(scene);
  return validateWorldData({ project: base.project, scene, manifest: base.manifest, artProfiles: Object.fromEntries(base.artProfiles.map((profile) => [profile.id, profile])) });
};

const button = (id: string, position: Vec3, verbs: string[]) => ({
  id,
  components: { transform: { position, yaw: 0 }, prop: { halfExtents: [0.05, 0.1, 0.05], color: '#00e5ff' }, interactable: { label: 'Lift', verbs, range: 1.5, uses: 0 } },
});

/** A flight up to a floor 3 m high, and a lift from the ground to a floor 6 m up, west of the main scene. */
function floorsScene(scene: SceneFile, start: Vec3): void {
  scene.staticBoxes.push(
    { id: 'upper-floor', center: [-15, 2.9, 3.5], halfExtents: [2, 0.1, 2.5] },
    { id: 'lift-upper-floor', center: [-20, 5.9, 10], halfExtents: [1.2, 0.1, 1.2] },
  );
  scene.structures = {
    walls: [{ id: 'upper-rail', from: [-17, 6], to: [-17, 1], y: 3, height: 1 }],
    stairs: [{ id: 'flight', from: [-15, 0, 10], to: [-15, 3, 6], width: 1.2 }],
  };
  scene.entities.push(
    { id: 'lift-g-door', components: { transform: { position: [-20, 1.1, 11.05], yaw: 0 }, prop: { halfExtents: [1, 1.1, 0.05], color: '#7d8591' } } },
    { id: 'lift-u-door', components: { transform: { position: [-20, 7.1, 11.05], yaw: 0 }, prop: { halfExtents: [1, 1.1, 0.05], color: '#7d8591' } } },
    button('lift-g-call', [-18.8, 1.2, 11.2], ['call']),
    button('lift-u-call', [-18.8, 7.2, 11.2], ['call']),
    button('lift-g-panel', [-20.85, 1.2, 10], ['go to U']),
    button('lift-u-panel', [-20.85, 7.2, 10], ['go to G']),
  );
  scene.lifts = [{
    id: 'lift',
    halfExtents: [1, 1.2, 1],
    speed: 6,
    stops: [
      { id: 'g', label: 'G', car: [-20, 0, 10], door: 'lift-g-door', call: 'lift-g-call', panel: 'lift-g-panel' },
      { id: 'u', label: 'U', car: [-20, 6, 10], door: 'lift-u-door', call: 'lift-u-call', panel: 'lift-u-panel' },
    ],
  }];
  const player = scene.entities.find((entity) => entity.id === 'player')!;
  (player.components['transform'] as { position: Vec3 }).position = start;
}

describe('floors above the ground', () => {
  it('draws a flight as steps and gives it a ramp to walk on', () => {
    const structures = { walls: [], stairs: [{ id: 'flight', from: [0, 0, 0] as Vec3, to: [0, 3, -4] as Vec3, width: 1.2 }] };
    const part = structureParts(structures).find((each) => each.id === 'flight')!;
    expect(part.kind).toBe('stair');
    // 3 m in steps of about 17 cm, six faces of two triangles each.
    expect(part.groups[0]!.indices.length / 3).toBe(18 * 12);
    const [ramp] = structureRamps(structures);
    expect(ramp!.center[1]).toBeLessThan(1.5);
    expect(ramp!.halfExtents[0]).toBeCloseTo(2.5 + 0.12, 5);
  });

  it('stands a wall on its own floor', () => {
    const [wall] = structureParts({ walls: [{ id: 'w', from: [0, 0], to: [2, 0], y: 3, height: 1 }] });
    const ys = wall!.groups.flatMap((group) => group.positions.filter((_, i) => i % 3 === 1));
    expect(Math.min(...ys)).toBeCloseTo(3, 5);
    expect(Math.max(...ys)).toBeCloseTo(4, 5);
  });

  it('refuses a flight steeper than 45 degrees', () => {
    expect(() => withScene((scene) => {
      scene.structures = { walls: [], stairs: [{ id: 'ladder', from: [0, 0, 0], to: [0, 3, -1], width: 1 }] };
    })).toThrow(/no steeper than 45 degrees/);
  });

  it('carries the player up a flight of stairs to the floor above', async () => {
    const host = await WorldHost.create({ data: withScene((scene) => floorsScene(scene, [-15, 0.02, 11.5])), seed: 1 });
    host.pause();
    host.stepTicks(5);
    host.submit({ type: 'Move', actor: 'player', x: 0, z: -1 } as never);
    host.stepTicks(60 * 6);
    const [x, y, z] = host.simulation.world.get<{ position: Vec3 }>('player', 'transform')!.position;
    expect(y).toBeGreaterThan(2.9);
    expect(z).toBeLessThan(6);
    expect(Math.abs(x + 15)).toBeLessThan(0.6);
    host.dispose();
  }, 30_000);

  it('takes the player up in the lift, and keeps the doors shut while it travels', async () => {
    const host = await WorldHost.create({ data: withScene((scene) => floorsScene(scene, [-19.4, 0.02, 12.0])), seed: 1 });
    host.pause();
    const position = () => host.simulation.world.get<{ position: Vec3 }>('player', 'transform')!.position;
    const opened = (door: string) => host.simulation.world.get<{ opened?: boolean }>(door, 'prop')!.opened === true;
    host.stepTicks(5);
    host.submit({ type: 'Interact', actor: 'player', target: 'lift-g-call', verb: 'call' } as never);
    host.stepTicks(2);
    expect(opened('lift-g-door')).toBe(true);
    // Into the car, and the button for the floor above.
    host.submit({ type: 'Move', actor: 'player', x: 0, z: -1 } as never);
    host.stepTicks(80);
    host.submit({ type: 'Move', actor: 'player', x: 0, z: 0 } as never);
    host.stepTicks(10);
    const inCar = position();
    expect(inCar[2]).toBeLessThan(10.9);
    host.submit({ type: 'Interact', actor: 'player', target: 'lift-g-panel', verb: 'go to U' } as never);
    host.stepTicks(90);
    expect(opened('lift-g-door')).toBe(false);
    expect(position()[1]).toBeLessThan(0.5);
    host.stepTicks(60 * 4);
    const [x, y, z] = position();
    expect(y).toBeGreaterThan(5.9);
    expect(y).toBeLessThan(6.3);
    expect(Math.hypot(x - inCar[0], z - inCar[2])).toBeLessThan(0.1);
    expect(opened('lift-u-door')).toBe(true);
    const events = host.simulation.eventsSince(0).map((event) => event.type);
    expect(events).toEqual(expect.arrayContaining(['lift.departed', 'lift.arrived']));
    // Out on the upper floor: the doors close behind, and the ground floor's call brings the car down.
    host.submit({ type: 'Move', actor: 'player', x: 0, z: 1 } as never);
    host.stepTicks(80);
    host.submit({ type: 'Move', actor: 'player', x: 0, z: 0 } as never);
    host.stepTicks(60 * 10);
    expect(opened('lift-u-door')).toBe(false);
    host.dispose();
  }, 30_000);

  it('does not let a button be pressed from another floor', async () => {
    const host = await WorldHost.create({ data: withScene((scene) => floorsScene(scene, [-19.4, 0.02, 12.0])), seed: 1 });
    host.pause();
    host.stepTicks(5);
    host.submit({ type: 'Interact', actor: 'player', target: 'lift-u-call', verb: 'call' } as never);
    host.stepTicks(2);
    // The upper floor's button is straight above, 6 m up: out of reach, so the lift stays put.
    expect(host.simulation.world.get<{ phase: string }>('lift.lift', 'lift')!.phase).toBe('idle');
    expect(host.simulation.world.get<{ opened?: boolean }>('lift-u-door', 'prop')!.opened).not.toBe(true);
    host.dispose();
  }, 30_000);
});
