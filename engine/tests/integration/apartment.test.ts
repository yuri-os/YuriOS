import { resolve } from 'node:path';
import { beforeAll, describe, expect, it } from 'vitest';
import { WorldHost, sceneAssets, sceneMaterials, validateWorldData, type WorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { HostToView, SceneFile, Welcome } from '@yuri3d/schema';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');

let data: WorldData;
beforeAll(async () => {
  data = await loadProject(FIXTURE, 'apartment');
});

/** The scene checked again with a change, as a project edit would be. */
const withScene = (change: (scene: SceneFile) => SceneFile) => () => validateWorldData({
  project: data.project,
  scene: change(structuredClone(data.scene)),
  manifest: data.manifest,
  artProfiles: Object.fromEntries(data.artProfiles.map((profile) => [profile.id, profile])),
});

describe('the example apartment', () => {
  it('welcomes a view with its lights, its painted boxes and the materials they use', async () => {
    const host = await WorldHost.create({ data, seed: 1 });
    const messages: HostToView[] = [];
    host.attachView((message) => messages.push(message));
    const welcome = messages.find((message) => message.type === 'welcome') as Welcome;
    expect(welcome.scene.lights?.map((light) => light.id)).toContain('key');
    expect(welcome.scene.lights?.find((light) => light.id === 'key')?.shadows).toBe(true);
    const screen = welcome.scene.staticBoxes.find((box) => box.id === 'monitor-screen')!;
    expect(screen.material).toBe('terminal-screen');
    expect(welcome.materials['terminal-screen']).toMatchObject({ texture: 'texture.terminal', emissive: '#ffffff' });
    const profile = welcome.artProfiles.find((each) => each.id === welcome.artProfile)!;
    expect(profile.bloom?.threshold).toBeGreaterThan(0);
    host.dispose();
  });

  it('packages the materials its boxes are painted with, and their textures', () => {
    const materials = sceneMaterials(data);
    expect(Object.keys(materials)).toEqual(expect.arrayContaining(['neon-cyan', 'city-night', 'deck-metal']));
    expect([...sceneAssets(data)]).toEqual(expect.arrayContaining(['texture.city-night', 'texture.neon-sign', 'texture.terminal', 'texture.metal-deck']));
  });

  it('walks from the hallway through the front door to the middle of the room', async () => {
    const host = await WorldHost.create({ data, seed: 1 });
    host.pause();
    const position = () => host.simulation.world.get<{ position: [number, number, number] }>('player', 'transform')!.position;
    const goal: [number, number] = [0.4, 1.5];
    host.stepTicks(10);
    host.submit({ type: 'QueueAction', actor: 'player', action: { kind: 'moveTo', x: goal[0], z: goal[1] } } as never);
    for (let ticks = 0; ticks < 60 * 30; ticks += 30) {
      host.stepTicks(30);
      const [x, , z] = position();
      if (Math.hypot(x - goal[0], z - goal[1]) < 0.4) break;
    }
    const [x, y, z] = position();
    expect(Math.hypot(x - goal[0], z - goal[1])).toBeLessThan(0.5);
    expect(y).toBeLessThan(0.1);
    host.dispose();
  }, 30_000);

  it('refuses a box painted with a missing material, a bulb that casts shadows and a light used twice', () => {
    expect(withScene((scene) => ({ ...scene, staticBoxes: [...scene.staticBoxes, { id: 'odd', center: [0, 1, 0], halfExtents: [0.1, 0.1, 0.1], material: 'nope' }] }))).toThrow('Box odd uses unknown material nope');
    expect(withScene((scene) => ({ ...scene, lights: [{ id: 'bulb', kind: 'point', position: [0, 2, 0], color: '#ffffff', intensity: 1, shadows: true }] }))).toThrow('only a spot casts shadows');
    expect(withScene((scene) => ({ ...scene, lights: [...scene.lights!, scene.lights![0]!] }))).toThrow('duplicate light key');
    expect(withScene((scene) => ({ ...scene, lights: [{ id: 'spot', kind: 'spot', position: [0, 2, 0], target: [0, 2, 0], color: '#ffffff', intensity: 1 }] }))).toThrow('aims at itself');
    expect(withScene((scene) => scene)).not.toThrow();
  });
});
