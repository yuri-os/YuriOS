/**
 * The cottage's roof, built in code because a scene's boxes cannot slope: a gabled roof of shingles
 * along the cottage's length, its gable ends in logs, board soffits under the eaves, and a shallower
 * porch roof running on from the south eave. The textures are the project's own generated ones,
 * stored in the model, and repeat by the metre as a wall's do.
 *
 * The model's origin is the middle of the cottage at the height of the eaves, where the walls stop.
 */

export interface RoofTextures {
  shingles: Uint8Array;
  logs: Uint8Array;
  boards: Uint8Array;
}

export interface RoofPlan {
  /** Half the cottage's length and depth, to the outer faces of its walls. */
  halfX: number;
  halfZ: number;
  /** The main roof's pitch, in degrees. */
  pitch: number;
  /** How far the roof reaches past the north wall, and past each gable. */
  eave: number;
  gable: number;
  /** Where the porch roof ends to the south, its pitch and its half-width. */
  porchTo: number;
  porchPitch: number;
  porchHalfX: number;
  /** Thickness of the roof. */
  thickness: number;
}

type V3 = [number, number, number];
type Uv = (p: V3) => [number, number];

const SHINGLE_TILE = 1.6;
const LOG_TILE = 1.4;
const BOARD_TILE = 1.2;
const TRIM = [0.82, 0.76, 0.66, 1];

const sub = (a: V3, b: V3): V3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const cross = (a: V3, b: V3): V3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const dot = (a: V3, b: V3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const unit = (a: V3): V3 => {
  const l = Math.hypot(...a) || 1;
  return [a[0] / l, a[1] / l, a[2] / l];
};

/** Triangles by material, each with positions, normals and texture coordinates. */
class Mesh {
  readonly parts = [0, 1, 2, 3].map(() => ({ positions: [] as number[], normals: [] as number[], uvs: [] as number[] }));

  /** A flat polygon (3 or 4 corners) facing toward `outward`. */
  face(material: number, corners: V3[], outward: V3, uv: Uv): void {
    let normal = unit(cross(sub(corners[1]!, corners[0]!), sub(corners[corners.length - 1]!, corners[0]!)));
    let order = corners;
    if (dot(normal, outward) < 0) {
      normal = [-normal[0], -normal[1], -normal[2]];
      order = [...corners].reverse();
    }
    const part = this.parts[material]!;
    const triangles = order.length === 4 ? [[0, 1, 2], [0, 2, 3]] : [[0, 1, 2]];
    for (const triangle of triangles) {
      for (const index of triangle) {
        const p = order[index]!;
        part.positions.push(...p);
        part.normals.push(...normal);
        part.uvs.push(...uv(p));
      }
    }
  }

  /**
   * A slab: its top surface given by four corners going round, its underside straight below it by
   * `depth`, and its four edges trimmed.
   */
  slab(top: V3[], depth: number, topMaterial: number, bottomMaterial: number, topUv: Uv, bottomUv: Uv): void {
    const bottom = top.map((p): V3 => [p[0], p[1] - depth, p[2]]);
    const up = unit(cross(sub(top[1]!, top[0]!), sub(top[3]!, top[0]!)));
    const upward: V3 = up[1] >= 0 ? up : [-up[0], -up[1], -up[2]];
    this.face(topMaterial, top, upward, topUv);
    this.face(bottomMaterial, bottom, [-upward[0], -upward[1], -upward[2]], bottomUv);
    const middle: V3 = [0, 0, 0];
    for (const p of top) for (let i = 0; i < 3; i++) middle[i]! += p[i]! / 4;
    for (let i = 0; i < 4; i++) {
      const a = top[i]!;
      const b = top[(i + 1) % 4]!;
      const edgeMiddle: V3 = [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2, (a[2] + b[2]) / 2];
      const outward = sub(edgeMiddle, middle);
      outward[1] = 0;
      this.face(3, [a, b, bottom[(i + 1) % 4]!, bottom[i]!], outward, () => [0, 0]);
    }
  }
}

export function roofMesh(plan: RoofPlan): Mesh {
  const mesh = new Mesh();
  const tan = Math.tan((plan.pitch * Math.PI) / 180);
  const rise = plan.halfZ * tan;
  const x0 = -plan.halfX - plan.gable;
  const x1 = plan.halfX + plan.gable;
  const t = plan.thickness;
  const slopeV = (z: number, y: number) => Math.hypot(z, y);
  // The ridge sits a slab's thickness above the walls' apex, so the gables close under it.
  const lift = t / Math.cos((plan.pitch * Math.PI) / 180);
  const northEaveZ = -plan.halfZ - plan.eave;
  const northEaveY = -plan.eave * tan + lift;
  const ridgeY = rise + lift;
  const shingleUv = (along: (p: V3) => number): Uv => (p) => [p[0] / SHINGLE_TILE, along(p) / SHINGLE_TILE];
  const boardUv: Uv = (p) => [p[0] / BOARD_TILE, p[2] / BOARD_TILE];
  // North slope, from the ridge down past the north wall.
  mesh.slab([[x0, ridgeY, 0], [x1, ridgeY, 0], [x1, northEaveY, northEaveZ], [x0, northEaveY, northEaveZ]], lift, 0, 2,
    shingleUv((p) => slopeV(p[2], p[1] - ridgeY)), boardUv);
  // South slope, from the ridge to the south wall, where the porch roof carries on.
  mesh.slab([[x0, ridgeY, 0], [x1, ridgeY, 0], [x1, lift, plan.halfZ], [x0, lift, plan.halfZ]], lift, 0, 2,
    shingleUv((p) => slopeV(p[2], p[1] - ridgeY)), boardUv);
  // The porch roof, shallower, over the whole front.
  const porchTan = Math.tan((plan.porchPitch * Math.PI) / 180);
  const porchLift = t / Math.cos((plan.porchPitch * Math.PI) / 180);
  const porchEndY = lift - (plan.porchTo - plan.halfZ) * porchTan;
  const px0 = -plan.porchHalfX;
  const px1 = plan.porchHalfX;
  mesh.slab([[px0, lift, plan.halfZ], [px1, lift, plan.halfZ], [px1, porchEndY, plan.porchTo], [px0, porchEndY, plan.porchTo]], porchLift, 0, 2,
    shingleUv((p) => p[2] - plan.halfZ), boardUv);
  // A ridge cap along the top.
  mesh.slab([[x0 - 0.02, ridgeY + 0.09, -0.13], [x1 + 0.02, ridgeY + 0.09, -0.13], [x1 + 0.02, ridgeY + 0.09, 0.13], [x0 - 0.02, ridgeY + 0.09, 0.13]], 0.12, 3, 3, () => [0, 0], () => [0, 0]);
  // The gable ends, in logs, from the tops of the walls up under the ridge.
  for (const side of [-1, 1]) {
    const x = side * plan.halfX;
    mesh.face(1, [[x, 0, -plan.halfZ], [x, 0, plan.halfZ], [x, rise, 0]], [side, 0, 0], (p) => [p[2] / LOG_TILE, p[1] / LOG_TILE]);
  }
  return mesh;
}

/** Writes the roof as a GLB with its three textures inside it. */
export function buildRoofGlb(plan: RoofPlan, textures: RoofTextures, generator: string): Uint8Array {
  const mesh = roofMesh(plan);
  const chunks: Uint8Array[] = [];
  const views: Record<string, number>[] = [];
  const accessors: Record<string, unknown>[] = [];
  let offset = 0;
  const addView = (bytes: Uint8Array, target?: number): number => {
    const padded = new Uint8Array((bytes.byteLength + 3) & ~3);
    padded.set(bytes);
    views.push({ buffer: 0, byteOffset: offset, byteLength: bytes.byteLength, ...(target ? { target } : {}) });
    chunks.push(padded);
    offset += padded.byteLength;
    return views.length - 1;
  };
  const addAccessor = (values: number[], type: 'VEC2' | 'VEC3', size: number): number => {
    const data = new Float32Array(values);
    const view = addView(new Uint8Array(data.buffer), 34962);
    const min: number[] = [];
    const max: number[] = [];
    for (let c = 0; c < size; c++) {
      let lo = Infinity;
      let hi = -Infinity;
      for (let i = c; i < values.length; i += size) {
        lo = Math.min(lo, values[i]!);
        hi = Math.max(hi, values[i]!);
      }
      min.push(lo);
      max.push(hi);
    }
    accessors.push({ bufferView: view, componentType: 5126, count: values.length / size, type, ...(type === 'VEC3' ? { min, max } : {}) });
    return accessors.length - 1;
  };
  const primitives = mesh.parts.flatMap((part, material) => {
    if (!part.positions.length) return [];
    return [{
      attributes: { POSITION: addAccessor(part.positions, 'VEC3', 3), NORMAL: addAccessor(part.normals, 'VEC3', 3), TEXCOORD_0: addAccessor(part.uvs, 'VEC2', 2) },
      material,
    }];
  });
  const images = [textures.shingles, textures.logs, textures.boards].map((png) => ({ bufferView: addView(png), mimeType: 'image/png' }));
  const textured = (index: number, roughness: number) => ({ pbrMetallicRoughness: { baseColorTexture: { index }, metallicFactor: 0, roughnessFactor: roughness } });
  const json = {
    asset: { version: '2.0', generator },
    scene: 0,
    scenes: [{ nodes: [0] }],
    nodes: [{ mesh: 0, name: 'cottage-roof' }],
    meshes: [{ primitives }],
    materials: [
      { name: 'shingles', ...textured(0, 0.92) },
      { name: 'logs', ...textured(1, 0.85) },
      { name: 'boards', ...textured(2, 0.8) },
      { name: 'trim', pbrMetallicRoughness: { baseColorFactor: TRIM, metallicFactor: 0, roughnessFactor: 0.75 } },
    ],
    samplers: [{ magFilter: 9729, minFilter: 9987, wrapS: 10497, wrapT: 10497 }],
    textures: images.map((_, source) => ({ source, sampler: 0 })),
    images,
    accessors,
    bufferViews: views,
    buffers: [{ byteLength: offset }],
  };
  const text = new TextEncoder().encode(JSON.stringify(json));
  const jsonChunk = new Uint8Array((text.byteLength + 3) & ~3).fill(0x20);
  jsonChunk.set(text);
  const out = new Uint8Array(12 + 8 + jsonChunk.byteLength + 8 + offset);
  const view = new DataView(out.buffer);
  view.setUint32(0, 0x46546c67, true);
  view.setUint32(4, 2, true);
  view.setUint32(8, out.byteLength, true);
  view.setUint32(12, jsonChunk.byteLength, true);
  view.setUint32(16, 0x4e4f534a, true);
  out.set(jsonChunk, 20);
  view.setUint32(20 + jsonChunk.byteLength, offset, true);
  view.setUint32(24 + jsonChunk.byteLength, 0x004e4942, true);
  let at = 28 + jsonChunk.byteLength;
  for (const chunk of chunks) {
    out.set(chunk, at);
    at += chunk.byteLength;
  }
  return out;
}
