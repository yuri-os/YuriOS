/**
 * Terrain Tiles have voids in places: patches of pixels thousands of metres below their surroundings,
 * where a source had no data. Left in, they make pits, and the smooth interpolation between pixels
 * raises spikes beside them.
 */

/** A pixel this far from the middle of its neighbourhood is a void. No real slope rises that far in a few pixels. */
const VOID_DEPTH = 100;
/** The neighbourhood's half width, in pixels. Voids up to about this size across are filled. */
const REACH = 4;

/**
 * Replaces each void pixel in a grid of heights with the median of the 9 × 9 pixels around it, in
 * place, and returns how many it replaced. Only pixels near a jump of more than `VOID_DEPTH` between
 * neighbours are looked at, so smooth ground costs little.
 */
export function fillVoids(heights: Float32Array, width: number, height: number): number {
  const jump = new Uint8Array(width * height);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const i = y * width + x;
      const h = heights[i]!;
      if ((x + 1 < width && Math.abs(h - heights[i + 1]!) > VOID_DEPTH) || (y + 1 < height && Math.abs(h - heights[i + width]!) > VOID_DEPTH)) {
        jump[i] = 1;
        if (x + 1 < width) jump[i + 1] = 1;
        if (y + 1 < height) jump[i + width] = 1;
      }
    }
  }
  // Every pixel within reach of a jump, so the inside of a void patch is looked at too.
  const near = new Uint8Array(width * height);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      if (!jump[y * width + x]) continue;
      for (let dy = -REACH; dy <= REACH; dy++) {
        const row = y + dy;
        if (row < 0 || row >= height) continue;
        near.fill(1, row * width + Math.max(0, x - REACH), row * width + Math.min(width, x + REACH + 1));
      }
    }
  }
  const replaced: [number, number][] = [];
  const around: number[] = [];
  for (let i = 0; i < near.length; i++) {
    if (!near[i]) continue;
    const x = i % width;
    const y = (i - x) / width;
    around.length = 0;
    for (let row = Math.max(0, y - REACH); row <= Math.min(height - 1, y + REACH); row++) {
      for (let column = Math.max(0, x - REACH); column <= Math.min(width - 1, x + REACH); column++) around.push(heights[row * width + column]!);
    }
    around.sort((a, b) => a - b);
    const median = around[around.length >> 1]!;
    if (Math.abs(heights[i]! - median) > VOID_DEPTH) replaced.push([i, median]);
  }
  // Written after all are found, so one fill does not change the next one's neighbourhood.
  for (const [i, median] of replaced) heights[i] = median;
  return replaced.length;
}
