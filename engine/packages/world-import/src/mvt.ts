/**
 * Reads Mapbox Vector Tiles (version 2), the format OpenFreeMap serves. A tile is a protocol buffer
 * of layers, each a list of features with tags and geometry in tile units, `extent` to a side.
 * https://github.com/mapbox/vector-tile-spec/tree/master/2.1
 */

export type MvtValue = string | number | boolean;

export interface MvtFeature {
  id: number | null;
  type: 'point' | 'line' | 'polygon' | 'unknown';
  properties: Record<string, MvtValue>;
  /**
   * Points: one ring per point. Lines: one ring per line. Polygons: rings in order, each exterior
   * ring followed by its holes, with `exterior` saying which is which.
   */
  rings: [number, number][][];
  exterior: boolean[];
}

export interface MvtLayer {
  name: string;
  extent: number;
  features: MvtFeature[];
}

export class MvtError extends Error {}

class Reader {
  at = 0;
  readonly bytes: Uint8Array;
  readonly end: number;

  constructor(bytes: Uint8Array, end = bytes.byteLength) {
    this.bytes = bytes;
    this.end = end;
  }

  varint(): number {
    let result = 0;
    let shift = 0;
    for (;;) {
      if (this.at >= this.end) throw new MvtError('Truncated varint');
      const byte = this.bytes[this.at++]!;
      // Past 2^53 precision is lost, which IDs and tags never reach in practice.
      result += (byte & 0x7f) * 2 ** shift;
      if (byte < 0x80) return result;
      shift += 7;
      if (shift > 63) throw new MvtError('Varint too long');
    }
  }

  /** A length-delimited field, as a reader over just its bytes. */
  sub(): Reader {
    const length = this.varint();
    const start = this.at;
    if (start + length > this.end) throw new MvtError('Truncated field');
    this.at += length;
    const reader = new Reader(this.bytes, start + length);
    reader.at = start;
    return reader;
  }

  string(): string {
    const sub = this.sub();
    return new TextDecoder().decode(this.bytes.subarray(sub.at, sub.end));
  }

  packed(): number[] {
    const sub = this.sub();
    const out: number[] = [];
    while (sub.at < sub.end) out.push(sub.varint());
    return out;
  }

  skip(wire: number): void {
    if (wire === 0) this.varint();
    else if (wire === 1) this.at += 8;
    else if (wire === 2) this.sub();
    else if (wire === 5) this.at += 4;
    else throw new MvtError(`Unsupported wire type ${wire}`);
    if (this.at > this.end) throw new MvtError('Truncated field');
  }

  get done(): boolean {
    return this.at >= this.end;
  }
}

const zigzag = (n: number) => (n % 2 === 0 ? n / 2 : -(n + 1) / 2);

function readValue(reader: Reader): MvtValue {
  let value: MvtValue = '';
  while (!reader.done) {
    const key = reader.varint();
    const field = Math.floor(key / 8);
    const wire = key & 7;
    const view = new DataView(reader.bytes.buffer, reader.bytes.byteOffset);
    if (field === 1) value = reader.string();
    else if (field === 2) {
      value = view.getFloat32(reader.at, true);
      reader.at += 4;
    } else if (field === 3) {
      value = view.getFloat64(reader.at, true);
      reader.at += 8;
    } else if (field === 4 || field === 5) value = reader.varint();
    else if (field === 6) value = zigzag(reader.varint());
    else if (field === 7) value = reader.varint() !== 0;
    else reader.skip(wire);
  }
  return value;
}

/** Twice the signed area in tile coordinates, where y runs down: positive for an exterior ring. */
function ringArea(ring: [number, number][]): number {
  let total = 0;
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) total += (ring[j]![0] - ring[i]![0]) * (ring[i]![1] + ring[j]![1]);
  return total;
}

function decodeGeometry(commands: number[], type: MvtFeature['type']): Pick<MvtFeature, 'rings' | 'exterior'> {
  const rings: [number, number][][] = [];
  let x = 0;
  let y = 0;
  let ring: [number, number][] | null = null;
  for (let i = 0; i < commands.length;) {
    const command = commands[i++]!;
    const id = command & 7;
    const count = command >>> 3;
    if (id === 1 || id === 2) {
      for (let n = 0; n < count; n++) {
        if (i + 1 >= commands.length + 1) throw new MvtError('Truncated geometry');
        x += zigzag(commands[i++]!);
        y += zigzag(commands[i++]!);
        if (id === 1) {
          if (ring && ring.length) rings.push(ring);
          ring = [];
        }
        ring?.push([x, y]);
      }
    } else if (id === 7) {
      if (ring && ring.length) rings.push(ring);
      ring = null;
    } else throw new MvtError(`Unknown geometry command ${id}`);
  }
  if (ring && ring.length) rings.push(ring);
  if (type === 'point') return { rings: rings.flatMap((r) => r.map((p) => [p])), exterior: [] };
  if (type !== 'polygon') return { rings, exterior: rings.map(() => true) };
  // Version 2 says a positive area is an exterior ring. Zero-area rings are dropped.
  const kept = rings.filter((r) => r.length >= 3 && ringArea(r) !== 0);
  return { rings: kept, exterior: kept.map((r) => ringArea(r) > 0) };
}

function readFeature(reader: Reader, keys: string[], values: MvtValue[]): MvtFeature {
  let id: number | null = null;
  let tags: number[] = [];
  let type: MvtFeature['type'] = 'unknown';
  let geometry: number[] = [];
  while (!reader.done) {
    const key = reader.varint();
    const field = Math.floor(key / 8);
    const wire = key & 7;
    if (field === 1 && wire === 0) id = reader.varint();
    else if (field === 2 && wire === 2) tags = reader.packed();
    else if (field === 3 && wire === 0) type = (['unknown', 'point', 'line', 'polygon'] as const)[reader.varint()] ?? 'unknown';
    else if (field === 4 && wire === 2) geometry = reader.packed();
    else reader.skip(wire);
  }
  const properties: Record<string, MvtValue> = {};
  for (let i = 0; i + 1 < tags.length; i += 2) {
    const name = keys[tags[i]!];
    const value = values[tags[i + 1]!];
    if (name !== undefined && value !== undefined) properties[name] = value;
  }
  return { id, type, properties, ...decodeGeometry(geometry, type) };
}

function readLayer(reader: Reader): MvtLayer {
  let name = '';
  let extent = 4096;
  const keys: string[] = [];
  const values: MvtValue[] = [];
  const featureReaders: Reader[] = [];
  while (!reader.done) {
    const key = reader.varint();
    const field = Math.floor(key / 8);
    const wire = key & 7;
    if (field === 1 && wire === 2) name = reader.string();
    else if (field === 2 && wire === 2) featureReaders.push(reader.sub());
    else if (field === 3 && wire === 2) keys.push(reader.string());
    else if (field === 4 && wire === 2) values.push(readValue(reader.sub()));
    else if (field === 5 && wire === 0) extent = reader.varint();
    else reader.skip(wire);
  }
  // Keys and values may come after the features that use them, so features are read last.
  return { name, extent, features: featureReaders.map((sub) => readFeature(sub, keys, values)) };
}

/** Every layer of a tile, by name. */
export function decodeMvt(bytes: Uint8Array): Map<string, MvtLayer> {
  const reader = new Reader(bytes);
  const layers = new Map<string, MvtLayer>();
  while (!reader.done) {
    const key = reader.varint();
    if (Math.floor(key / 8) === 3 && (key & 7) === 2) {
      const layer = readLayer(reader.sub());
      layers.set(layer.name, layer);
    } else reader.skip(key & 7);
  }
  return layers;
}
