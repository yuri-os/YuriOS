import { describe, expect, it } from 'vitest';
import { decodeMvt, nearestSource } from './index.ts';
import { MvtError } from './mvt.ts';

/** Writes just enough protocol buffer to make vector tiles by hand. */
const varint = (value: number): number[] => {
  const out: number[] = [];
  let v = value;
  while (v > 127) {
    out.push((v & 127) | 128);
    v = Math.floor(v / 128);
  }
  out.push(v);
  return out;
};
const field = (number: number, wire: number) => varint(number * 8 + wire);
const bytes = (number: number, body: number[]) => [...field(number, 2), ...varint(body.length), ...body];
const text = (number: number, value: string) => bytes(number, [...new TextEncoder().encode(value)]);
const zigzag = (n: number) => (n << 1) ^ (n >> 31);
const command = (id: number, count: number) => (id & 7) | (count << 3);

/** A square from (x, y), `side` units, as MoveTo, three LineTos and ClosePath. */
const square = (x: number, y: number, side: number) => [
  command(1, 1), zigzag(x), zigzag(y),
  command(2, 3), zigzag(side), zigzag(0), zigzag(0), zigzag(side), zigzag(-side), zigzag(0),
  command(7, 1),
];

describe('vector tiles', () => {
  it('reads layers, tags and polygon rings', () => {
    const feature = [...field(1, 0), ...varint(42), ...bytes(2, [0, 0, 1, 1]), ...field(3, 0), ...varint(3), ...bytes(4, square(100, 100, 200).flatMap(varint))];
    const layer = [
      ...field(15, 0), ...varint(2),
      ...text(1, 'water'),
      ...bytes(2, feature),
      ...text(3, 'class'), ...text(3, 'depth'),
      ...bytes(4, text(1, 'lake')), ...bytes(4, [...field(5, 0), ...varint(7)]),
      ...field(5, 0), ...varint(4096),
    ];
    const tile = decodeMvt(new Uint8Array(bytes(3, layer)));
    const water = tile.get('water')!;
    expect(water.extent).toBe(4096);
    const [lake] = water.features;
    expect(lake!.id).toBe(42);
    expect(lake!.type).toBe('polygon');
    expect(lake!.properties).toEqual({ class: 'lake', depth: 7 });
    expect(lake!.rings[0]!.slice(0, 4)).toEqual([[100, 100], [300, 100], [300, 300], [100, 300]]);
  });

  it('refuses a tile cut short', () => {
    const layer = [...field(15, 0), ...varint(2), ...text(1, 'water')];
    const whole = bytes(3, layer);
    expect(() => decodeMvt(new Uint8Array(whole.slice(0, whole.length - 3)))).toThrow(MvtError);
  });
});

describe('import rasters', () => {
  it('finds each cell its nearest source', () => {
    const source = new Uint8Array(25);
    source[0] = 1;
    source[24] = 1;
    const nearest = nearestSource(source, 5, 5);
    expect(nearest[1]).toBe(0);
    expect(nearest[23]).toBe(24);
    expect(nearest[12]).toBeGreaterThanOrEqual(0);
  });
});
