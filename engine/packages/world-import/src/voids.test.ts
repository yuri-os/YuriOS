import { describe, expect, it } from 'vitest';
import { fillVoids } from './voids.ts';

describe('fillVoids', () => {
  const slope = (width: number, height: number) => {
    const heights = new Float32Array(width * height);
    for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) heights[y * width + x] = 20 + x * 3 + y;
    return heights;
  };

  it('fills a patch of void pixels from the ground around it', () => {
    const heights = slope(40, 30);
    const before = heights.slice();
    for (const [x, y] of [[10, 10], [11, 10], [10, 11], [11, 11], [12, 11], [11, 12]] as const) heights[y * 40 + x] = -5000 - x;
    expect(fillVoids(heights, 40, 30)).toBe(6);
    for (let i = 0; i < heights.length; i++) expect(Math.abs(heights[i]! - before[i]!)).toBeLessThan(10);
  });

  it('leaves real ground alone, steep slopes included', () => {
    const heights = slope(30, 30);
    for (let i = 0; i < heights.length; i++) heights[i]! += (i % 30) * 9;
    const before = heights.slice();
    expect(fillVoids(heights, 30, 30)).toBe(0);
    expect(heights).toEqual(before);
  });

  it('fills a void on the grid edge', () => {
    const heights = slope(20, 20);
    heights[0] = -8000;
    heights[1] = -7000;
    expect(fillVoids(heights, 20, 20)).toBe(2);
    expect(heights[0]).toBeGreaterThan(0);
  });
});
