import { describe, expect, it } from 'vitest';
import { decodePng, encodePng, makeTileable, shrinkTo, type Rgba } from './png.ts';

/** A picture with a hard left-to-right and top-to-bottom ramp, so its edges are far apart. */
function ramp(width: number, height: number, alpha = 255): Rgba {
  const data = new Uint8Array(width * height * 4);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) data.set([Math.round((x / (width - 1)) * 255), Math.round((y / (height - 1)) * 255), (x * 7 + y * 13) % 256, alpha], (y * width + x) * 4);
  }
  return { width, height, data };
}

/** The largest difference between the first and last column, or row, in the two smooth channels. */
function edgeGap(image: Rgba, axis: 'x' | 'y'): number {
  let worst = 0;
  const count = axis === 'x' ? image.height : image.width;
  for (let i = 0; i < count; i++) {
    const a = axis === 'x' ? (i * image.width) * 4 : i * 4;
    const b = axis === 'x' ? (i * image.width + image.width - 1) * 4 : ((image.height - 1) * image.width + i) * 4;
    for (let c = 0; c < 2; c++) worst = Math.max(worst, Math.abs(image.data[a + c]! - image.data[b + c]!));
  }
  return worst;
}

describe('PNG', () => {
  it('reads back exactly what it wrote, with and without transparency', () => {
    for (const image of [ramp(17, 9), ramp(8, 8, 128)]) {
      const decoded = decodePng(encodePng(image));
      expect(decoded.width).toBe(image.width);
      expect(Buffer.from(decoded.data).equals(Buffer.from(image.data))).toBe(true);
    }
  });

  it('writes the same bytes for the same picture', () => {
    expect(Buffer.from(encodePng(ramp(16, 16))).equals(Buffer.from(encodePng(ramp(16, 16))))).toBe(true);
  });

  it('refuses what is not a PNG', () => {
    expect(() => decodePng(new Uint8Array([1, 2, 3, 4, 5, 6, 7, 8, 9]))).toThrow(/Not a PNG/);
  });
});

describe('making a picture tile', () => {
  it('makes each edge meet the opposite one', () => {
    const image = ramp(64, 64);
    expect(edgeGap(image, 'x')).toBeGreaterThan(200);
    const tiled = makeTileable(image);
    // Neighbours across the seam, as close as neighbours inside the picture.
    expect(edgeGap(tiled, 'x')).toBeLessThan(16);
    expect(edgeGap(tiled, 'y')).toBeLessThan(16);
    // The middle is left as it was.
    const middle = (32 * 64 + 32) * 4;
    expect([...tiled.data.subarray(middle, middle + 3)]).toEqual([...image.data.subarray(middle, middle + 3)]);
  });

  it('keeps a tiling picture tiling when it is shrunk', () => {
    const small = shrinkTo(makeTileable(ramp(64, 64)), 16);
    expect([small.width, small.height]).toEqual([16, 16]);
    expect(edgeGap(small, 'x')).toBeLessThan(40);
  });
});
