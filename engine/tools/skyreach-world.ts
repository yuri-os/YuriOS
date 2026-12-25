/**
 * Skyreach: a kilometre of highland written from code for the scene of `tools/make-skyreach.ts`. A
 * stepped mesa carries the home at the origin and looks south over a basin with a lake in it; beyond
 * the lake the ground climbs in shelves to a ring of mountains, which is where the world ends.
 *
 * It is composed for the view from the terrace. The near edge falls away, so the eye goes out over
 * the lake to the landmark on its island, and the mountains behind it close the frame.
 *
 * Plan coordinates are metres: x east, z south. It writes the same files as an import, as
 * `tools/lakeside-world.ts` does.
 */
import { LAND, type WorldChunk, type WorldFile } from '@yuri3d/schema';
import { clipRing, fillPolygon, Heightfield, ringArea2, reverseRing, segmentDistance, strokeLine, type Raster } from '@yuri3d/world';
import { fbm, smoothstep } from './lakeside-world.ts';

export const WORLD_ID = 'skyreach';
export const HALF = 512;
const CHUNK = 128;
const SPACING = 2;
const CELL = 2;

/** The mesa's top, where the home stands. */
export const GROUND = 150;
export const LAKE_LEVEL = 100;
const LAKE = { x: 10, z: 235, rx: 185, rz: 112 };
/** The island the landmark stands on. */
export const ISLAND = { x: 34, z: 236, r: 48 };
/** The level ground round the home. */
export const PAD = { minX: -15, maxX: 15, minZ: -13, maxZ: 12 };

/** From the terrace down the mesa's east shoulder and round to the shore: x, z and the ground's height there. */
export const TRAIL: [number, number, number][] = [
  [12, 9, 150], [30, 14, 149], [50, 8, 146.5], [72, 14, 141.5], [90, 32, 135], [96, 56, 127.5], [84, 78, 118.5], [62, 92, 109.5], [46, 106, 101.6],
];

/** How far a point is across the lake: below 1 is water, before the island. */
export function lakeReach(x: number, z: number): number {
  const dx = (x - LAKE.x) / LAKE.rx;
  const dz = (z - LAKE.z) / LAKE.rz;
  const angle = Math.atan2(dz, dx);
  return Math.hypot(dx, dz) / (1 + 0.12 * Math.sin(3 * angle + 0.6) + 0.07 * Math.sin(5 * angle + 2.1) + 0.03 * Math.sin(9 * angle));
}

export function lakeRing(points = 160): number[] {
  const ring: number[] = [];
  for (let i = 0; i < points; i++) {
    const angle = (i / points) * Math.PI * 2;
    const cx = Math.cos(angle) * LAKE.rx;
    const cz = Math.sin(angle) * LAKE.rz;
    let lo = 0;
    let hi = 2;
    for (let step = 0; step < 40; step++) {
      const mid = (lo + hi) / 2;
      if (lakeReach(LAKE.x + cx * mid, LAKE.z + cz * mid) < 1) lo = mid;
      else hi = mid;
    }
    ring.push(Math.round((LAKE.x + cx * lo) * 100) / 100, Math.round((LAKE.z + cz * lo) * 100) / 100);
  }
  return ringArea2(ring) > 0 ? ring : reverseRing(ring);
}

/** Cuts a slope into shelves `step` metres high with steep faces, as weathered rock stands. */
function shelves(h: number, step: number, sharp: number): number {
  const at = h / step;
  const base = Math.floor(at);
  const face = smoothstep(0.5 - 0.5 * (1 - sharp), 0.5 + 0.5 * (1 - sharp), at - base);
  return (base + face) * step;
}

/** How far a point is from the trail, and the trail's height beside it. */
function trailAt(x: number, z: number): { distance: number; height: number } {
  let distance = Infinity;
  let height = 0;
  for (let i = 0; i + 1 < TRAIL.length; i++) {
    const [ax, az, ay] = TRAIL[i]!;
    const [bx, bz, by] = TRAIL[i + 1]!;
    const d = segmentDistance(x, z, ax, az, bx, bz);
    if (d >= distance) continue;
    distance = d;
    const t = Math.max(0, Math.min(1, ((x - ax) * (bx - ax) + (z - az) * (bz - az)) / ((bx - ax) ** 2 + (bz - az) ** 2)));
    height = ay + (by - ay) * t;
  }
  return { distance, height };
}

export function heightAt(x: number, z: number): number {
  const r = Math.hypot(x, z - 60);
  // The basin's floor, rolling.
  let h = 108 + fbm(x, z, 130, 11) * 9 + fbm(x, z, 34, 17) * 1.6;
  // Mountains round the edge: ridged noise, sharper the higher.
  const rim = smoothstep(290, 500, r + fbm(x, z, 180, 23) * 70);
  const ridge = 1 - Math.abs(fbm(x, z, 210, 31, 5));
  const peaks = rim * (55 + 175 * ridge * ridge * ridge + fbm(x, z, 60, 37) * 26);
  h += peaks;
  h = h + (shelves(h, 17, 0.72) - h) * smoothstep(0.05, 0.3, rim) * 0.6;
  // The mesa: an uneven outline, falling in three shelves to the basin.
  // Cut close on the side of the view, so the ground falls away before the terrace.
  const outline = Math.hypot(x / 1.18, z > -8 ? (z + 8) * 1.75 : (z + 8) / 0.98) + fbm(x, z, 46, 41) * 13;
  const climb = 1 - smoothstep(36, 104, outline);
  const mesa = shelves(climb * 42, 14, 0.62) + fbm(x, z, 26, 43) * 1.1 * climb;
  h = Math.max(h, h * (1 - climb) + (108 + mesa) * climb);
  // High ground behind the home, so the view opens one way.
  h += 46 * smoothstep(48, 190, -z) * (0.7 + 0.5 * fbm(x, z, 90, 47));
  // The lake and its bed, with the island rising from it.
  const reach = lakeReach(x, z);
  const shore = LAKE_LEVEL + 0.5 + 2.2 * smoothstep(1.02, 1.3, reach);
  if (reach >= 1) h = shore + (h - shore) * smoothstep(1.02, 1.5, reach);
  else h = LAKE_LEVEL - 0.4 - 9 * Math.pow(1 - reach, 0.7);
  const isle = Math.hypot(x - ISLAND.x, z - ISLAND.z) + fbm(x, z, 24, 53) * 9;
  h = Math.max(h, LAKE_LEVEL - 9 + 16.5 * (1 - smoothstep(ISLAND.r * 0.35, ISLAND.r * 1.35, isle)));
  // Level ground for the home, then the trail cut across whatever slope it meets.
  const pad = Math.hypot(Math.max(PAD.minX - x, 0, x - PAD.maxX), Math.max(PAD.minZ - z, 0, z - PAD.maxZ));
  h += (GROUND - h) * (1 - smoothstep(0, 8, pad));
  const trail = trailAt(x, z);
  // It spreads as far as it stands above the ground, so it runs down a spur and not along a wall.
  h += (trail.height - h) * (1 - smoothstep(2.6, 11 + 1.6 * Math.abs(trail.height - h), trail.distance));
  return h;
}

export function buildSkyreach(floors: { minX: number; maxX: number; minZ: number; maxZ: number }[]): {
  world: WorldFile; terrain: Uint8Array; landcover: Uint8Array; chunks: Record<string, WorldChunk>; heights: Heightfield;
} {
  const columns = (HALF * 2) / SPACING + 1;
  const heights = new Float32Array(columns * columns);
  for (let row = 0; row < columns; row++) for (let column = 0; column < columns; column++) {
    heights[row * columns + column] = heightAt(-HALF + column * SPACING, -HALF + row * SPACING);
  }
  const field = new Heightfield(-HALF, -HALF, SPACING, columns, columns, heights);
  const encoded = field.encode();

  const cells = (HALF * 2) / CELL;
  const land: Raster = { originX: -HALF, originZ: -HALF, cellSize: CELL, columns: cells, rows: cells, data: new Uint8Array(cells * cells) };
  for (let row = 0; row < cells; row++) for (let column = 0; column < cells; column++) {
    const x = -HALF + (column + 0.5) * CELL;
    const z = -HALF + (row + 0.5) * CELL;
    const h = field.sample(x, z);
    const slope = field.slope(x, z);
    const reach = lakeReach(x, z);
    const home = Math.hypot(x, z);
    // Meadow by default. Woods gather in the lee of the hills and leave the ground before the terrace open.
    let cls: number = LAND.meadow;
    const wood = fbm(x, z, 95, 61) + 0.25 * fbm(x, z, 28, 67);
    const view = 1 - smoothstep(60, 150, Math.abs(x - 15)) * 1;
    if (home > 58 && wood > 0.08 + (z > 30 && z < 130 ? view * 0.5 : 0)) cls = LAND.forest;
    else if (home > 40 && wood > -0.03) cls = LAND.scrub;
    if (h > 232 + fbm(x, z, 40, 71) * 22) cls = LAND.rock;
    if (slope > 0.85) cls = LAND.rock;
    if (reach >= 1 && reach < 1.05) cls = LAND.sand;
    if (home < 34 && cls !== LAND.rock) cls = home < 23 ? LAND.park : LAND.grass;
    land.data[row * cells + column] = cls;
  }
  const ring = lakeRing();
  fillPolygon(land, [ring], LAND.water);
  for (let row = 0; row < cells; row++) for (let column = 0; column < cells; column++) {
    const x = -HALF + (column + 0.5) * CELL;
    const z = -HALF + (row + 0.5) * CELL;
    if (Math.hypot(x - ISLAND.x, z - ISLAND.z) < ISLAND.r * 1.6 && field.sample(x, z) > LAKE_LEVEL + 0.4) land.data[row * cells + column] = field.sample(x, z) > LAKE_LEVEL + 1.8 ? LAND.meadow : LAND.sand;
  }
  strokeLine(land, TRAIL.flatMap(([x, z]) => [x, z]), 2.6, LAND.path);
  for (const b of floors) fillPolygon(land, [[b.minX, b.minZ, b.maxX, b.minZ, b.maxX, b.maxZ, b.minX, b.maxZ]], LAND.building);

  const chunks: Record<string, WorldChunk> = {};
  const per = (HALF * 2) / CHUNK;
  for (let cz = 0; cz < per; cz++) for (let cx = 0; cx < per; cx++) {
    const x0 = -HALF + cx * CHUNK;
    const z0 = -HALF + cz * CHUNK;
    const piece = clipRing(ring, x0, z0, x0 + CHUNK, z0 + CHUNK);
    if (piece.length < 6) continue;
    chunks[`${cx}_${cz}`] = {
      schemaVersion: 1, chunk: [cx, cz], buildings: [], roads: [],
      water: [{ id: `lake-${cx}-${cz}`, kind: 'lake', points: piece.map((v) => Math.round(v * 100) / 100), level: LAKE_LEVEL }],
      waterways: [],
    };
  }
  const world: WorldFile = {
    schemaVersion: 1,
    id: WORLD_ID,
    name: 'Skyreach',
    origin: { lat: 43.5, lon: 11.2 },
    bounds: { min: [-HALF, -HALF], max: [HALF, HALF] },
    chunkSize: CHUNK,
    terrain: { file: 'terrain.bin', spacing: SPACING, columns, rows: columns, min: encoded.min, max: encoded.max },
    landcover: { file: 'landcover.bin', cellSize: CELL, columns: cells, rows: cells },
    chunks: Object.keys(chunks).sort(),
    seed: 23,
    sources: [{ name: 'Yuri3DEngine skyreach generator', url: 'tools/skyreach-world.ts', attribution: 'Made in code by tools/skyreach-world.ts; no map data', license: 'Apache-2.0' }],
    counts: { buildings: 0, roads: 0, water: Object.keys(chunks).length, waterways: 0, points: 0 },
  };
  return { world, terrain: encoded.bytes, landcover: land.data, chunks, heights: Heightfield.fromWorld(world, encoded.bytes) };
}
