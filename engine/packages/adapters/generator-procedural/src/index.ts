import { GeneratorError, type GeneratorOutput, type GeneratorProvider } from '@yuri3d/asset-pipeline';
import { Type, validate, type GenerationRequest, type Static } from '@yuri3d/schema';
import * as THREE from 'three';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';

export type GlbPart = [geometry: THREE.BufferGeometry, color: string, position?: [number, number, number], rotation?: [number, number, number], scale?: [number, number, number]];

/** Writes a GLB by hand, so the bytes depend only on the geometry and not on an exporter version. */
export function buildGlb(parts: GlbPart[], generator: string): Uint8Array {
  const colors = [...new Set(parts.map((part) => part[1]))];
  const views: { buffer: 0; byteOffset: number; byteLength: number; target: number }[] = [];
  const accessors: Record<string, unknown>[] = [];
  const chunks: Uint8Array[] = [];
  let offset = 0;
  const add = (data: Float32Array | Uint32Array, target: number, accessor: Record<string, unknown>) => {
    const bytes = new Uint8Array(data.buffer, data.byteOffset, data.byteLength);
    views.push({ buffer: 0, byteOffset: offset, byteLength: bytes.byteLength, target });
    chunks.push(bytes);
    offset += bytes.byteLength;
    accessors.push({ bufferView: views.length - 1, byteOffset: 0, ...accessor });
    return accessors.length - 1;
  };
  const matrix = new THREE.Matrix4();
  const primitives = colors.map((color, material) => {
    const merged = mergeGeometries(parts.filter((part) => part[1] === color).map(([geometry, , position = [0, 0, 0], rotation = [0, 0, 0], scale = [1, 1, 1]]) => {
      matrix.compose(new THREE.Vector3(...position), new THREE.Quaternion().setFromEuler(new THREE.Euler(...rotation)), new THREE.Vector3(...scale));
      const flat = (geometry.index ? geometry.toNonIndexed() : geometry.clone()).applyMatrix4(matrix);
      flat.deleteAttribute('uv');
      flat.computeVertexNormals(); // non-indexed, so each face is flat, which suits a faceted look
      return flat;
    }))!;
    const position = merged.getAttribute('position') as THREE.BufferAttribute;
    merged.computeBoundingBox();
    const { min, max } = merged.boundingBox!;
    return {
      attributes: {
        POSITION: add(new Float32Array(position.array), 34962, { componentType: 5126, count: position.count, type: 'VEC3', min: [min.x, min.y, min.z], max: [max.x, max.y, max.z] }),
        NORMAL: add(new Float32Array(merged.getAttribute('normal').array), 34962, { componentType: 5126, count: position.count, type: 'VEC3' }),
      },
      indices: add(Uint32Array.from({ length: position.count }, (_, index) => index), 34963, { componentType: 5125, count: position.count, type: 'SCALAR' }),
      material,
    };
  });
  const toRgb = (color: string) => { const c = new THREE.Color(color); return [c.r, c.g, c.b, 1]; };
  const json = {
    asset: { version: '2.0', generator },
    scene: 0,
    scenes: [{ nodes: [0] }],
    nodes: [{ mesh: 0 }],
    meshes: [{ primitives }],
    materials: colors.map((color) => ({ pbrMetallicRoughness: { baseColorFactor: toRgb(color), metallicFactor: 0, roughnessFactor: 0.9 } })),
    accessors,
    bufferViews: views,
    buffers: [{ byteLength: offset }],
  };
  const pad = (bytes: Uint8Array, fill: number) => {
    const out = new Uint8Array((bytes.byteLength + 3) & ~3).fill(fill);
    out.set(bytes);
    return out;
  };
  const jsonChunk = pad(new TextEncoder().encode(JSON.stringify(json)), 0x20);
  const binary = new Uint8Array(offset);
  let at = 0;
  for (const chunk of chunks) {
    binary.set(chunk, at);
    at += chunk.byteLength;
  }
  const out = new Uint8Array(12 + 8 + jsonChunk.byteLength + 8 + binary.byteLength);
  const view = new DataView(out.buffer);
  view.setUint32(0, 0x46546c67, true);
  view.setUint32(4, 2, true);
  view.setUint32(8, out.byteLength, true);
  view.setUint32(12, jsonChunk.byteLength, true);
  view.setUint32(16, 0x4e4f534a, true);
  out.set(jsonChunk, 20);
  view.setUint32(20 + jsonChunk.byteLength, binary.byteLength, true);
  view.setUint32(24 + jsonChunk.byteLength, 0x004e4942, true);
  out.set(binary, 28 + jsonChunk.byteLength);
  return out;
}

const Triple = Type.Tuple([Type.Number(), Type.Number(), Type.Number()]);
const Placement = {
  color: Type.String({ pattern: '^#[0-9a-fA-F]{6}$' }),
  position: Type.Optional(Triple),
  rotation: Type.Optional(Triple),
  scale: Type.Optional(Triple),
};
const POSITIVE = { exclusiveMinimum: 0, maximum: 200 };

/** What this provider builds from. It has no model, so a prompt means nothing to it. */
export const RecipeParams = Type.Object({
  parts: Type.Array(Type.Union([
    Type.Object({ shape: Type.Literal('box'), size: Type.Tuple([Type.Number(POSITIVE), Type.Number(POSITIVE), Type.Number(POSITIVE)]), ...Placement }, { additionalProperties: false }),
    Type.Object({
      shape: Type.Literal('cylinder'),
      radiusTop: Type.Number({ minimum: 0, maximum: 200 }),
      radiusBottom: Type.Number({ minimum: 0, maximum: 200 }),
      height: Type.Number(POSITIVE),
      sides: Type.Optional(Type.Integer({ minimum: 3, maximum: 64 })),
      ...Placement,
    }, { additionalProperties: false }),
    Type.Object({ shape: Type.Literal('ball'), radius: Type.Number(POSITIVE), detail: Type.Optional(Type.Integer({ minimum: 0, maximum: 4 })), ...Placement }, { additionalProperties: false }),
  ]), { minItems: 1, maxItems: 256 }),
}, { additionalProperties: false });
export type RecipeParams = Static<typeof RecipeParams>;

const VARIATION_SCALE = 0.1;
const VARIATION_LIGHTNESS = 0.06;

/** A small seeded generator, so that a seed always gives the same prop on every machine. */
function seeded(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function partsOf(recipe: RecipeParams, seed?: number): GlbPart[] {
  const random = seed === undefined ? null : seeded(seed);
  const vary = (spread: number) => (random ? 1 + (random() * 2 - 1) * spread : 1);
  return recipe.parts.map((part): GlbPart => {
    let geometry: THREE.BufferGeometry;
    if (part.shape === 'box') geometry = new THREE.BoxGeometry(...part.size);
    else if (part.shape === 'cylinder') geometry = new THREE.CylinderGeometry(part.radiusTop, part.radiusBottom, part.height, part.sides ?? 10);
    else geometry = new THREE.IcosahedronGeometry(part.radius, part.detail ?? 1);
    const [x, y, z] = part.scale ?? [1, 1, 1];
    const size = vary(VARIATION_SCALE);
    const color = new THREE.Color(part.color);
    if (random) color.offsetHSL(0, 0, (random() * 2 - 1) * VARIATION_LIGHTNESS);
    return [geometry, random ? `#${color.getHexString()}` : part.color, part.position ?? [0, 0, 0], part.rotation ?? [0, 0, 0], [x * size, y * size, z * size]];
  });
}

/**
 * Builds a prop from a recipe of shapes in `params`. It needs no GPU or install, and the same request
 * always gives the same bytes. With a `seed`, each part varies a little in size and shade.
 */
export const proceduralProvider: GeneratorProvider = {
  id: 'procedural',
  version: '1',
  async generate(request: GenerationRequest): Promise<GeneratorOutput> {
    const checked = validate(RecipeParams, request.params);
    if (!checked.ok) throw new GeneratorError('BAD_PARAMS', `The procedural provider needs a recipe of parts in params: ${checked.errors.join('; ')}`);
    const bytes = buildGlb(partsOf(checked.value, request.seed), 'Yuri3DEngine procedural provider');
    return { bytes, ...(request.seed === undefined ? {} : { seed: request.seed }) };
  },
};
