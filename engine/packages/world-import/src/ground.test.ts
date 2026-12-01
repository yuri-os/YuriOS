import { describe, expect, it } from 'vitest';
import { coverAround, flattenUnderBuildings } from './ground.ts';

describe('flattenUnderBuildings', () => {
  const N = 60;
  const at = (x: number, z: number) => z * N + x;
  /** A slope rising 1 m a sample to the east, with a 30 m block of "buildings" on it. */
  const city = () => {
    const heights = new Float32Array(N * N);
    const cover = new Uint8Array(N * N);
    for (let z = 0; z < N; z++) for (let x = 0; x < N; x++) heights[at(x, z)] = 10 + x;
    for (let z = 20; z < 30; z++) for (let x = 20; x < 30; x++) { heights[at(x, z)]! += 30; cover[at(x, z)] = 1; }
    return { heights, cover };
  };

  it('takes away bumps where buildings stand close together, and keeps the slope under them', () => {
    const { heights, cover } = city();
    const most = flattenUnderBuildings(heights, N, N, coverAround(cover, N, N, 3), 8);
    expect(most).toBeCloseTo(30, 0);
    for (let z = 22; z < 28; z++) for (let x = 22; x < 28; x++) expect(heights[at(x, z)]).toBeCloseTo(10 + x, 0);
  });

  it('changes nothing away from buildings', () => {
    const { heights, cover } = city();
    flattenUnderBuildings(heights, N, N, coverAround(cover, N, N, 3), 8);
    expect(heights[at(5, 5)]).toBe(15);
    expect(heights[at(50, 50)]).toBe(60);
  });

  it('keeps a built-up pier above the water around it', () => {
    const heights = new Float32Array(N * N).fill(-20);
    const cover = new Uint8Array(N * N);
    for (let z = 10; z < 50; z++) for (let x = 27; x < 33; x++) { heights[at(x, z)] = 25; cover[at(x, z)] = 1; }
    flattenUnderBuildings(heights, N, N, coverAround(cover, N, N, 2), 8);
    expect(heights[at(30, 30)]).toBeGreaterThanOrEqual(2);
  });
});
