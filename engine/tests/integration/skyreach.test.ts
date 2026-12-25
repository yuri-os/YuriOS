import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { WorldHost, type WorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { SceneUnit, Vec3 } from '@yuri3d/schema';
import { LAKE_LEVEL, TRAIL } from '../../tools/skyreach-world.ts';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');
const unit = (JSON.parse(readFileSync(resolve(FIXTURE, 'scenes/skyreach.scene.json'), 'utf8')) as { units: SceneUnit[] }).units[0]!;

let data: WorldData;
let host: WorldHost;
beforeAll(async () => {
  data = await loadProject(FIXTURE, 'skyreach');
  host = await WorldHost.create({ data, seed: 1 });
  host.pause();
  host.stepTicks(30);
}, 120_000);
afterAll(() => host?.dispose());

const position = () => host.simulation.world.get<{ position: Vec3 }>('player', 'transform')!.position;

/** Walks in a straight line to a point, and fails if something is in the way. */
function walkTo(x: number, z: number): void {
  for (let tick = 0; tick < 60 * 60; tick += 5) {
    const [px, , pz] = position();
    const distance = Math.hypot(x - px, z - pz);
    if (distance < 0.25) break;
    const scale = Math.min(1, distance / 0.6) / distance;
    host.submit({ type: 'Move', actor: 'player', x: (x - px) * scale, z: (z - pz) * scale } as never);
    host.stepTicks(5);
  }
  host.submit({ type: 'Move', actor: 'player', x: 0, z: 0 } as never);
  host.stepTicks(5);
  expect(Math.hypot(x - position()[0], z - position()[2]), `the way to (${x}, ${z})`).toBeLessThan(0.6);
}

/** Goes to a point as a resident does: plans the way, then walks it. */
function goTo(name: string, to: Vec3): void {
  const legs = host.planMultiLevel(position(), to, { snapTarget: true });
  if (!legs) throw new Error(`No way to ${name} from (${position().map((v) => v.toFixed(2)).join(', ')})`);
  for (const leg of legs) {
    if (leg.kind === 'stair') {
      walkTo(leg.from[0], leg.from[2]);
      walkTo(leg.to[0], leg.to[2]);
      continue;
    }
    if (leg.kind !== 'walk') throw new Error(`Skyreach has no ${leg.kind}`);
    host.submit({ type: 'MoveTo', actor: 'player', x: leg.to[0], z: leg.to[1] } as never);
    for (let tick = 0; tick < 90 * 60; tick += 10) {
      host.stepTicks(10);
      if (!host.actorLocomotionState('player')!.goal) break;
    }
  }
  const [x, y, z] = position();
  expect(Math.hypot(x - to[0], z - to[2]), name).toBeLessThan(0.6);
  expect(Math.abs(y - to[1]), `${name}: height`).toBeLessThan(0.25);
}

describe('skyreach', () => {
  it('has one home, with the anchors every home has, under the cinematic profile', () => {
    expect(unit.id).toBe('skyreach');
    for (const name of ['bed', 'window', 'desk', 'seat', 'door']) expect(unit.anchors[name], name).toBeDefined();
    expect(data.artProfiles.find((profile) => profile.id === 'skyreach')!.cinematic).toBeDefined();
  });

  it('lets a resident reach every anchor from the grass, on foot', () => {
    for (const [name, at] of Object.entries(unit.anchors)) goTo(name, at as Vec3);
  }, 60_000);

  it('has a trail that can be walked from the terrace to the shore', () => {
    goTo('the porch', unit.anchors['porch']!);
    for (const [x, z] of TRAIL) walkTo(x, z);
    expect(position()[1]).toBeGreaterThan(LAKE_LEVEL);
    expect(position()[1]).toBeLessThan(LAKE_LEVEL + 4);
  }, 60_000);
});
