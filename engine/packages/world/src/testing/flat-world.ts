import { LAND, type WorldBuilding, type WorldChunk, type WorldFile, type WorldRoad } from '@yuri3d/schema';
import { WorldModel } from '../model.ts';
import { Heightfield, LandCover } from '../terrain.ts';

/**
 * A small made-up world for tests: `size` metres square (256 unless given), centred on the origin and
 * flat at `ground`, grass everywhere, with what buildings and roads a test gives it, each in the
 * chunk of its first point.
 */
export function flatWorld(options: { ground?: number; buildings?: WorldBuilding[]; roads?: WorldRoad[]; slope?: number; size?: number } = {}): WorldModel {
  const ground = options.ground ?? 100;
  const size = options.size ?? 256;
  const spacing = 2;
  const columns = size / spacing + 1;
  const heights = new Float32Array(columns * columns);
  for (let r = 0; r < columns; r++) for (let c = 0; c < columns; c++) heights[r * columns + c] = ground + (options.slope ?? 0) * c * spacing;
  const land = new Uint8Array(size * size).fill(LAND.grass);
  const chunkSize = 128;
  const chunks = new Map<string, WorldChunk>();
  const chunkOf = (x: number, z: number) => {
    const key = `${Math.floor((x + size / 2) / chunkSize)}_${Math.floor((z + size / 2) / chunkSize)}`;
    let chunk = chunks.get(key);
    if (!chunk) {
      const [cx, cz] = key.split('_').map(Number) as [number, number];
      chunk = { schemaVersion: 1, chunk: [cx, cz], buildings: [], roads: [], water: [], waterways: [] };
      chunks.set(key, chunk);
    }
    return chunk;
  };
  for (const building of options.buildings ?? []) chunkOf(building.points[0]!, building.points[1]!).buildings.push(building);
  for (const road of options.roads ?? []) chunkOf(road.points[0]!, road.points[1]!).roads.push(road);
  const file: WorldFile = {
    schemaVersion: 1,
    id: 'flat',
    name: 'Flat',
    origin: { lat: 47.56, lon: 13.65 },
    bounds: { min: [-size / 2, -size / 2], max: [size / 2, size / 2] },
    chunkSize,
    terrain: { file: 'terrain.bin', spacing, columns, rows: columns, min: ground, max: ground + (options.slope ?? 0) * size },
    landcover: { file: 'landcover.bin', cellSize: 1, columns: size, rows: size },
    chunks: [...chunks.keys()].sort(),
    seed: 7,
    sources: [],
  };
  return new WorldModel(file, new Heightfield(-size / 2, -size / 2, spacing, columns, columns, heights), new LandCover(-size / 2, -size / 2, 1, size, size, land), chunks.values());
}

/** A two-storey house, 10 by 8 m, its corner at (x, z), its front door on the edge at z + 8, facing +z. */
export function house(id: string, x: number, z: number, base = 100): WorldBuilding {
  // Anticlockwise seen from above, the convention of every ring, starting with the front edge.
  return { id, kind: 'house', points: [x, z + 8, x + 10, z + 8, x + 10, z, x, z], height: 7, levels: 2, roof: 'gabled', entrance: 0, base };
}
