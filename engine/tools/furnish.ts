/**
 * Furnishing a scene with generated models, for the tools that write the example scenes. Each model
 * is scaled by the size that matters for it (a desk by its height, a kitchenette by its width), turned
 * to face into the room, stood against a wall if asked and given a box collider. What stands on a
 * piece goes on its top, measured from its model's triangles, so a scene can be written again after
 * its models are made again.
 */
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { readGlbJson } from '@yuri3d/asset-pipeline';
import type { ModelMetrics } from '@yuri3d/schema';
import { placement } from '@yuri3d/structures';

export type V3 = [number, number, number];
export type Manifest = { assets: { id: string; uri: string; model?: ModelMetrics }[] };

/** Faces: +x east, -x west, +z south, -z north. A generated model faces +z. */
export const FACING = { east: Math.PI / 2, west: -Math.PI / 2, south: 0, north: Math.PI } as const;
export type Side = keyof typeof FACING;

/** A room's inner wall faces. */
export type Walls = Record<Side, number>;

export interface Shape { positions: Float32Array; indices: Uint32Array; metrics: ModelMetrics }

export interface Piece {
  id: string;
  prop: string;
  /** The model's height, its width (side to side as it faces you) or its longest side across, in metres. */
  fit: { height: number } | { width: number } | { long: number };
  faces: Side;
  /** A further turn, in radians. */
  turn?: number;
  /** The footprint's middle, in x and z. */
  at: [number, number];
  /** Pushed back against this wall, keeping the other coordinate of `at`. */
  against?: Side;
  /** What it stands on. The ground when left out. */
  y?: number;
  collider?: boolean;
}

export interface Placed { shape: Shape; scale: number; yaw: number; x: [number, number]; z: [number, number]; top: number; surface: number }

export const middle = (range: readonly [number, number]) => (range[0] + range[1]) / 2;

/** The smallest and largest of the vertices that `keep` accepts. */
export function extent(shape: Pick<Shape, 'positions'>, keep: (x: number, y: number, z: number) => boolean): [V3, V3] {
  const low: V3 = [Infinity, Infinity, Infinity];
  const high: V3 = [-Infinity, -Infinity, -Infinity];
  const p = shape.positions;
  for (let i = 0; i < p.length; i += 3) {
    if (!keep(p[i]!, p[i + 1]!, p[i + 2]!)) continue;
    for (let axis = 0; axis < 3; axis++) {
      low[axis] = Math.min(low[axis]!, p[i + axis]!);
      high[axis] = Math.max(high[axis]!, p[i + axis]!);
    }
  }
  return [low, high];
}

/** The height of the largest upward-facing area above a quarter of the model's height: a desk's top, a counter. */
export function topSurface(shape: Shape): number {
  const { min, max } = shape.metrics.bounds;
  const bins = new Float64Array(100);
  const span = max[1] - min[1];
  const p = shape.positions;
  for (let t = 0; t < shape.indices.length; t += 3) {
    const [a, b, c] = [shape.indices[t]! * 3, shape.indices[t + 1]! * 3, shape.indices[t + 2]! * 3];
    const u = [p[b]! - p[a]!, p[b + 1]! - p[a + 1]!, p[b + 2]! - p[a + 2]!];
    const v = [p[c]! - p[a]!, p[c + 1]! - p[a + 1]!, p[c + 2]! - p[a + 2]!];
    const n = [u[1]! * v[2]! - u[2]! * v[1]!, u[2]! * v[0]! - u[0]! * v[2]!, u[0]! * v[1]! - u[1]! * v[0]!];
    const length = Math.hypot(n[0]!, n[1]!, n[2]!);
    if (length === 0 || n[1]! / length < 0.92) continue;
    const y = (p[a + 1]! + p[b + 1]! + p[c + 1]!) / 3;
    const bin = Math.min(99, Math.floor(((y - min[1]) / span) * 100));
    if (bin >= 25) bins[bin]! += length / 2;
  }
  let best = 25;
  for (let i = 25; i < 100; i++) if (bins[i]! > bins[best]!) best = i;
  return min[1] + ((best + 0.5) / 100) * span;
}

/** A 1 m cube standing on the ground, for working out where a model not made yet would go. */
const CUBE: Shape = {
  positions: new Float32Array([-0.5, 0, -0.5, 0.5, 0, -0.5, 0.5, 1, -0.5, -0.5, 1, -0.5, -0.5, 0, 0.5, 0.5, 0, 0.5, 0.5, 1, 0.5, -0.5, 1, 0.5]),
  indices: new Uint32Array([3, 7, 6, 3, 6, 2]),
  metrics: { triangles: 2, primitives: 1, materials: 0, textures: 0, bounds: { min: [-0.5, 0, -0.5], max: [0.5, 1, 0.5] } },
};

export class Furnisher {
  readonly models: Record<string, unknown>[] = [];
  /** Props with no model yet, left out when `leaveOutMissing` is set. */
  readonly missing: string[] = [];
  private readonly shapes = new Map<string, Promise<Shape>>();

  private readonly projectDir: string;
  private readonly manifest: Manifest;
  private readonly leaveOutMissing: boolean;

  constructor(projectDir: string, manifest: Manifest, leaveOutMissing = false) {
    this.projectDir = projectDir;
    this.manifest = manifest;
    this.leaveOutMissing = leaveOutMissing;
  }

  /** With `leaveOutMissing`, a prop whose model is not made yet is left out instead of stopping the tool, and what stands around it is placed as if it were a box of its size. */
  static async open(projectDir: string, leaveOutMissing = false): Promise<Furnisher> {
    return new Furnisher(projectDir, JSON.parse(await readFile(join(projectDir, 'assets/manifest.json'), 'utf8')) as Manifest, leaveOutMissing);
  }

  shape(prop: string): Promise<Shape> {
    let shape = this.shapes.get(prop);
    if (!shape) {
      shape = this.read(prop);
      this.shapes.set(prop, shape);
    }
    return shape;
  }

  /** Places a model in a room whose inner walls are `walls`, and returns where it went. */
  async place(piece: Piece, walls: Walls): Promise<Placed> {
    const made = this.manifest.assets.some((asset) => asset.id === `prop.${piece.prop}` && asset.model);
    if (!made && this.leaveOutMissing && !this.missing.includes(piece.prop)) this.missing.push(piece.prop);
    const shape = made || !this.leaveOutMissing ? await this.shape(piece.prop) : CUBE;
    const { min, max } = shape.metrics.bounds;
    const size = [max[0] - min[0], max[1] - min[1], max[2] - min[2]] as V3;
    const fit = piece.fit;
    const scale = 'height' in fit ? fit.height / size[1] : 'width' in fit ? fit.width / size[0] : fit.long / Math.max(size[0], size[2]);
    const yaw = FACING[piece.faces] + (piece.turn ?? 0);
    const halfX = ((Math.abs(Math.cos(yaw)) * size[0] + Math.abs(Math.sin(yaw)) * size[2]) * scale) / 2;
    const halfZ = ((Math.abs(Math.sin(yaw)) * size[0] + Math.abs(Math.cos(yaw)) * size[2]) * scale) / 2;
    const gap = 0.02;
    let [x, z] = piece.at;
    if (piece.against === 'west') x = walls.west + halfX + gap;
    if (piece.against === 'east') x = walls.east - halfX - gap;
    if (piece.against === 'north') z = walls.north + halfZ + gap;
    if (piece.against === 'south') z = walls.south - halfZ - gap;
    const y = piece.y ?? 0;
    if (shape !== CUBE) this.models.push({ id: piece.id, asset: `prop.${piece.prop}`, ...placement(shape.metrics, [x, y, z], yaw, scale, piece.collider ?? true) });
    return { shape, scale, yaw, x: [x - halfX, x + halfX], z: [z - halfZ, z + halfZ], top: y + size[1] * scale, surface: y + (topSurface(shape) - min[1]) * scale };
  }

  /** The positions and triangles of a GLB's meshes, as stored. Generated props have no node transforms, which is checked against their bounds. */
  private async read(prop: string): Promise<Shape> {
    const entry = this.manifest.assets.find((asset) => asset.id === `prop.${prop}`);
    if (!entry?.model) throw new Error(`No model prop.${prop} in the manifest. Make it with tools/make-props.ts`);
    const bytes = new Uint8Array(await readFile(join(this.projectDir, entry.uri)));
    const gltf = readGlbJson(bytes, 64 * 1024 * 1024) as unknown as {
      meshes: { primitives: { attributes: Record<string, number>; indices?: number }[] }[];
      accessors: { bufferView: number; byteOffset?: number; count: number; componentType: number; type: string }[];
      bufferViews: { byteOffset?: number; byteStride?: number }[];
    };
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const binStart = 20 + view.getUint32(12, true) + 8;
    const read = (index: number, components: number): number[] => {
      const accessor = gltf.accessors[index]!;
      const bufferView = gltf.bufferViews[accessor.bufferView]!;
      const size = { 5126: 4, 5125: 4, 5123: 2, 5121: 1 }[accessor.componentType as 5126 | 5125 | 5123 | 5121];
      if (!size) throw new Error(`prop.${prop}: accessor ${index} has component type ${accessor.componentType}`);
      const stride = bufferView.byteStride ?? size * components;
      const start = binStart + (bufferView.byteOffset ?? 0) + (accessor.byteOffset ?? 0);
      const out: number[] = [];
      for (let i = 0; i < accessor.count; i++) {
        for (let c = 0; c < components; c++) {
          const at = start + i * stride + c * size;
          out.push(accessor.componentType === 5126 ? view.getFloat32(at, true) : accessor.componentType === 5125 ? view.getUint32(at, true) : accessor.componentType === 5123 ? view.getUint16(at, true) : view.getUint8(at));
        }
      }
      return out;
    };
    const positions: number[] = [];
    const indices: number[] = [];
    for (const mesh of gltf.meshes) {
      for (const primitive of mesh.primitives) {
        const base = positions.length / 3;
        const points = read(primitive.attributes['POSITION']!, 3);
        for (const value of points) positions.push(value);
        const triangles = primitive.indices === undefined ? Array.from({ length: points.length / 3 }, (_, i) => i) : read(primitive.indices, 1);
        for (const index of triangles) indices.push(base + index);
      }
    }
    const shape = { positions: new Float32Array(positions), indices: new Uint32Array(indices), metrics: entry.model };
    const [low, high] = extent(shape, () => true);
    const { min, max } = entry.model.bounds;
    if ([0, 1, 2].some((axis) => Math.abs(low[axis]! - min[axis]!) > 1e-3 || Math.abs(high[axis]! - max[axis]!) > 1e-3)) {
      throw new Error(`prop.${prop}: its vertices do not span its recorded bounds, so it has node transforms this tool does not apply`);
    }
    return shape;
  }
}

/**
 * Where to lay a glowing strip in a generated floor lamp, whose white tube is not lit: the bar across
 * its top, found as the vertices in the upper half near the model's two ends. The lamp must face
 * along x or z, because the strip is a box along one of them.
 */
export function lampTube(lamp: Placed): { center: V3; size: V3 } {
  const { min, max } = lamp.shape.metrics.bounds;
  const middleX = (min[0] + max[0]) / 2;
  const reach = ((max[0] - min[0]) / 2) * 0.75;
  let [barLow, barHigh] = extent(lamp.shape, (x, y) => y > (min[1] + max[1]) / 2 && Math.abs(x - middleX) > reach);
  if (!Number.isFinite(barLow[1])) {
    // Lamps whose upper head is narrower than 75% of the base fall back to the top 15% of geometry.
    [barLow, barHigh] = extent(lamp.shape, (_x, y) => y >= min[1] + (max[1] - min[1]) * 0.85);
  }
  const thickness = Math.min(0.12, Math.max(0.03, Math.max(barHigh[1] - barLow[1], barHigh[2] - barLow[2]) * 1.1 * lamp.scale));
  const floor = lamp.top - (max[1] - min[1]) * lamp.scale;
  const y = floor + ((barLow[1] + barHigh[1]) / 2 - min[1]) * lamp.scale;
  // The bar's middle from the model's, turned as the model is.
  const along = ((barLow[0] + barHigh[0]) / 2 - middleX) * lamp.scale;
  const across = ((barLow[2] + barHigh[2]) / 2 - (min[2] + max[2]) / 2) * lamp.scale;
  const x = middle(lamp.x) + along * Math.cos(lamp.yaw) + across * Math.sin(lamp.yaw);
  const z = middle(lamp.z) - along * Math.sin(lamp.yaw) + across * Math.cos(lamp.yaw);
  if (Math.abs(Math.sin(lamp.yaw)) > 1e-6 && Math.abs(Math.cos(lamp.yaw)) > 1e-6) throw new Error('The lamp tube is a box along x or z, so the lamp must face along one of them');
  const rawSpan = Math.max(barHigh[0] - barLow[0], (max[0] - min[0]) * 0.4);
  const length = Math.min(0.35, rawSpan * 0.65 * lamp.scale);
  return { center: [x, y, z], size: Math.abs(Math.sin(lamp.yaw)) > 0.5 ? [thickness, thickness, length] : [length, thickness, thickness] };
}
