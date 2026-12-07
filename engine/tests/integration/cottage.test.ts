import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { WorldHost, type WorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { SceneUnit, Vec3 } from '@yuri3d/schema';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');
const scene = JSON.parse(readFileSync(resolve(FIXTURE, 'scenes/cottage.scene.json'), 'utf8')) as { units: SceneUnit[]; structures: { stairs: { id: string; from: Vec3; to: Vec3 }[] } };
const unit = scene.units[0]!;
const anchor = (name: string): Vec3 => unit.anchors[name]!;
const FLOOR = anchor('bed')[1];

let data: WorldData;
beforeAll(async () => {
  data = await loadProject(FIXTURE, 'cottage');
}, 120_000);

let host: WorldHost | null = null;
afterAll(() => host?.dispose());

const position = () => host!.simulation.world.get<{ position: Vec3 }>('player', 'transform')!.position;

/** Walks the player in a straight line to a point, and fails if it gets stuck. */
function walkTo(x: number, z: number, seconds = 25): void {
  for (let tick = 0; tick < seconds * 60; tick += 5) {
    const [px, , pz] = position();
    const dx = x - px;
    const dz = z - pz;
    const distance = Math.hypot(dx, dz);
    if (distance < 0.25) {
      host!.submit({ type: 'Move', actor: 'player', x: 0, z: 0 } as never);
      host!.stepTicks(10);
      return;
    }
    const scale = Math.min(1, distance / 0.6) / distance;
    host!.submit({ type: 'Move', actor: 'player', x: dx * scale, z: dz * scale } as never);
    host!.stepTicks(5);
  }
  const [px, py, pz] = position();
  throw new Error(`Stuck on the way to (${x}, ${z}) at (${px.toFixed(2)}, ${py.toFixed(2)}, ${pz.toFixed(2)})`);
}

/** Goes to a point as a resident does: plans across the ground, steps and floors, then walks each leg. */
function goTo(to: Vec3): void {
  const legs = host!.planMultiLevel(position(), to, { snapTarget: true });
  if (!legs) throw new Error(`No way from (${position().map((v) => v.toFixed(2)).join(', ')}) to (${to.join(', ')})`);
  for (const leg of legs) {
    if (leg.kind === 'walk') {
      host!.submit({ type: 'MoveTo', actor: 'player', x: leg.to[0], z: leg.to[1] } as never);
      for (let tick = 0; tick < 90 * 60; tick += 10) {
        host!.stepTicks(10);
        const state = host!.actorLocomotionState('player')!;
        if (!state.goal) break;
      }
      const [px, , pz] = position();
      if (Math.hypot(px - leg.to[0], pz - leg.to[1]) > 0.6) throw new Error(`Stopped short of (${leg.to.join(', ')}) at (${px.toFixed(2)}, ${pz.toFixed(2)})`);
    } else if (leg.kind === 'stair') {
      walkTo(leg.from[0], leg.from[2]);
      walkTo(leg.to[0], leg.to[2]);
    } else {
      throw new Error(`The cottage has no ${leg.kind}`);
    }
  }
}

describe('the lakeside cottage', () => {
  it('loads on its lakeside world, with one home', async () => {
    host = await WorldHost.create({ data, seed: 1 });
    host.pause();
    host.stepTicks(30);
    expect(scene.units).toHaveLength(1);
    expect(unit.id).toBe('cottage');
    for (const name of ['bed', 'window', 'desk', 'seat', 'door']) expect(unit.anchors[name], name).toBeDefined();
    // The player starts on the grass in front of the cottage, on the ground and not under it.
    expect(position()[1]).toBeGreaterThan(98.6);
  }, 60_000);

  it('climbs the porch steps and goes in at the front door', () => {
    const steps = scene.structures.stairs.find((stair) => stair.id === 'porch-steps')!;
    walkTo(steps.from[0], steps.from[2] + 0.6);
    walkTo(steps.to[0], steps.to[2] - 0.5);
    expect(position()[1]).toBeCloseTo(FLOOR, 1);
    walkTo(anchor('door')[0], anchor('door')[2]);
    expect(position()[2]).toBeLessThan(unit.bounds.max[2]);
  });

  it('reaches every anchor inside: the bed, the desk, the sofa, the hearth, the kitchen and the window', () => {
    for (const name of ['seat', 'hearth', 'armchair', 'desk', 'window', 'table', 'kitchen', 'bed']) {
      goTo(anchor(name));
      const [x, y, z] = position();
      expect(Math.hypot(x - anchor(name)[0], z - anchor(name)[2]), name).toBeLessThan(0.6);
      expect(y, name).toBeCloseTo(FLOOR, 1);
    }
  });

  it('goes back out and down to the end of the jetty, without falling in the lake', () => {
    goTo(anchor('door'));
    walkTo(anchor('door')[0], anchor('porch')[2]);
    const steps = scene.structures.stairs.find((stair) => stair.id === 'porch-steps')!;
    walkTo(steps.from[0], steps.from[2] + 0.6);
    const jetty = scene.structures.stairs.find((stair) => stair.id === 'jetty-step')!;
    walkTo(jetty.from[0], jetty.from[2] - 0.8);
    walkTo(jetty.to[0], jetty.to[2] + 0.6);
    walkTo(anchor('jetty')[0], anchor('jetty')[2]);
    expect(position()[1]).toBeCloseTo(anchor('jetty')[1], 1);
    // Walking off the side stops at its edge.
    walkTo(anchor('jetty')[0], anchor('jetty')[2] - 1.5);
    for (let i = 0; i < 40; i++) {
      host!.submit({ type: 'Move', actor: 'player', x: 1, z: 0 } as never);
      host!.stepTicks(5);
    }
    expect(position()[1]).toBeCloseTo(anchor('jetty')[1], 1);
  });

  it('finds its own way from the jetty to the bed, as a resident does', () => {
    const [x, , z] = anchor('bed');
    const legs = host!.planMultiLevel(position(), anchor('bed'), { snapTarget: true });
    // Off the jetty, across the grass, up the porch steps and in.
    expect(legs?.filter((leg) => leg.kind === 'stair').map((leg) => leg.kind === 'stair' && leg.id)).toEqual(['jetty-step', 'porch-steps']);
    goTo(anchor('bed'));
    const [px, py, pz] = position();
    expect(Math.hypot(px - x, pz - z)).toBeLessThan(0.6);
    expect(py).toBeCloseTo(FLOOR, 1);
  });
});
