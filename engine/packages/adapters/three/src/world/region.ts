import type { WorldChunk } from '@yuri3d/schema';
import type { ChunkMeshes } from './builder.ts';
import type { MeshData } from './meshes.ts';

/** A region contains at most 16 chunks. Building indices follow the original world-file order. */
export const REGION_SIZE = 4;
export function regionKey(cx: number, cz: number): string {
  return `${Math.floor(cx / REGION_SIZE)}_${Math.floor(cz / REGION_SIZE)}`;
}
export interface RegionIndex {
  version: 1;
  generation: string;
  counts: number[];
  /** Chunk ordinal and world-space bounds of tall buildings, used until their shells arrive. */
  skyline: number[][];
}
export const meshKinds = ['shells', 'roads', 'bridges', 'water'] as const;
export interface CookedChunk { data: WorldChunk; trees: Float32Array; grass: Uint8Array }
export interface CookedRegion {
  chunks: CookedChunk[];
  meshes: Omit<ChunkMeshes, 'trees'>;
}

/** Join each material's geometry before transfer. Vertices are already in world coordinates. */
export function joinMeshes(parts: MeshData[]): MeshData | null {
  if (!parts.length) return null;
  const vertices = parts.reduce((n, m) => n + m.positions.length / 3, 0);
  const attributes: MeshData['attributes'] = {};
  for (const [key, { size }] of Object.entries(parts[0]!.attributes))
    attributes[key] = { size, array: new Float32Array(vertices * size) };
  const mesh: MeshData = {
    positions: new Float32Array(vertices * 3), normals: new Float32Array(vertices * 3),
    indices: new Uint32Array(parts.reduce((n, m) => n + m.indices.length, 0)), attributes,
  };
  let vertex = 0, index = 0;
  for (const part of parts) {
    mesh.positions.set(part.positions, vertex * 3);
    mesh.normals.set(part.normals, vertex * 3);
    for (const [key, { array, size }] of Object.entries(part.attributes)) attributes[key]!.array.set(array, vertex * size);
    for (const i of part.indices) mesh.indices[index++] = vertex + i;
    vertex += part.positions.length / 3;
  }
  const min: [number, number, number] = [Infinity, Infinity, Infinity], max: [number, number, number] = [-Infinity,-Infinity,-Infinity];
  const axes = [0, 1, 2] as const;
  for (let i = 0; i < mesh.positions.length; i += 3) for (const a of axes) {
    const value = mesh.positions[i+a]!;
    min[a] = Math.min(min[a], value); max[a] = Math.max(max[a], value);
  }
  mesh.bounds = { min, max };
  return mesh;
}

/** JSON contains the small attribute directory and footprints. All GPU arrays follow it aligned,
 * so the browser can construct views over one response buffer without copying vertices. */
export function encodeRegion(region: CookedRegion): Uint8Array {
  const arrays: (Float32Array | Uint32Array | Uint8Array)[] = [];
  let bytes = 0;
  const header = new TextEncoder().encode(JSON.stringify(region, (_name, value: unknown) => {
    if (!(value instanceof Float32Array || value instanceof Uint32Array || value instanceof Uint8Array)) return value;
    const field = { bufferType: value instanceof Uint8Array ? 'u8' : value instanceof Uint32Array ? 'u32' : 'f32', offset: bytes, length: value.length };
    bytes += Math.ceil(value.byteLength / 4) * 4;
    arrays.push(value);
    return field;
  }));
  const start = Math.ceil((4 + header.length) / 4) * 4;
  const packed = new Uint8Array(start + bytes);
  new DataView(packed.buffer).setUint32(0, header.length, true);
  packed.set(header, 4);
  let at = start;
  for (const array of arrays) {
    packed.set(new Uint8Array(array.buffer, array.byteOffset, array.byteLength), at);
    at += Math.ceil(array.byteLength / 4) * 4;
  }
  return packed;
}

export function decodeRegion(buffer: ArrayBuffer): CookedRegion {
  const length = new DataView(buffer).getUint32(0, true);
  const data = Math.ceil((length + 4) / 4) * 4;
  return JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 4, length)), (_key, value) => {
    if (value?.bufferType === 'u8') return new Uint8Array(buffer, data + value.offset, value.length);
    if (value?.bufferType === 'f32') return new Float32Array(buffer, data + value.offset, value.length);
    if (value?.bufferType === 'u32') return new Uint32Array(buffer, data + value.offset, value.length);
    return value;
  }) as CookedRegion;
}
