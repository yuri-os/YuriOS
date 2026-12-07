import { describe, expect, it } from 'vitest';
import { LAND } from '@yuri3d/schema';
import { WorldModel } from '@yuri3d/world';
import { flatWorld, house } from '@yuri3d/world/testing';
import { build, localBuilder, type ChunkMeshes } from './builder.ts';
import { NearMaps } from './grass.ts';
import { buildingDetail, chunkRoads, chunkShells, facadeParams, paintedOpenings, terrainTile, type MeshData } from './meshes.ts';
import { LAYER, SURFACE_LAYERS, buildingLook } from './surfaces.ts';

/** Every number finite and every index pointing at a vertex. */
function expectSound(mesh: MeshData | null): void {
  expect(mesh).not.toBeNull();
  const { positions, normals, indices, attributes } = mesh!;
  const vertices = positions.length / 3;
  expect(normals.length).toBe(positions.length);
  expect(indices.length % 3).toBe(0);
  for (const value of positions) expect(Number.isFinite(value)).toBe(true);
  for (const index of indices) expect(index).toBeLessThan(vertices);
  for (const attribute of Object.values(attributes)) expect(attribute.array.length).toBe(vertices * attribute.size);
}

const world = flatWorld({
  buildings: [house('h1', 0, 0), { ...house('h2', 20, 0), kind: 'apartments', levels: 4, height: 13, roof: 'flat' }],
  roads: [{ id: 'r1', kind: 'secondary', points: [-60, 20, 60, 20], width: 7 }, { id: 'r2', kind: 'rail', points: [-60, -40, 60, -40], width: 4 }],
});
const chunkOfHouse = world.chunkAt(1, 1);
const buildings = world.chunk(...chunkOfHouse)!.buildings;

describe('world meshes', () => {
  it('names every surface layer once, the indoor ones apart from the outdoor', () => {
    expect(Object.keys(LAYER)).toHaveLength(SURFACE_LAYERS.length);
    expect(LAYER['plaster']).not.toBe(LAYER['indoor-plaster']);
    const look = buildingLook('house', 0.3);
    expect(look.floorLayer).toBe(LAYER['indoor-wood-floor']);
  });

  it('makes ground tiles with skirts that follow the heights', () => {
    const tile = terrainTile(world, -64, -64, 64, 16);
    expectSound(tile);
    // 17 by 17 on top, and a skirt under each edge.
    expect(tile.positions.length / 3).toBe(17 * 17 + 4 * 17);
    expect(Math.max(...Array.from({ length: 17 * 17 }, (_, i) => tile.positions[i * 3 + 1]!))).toBeCloseTo(100);
  });

  it('paints far windows where the layout puts them', () => {
    for (const building of buildings) {
      const layout = world.layout(building);
      for (const wall of layout.walls) {
        if (!wall.exterior || wall.shared) continue;
        const painted = paintedOpenings(facadeParams(layout, wall)).map(({ kind, s0, s1, y0, y1 }) => [kind, s0, s1, y0, y1].map((v) => (typeof v === 'number' ? v.toFixed(2) : v)).join(' ')).sort();
        const laid = wall.openings.map(({ kind, s0, s1, y0, y1 }) => [kind, s0, s1, y0, y1].map((v) => (typeof v === 'number' ? v.toFixed(2) : v)).join(' ')).sort();
        expect(painted).toEqual(laid);
      }
    }
  });

  it('makes shells far off and whole buildings near, with a leaf for every door', () => {
    expectSound(chunkShells(world, world.chunk(...chunkOfHouse)!, 0));
    const detail = buildingDetail(world, buildings[0]!);
    expectSound(detail.exterior);
    expectSound(detail.interior);
    expectSound(detail.glass);
    const layout = world.layout(buildings[0]!);
    const doors = layout.walls.reduce((count, wall) => count + wall.openings.filter((opening) => opening.kind === 'door').length, 0);
    expect(detail.doors.length / 8).toBe(doors);
    for (const value of detail.doors) expect(Number.isFinite(value)).toBe(true);
  });

  it('marks each pane with its storey and bay, the building hash and its shell number, which pick the windows lit at night', () => {
    const building = buildings.find((candidate) => world.layout(candidate).walls.some((wall) => wall.exterior && !wall.shared && wall.openings.some((opening) => opening.kind === 'window')))!;
    const layout = world.layout(building);
    const pane = buildingDetail(world, building, 7).glass!.attributes['pane']!.array;
    const places = new Set<string>();
    for (let i = 0; i < pane.length; i += 4) {
      const [storey, bay, hash, number] = [pane[i]!, pane[i + 1]!, pane[i + 2]!, pane[i + 3]!];
      expect(number).toBe(7);
      expect(hash).toBe(Math.fround(layout.hash));
      expect(storey).toBeGreaterThanOrEqual(0);
      expect(storey).toBeLessThan(layout.levels.length);
      expect(bay).toBeGreaterThanOrEqual(0);
      places.add(`${storey} ${bay}`);
    }
    expect(places.size).toBeGreaterThan(1);
    // Without a number, as in a building drawn on its own, no pane is lit.
    expect(buildingDetail(world, building).glass!.attributes['pane']!.array[0]).toBe(-1);
  });

  it('lays roads on the ground, facing up', () => {
    const chunk = world.chunk(...world.chunkAt(-60, 20))!;
    const roads = chunkRoads(world, chunk);
    expectSound(roads);
    for (let i = 0; i < roads!.normals.length; i += 3) expect(roads!.normals[i + 1]).toBeGreaterThan(0.9);
    for (let i = 0; i < roads!.positions.length; i += 3) expect(roads!.positions[i + 1]).toBeGreaterThan(100);
  });

  it('answers build requests in this thread as a worker would', async () => {
    const builder = localBuilder(world);
    const [cx, cz] = chunkOfHouse;
    const meshes = await builder.request<ChunkMeshes>({ type: 'chunk', cx, cz, firstIndex: 5 });
    expect(meshes.shells!.attributes['building']!.array[0]).toBe(5);
    expect(meshes.trees.length % 6).toBe(0);
    const { transfer } = build(world, { type: 'detail', cx, cz, index: 0, number: 5 });
    expect(transfer.length).toBeGreaterThan(3);
    await expect(builder.request({ type: 'detail', cx, cz, index: 99, number: 104 })).rejects.toThrow(/No building 99/);
  });

  it('keeps grass density zero inside authored floor/plaza footprints while keeping surrounding parkland lush', () => {
    const base = flatWorld({ size: 256 });
    base.land.data.fill(LAND.park);
    const cleared = new WorldModel(base.file, base.terrain, base.land, [], {
      id: base.file.id,
      clear: [[[-50, -50], [50, -50], [50, 50], [-50, 50]]],
    });
    const maps = new NearMaps(cleared, [
      { kind: 'box', minX: -12, maxX: 12, minZ: -10, maxZ: 10, minY: 99, maxY: 101 },
      { kind: 'poly', points: [-12, 10, 12, 10, 12, 18, -12, 18], minX: -12, maxX: 12, minZ: 10, maxZ: 18, y: 100 },
    ]);
    maps.update(0, 0);
    const data = maps.density.image.data as Uint8Array;
    const { x: x0, y: z0, z: cell } = maps.info.value;
    const sample = (x: number, z: number) => {
      const c = Math.floor((x - x0) / cell);
      const r = Math.floor((z - z0) / cell);
      return data[r * 256 + c]!;
    };
    // Inside the tower lobby and plaza: no grass.
    expect(sample(0, 0)).toBe(0);
    expect(sample(0, 14)).toBe(0);
    // Immediately outside the plaza (even inside the wider scene.world.clear box): full 3D park grass!
    expect(sample(24, 0)).toBeGreaterThan(0);
    expect(sample(0, 26)).toBeGreaterThan(0);
    maps.dispose();
  });
});
