/**
 * The lakeside: a small world written from code rather than imported from a map, for the cottage
 * scene (`tools/make-cottage.ts`). It is a clearing on a gentle rise above a lake, with woods all
 * round that climb into low hills at the edges, so the place closes in on itself and nothing past
 * its 384 m square is ever in view.
 *
 * It is the same files an import writes (`world.json`, `terrain.bin`, `landcover.bin` and a chunk
 * for each piece of the lake), so the world renderer draws it with everything a real place gets:
 * textured ground, the lake reflecting the sky, trees that sway, grass, and the clock and weather.
 *
 * Plan coordinates are metres with the cottage at the origin: x east, z south, so the lake lies to
 * the south and the afternoon sun comes over it.
 */
import { LAND, type WorldChunk, type WorldFile } from '@yuri3d/schema';
import { clipRing, fillPolygon, Heightfield, ringArea2, reverseRing, strokeLine, type Raster } from '@yuri3d/world';

export const WORLD_ID = 'lakeside';
/** Half the side of the square. */
export const HALF = 192;
export const CHUNK = 128;
const SPACING = 2;
const CELL = 1;

/** The clearing's ground, which the cottage stands on. */
export const GROUND = 100;
/** The lake's surface. */
export const LAKE_LEVEL = 98.6;
/** Where the lake is: its middle and its two radii before the shoreline wanders. */
const LAKE = { x: -6, z: 64, rx: 64, rz: 40 };

/** The cottage's footprint with its porch, kept level and free of grass. */
export const PAD = { minX: -5.6, maxX: 5.6, minZ: -4.7, maxZ: 6.4 };
/** The kitchen garden beside the cottage, kept level. */
export const GARDEN = { minX: 8.5, maxX: 17.5, minZ: -5.5, maxZ: 5.5 };

// --- Noise, seeded so the world is the same on every run

function hash(x: number, z: number, seed: number): number {
  let h = Math.imul(x, 374761393) ^ Math.imul(z, 668265263) ^ Math.imul(seed, 1442695041);
  h = Math.imul(h ^ (h >>> 13), 1274126177);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}

const smooth = (t: number) => t * t * (3 - 2 * t);
export const smoothstep = (a: number, b: number, x: number) => smooth(Math.max(0, Math.min(1, (x - a) / (b - a))));

function valueNoise(x: number, z: number, seed: number): number {
  const x0 = Math.floor(x);
  const z0 = Math.floor(z);
  const u = smooth(x - x0);
  const v = smooth(z - z0);
  const a = hash(x0, z0, seed);
  const b = hash(x0 + 1, z0, seed);
  const c = hash(x0, z0 + 1, seed);
  const d = hash(x0 + 1, z0 + 1, seed);
  return (a + (b - a) * u + (c - a) * v + (a - b - c + d) * u * v) * 2 - 1;
}

/** Fractal noise from -1 to 1, its largest wave `wavelength` metres across. */
export function fbm(x: number, z: number, wavelength: number, seed: number, octaves = 4): number {
  let sum = 0;
  let amplitude = 1;
  let total = 0;
  let frequency = 1 / wavelength;
  for (let i = 0; i < octaves; i++) {
    sum += valueNoise(x * frequency, z * frequency, seed + i * 17) * amplitude;
    total += amplitude;
    amplitude *= 0.5;
    frequency *= 2.03;
  }
  return sum / total;
}

// --- The lake's shore

/** How far a point is across the lake, as a share of the shore's distance in its direction: below 1 is water. */
export function lakeReach(x: number, z: number): number {
  const dx = (x - LAKE.x) / LAKE.rx;
  const dz = (z - LAKE.z) / LAKE.rz;
  const angle = Math.atan2(dz, dx);
  const shore = 1 + 0.13 * Math.sin(3 * angle + 1.1) + 0.07 * Math.sin(5 * angle + 2.4) + 0.04 * Math.sin(8 * angle + 0.3);
  return Math.hypot(dx, dz) / shore;
}

/** The shoreline as a ring of points, counter-clockwise seen from above, found by walking out from the middle. */
export function lakeRing(points = 112): number[] {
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

/** The nearest shore going south from a point, by bisection: where a jetty from there meets the water. */
export function shoreSouthOf(x: number, z: number): number {
  let lo = z;
  let hi = LAKE.z;
  for (let step = 0; step < 40; step++) {
    const mid = (lo + hi) / 2;
    if (lakeReach(x, mid) < 1) hi = mid;
    else lo = mid;
  }
  return hi;
}

// --- Height

/** Distance from a point to a rectangle, zero inside. */
const rectDistance = (x: number, z: number, r: { minX: number; maxX: number; minZ: number; maxZ: number }) =>
  Math.hypot(Math.max(r.minX - x, 0, x - r.maxX), Math.max(r.minZ - z, 0, z - r.maxZ));

/** The ground's height at a point, before it is stored on the 2 m grid. */
export function heightAt(x: number, z: number): number {
  const reach = lakeReach(x, z);
  const fromMiddle = Math.hypot(x, z - 22);
  const wild = smoothstep(30, 90, fromMiddle);
  // The clearing rises gently away from the lake, and the woods roll more the further out they are.
  let h = GROUND + 0.022 * Math.max(0, -z) - 0.9 * smoothstep(6, 30, z) + fbm(x, z, 70, 11) * (0.5 + 2.6 * wild);
  // Low hills ring the place, so the woods climb out of sight before the world ends.
  const rim = smoothstep(105, 182, fromMiddle);
  h += 24 * rim * rim + fbm(x, z, 45, 29) * 7 * rim;
  // The shore comes down to the water's edge, and the bed falls away under it.
  const shore = LAKE_LEVEL + 0.28 + 0.9 * smoothstep(1.06, 1.4, reach);
  if (reach >= 1) {
    const toShore = smoothstep(1.02, 1.55, reach);
    h = shore + (h - shore) * toShore;
    if (reach < 1.06) h = Math.min(h, LAKE_LEVEL - 0.3 + ((reach - 1) / 0.06) * 0.58);
  } else {
    h = LAKE_LEVEL - 0.3 - 3.6 * Math.pow(1 - reach, 0.7) + fbm(x, z, 25, 41) * 0.3 * (1 - reach);
  }
  // Level ground for the cottage and the garden, with a soft edge.
  h += (GROUND - h) * (1 - smoothstep(0, 7, rectDistance(x, z, PAD)));
  h += (GROUND - h) * (1 - smoothstep(0, 4, rectDistance(x, z, GARDEN)));
  return h;
}

// --- Land cover

/** The footpaths: from the porch steps to the jetty, round to the fire pit, and off into the woods. */
export interface Paths { jetty: number[]; firePit: number[]; woods: number[] }

/** Writes the world's files' contents. `paths` and `extraBuilding` come from the scene, which knows where things stand. */
export function buildLakeside(paths: Paths, buildings: { minX: number; maxX: number; minZ: number; maxZ: number }[]): {
  world: WorldFile;
  terrain: Uint8Array;
  landcover: Uint8Array;
  chunks: Record<string, WorldChunk>;
  heights: Heightfield;
} {
  const columns = (HALF * 2) / SPACING + 1;
  const heights = new Float32Array(columns * columns);
  for (let row = 0; row < columns; row++) {
    for (let column = 0; column < columns; column++) heights[row * columns + column] = heightAt(-HALF + column * SPACING, -HALF + row * SPACING);
  }
  const field = new Heightfield(-HALF, -HALF, SPACING, columns, columns, heights);
  const encoded = field.encode();

  const cells = (HALF * 2) / CELL;
  const land: Raster = { originX: -HALF, originZ: -HALF, cellSize: CELL, columns: cells, rows: cells, data: new Uint8Array(cells * cells) };
  for (let row = 0; row < cells; row++) {
    const z = -HALF + (row + 0.5) * CELL;
    for (let column = 0; column < cells; column++) {
      const x = -HALF + (column + 0.5) * CELL;
      // The clearing is an uneven oval round the cottage: a mown lawn (a park's, which the view grows
      // short), long grass, then meadow, then scrub into the woods. The lawn stays inside the ground the
      // scene clears of trees, which a park would otherwise grow.
      const clearing = Math.hypot((x - 3) / 36, (z - 9) / 27) * (1 + 0.16 * fbm(x, z, 22, 53));
      const reach = lakeReach(x, z);
      let cls: number = LAND.forest;
      if (clearing < 0.46) cls = LAND.park;
      else if (clearing < 0.62) cls = LAND.grass;
      else if (clearing < 1) cls = LAND.meadow;
      else if (clearing < 1.14) cls = LAND.scrub;
      else if (fbm(x, z, 30, 67) > 0.42) cls = LAND.meadow; // the odd glade in the woods
      // A reedy margin on the lake's far western bay, and a little beach below the cottage.
      if (reach >= 1 && reach < 1.09 && x < -40) cls = LAND.wetland;
      if (reach >= 1 && reach < 1.05 && x > -6 && x < 20 && z < LAKE.z) cls = LAND.sand;
      land.data[row * cells + column] = cls;
    }
  }
  const ring = lakeRing();
  fillPolygon(land, [ring], LAND.water);
  strokeLine(land, paths.jetty, 1.5, LAND.path);
  strokeLine(land, paths.firePit, 1.3, LAND.path);
  strokeLine(land, paths.woods, 1.4, LAND.path);
  for (const b of buildings) fillPolygon(land, [[b.minX, b.minZ, b.maxX, b.minZ, b.maxX, b.maxZ, b.minX, b.maxZ]], LAND.building);

  // The lake, cut into the chunks it crosses, as an import cuts water.
  const chunks: Record<string, WorldChunk> = {};
  const per = (HALF * 2) / CHUNK;
  for (let cz = 0; cz < per; cz++) {
    for (let cx = 0; cx < per; cx++) {
      const x0 = -HALF + cx * CHUNK;
      const z0 = -HALF + cz * CHUNK;
      const piece = clipRing(ring, x0, z0, x0 + CHUNK, z0 + CHUNK);
      if (piece.length < 6) continue;
      chunks[`${cx}_${cz}`] = {
        schemaVersion: 1,
        chunk: [cx, cz],
        buildings: [],
        roads: [],
        water: [{ id: `lake-${cx}-${cz}`, kind: 'lake', points: piece.map((v) => Math.round(v * 100) / 100), level: LAKE_LEVEL }],
        waterways: [],
      };
    }
  }

  const world: WorldFile = {
    schemaVersion: 1,
    id: WORLD_ID,
    name: 'Lakeside clearing',
    // A made-up place at a latitude with long summer evenings, where pines, firs and birches grow together.
    origin: { lat: 52.4, lon: 9.2 },
    bounds: { min: [-HALF, -HALF], max: [HALF, HALF] },
    chunkSize: CHUNK,
    terrain: { file: 'terrain.bin', spacing: SPACING, columns, rows: columns, min: encoded.min, max: encoded.max },
    landcover: { file: 'landcover.bin', cellSize: CELL, columns: cells, rows: cells },
    chunks: Object.keys(chunks).sort(),
    seed: 7,
    sources: [{
      name: 'Yuri3DEngine lakeside generator',
      url: 'tools/lakeside-world.ts',
      attribution: 'Made in code by tools/lakeside-world.ts; no map data',
      license: 'Apache-2.0',
    }],
    counts: { buildings: 0, roads: 0, water: Object.keys(chunks).length, waterways: 0, points: 0 },
  };
  return { world, terrain: encoded.bytes, landcover: land.data, chunks, heights: Heightfield.fromWorld(world, encoded.bytes) };
}
