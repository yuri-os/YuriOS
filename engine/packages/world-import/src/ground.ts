/**
 * Terrain Tiles outside Europe and the United States come mostly from SRTM, which measured the tops of
 * whatever stood on the ground. Where towers stand close together, as in Hong Kong, the "ground" rises
 * tens of metres under them. An opening, the lowest height within reach and then the highest of those,
 * takes away bumps narrower than its window and keeps slopes and steps as they are. It is applied
 * where buildings cover much of the ground and faded out where they do not, so open hills keep their tops.
 */

/** Ground this far into the surrounding cover of buildings is fully corrected. */
const DENSE = 0.35;
/** Below this share of ground under buildings, nothing is changed. */
const SPARSE = 0.15;
/** Land is not taken lower than this above sea level by the correction, as a pier between water would be. */
const SHORE = 2;

/** The lowest (or highest) value within `reach` samples along rows, then along columns. */
function spread(values: Float32Array, columns: number, rows: number, reach: number, pick: (a: number, b: number) => number): Float32Array {
  const across = new Float32Array(values.length);
  for (let row = 0; row < rows; row++) {
    for (let column = 0; column < columns; column++) {
      let best = values[row * columns + column]!;
      for (let c = Math.max(0, column - reach); c <= Math.min(columns - 1, column + reach); c++) best = pick(best, values[row * columns + c]!);
      across[row * columns + column] = best;
    }
  }
  const out = new Float32Array(values.length);
  for (let column = 0; column < columns; column++) {
    for (let row = 0; row < rows; row++) {
      let best = across[row * columns + column]!;
      for (let r = Math.max(0, row - reach); r <= Math.min(rows - 1, row + reach); r++) best = pick(best, across[r * columns + column]!);
      out[row * columns + column] = best;
    }
  }
  return out;
}

/** The share of the ground within `reach` samples of each sample that `cover` marks. */
export function coverAround(cover: Uint8Array, columns: number, rows: number, reach: number): Float32Array {
  const sums = new Float64Array((columns + 1) * (rows + 1));
  for (let row = 0; row < rows; row++) {
    for (let column = 0; column < columns; column++) {
      sums[(row + 1) * (columns + 1) + column + 1] = cover[row * columns + column]! + sums[row * (columns + 1) + column + 1]! + sums[(row + 1) * (columns + 1) + column]! - sums[row * (columns + 1) + column]!;
    }
  }
  const out = new Float32Array(columns * rows);
  for (let row = 0; row < rows; row++) {
    const r0 = Math.max(0, row - reach);
    const r1 = Math.min(rows, row + reach + 1);
    for (let column = 0; column < columns; column++) {
      const c0 = Math.max(0, column - reach);
      const c1 = Math.min(columns, column + reach + 1);
      const total = sums[r1 * (columns + 1) + c1]! - sums[r0 * (columns + 1) + c1]! - sums[r1 * (columns + 1) + c0]! + sums[r0 * (columns + 1) + c0]!;
      out[row * columns + column] = total / ((r1 - r0) * (c1 - c0));
    }
  }
  return out;
}

/**
 * Lowers the ground under close-set buildings in a grid of heights, in place. `density` is the share
 * of the ground around each sample that buildings cover, and `reach` the opening's half width in
 * samples. Returns how far the ground was lowered at most.
 */
export function flattenUnderBuildings(heights: Float32Array, columns: number, rows: number, density: Float32Array, reach: number): number {
  const opened = spread(spread(heights, columns, rows, reach, Math.min), columns, rows, reach, Math.max);
  let most = 0;
  for (let i = 0; i < heights.length; i++) {
    const weight = Math.min(1, Math.max(0, (density[i]! - SPARSE) / (DENSE - SPARSE)));
    if (weight === 0) continue;
    const original = heights[i]!;
    const lowered = Math.max(opened[i]!, Math.min(original, SHORE));
    const next = original + (lowered - original) * weight;
    most = Math.max(most, original - next);
    heights[i] = next;
  }
  return most;
}
