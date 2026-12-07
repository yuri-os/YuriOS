import { LAND } from '@yuri3d/schema/land';
import type { WorldModel } from './model.ts';

/**
 * Trees and bushes, scattered where the land cover says they grow and kept clear of roads,
 * buildings and water. Seeded by the world and the chunk, so the simulation's trunks and the view's
 * trees are the same trees in every run.
 */

export const TREE_SPECIES = ['broadleaf', 'conifer', 'birch', 'bush', 'palm'] as const;
export type TreeSpecies = (typeof TREE_SPECIES)[number];

export interface TreeInstance {
  x: number;
  y: number;
  z: number;
  species: number;
  /** Multiplies the species' size. */
  scale: number;
  yaw: number;
}

/** Chance of a tree per candidate point, by land class. Candidates are on a jittered grid. */
const DENSITY: Partial<Record<number, number>> = {
  [LAND.forest]: 0.85,
  [LAND.scrub]: 0.38,
  [LAND.wetland]: 0.2,
  [LAND.park]: 0.36,
  [LAND.residential]: 0.16,
  [LAND.meadow]: 0.09,
  [LAND.grass]: 0.16,
};
/** Land a trunk must keep away from (sidewalks & park paths are allowed adjacent to trunks). */
const CLEAR = new Set<number>([LAND.building, LAND.road, LAND.rail, LAND.water, LAND.rock, LAND.ice, LAND.sand]);
/** Land a paved boulevard/promenade tree must keep away from (buildings, roadways, rail and water). */
const PROMENADE_CLEAR = new Set<number>([LAND.building, LAND.road, LAND.rail, LAND.water]);
export const TREE_SPACING = 5;

export function random(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function treesInChunk(world: WorldModel, cx: number, cz: number): TreeInstance[] {
  const { x0, z0, x1, z1 } = world.chunkBounds(cx, cz);
  const rng = random((world.file.seed * 73856093) ^ (cx * 19349663) ^ (cz * 83492791));
  const land = world.land;
  const absLat = Math.abs(world.file.origin.lat);
  const subtropical = absLat < 28;
  const temperate = absLat >= 28 && absLat < 45;
  const trees: TreeInstance[] = [];
  const clearOf = (x: number, z: number, reach: number, blocked: ReadonlySet<number>) => {
    for (const [dx, dz] of [[0, 0], [reach, 0], [-reach, 0], [0, reach], [0, -reach], [reach * 0.7, reach * 0.7], [-reach * 0.7, -reach * 0.7], [reach * 0.7, -reach * 0.7], [-reach * 0.7, reach * 0.7]] as const) {
      const cls = land.classAt(x + dx, z + dz);
      if (cls < 0 || blocked.has(cls)) return false;
    }
    return true;
  };
  /** True when a paved plaza, sidewalk or promenade sits near a road, water or parkland, where cities plant street trees. */
  const nearStreetOrEdge = (x: number, z: number) => {
    for (const [dx, dz] of [[5, 0], [-5, 0], [0, 5], [0, -5], [10, 0], [-10, 0], [0, 10], [0, -10], [16, 0], [-16, 0], [0, 16], [0, -16]] as const) {
      const cls = land.classAt(x + dx, z + dz);
      if (cls === LAND.road || cls === LAND.water || cls === LAND.park || cls === LAND.grass) return true;
    }
    return false;
  };
  for (let z = z0; z < z1; z += TREE_SPACING) {
    for (let x = x0; x < x1; x += TREE_SPACING) {
      const px = x + rng() * TREE_SPACING;
      const pz = z + rng() * TREE_SPACING;
      const roll = rng();
      const pick = rng();
      const size = rng();
      const yaw = rng() * Math.PI * 2;
      const cls = land.classAt(px, pz);
      const isPromenade = cls === LAND.paved;
      const density = isPromenade ? 0.095 : (DENSITY[cls] ?? 0);
      if (roll >= density) continue;
      if (world.terrain.slope(px, pz) > 0.7) continue;
      if (isPromenade) {
        if (!nearStreetOrEdge(px, pz) || !clearOf(px, pz, 2.2, PROMENADE_CLEAR)) continue;
        const y = world.terrain.sample(px, pz);
        // Subtropical waterfronts (Hong Kong) line promenades with palms and lush banyans; temperate cities use street broadleafs and birches.
        const species = subtropical ? (pick < 0.55 ? 4 : 0) : temperate ? (pick < 0.35 ? 2 : 0) : (pick < 0.4 ? 2 : 0);
        trees.push({ x: px, y, z: pz, species, scale: 0.8 + size * 0.45, yaw });
        continue;
      }
      const bush = cls === LAND.scrub ? pick < 0.48 : cls === LAND.wetland ? pick < 0.42 : cls === LAND.residential ? pick < 0.25 : pick < 0.08;
      if (!clearOf(px, pz, bush ? 1.0 : 1.6, CLEAR)) continue;
      const y = world.terrain.sample(px, pz);
      let species: number;
      if (bush) species = 3;
      else {
        const altitude = Math.max(0, Math.min(1, (y - world.terrain.min - 150) / 500));
        if (subtropical && altitude < 0.35 && (cls === LAND.park || cls === LAND.residential || cls === LAND.grass || cls === LAND.wetland)) {
          species = pick < 0.42 ? 4 : pick < 0.58 ? 2 : 0;
        } else {
          // Conifers take over higher up and in alpine climates; birches mix into parks and temperate cities.
          const coniferBase = subtropical ? 0.12 : temperate ? 0.22 : 0.38;
          const conifer = cls === LAND.forest ? coniferBase + altitude * 0.5 : coniferBase * 0.5;
          const birch = cls === LAND.park || cls === LAND.wetland || cls === LAND.residential ? (temperate ? 0.36 : 0.28) : 0.08;
          species = pick < conifer ? 1 : pick < conifer + birch ? 2 : 0;
        }
      }
      trees.push({ x: px, y, z: pz, species, scale: 0.75 + size * 0.65, yaw });
    }
  }
  return trees;
}

/** How long the grass grows, 0 to 1 of a meadow's: a park's lawn, garden or green is mown short. */
export function grassLength(cls: number): number {
  return cls === LAND.park ? 0.3 : 1;
}

/** How thick the grass grows at a point, 0 to 1, for the view's grass. */
export function grassDensity(cls: number): number {
  switch (cls) {
    case LAND.grass: return 1;
    case LAND.meadow: return 1;
    case LAND.park: return 0.85;
    case LAND.residential: return 0.6;
    case LAND.scrub: return 0.7;
    case LAND.wetland: return 0.8;
    case LAND.farmland: return 0.4;
    case LAND.forest: return 0.25;
    default: return 0;
  }
}
