/* The land-cover classes, kept apart from the TypeBox schemas on purpose.
 * Code that only needs these numbers (the world model, and through it the map
 * cook worker) imports `@yuri3d/schema/land` instead of the package index, which
 * would load TypeBox: about 250 modules a fresh cook worker otherwise reads
 * before it can cook a region in a few tens of milliseconds. */

/** What covers the ground in each cell of the land-cover raster. */
export const LAND = {
  grass: 0,
  forest: 1,
  scrub: 2,
  farmland: 3,
  meadow: 4,
  park: 5,
  sand: 6,
  rock: 7,
  wetland: 8,
  ice: 9,
  paved: 10,
  residential: 11,
  water: 12,
  road: 13,
  path: 14,
  rail: 15,
  building: 16,
} as const;
export type LandClass = (typeof LAND)[keyof typeof LAND];
export const LAND_NAMES = Object.keys(LAND) as (keyof typeof LAND)[];
