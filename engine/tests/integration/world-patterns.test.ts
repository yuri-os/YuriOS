import { describe, expect, it } from 'vitest';
import { makePattern, type PatternName } from '../../tools/world-patterns.ts';

/** The cottage's surfaces, drawn in code because the picture model will not draw them straight. */
const COTTAGE: PatternName[] = ['log-wall', 'pine-boards', 'oak-planks', 'deck-boards', 'shingles', 'fieldstone', 'limewash'];

describe('the patterns drawn in code', () => {
  it.each(COTTAGE)('%s tiles: the step across its edges is one that also occurs inside it', (name) => {
    const picture = makePattern(name, 7);
    const size = picture.width;
    const at = (x: number, y: number) => {
      const i = (y * size + x) * 4;
      return picture.data[i]! + picture.data[i + 1]! + picture.data[i + 2]!;
    };
    /** The average step between column `j - 1` and column `j` (or rows), wrapping at 0. */
    const step = (j: number, rows: boolean) => {
      let sum = 0;
      for (let i = 0; i < size; i++) sum += rows ? Math.abs(at(i, j) - at(i, (j + size - 1) % size)) : Math.abs(at(j, i) - at((j + size - 1) % size, i));
      return sum / size;
    };
    for (const rows of [false, true]) {
      // A board's groove or a course of chinking may fall on the edge, as it does inside.
      let biggest = 0;
      for (let j = 1; j < size; j++) biggest = Math.max(biggest, step(j, rows));
      expect(step(0, rows), rows ? 'across the top and bottom' : 'across the sides').toBeLessThanOrEqual(biggest * 1.05);
    }
  });

  it('draws the same picture from the same seed, and another from another', () => {
    const a = makePattern('oak-planks', 3);
    expect(Buffer.from(makePattern('oak-planks', 3).data).equals(Buffer.from(a.data))).toBe(true);
    expect(Buffer.from(makePattern('oak-planks', 4).data).equals(Buffer.from(a.data))).toBe(false);
  });
});
