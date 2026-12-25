/**
 * Skyreach's large models, built in code: spires of layered rock with grass on their crowns, stones
 * that hang in the air, the broken ring that is the place's landmark, and ruined columns. Each is one
 * GLB with the project's own rock texture inside it and its tints in vertex colours.
 */
import { fbm, smoothstep } from './lakeside-world.ts';

type V3 = [number, number, number];
interface Part { material: number; positions: number[]; normals: number[]; uvs: number[]; colors: number[]; indices: number[] }
export interface Model { name: string; parts: Part[] }

const part = (material: number): Part => ({ material, positions: [], normals: [], uvs: [], colors: [], indices: [] });
const ROCK = 0;
const METAL = 1;
const GLOW = 2;
/** Dressed stone, smoother than living rock. */
const CUT = 3;
const mix = (a: number, b: number, t: number) => a + (b - a) * t;
const mix3 = (a: V3, b: V3, t: number): V3 => [mix(a[0], b[0], t), mix(a[1], b[1], t), mix(a[2], b[2], t)];

/** A closed surface over rings of points, its normals from the shape it makes. */
function skin(out: Part, rings: V3[][], tile: number, tint: (p: V3, n: V3) => V3): void {
  const rows = rings.length;
  const columns = rings[0]!.length;
  const base = out.positions.length / 3;
  const at = (r: number, c: number) => rings[Math.max(0, Math.min(rows - 1, r))]![((c % columns) + columns) % columns]!;
  let along = 0;
  for (let r = 0; r < rows; r++) {
    if (r) along += Math.hypot(...[0, 1, 2].map((i) => at(r, 0)[i]! - at(r - 1, 0)[i]!) as V3);
    let round = 0;
    for (let c = 0; c <= columns; c++) {
      const p = at(r, c);
      if (c) round += Math.hypot(...[0, 1, 2].map((i) => at(Math.floor(rows / 2), c)[i]! - at(Math.floor(rows / 2), c - 1)[i]!) as V3);
      const u = [0, 1, 2].map((i) => at(r, c + 1)[i]! - at(r, c - 1)[i]!) as V3;
      const v = [0, 1, 2].map((i) => at(r + 1, c)[i]! - at(r - 1, c)[i]!) as V3;
      let n: V3 = [v[1] * u[2] - v[2] * u[1], v[2] * u[0] - v[0] * u[2], v[0] * u[1] - v[1] * u[0]];
      const l = Math.hypot(...n);
      n = l < 1e-6 ? [0, r === 0 ? -1 : 1, 0] : [n[0] / l, n[1] / l, n[2] / l];
      out.positions.push(...p);
      out.normals.push(...n);
      out.uvs.push(round / tile, along / tile);
      out.colors.push(...tint(p, n));
    }
  }
  for (let r = 0; r + 1 < rows; r++) for (let c = 0; c < columns; c++) {
    const i = base + r * (columns + 1) + c;
    const j = i + columns + 1;
    out.indices.push(i, j, i + 1, i + 1, j, j + 1);
  }
}

const STONE: V3 = [0.98, 0.93, 0.87];
const STONE_COOL: V3 = [0.62, 0.68, 0.78];
const MOSS: V3 = [0.5, 0.78, 0.26];

/** Rock in layers: hard bands stand out, soft ones weather back, and grass takes what faces up. */
function rockTint(height: number, green: number) {
  return (p: V3, n: V3): V3 => {
    const band = 0.5 + 0.5 * fbm(p[0] * 0.3, p[1] * 2.6, 9, 83, 3);
    const stone = mix3(STONE_COOL, STONE, smoothstep(0.2, 0.8, band));
    const foot = mix(0.72, 1, smoothstep(0, height * 0.25, p[1]));
    // Thicker toward the crown, where rain and light reach it, trailing down the ledges below.
    const crown = smoothstep(0.55, 1, p[1] / height);
    const moss = green * smoothstep(0.5 - 0.42 * crown, 0.82 - 0.42 * crown, n[1] + 0.34 * fbm(p[0], p[2] + p[1] * 0.3, 7, 89));
    return mix3([stone[0] * foot, stone[1] * foot, stone[2] * foot], MOSS, moss);
  };
}

export function spire(name: string, seed: number, height: number, radius: number, lean: number): Model {
  const rock = part(ROCK);
  const around = 56;
  const rows = 84;
  const rings: V3[][] = [];
  for (let r = 0; r <= rows; r++) {
    const t = r / rows;
    const y = height * Math.min(1, t * 1.06);
    const cap = Math.max(0, (t - 0.8) / 0.2);
    // Wide at the foot, a waist, then a shoulder under the crown.
    const profile = 1.25 - 0.62 * smoothstep(0, 0.42, t) + 0.16 * smoothstep(0.5, 0.78, t);
    // Ledges: the radius steps back and out again with height.
    const ring: V3[] = [];
    for (let c = 0; c < around; c++) {
      const a = (c / around) * Math.PI * 2;
      const dx = Math.cos(a);
      const dz = Math.sin(a);
      // Buttresses and clefts run up the rock, breaking its outline.
      const cleft = 1 - 0.34 * Math.pow(1 - Math.abs(fbm(dx * 14 + seed * 9, dz * 14 + y * 0.05, 11, seed)), 6);
      const lump = 1 + 0.42 * fbm(dx * 15 + seed * 31, dz * 15 + y * 0.16, 17, seed + 3) + 0.1 * fbm(dx * 26, dz * 26 + y * 0.5, 7, seed + 5);
      // Ledges run round it unevenly, each at its own height on each side.
      const at = (y / height) * 5.5 + 1.1 * fbm(dx * 9 + seed, dz * 9 + y * 0.06, 9, seed + 9) + 20;
      const ledge = 0.17 * smoothstep(0, 0.75, at - Math.floor(at)) * (1 - smoothstep(0.86, 1, at - Math.floor(at)));
      const reach = radius * (profile + ledge) * cleft * lump * Math.sqrt(Math.max(0, 1 - cap * cap));
      ring.push([dx * reach + lean * height * t * t, y + cap * radius * 0.1 * fbm(dx * 9, dz * 9, 5, seed), dz * reach]);
    }
    rings.push(ring);
  }
  skin(rock, rings, 17, rockTint(height, 1));
  return { name, parts: [rock] };
}

/** A weathered rock lying on the ground: a lumpy dome, wider than it is high, with its foot below its origin. */
export function boulder(name: string, seed: number, radius: number): Model {
  const rock = part(ROCK);
  const around = 36;
  const rows = 22;
  const rings: V3[][] = [];
  for (let r = 0; r <= rows; r++) {
    const a = (r / rows) * Math.PI * 0.62 - Math.PI * 0.12;
    const ring: V3[] = [];
    for (let c = 0; c < around; c++) {
      const b = (c / around) * Math.PI * 2;
      const across = r === rows ? 0 : Math.cos(a);
      const lump = 1 + 0.42 * fbm(Math.cos(b) * across * 9 + seed * 17, Math.sin(b) * across * 9 + Math.sin(a) * 7, 7, seed) + 0.1 * fbm(Math.cos(b) * across * 24, Math.sin(b) * across * 24 + Math.sin(a) * 16, 5, seed + 1);
      ring.push([Math.cos(b) * across * radius * lump, Math.sin(a) * radius * 0.72 * lump, Math.sin(b) * across * radius * lump * 0.86]);
    }
    rings.push(ring);
  }
  skin(rock, rings, Math.max(2, radius * 1.6), rockTint(radius * 0.8, 0.55));
  return { name, parts: [rock] };
}

/** A stone hanging in the air: flat and green above, drawn to a point below. */
export function floatingStone(name: string, seed: number, radius: number): Model {
  const rock = part(ROCK);
  const around = 40;
  const rows = 34;
  const depth = radius * 1.45;
  const rings: V3[][] = [];
  for (let r = 0; r <= rows; r++) {
    const t = r / rows;
    const under = Math.min(1, t / 0.86);
    const top = Math.max(0, (t - 0.86) / 0.14);
    const profile = Math.pow(under, 0.62) * Math.sqrt(Math.max(0, 1 - top * top));
    const ring: V3[] = [];
    for (let c = 0; c < around; c++) {
      const a = (c / around) * Math.PI * 2;
      const reach = radius * profile * (1 + 0.36 * fbm(Math.cos(a) * 12 + seed * 13, Math.sin(a) * 12 + under * 9, 9, seed));
      ring.push([Math.cos(a) * reach, depth * under + top * radius * 0.12, Math.sin(a) * reach]);
    }
    rings.push(ring);
  }
  skin(rock, rings, 6, rockTint(depth, 1));
  return { name, parts: [rock] };
}

/** A flat-shaded box turned by `turn`, for cut stone. */
function block(out: Part, centre: V3, size: V3, turn: (p: V3) => V3, tint: V3, tile = 5): void {
  const h: V3 = [size[0] / 2, size[1] / 2, size[2] / 2];
  for (const axis of [0, 1, 2]) for (const sign of [-1, 1]) {
    const u = (axis + 1) % 3;
    const v = (axis + 2) % 3;
    const corners = [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([a, b]) => {
      const p: V3 = [0, 0, 0];
      p[axis] = sign * h[axis]!;
      p[u] = a! * h[u]!;
      p[v] = b! * h[v]!;
      return p;
    });
    const placed = corners.map((p) => turn([p[0] + centre[0], p[1] + centre[1], p[2] + centre[2]]));
    if (sign < 0) { placed.reverse(); corners.reverse(); }
    const [a, b, c] = placed as [V3, V3, V3];
    const e = [b[0] - a[0], b[1] - a[1], b[2] - a[2]] as V3;
    const f = [c[0] - a[0], c[1] - a[1], c[2] - a[2]] as V3;
    const n: V3 = [e[1] * f[2] - e[2] * f[1], e[2] * f[0] - e[0] * f[2], e[0] * f[1] - e[1] * f[0]];
    const l = Math.hypot(...n) || 1;
    const base = out.positions.length / 3;
    placed.forEach((p, i) => {
      out.positions.push(...p);
      out.normals.push(n[0] / l, n[1] / l, n[2] / l);
      out.uvs.push((corners[i]![u]! + centre[u]!) / tile, (corners[i]![v]! + centre[v]!) / tile);
      out.colors.push(...tint);
    });
    out.indices.push(base, base + 1, base + 2, base, base + 2, base + 3);
  }
}

/**
 * The landmark: a ring of pale stone standing on edge, split into segments of uneven depth, broken near
 * its top, with a line of light still running round its inner face. Its foot is below the ground.
 */
export function brokenRing(radius: number): Model {
  const stone = part(CUT);
  const metal = part(METAL);
  const glow = part(GLOW);
  const segments = 64;
  const noise = (i: number, seed: number) => 0.5 + 0.5 * Math.sin(i * 127.1 + seed * 311.7) * Math.cos(i * 74.7 + seed);
  for (let i = 0; i < segments; i++) {
    const a = (i / segments) * Math.PI * 2;
    const degrees = (a * 180) / Math.PI;
    // The break, just past the top on one side, with stones left hanging in it.
    const gap = degrees > 52 && degrees < 100;
    const hanging = gap && i % 3 === 0;
    if (gap && !hanging) continue;
    const drift = hanging ? 5 + 9 * noise(i, 3) : 0;
    const spin = hanging ? (noise(i, 5) - 0.5) * 0.9 : 0;
    const turn = (p: V3): V3 => {
      // Out along the ring's radius, then round it, then tipped back a little.
      const sx = p[0] * Math.cos(spin) - p[1] * Math.sin(spin);
      const sy = p[0] * Math.sin(spin) + p[1] * Math.cos(spin);
      const r = radius + drift + sy;
      const x = Math.cos(a) * r - Math.sin(a) * sx;
      const y = Math.sin(a) * r + Math.cos(a) * sx;
      const tip = 0.1;
      return [x, y * Math.cos(tip) - p[2] * Math.sin(tip) + radius * 0.72, p[2] * Math.cos(tip) + y * Math.sin(tip)];
    };
    const arc = (2 * Math.PI * (radius + 6)) / segments;
    // Weathered: darker and greener toward the foot, where the lake's damp reaches.
    const shade = 0.5 + 0.26 * noise(i, 7);
    const damp = smoothstep(0.2, -0.75, Math.sin(a));
    const tint = mix3([shade, shade * 0.95, shade * 0.87], [shade * 0.6, shade * 0.74, shade * 0.52], damp);
    const thick = 9 + (i % 4 === 0 ? 3 : 0) + 1.6 * noise(i, 1);
    block(stone, [0, thick / 2, 0], [arc * (hanging ? 0.8 : 1.02), thick, 12], turn, tint);
    // Raised collars and a recessed inner band.
    if (i % 4 === 0) block(metal, [0, thick / 2, 0], [arc * 0.34, thick + 1.6, 13.8], turn, [1, 1, 1]);
    block(metal, [0, -0.5, 0], [arc * (hanging ? 0.8 : 1.02), 1, 7] , turn, [0.8, 0.85, 0.9]);
    if (!hanging && i % 8 !== 5) block(glow, [0, -1.05, 0], [arc * 0.9, 0.2, 2.2], turn, [1, 1, 1]);
    for (const side of [-1, 1]) if (!hanging && i % 2) block(glow, [0, thick * 0.5, side * 6.05], [arc * 0.55, 0.7, 0.14], turn, [1, 1, 1]);
  }
  return { name: 'broken-ring', parts: [stone, metal, glow] };
}

/** A fluted column on a plinth, broken off at `height`, with a line of light in its shaft. */
export function column(name: string, seed: number, height: number, whole: boolean): Model {
  const stone = part(CUT);
  const glow = part(GLOW);
  const still = (p: V3) => p;
  block(stone, [0, 0.1, 0], [2.6, 1.0, 2.6], still, [0.62, 0.6, 0.54], 3);
  block(stone, [0, 0.85, 0], [2.1, 0.5, 2.1], still, [0.72, 0.69, 0.62], 3);
  const around = 32;
  const rows = 14;
  const rings: V3[][] = [];
  for (let r = 0; r <= rows; r++) {
    const t = r / rows;
    const ring: V3[] = [];
    for (let c = 0; c < around; c++) {
      const a = (c / around) * Math.PI * 2;
      const reach = (0.78 - 0.12 * t) * (c % 4 < 2 ? 1 : 0.92) * (r === rows ? 0 : 1);
      const jag = whole ? 0 : smoothstep(0.7, 0.95, t) * 1.5 * fbm(Math.cos(a) * 5, Math.sin(a) * 5, 3, seed);
      ring.push([Math.cos(a) * reach, 1 + (height - 1) * Math.min(1, t * 1.05) + jag, Math.sin(a) * reach]);
    }
    rings.push(ring);
  }
  skin(stone, rings, 3, rockTint(height, whole ? 0.2 : 0.6));
  if (whole) {
    block(stone, [0, height + 0.3, 0], [2.0, 0.7, 2.0], still, [0.72, 0.69, 0.62], 3);
    block(stone, [0, height + 0.85, 0], [2.5, 0.5, 2.5], still, [0.66, 0.63, 0.57], 3);
  }
  block(glow, [0, 2.6, 0.78], [0.1, 1.7, 0.05], still, [1, 1, 1]);
  return { name, parts: [stone, glow] };
}

/** Writes a model as a GLB. `rock` and `cut` are the images its stone is drawn with; only what it uses is stored. */
export function modelGlb(model: Model, rock: Uint8Array, cut: Uint8Array, glow: V3, generator: string): Uint8Array {
  const chunks: Uint8Array[] = [];
  const views: Record<string, number>[] = [];
  const accessors: Record<string, unknown>[] = [];
  let offset = 0;
  const view = (bytes: Uint8Array, target?: number): number => {
    const padded = new Uint8Array((bytes.byteLength + 3) & ~3);
    padded.set(bytes);
    views.push({ buffer: 0, byteOffset: offset, byteLength: bytes.byteLength, ...(target ? { target } : {}) });
    chunks.push(padded);
    offset += padded.byteLength;
    return views.length - 1;
  };
  const floats = (values: number[], size: 2 | 3, bounds = false): number => {
    const data = new Float32Array(values);
    const low = Array(size).fill(Infinity) as number[];
    const high = Array(size).fill(-Infinity) as number[];
    data.forEach((v, i) => { low[i % size] = Math.min(low[i % size]!, v); high[i % size] = Math.max(high[i % size]!, v); });
    accessors.push({ bufferView: view(new Uint8Array(data.buffer), 34962), componentType: 5126, count: values.length / size, type: size === 2 ? 'VEC2' : 'VEC3', ...(bounds ? { min: low, max: high } : {}) });
    return accessors.length - 1;
  };
  const parts = model.parts.filter((p) => p.indices.length);
  const used = [...new Set(parts.map((p) => p.material))];
  const primitives = parts.map((p) => {
    const attributes = { POSITION: floats(p.positions, 3, true), NORMAL: floats(p.normals, 3), TEXCOORD_0: floats(p.uvs, 2), COLOR_0: floats(p.colors, 3) };
    accessors.push({ bufferView: view(new Uint8Array(new Uint32Array(p.indices).buffer), 34963), componentType: 5125, count: p.indices.length, type: 'SCALAR' });
    return { attributes, indices: accessors.length - 1, material: used.indexOf(p.material) };
  });
  const materials: Record<string, unknown>[] = [
    { name: 'stone', pbrMetallicRoughness: { baseColorTexture: { index: 0 }, metallicFactor: 0, roughnessFactor: 0.92 } },
    { name: 'bronze', pbrMetallicRoughness: { baseColorFactor: [0.2, 0.19, 0.2, 1], metallicFactor: 0.55, roughnessFactor: 0.42 } },
    { name: 'light', pbrMetallicRoughness: { baseColorFactor: [0.02, 0.02, 0.02, 1], metallicFactor: 0, roughnessFactor: 1 }, emissiveFactor: glow, extensions: { KHR_materials_emissive_strength: { emissiveStrength: 9 } } },
  ];
  const images = [...(used.includes(ROCK) ? [rock] : []), ...(used.includes(CUT) ? [cut] : [])].map((png) => ({ bufferView: view(png), mimeType: 'image/png' }));
  materials.push({ name: 'cut stone', pbrMetallicRoughness: { baseColorTexture: { index: images.length - 1 }, metallicFactor: 0, roughnessFactor: 0.78 } });
  const json = {
    asset: { version: '2.0', generator },
    extensionsUsed: used.includes(GLOW) ? ['KHR_materials_emissive_strength'] : undefined,
    scene: 0, scenes: [{ nodes: [0] }], nodes: [{ mesh: 0, name: model.name }], meshes: [{ primitives }],
    materials: used.map((m) => materials[m]),
    samplers: [{ magFilter: 9729, minFilter: 9987, wrapS: 10497, wrapT: 10497 }],
    textures: images.map((_, source) => ({ source, sampler: 0 })),
    images,
    accessors, bufferViews: views, buffers: [{ byteLength: offset }],
  };
  const text = new TextEncoder().encode(JSON.stringify(json));
  const head = new Uint8Array((text.byteLength + 3) & ~3).fill(0x20);
  head.set(text);
  const out = new Uint8Array(28 + head.byteLength + offset);
  const data = new DataView(out.buffer);
  [0x46546c67, 2, out.byteLength, head.byteLength, 0x4e4f534a].forEach((v, i) => data.setUint32(i * 4, v, true));
  out.set(head, 20);
  data.setUint32(20 + head.byteLength, offset, true);
  data.setUint32(24 + head.byteLength, 0x004e4942, true);
  let at = 28 + head.byteLength;
  for (const chunk of chunks) { out.set(chunk, at); at += chunk.byteLength; }
  return out;
}
