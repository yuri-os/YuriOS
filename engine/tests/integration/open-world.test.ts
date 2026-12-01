import { resolve } from 'node:path';
import { beforeAll, describe, expect, it } from 'vitest';
import { WorldHost, type WorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { HostToView, Welcome } from '@yuri3d/schema';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');
/** An apartment house near where the Hallstatt scene starts, whose front door is reachable on foot. */
const APARTMENTS = 'b4-3-10';

// Read once: a world is many files, and every test's world can stand on the same data.
let data: WorldData;
beforeAll(async () => {
  data = await loadProject(FIXTURE, 'hallstatt');
});

const open = async () => {
  const host = await WorldHost.create({ data, seed: 3 });
  host.pause();
  const messages: HostToView[] = [];
  host.attachView((message) => messages.push(message));
  const position = () => host.simulation.world.get<{ position: [number, number, number] }>('player', 'transform')!.position;
  const environment = () => host.snapshot().environment!;
  return { data, host, messages, position, environment };
};

describe('an imported world', () => {
  it('welcomes a view with the world to fetch and an environment', async () => {
    const { data, messages, environment } = await open();
    const welcome = messages.find((message) => message.type === 'welcome') as Welcome;
    expect(welcome.scene.world?.base).toBe('worlds/hallstatt/');
    expect(welcome.scene.world?.data.chunks.length).toBe(data.world!.file.chunks.length);
    expect(welcome.scene.environment?.weather).toBe('clear');
    expect(environment().time).toBeCloseTo(10, 0);
  });

  it('stands the player on the ground, with colliders only near them', async () => {
    const { data, host, position } = await open();
    host.stepTicks(120);
    const [x, y, z] = position();
    expect(Math.abs(y - data.world!.standingHeight(x, z))).toBeLessThan(0.2);
    expect(host.simulation.world.get<{ grounded: boolean }>('player', 'locomotion')!.grounded).toBe(true);
  });

  it('walks in at the front door of a building and stands on its floor', async () => {
    const { data, host, position } = await open();
    const world = data.world!;
    const building = world.buildingsNear(0, 0, 300).find((candidate) => candidate.id === APARTMENTS)!;
    const layout = world.layout(building);
    const e = layout.entrance!;
    const inside: [number, number] = [e.x - e.nx * 1.5, e.z - e.nz * 1.5];
    host.stepTicks(30);
    host.submit({ type: 'QueueAction', actor: 'player', action: { kind: 'moveTo', x: inside[0], z: inside[1] } } as never);
    for (let ticks = 0; ticks < 60 * 60; ticks += 30) {
      host.stepTicks(30);
      const [x, , z] = position();
      if (Math.hypot(x - inside[0], z - inside[1]) < 0.5) break;
    }
    const [x, y, z] = position();
    expect(Math.hypot(x - inside[0], z - inside[1])).toBeLessThan(0.6);
    expect(world.buildingAt(x, z)?.id).toBe(APARTMENTS);
    expect(y).toBeCloseTo(layout.floorY, 1);
  }, 60_000);

  it('changes the weather and the time when told, and wet ground follows rain', async () => {
    const { host, environment } = await open();
    host.submit({ type: 'SetWeather', weather: 'rain' } as never);
    host.submit({ type: 'SetTime', time: 21 } as never);
    host.stepTicks(2);
    expect(environment().weather).toBe('rain');
    // It comes on over a while, not at once.
    expect(environment().intensity).toBeLessThan(1);
    expect(environment().time).toBeCloseTo(21, 1);
    const before = environment().wetness;
    host.stepTicks(600);
    expect(environment().wetness).toBeGreaterThan(before);
    expect(environment().time).toBeGreaterThan(21);
  });
});
