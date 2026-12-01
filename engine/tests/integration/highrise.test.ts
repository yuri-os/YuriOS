import { resolve } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { WorldHost, type WorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { Vec3 } from '@yuri3d/schema';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');

// The tower's frame, as tools/make-highrise.ts lays it out: plan positions from its north-west corner.
const X0 = 914;
const Z0 = -678;
const G = 2.15;
const STOREY = 3.3;
const floorY = (storey: number) => G + storey * STOREY;
const at = (u: number, v: number): [number, number] => [X0 + u, Z0 + v];

let data: WorldData;
beforeAll(async () => {
  data = await loadProject(FIXTURE, 'highrise');
}, 120_000);

let host: WorldHost | null = null;
afterAll(() => host?.dispose());

const position = () => host!.simulation.world.get<{ position: Vec3 }>('player', 'transform')!.position;

/** Walks the player in a straight line to a plan point, and fails if it gets stuck. */
function walkTo(u: number, v: number, seconds = 20): void {
  const [x, z] = at(u, v);
  for (let tick = 0; tick < seconds * 60; tick += 5) {
    const [px, , pz] = position();
    const dx = x - px;
    const dz = z - pz;
    const distance = Math.hypot(dx, dz);
    if (distance < 0.2) {
      host!.submit({ type: 'Move', actor: 'player', x: 0, z: 0 } as never);
      host!.stepTicks(10);
      return;
    }
    const scale = Math.min(1, distance / 0.6) / distance;
    host!.submit({ type: 'Move', actor: 'player', x: dx * scale, z: dz * scale } as never);
    host!.stepTicks(5);
  }
  const [px, py, pz] = position();
  throw new Error(`Stuck on the way to (${u}, ${v}) at (${(px - X0).toFixed(2)}, ${py.toFixed(2)}, ${(pz - Z0).toFixed(2)})`);
}

function interact(target: string, verb: string): void {
  host!.submit({ type: 'Interact', actor: 'player', target, verb } as never);
  host!.stepTicks(2);
}

/** Steps until the lift arrives, and returns who rode in it. */
function arrival(label: string, seconds = 30): string[] {
  const since = host!.simulation.eventsSince(0).at(-1)?.seq ?? 0;
  for (let tick = 0; tick < seconds * 60; tick += 10) {
    host!.stepTicks(10);
    const arrived = host!.simulation.eventsSince(since).find((event) => event.type === 'lift.arrived');
    if (arrived) {
      expect((arrived.data as { label: string }).label).toBe(label);
      host!.stepTicks(30);
      return (arrived.data as { riders: string[] }).riders;
    }
  }
  throw new Error(`The lift did not reach ${label} in ${seconds} s`);
}

describe('the high-rise', () => {
  it('loads, with the duplex 30 floors up', async () => {
    host = await WorldHost.create({ data, seed: 1 });
    host.pause();
    host.stepTicks(30);
    expect(position()[1]).toBeCloseTo(floorY(30), 0);
  }, 60_000);

  it('climbs the duplex stairs to the bedroom floor and comes back down', () => {
    walkTo(21.5, 17.5);
    walkTo(23.3, 16.2);
    walkTo(23.3, 9.6);
    expect(position()[1]).toBeCloseTo(floorY(31), 0);
    walkTo(23.3, 16.2);
    expect(position()[1]).toBeCloseTo(floorY(30), 0);
  }, 60_000);

  it('goes out of the front door and down in the lift to the lobby', () => {
    walkTo(14.6, 16.5);
    walkTo(14.6, 4.5);
    // A look into the stairwell on the way.
    walkTo(6.75, 4.0);
    walkTo(6.75, 2.2);
    expect(position()[1]).toBeCloseTo(floorY(30), 0);
    walkTo(6.75, 4.0);
    walkTo(9.0, 4.0);
    interact('lift-call-30', 'call');
    // The car waits at the lobby, so it comes up first.
    expect(arrival('30')).toEqual([]);
    expect(host!.simulation.world.get<{ opened?: boolean }>('lift-door-30', 'prop')!.opened).toBe(true);
    walkTo(8.65, 1.5);
    interact('lift-panel-30', 'go to G');
    expect(arrival('G')).toEqual(['player']);
    expect(position()[1]).toBeCloseTo(G, 0);
    walkTo(8.65, 4.5);
  }, 120_000);

  it('rides up to the roof and back', () => {
    walkTo(9.0, 4.0);
    interact('lift-call-g', 'call');
    host!.stepTicks(30);
    expect(host!.simulation.world.get<{ opened?: boolean }>('lift-door-g', 'prop')!.opened).toBe(true);
    walkTo(8.65, 1.5);
    interact('lift-panel-g', 'go to R');
    expect(arrival('R')).toEqual(['player']);
    walkTo(8.65, 4.5);
    walkTo(16, 12);
    expect(position()[1]).toBeCloseTo(floorY(34), 0);
    walkTo(9.0, 4.0);
    interact('lift-call-r', 'call');
    host!.stepTicks(30);
    walkTo(8.65, 1.5);
    interact('lift-panel-r', 'go to G');
    expect(arrival('G')).toEqual(['player']);
    walkTo(8.65, 4.5);
  }, 120_000);

  it('walks out of the street doors', () => {
    walkTo(16, 2);
    walkTo(16, -3);
    const [, y, z] = position();
    expect(z).toBeLessThan(Z0);
    expect(y).toBeGreaterThan(1);
  }, 60_000);

  it('climbs the stairwell from the lobby', () => {
    walkTo(16, 2);
    walkTo(6.75, 4.0);
    walkTo(6.75, 2.2);
    for (let storey = 0; storey < 2; storey++) {
      walkTo(6.75, 0.76);
      walkTo(2.65, 0.76);
      walkTo(2.65, 2.19);
      walkTo(6.75, 2.19);
      expect(position()[1]).toBeCloseTo(floorY(storey + 1), 0);
    }
  }, 120_000);
});
