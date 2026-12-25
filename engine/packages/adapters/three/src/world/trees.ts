import * as THREE from 'three';
import { THROUGH_GLSL, type WorldUniforms } from './materials.ts';

/**
 * Trees: five species made in code from a trunk, branches and cards of leaves (broadleaf, conifer,
 * birch, bush and urban palm), drawn as instances in three levels of detail, the farthest a picture
 * of the nearest. Each instance gets subtle hue variation, crown shading and wind sway.
 */

const SPECIES = 5;
type Lod = 0 | 1 | 2;

interface SpeciesShape {
  height: number;
  trunkHeight: number;
  trunkRadius: number;
  crownCenter: number;
  crownRadius: [number, number];
  cards: number;
  cardSize: number;
  bark: [number, number, number];
  leaf: [number, number, number];
  kind: 'broadleaf' | 'conifer' | 'palm';
}

const SHAPES: SpeciesShape[] = [
  { height: 9.5, trunkHeight: 3.1, trunkRadius: 0.22, crownCenter: 5.9, crownRadius: [3.3, 2.8], cards: 108, cardSize: 1.55, bark: [0.36, 0.3, 0.24], leaf: [0.22, 0.38, 0.12], kind: 'broadleaf' },
  { height: 14.5, trunkHeight: 1.7, trunkRadius: 0.22, crownCenter: 7.2, crownRadius: [2.6, 6.4], cards: 84, cardSize: 1.95, bark: [0.3, 0.24, 0.19], leaf: [0.11, 0.25, 0.13], kind: 'conifer' },
  { height: 11.5, trunkHeight: 4.1, trunkRadius: 0.14, crownCenter: 7.3, crownRadius: [2.2, 3.6], cards: 84, cardSize: 1.25, bark: [0.86, 0.84, 0.79], leaf: [0.36, 0.52, 0.17], kind: 'broadleaf' },
  { height: 1.7, trunkHeight: 0, trunkRadius: 0, crownCenter: 0.8, crownRadius: [1.2, 0.8], cards: 32, cardSize: 1.05, bark: [0.3, 0.25, 0.2], leaf: [0.21, 0.36, 0.14], kind: 'broadleaf' },
  { height: 10.5, trunkHeight: 7.8, trunkRadius: 0.19, crownCenter: 8.6, crownRadius: [3.2, 1.8], cards: 14, cardSize: 3.1, bark: [0.44, 0.37, 0.3], leaf: [0.2, 0.42, 0.14], kind: 'palm' },
];

function mulberry(seed: number) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** A tapered cylinder from a to b, with bark colour in its vertex colours. */
function limb(out: { p: number[]; n: number[]; uv: number[]; c: number[]; idx: number[] }, a: THREE.Vector3, b: THREE.Vector3, r0: number, r1: number, sides: number, color: [number, number, number], marks: boolean, random: () => number, curve = 0): void {
  const axis = new THREE.Vector3().subVectors(b, a);
  const length = axis.length();
  axis.normalize();
  const side = Math.abs(axis.y) < 0.9 ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(1, 0, 0);
  const u = new THREE.Vector3().crossVectors(axis, side).normalize();
  const v = new THREE.Vector3().crossVectors(axis, u).normalize();
  const rings = Math.max(2, Math.ceil(length / 1.1) + 1);
  const base = out.p.length / 3;
  for (let ring = 0; ring < rings; ring++) {
    const t = ring / (rings - 1);
    const r = r0 + (r1 - r0) * t;
    const bend = curve * Math.sin(t * Math.PI * 0.85);
    const centre = new THREE.Vector3().copy(a).addScaledVector(axis, length * t).addScaledVector(u, bend);
    for (let s = 0; s <= sides; s++) {
      const angle = (s / sides) * Math.PI * 2;
      const normal = new THREE.Vector3().copy(u).multiplyScalar(Math.cos(angle)).addScaledVector(v, Math.sin(angle));
      const p = new THREE.Vector3().copy(centre).addScaledVector(normal, r);
      out.p.push(p.x, p.y, p.z);
      out.n.push(normal.x, normal.y, normal.z);
      out.uv.push((s / sides) * 2, (length * t) / 1.2);
      const mark = marks && random() < 0.18 ? 0.25 : 1;
      const shade = 0.8 + 0.2 * t;
      out.c.push(color[0] * mark * shade, color[1] * mark * shade, color[2] * mark * shade);
    }
  }
  for (let ring = 0; ring + 1 < rings; ring++) for (let s = 0; s < sides; s++) {
    const i0 = base + ring * (sides + 1) + s;
    const i1 = i0 + sides + 1;
    out.idx.push(i0, i0 + 1, i1, i0 + 1, i1 + 1, i1);
  }
}

/**
 * A conifer's boughs: whorls up the trunk, long at the foot and short at the top, each a spray that
 * leaves the trunk level and droops to its tip, crossed by a second so it has body from the side.
 */
function boughs(out: { p: number[]; n: number[]; uv: number[]; c: number[]; idx: number[] }, shape: SpeciesShape, lod: Lod, random: () => number): void {
  const whorls = lod === 0 ? 17 : 12;
  const around = lod === 0 ? 7 : 5;
  const segments = lod === 0 ? 3 : 2;
  const foot = shape.trunkHeight * 0.75;
  for (let w = 0; w < whorls; w++) {
    const t = w / (whorls - 1);
    const y = foot + (shape.height - foot - 0.25) * (1 - Math.pow(1 - t, 1.12));
    const length = (shape.crownRadius[0] * 1.12 * Math.pow(1 - t, 0.82) + 0.42);
    const count = t > 0.85 ? around - 2 : around;
    for (let i = 0; i < count; i++) {
      const angle = ((i + (w % 2) * 0.5) / count) * Math.PI * 2 + (random() - 0.5) * 0.4;
      const reach = length * (0.8 + random() * 0.34);
      const width = reach * (lod === 0 ? 0.62 : 0.85);
      const droop = reach * (0.34 + random() * 0.16) * (1 - t * 0.7);
      const lift = t > 0.8 ? reach * 0.8 : reach * 0.1;
      const c = Math.cos(angle);
      const s = Math.sin(angle);
      const tint = (0.78 + random() * 0.32) * (0.72 + 0.4 * t);
      for (const roll of lod === 0 ? [0.32, -0.95] : [i % 2 ? 0.75 : -0.75]) {
        const base = out.p.length / 3;
        for (let k = 0; k <= segments; k++) {
          const v = k / segments;
          const px = c * reach * v;
          const pz = s * reach * v;
          const py = y + lift * v - droop * v * v;
          for (const side of [-0.5, 0.5]) {
            const across = side * width;
            out.p.push(px - s * across * Math.cos(roll), py + across * Math.sin(roll) - Math.abs(side) * width * 0.16 * v, pz + c * across * Math.cos(roll));
            const nx = c * 0.62 - s * side * 0.5;
            const nz = s * 0.62 + c * side * 0.5;
            const l = Math.hypot(nx, 0.72, nz);
            out.n.push(nx / l, 0.72 / l, nz / l);
            out.uv.push(side + 0.5, v);
            // Dark by the trunk, light at the tips.
            const shade = tint * (0.5 + 0.72 * v);
            out.c.push(shape.leaf[0] * shade, shape.leaf[1] * shade, shape.leaf[2] * shade);
          }
        }
        for (let k = 0; k < segments; k++) {
          const at = base + k * 2;
          out.idx.push(at, at + 1, at + 3, at, at + 3, at + 2);
        }
      }
    }
  }
}

/** One species at one level of detail: group 0 is wood, group 1 leaves. */
function speciesGeometry(species: number, lod: Lod): THREE.BufferGeometry {
  const shape = SHAPES[species]!;
  const random = mulberry(1000 + species * 17);
  const wood = { p: [] as number[], n: [] as number[], uv: [] as number[], c: [] as number[], idx: [] as number[] };
  const leaves = { p: [] as number[], n: [] as number[], uv: [] as number[], c: [] as number[], idx: [] as number[] };
  const sides = lod === 0 ? 7 : 4;

  if (shape.kind === 'palm') {
    const lean = 0.55;
    const top = new THREE.Vector3(0, shape.trunkHeight, 0);
    limb(wood, new THREE.Vector3(0, -0.35, 0), top, shape.trunkRadius * 1.15, shape.trunkRadius * 0.55, sides, shape.bark, false, random, lean);
    const crown = new THREE.Vector3(0, shape.trunkHeight, lean * Math.sin(0.85 * Math.PI));
    const fronds = lod === 0 ? shape.cards : 8;
    const segs = lod === 0 ? 4 : 2;
    for (let i = 0; i < fronds; i++) {
      const tier = i < fronds * 0.45 ? 0 : 1;
      const angle = (i / fronds) * Math.PI * 2 + (tier ? 0.28 : 0) + (random() - 0.5) * 0.25;
      const len = shape.cardSize * (tier ? 0.85 : 1.05) * (0.85 + random() * 0.25);
      const width = len * 0.34;
      const rise = tier ? 1.35 : 0.7;
      const droop = tier ? 1.4 : 2.1;
      const dirX = Math.cos(angle);
      const dirZ = Math.sin(angle);
      const sideX = -dirZ;
      const sideZ = dirX;
      const base = leaves.p.length / 3;
      const tint = 0.82 + random() * 0.32;
      for (let k = 0; k <= segs; k++) {
        const t = k / segs;
        const dist = t * len;
        const y = crown.y + Math.sin(t * Math.PI * 0.65) * rise - t * t * droop;
        const w = width * Math.sin(Math.min(1, t * 1.15) * Math.PI * 0.85 + 0.15);
        const shade = (0.72 + 0.35 * (1 - t * 0.35)) * tint;
        for (const s of [-0.5, 0.5]) {
          leaves.p.push(crown.x + dirX * dist + sideX * w * s, y - Math.abs(s) * 0.18 * t, crown.z + dirZ * dist + sideZ * w * s);
          const nx = dirX * 0.35 + sideX * s * 0.4;
          const nz = dirZ * 0.35 + sideZ * s * 0.4;
          const nl = Math.hypot(nx, 0.9, nz);
          leaves.n.push(nx / nl, 0.9 / nl, nz / nl);
          leaves.uv.push(s + 0.5, t);
          leaves.c.push(shape.leaf[0] * shade, shape.leaf[1] * shade, shape.leaf[2] * shade);
        }
      }
      for (let k = 0; k < segs; k++) {
        const i0 = base + k * 2;
        leaves.idx.push(i0, i0 + 1, i0 + 3, i0, i0 + 3, i0 + 2);
      }
    }
  } else {
    if (shape.trunkHeight > 0) {
      const top = new THREE.Vector3(0, shape.kind === 'conifer' ? shape.height * 0.92 : shape.trunkHeight + (shape.crownCenter - shape.trunkHeight) * 0.82, 0);
      limb(wood, new THREE.Vector3(0, -0.3, 0), top, shape.trunkRadius, shape.trunkRadius * 0.35, sides, shape.bark, species === 2, random);
      if (shape.kind === 'broadleaf') {
        const branches = lod === 0 ? 7 : 3;
        for (let i = 0; i < branches; i++) {
          const angle = (i / branches) * Math.PI * 2 + random() * 0.7;
          const from = new THREE.Vector3(0, shape.trunkHeight + random() * (shape.crownCenter - shape.trunkHeight), 0);
          const to = new THREE.Vector3(Math.cos(angle) * shape.crownRadius[0] * 0.78, from.y + shape.crownRadius[1] * (0.4 + random() * 0.6), Math.sin(angle) * shape.crownRadius[0] * 0.78);
          limb(wood, from, to, shape.trunkRadius * 0.45, shape.trunkRadius * 0.11, lod === 0 ? 5 : 3, shape.bark, species === 2, random);
        }
      }
    }
    if (shape.kind === 'conifer') boughs(leaves, shape, lod, random);
    // Leaf cards: in the crown's shell, facing every way, with normals pointing out of the crown so it lights as one soft volume.
    const cards = lod === 0 ? shape.cards : Math.max(10, Math.round(shape.cards * 0.3));
    const size = shape.cardSize * (lod === 0 ? 1 : 1.55);
    const centre = new THREE.Vector3(0, shape.crownCenter, 0);
    for (let i = 0; shape.kind !== 'conifer' && i < cards; i++) {
      const theta = random() * Math.PI * 2;
      const phi = Math.acos(1 - 2 * random());
      const shell = 0.5 + random() * 0.5;
      const position = new THREE.Vector3(Math.sin(phi) * Math.cos(theta) * shape.crownRadius[0] * shell, Math.cos(phi) * shape.crownRadius[1] * shell, Math.sin(phi) * Math.sin(theta) * shape.crownRadius[0] * shell).add(centre);
      const out = new THREE.Vector3().subVectors(position, new THREE.Vector3(0, position.y * 0.6 + centre.y * 0.4, 0)).normalize();
      const a = new THREE.Vector3(random() - 0.5, random() - 0.5, random() - 0.5).normalize();
      const b = new THREE.Vector3().crossVectors(a, out).normalize();
      const c = new THREE.Vector3().crossVectors(b, a).normalize();
      const s = size * (0.75 + random() * 0.5);
      const base = leaves.p.length / 3;
      const heightRatio = Math.max(0, Math.min(1, (position.y - shape.trunkHeight) / Math.max(0.5, shape.height - shape.trunkHeight)));
      // Gentle crown ambient occlusion so lower boughs stay dimensional without turning muddy.
      const crownAo = 0.8 + 0.28 * heightRatio;
      const tint = (0.86 + random() * 0.3) * crownAo;
      for (const [du, dv] of [[-0.5, -0.5], [0.5, -0.5], [0.5, 0.5], [-0.5, 0.5]] as const) {
        const p = new THREE.Vector3().copy(position).addScaledVector(a, du * s).addScaledVector(c, dv * s);
        leaves.p.push(p.x, p.y, p.z);
        const n = new THREE.Vector3().subVectors(p, centre).normalize().lerp(out, 0.5).normalize();
        leaves.n.push(n.x, n.y, n.z);
        leaves.uv.push(du + 0.5, dv + 0.5);
        leaves.c.push(shape.leaf[0] * tint, shape.leaf[1] * tint, shape.leaf[2] * tint);
      }
      leaves.idx.push(base, base + 1, base + 2, base, base + 2, base + 3);
    }
  }

  const geometry = new THREE.BufferGeometry();
  const offset = wood.p.length / 3;
  geometry.setAttribute('position', new THREE.Float32BufferAttribute([...wood.p, ...leaves.p], 3));
  geometry.setAttribute('normal', new THREE.Float32BufferAttribute([...wood.n, ...leaves.n], 3));
  geometry.setAttribute('uv', new THREE.Float32BufferAttribute([...wood.uv, ...leaves.uv], 2));
  geometry.setAttribute('color', new THREE.Float32BufferAttribute([...wood.c, ...leaves.c], 3));
  geometry.setIndex([...wood.idx, ...leaves.idx.map((i) => i + offset)]);
  geometry.addGroup(0, wood.idx.length, 0);
  geometry.addGroup(wood.idx.length, leaves.idx.length, 1);
  return geometry;
}

/** High-resolution leaf clusters, pine sprays or feathery palm fronds drawn into a canvas. */
function leafTexture(kind: SpeciesShape['kind'], seed: number): THREE.Texture {
  const size = 512;
  const canvas = typeof OffscreenCanvas !== 'undefined' ? new OffscreenCanvas(size, size) : Object.assign(document.createElement('canvas'), { width: size, height: size });
  const ctx = canvas.getContext('2d') as CanvasRenderingContext2D;
  const random = mulberry(seed);
  ctx.clearRect(0, 0, size, size);
  if (kind === 'palm') {
    // Central rachis running from base (v=0) to tip (v=1).
    ctx.strokeStyle = 'rgb(115,135,72)';
    ctx.lineWidth = 7;
    ctx.beginPath();
    ctx.moveTo(size * 0.5, 0);
    ctx.lineTo(size * 0.5, size);
    ctx.stroke();
    // Feathery leaflets sweeping outward along both sides.
    for (let i = 0; i < 64; i++) {
      const t = 0.04 + (i / 64) * 0.92;
      const y = t * size;
      const span = Math.sin(Math.min(1, t * 1.1) * Math.PI * 0.92) * size * 0.46;
      for (const side of [-1, 1]) {
        const g = 185 + random() * 65;
        ctx.fillStyle = `rgb(${Math.round(g * 0.72)},${Math.round(g)},${Math.round(g * 0.54)})`;
        ctx.beginPath();
        ctx.moveTo(size * 0.5, y - 3);
        ctx.quadraticCurveTo(size * 0.5 + side * span * 0.55, y + 6, size * 0.5 + side * span, y + 26 + random() * 14);
        ctx.quadraticCurveTo(size * 0.5 + side * span * 0.5, y + 18, size * 0.5, y + 5);
        ctx.closePath();
        ctx.fill();
      }
    }
  } else if (kind === 'conifer') {
    ctx.strokeStyle = 'rgb(74,60,44)';
    ctx.lineWidth = 5;
    ctx.beginPath();
    ctx.moveTo(size * 0.5, size);
    ctx.lineTo(size * 0.5, 0);
    ctx.stroke();
    for (let i = 0; i < 1600; i++) {
      const y = random() * size;
      const side = random() < 0.5 ? -1 : 1;
      const reach = (0.14 + 0.34 * (y / size)) * size * (0.55 + random() * 0.45);
      const g = 88 + random() * 88;
      ctx.strokeStyle = `rgb(${Math.round(g * 0.52)},${Math.round(g)},${Math.round(g * 0.58)})`;
      ctx.lineWidth = 2.4;
      ctx.beginPath();
      ctx.moveTo(size * 0.5, y);
      ctx.lineTo(size * 0.5 + side * reach * (0.35 + random() * 0.65), y + reach * 0.38 * (0.3 + random() * 0.7));
      ctx.stroke();
    }
  } else {
    // Subtle dark inner twigs to anchor the leaf cluster.
    ctx.strokeStyle = 'rgba(65,52,38,0.85)';
    ctx.lineWidth = 4;
    for (let b = 0; b < 5; b++) {
      const ang = (b / 5) * Math.PI * 2 + random() * 0.5;
      ctx.beginPath();
      ctx.moveTo(size * 0.5, size * 0.5);
      ctx.lineTo(size * 0.5 + Math.cos(ang) * size * 0.34, size * 0.5 + Math.sin(ang) * size * 0.34);
      ctx.stroke();
    }
    // Layered shaded leaf clusters: darker interior leaves first, brighter sunlit leaves on top.
    for (let pass = 0; pass < 2; pass++) {
      const count = pass === 0 ? 150 : 140;
      for (let i = 0; i < count; i++) {
        const x = size * (0.1 + random() * 0.8);
        const y = size * (0.1 + random() * 0.8);
        if (Math.hypot(x - size / 2, y - size / 2) > size * 0.45) continue;
        const g = (pass === 0 ? 155 : 195) + random() * 55;
        ctx.fillStyle = `rgb(${Math.round(g * 0.74)},${Math.round(g)},${Math.round(g * 0.56)})`;
        ctx.save();
        ctx.translate(x, y);
        ctx.rotate(random() * Math.PI * 2);
        const rx = 18 + random() * 14;
        const ry = 9 + random() * 7;
        ctx.beginPath();
        ctx.moveTo(-rx, 0);
        ctx.quadraticCurveTo(0, -ry, rx, 0);
        ctx.quadraticCurveTo(0, ry, -rx, 0);
        ctx.fill();
        ctx.restore();
      }
    }
  }
  const texture = new THREE.CanvasTexture(canvas as HTMLCanvasElement);
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = 4;
  return texture;
}

const INSTANCE_GLSL_PARS = /* glsl */ `
attribute vec4 aTree;
attribute float aYaw;
uniform vec2 uWind;
uniform vec4 uWeather;
uniform float uTreeHeight;
varying float vTreeVar;
varying float vTreeHeightFrac;
`;

/** Rotates, scales and places an instance, and bends its top downwind. */
const INSTANCE_GLSL = /* glsl */ `
{
  float cy = cos(aYaw); float sy = sin(aYaw);
  transformed = vec3(cy * transformed.x + sy * transformed.z, transformed.y, -sy * transformed.x + cy * transformed.z) * aTree.w;
  float h = clamp(transformed.y / max(0.5, uTreeHeight * aTree.w), 0.0, 1.0);
  float phase = uWeather.w * 1.7 + aTree.x * 0.13 + aTree.z * 0.17;
  float gust = 0.6 + 0.4 * sin(phase) * sin(phase * 0.37 + 1.3);
  vec2 bend = uWind * 0.018 * gust * h * h * uTreeHeight * aTree.w;
  bend += vec2(sin(phase * 3.1 + transformed.y), cos(phase * 2.7 + transformed.x)) * 0.022 * length(uWind) * h;
  transformed.xz += bend;
  transformed += aTree.xyz;
  vTreeVar = fract(sin(dot(aTree.xz, vec2(12.9898, 78.233))) * 43758.5453);
  vTreeHeightFrac = h;
}`;

const INSTANCE_NORMAL_GLSL = /* glsl */ `
{
  float cy = cos(aYaw); float sy = sin(aYaw);
  objectNormal = vec3(cy * objectNormal.x + sy * objectNormal.z, objectNormal.y, -sy * objectNormal.x + cy * objectNormal.z);
}`;

function instanced<T extends THREE.Material>(material: T, uniforms: WorldUniforms, height: number, key: string, foliageTint = false): T {
  const extra = { uTreeHeight: { value: height } };
  material.onBeforeCompile = (shader) => {
    shader.uniforms['uWind'] = uniforms.uWind;
    shader.uniforms['uWeather'] = uniforms.uWeather;
    if (foliageTint) Object.assign(shader.uniforms, { uSunDir: uniforms.uSunDir, uSunLight: uniforms.uSunLight });
    Object.assign(shader.uniforms, extra);
    shader.vertexShader = shader.vertexShader
      .replace('#include <common>', `#include <common>\n${INSTANCE_GLSL_PARS}`)
      .replace('#include <begin_vertex>', `#include <begin_vertex>\n${INSTANCE_GLSL}`);
    if (shader.vertexShader.includes('#include <beginnormal_vertex>')) shader.vertexShader = shader.vertexShader.replace('#include <beginnormal_vertex>', `#include <beginnormal_vertex>\n${INSTANCE_NORMAL_GLSL}`);
    if (foliageTint) {
      shader.fragmentShader = shader.fragmentShader
        .replace('#include <common>', '#include <common>\nvarying float vTreeVar;\nvarying float vTreeHeightFrac;\nuniform vec4 uWeather;\n' + THROUGH_GLSL)
        .replace('#include <emissivemap_fragment>', '#include <emissivemap_fragment>\ntotalEmissiveRadiance += yThrough(diffuseColor.rgb, -vViewPosition) * 0.6;')
        .replace('#include <color_fragment>', `#include <color_fragment>
// Per-tree hue & value variation plus snow dusting on upper boughs.
vec3 treeShift = mix(vec3(0.92, 1.0, 0.90), vec3(1.12, 1.04, 0.88), vTreeVar);
diffuseColor.rgb *= treeShift * (0.9 + 0.18 * vTreeHeightFrac);
diffuseColor.rgb = mix(diffuseColor.rgb, vec3(0.88, 0.91, 0.95), uWeather.y * smoothstep(0.45, 0.95, vTreeHeightFrac) * 0.7);`);
    }
  };
  material.customProgramCacheKey = () => key;
  return material;
}

interface SpeciesLod {
  mesh: THREE.Mesh<THREE.InstancedBufferGeometry, THREE.Material[]>;
  tree: THREE.InstancedBufferAttribute;
  yaw: THREE.InstancedBufferAttribute;
}

export interface TreeDistances {
  /** Full detail within this, in metres. */
  near: number;
  /** Fewer leaves within this; a picture beyond. */
  mid: number;
  /** None beyond this. */
  far: number;
}

/** Every tree near enough to draw, sorted each time the camera has moved far enough. */
export class TreeLayer {
  readonly group = new THREE.Group();
  private readonly lods: SpeciesLod[][] = [];
  private readonly chunks = new Map<string, Float32Array>();
  private readonly disposables: { dispose(): void }[] = [];
  private lastX = Infinity;
  private lastZ = Infinity;
  private dirty = true;
  private distances: TreeDistances;

  constructor(renderer: THREE.WebGLRenderer, uniforms: WorldUniforms, barkTexture: THREE.Texture | null, distances: TreeDistances) {
    this.distances = { ...distances };
    this.group.name = 'trees';
    for (let species = 0; species < SPECIES; species++) {
      const shape = SHAPES[species]!;
      const leaves = leafTexture(shape.kind, 50 + species);
      this.disposables.push(leaves);
      const bark = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.95, map: species === 2 ? null : barkTexture });
      if (bark.map) bark.color.setScalar(2.2);
      const leaf = new THREE.MeshStandardMaterial({ vertexColors: true, roughness: 0.72, map: leaves, alphaTest: 0.4, side: THREE.DoubleSide, alphaToCoverage: true });
      const depth = new THREE.MeshDepthMaterial({ depthPacking: THREE.RGBADepthPacking, map: leaves, alphaTest: 0.4 });
      instanced(bark, uniforms, shape.height, `tree-bark-${species}`);
      instanced(leaf, uniforms, shape.height, `tree-leaf-${species}`, true);
      instanced(depth, uniforms, shape.height, `tree-depth-${species}`);
      this.disposables.push(bark, leaf, depth);
      const lods: SpeciesLod[] = [];
      for (const lod of [0, 1] as Lod[]) {
        const base = speciesGeometry(species, lod);
        lods.push(this.makeLod(base, [bark, leaf], depth, lod === 0));
      }
      // The far picture: the near tree drawn once from the side onto two crossed cards.
      const { target, texture } = this.impostor(renderer, speciesGeometry(species, 0), leaves, barkTexture, shape);
      this.disposables.push(target, texture);
      const card = new THREE.MeshStandardMaterial({ map: texture, alphaTest: 0.45, side: THREE.DoubleSide, roughness: 0.85 });
      instanced(card, uniforms, shape.height, `tree-card-${species}`, true);
      this.disposables.push(card);
      lods.push(this.makeLod(crossedCards(shape), [card, card], null, false));
      this.lods.push(lods);
    }
  }

  /** Adjusts tree LOD radii at runtime (for adaptive quality). */
  setDistances(distances: TreeDistances): void {
    if (this.distances.near === distances.near && this.distances.mid === distances.mid && this.distances.far === distances.far) return;
    this.distances = { ...distances };
    this.dirty = true;
  }

  private makeLod(base: THREE.BufferGeometry, materials: THREE.Material[], depth: THREE.Material | null, castShadow: boolean): SpeciesLod {
    const geometry = new THREE.InstancedBufferGeometry();
    geometry.index = base.index;
    for (const [name, attribute] of Object.entries(base.attributes)) geometry.setAttribute(name, attribute);
    for (const group of base.groups) geometry.addGroup(group.start, group.count, group.materialIndex);
    const tree = new THREE.InstancedBufferAttribute(new Float32Array(4 * 1024), 4);
    const yaw = new THREE.InstancedBufferAttribute(new Float32Array(1024), 1);
    tree.setUsage(THREE.DynamicDrawUsage);
    yaw.setUsage(THREE.DynamicDrawUsage);
    geometry.setAttribute('aTree', tree);
    geometry.setAttribute('aYaw', yaw);
    geometry.instanceCount = 0;
    const mesh = new THREE.Mesh(geometry, materials);
    mesh.frustumCulled = false;
    mesh.castShadow = castShadow;
    mesh.receiveShadow = true;
    if (depth) mesh.customDepthMaterial = depth;
    this.group.add(mesh);
    this.disposables.push(geometry, base);
    return { mesh, tree, yaw };
  }

  /** Draws a tree onto a picture with no light, to be lit as a card in the world. */
  private impostor(renderer: THREE.WebGLRenderer, geometry: THREE.BufferGeometry, leaves: THREE.Texture, bark: THREE.Texture | null, shape: SpeciesShape): { target: THREE.WebGLRenderTarget; texture: THREE.Texture } {
    const width = 256;
    const height = Math.round(width * Math.min(2, shape.height / (shape.crownRadius[0] * 2 + 0.5)));
    const target = new THREE.WebGLRenderTarget(width, height, { colorSpace: THREE.SRGBColorSpace });
    const scene = new THREE.Scene();
    const mesh = new THREE.Mesh(geometry, [
      new THREE.MeshBasicMaterial({ vertexColors: true, map: bark }),
      new THREE.MeshBasicMaterial({ vertexColors: true, map: leaves, alphaTest: 0.4, side: THREE.DoubleSide }),
    ]);
    scene.add(mesh);
    const halfWidth = Math.max(shape.crownRadius[0] + 0.5, shape.height / 4);
    const camera = new THREE.OrthographicCamera(-halfWidth, halfWidth, shape.height + 0.2, shape.height + 0.2 - (halfWidth * 2 * height) / width, 0.1, 50);
    camera.position.set(0, 0, 20);
    camera.lookAt(0, 0, 0);
    camera.position.y = 0;
    const previousTarget = renderer.getRenderTarget();
    const previousClearColor = new THREE.Color();
    renderer.getClearColor(previousClearColor);
    const previousClear = renderer.getClearAlpha();
    const previousTone = renderer.toneMapping;
    renderer.toneMapping = THREE.NoToneMapping;
    renderer.setRenderTarget(target);
    renderer.setClearColor(0x000000, 0);
    renderer.clear();
    renderer.render(scene, camera);
    renderer.setRenderTarget(previousTarget);
    renderer.setClearColor(previousClearColor, previousClear);
    renderer.toneMapping = previousTone;
    for (const material of mesh.material) material.dispose();
    geometry.dispose();
    const texture = target.texture;
    (texture as THREE.Texture & { userData: { bottom: number; top: number; halfWidth: number } }).userData = { bottom: camera.bottom, top: camera.top, halfWidth };
    return { target, texture };
  }

  /** Takes a chunk's trees: 6 numbers each, as the builder makes them. */
  setChunk(key: string, trees: Float32Array | null): void {
    if (trees && trees.length) this.chunks.set(key, trees);
    else if (!this.chunks.delete(key)) return;
    this.dirty = true;
  }

  /** Sorts the trees by distance into their detail levels, when the camera has moved a few metres. */
  update(cameraX: number, cameraZ: number): boolean {
    if (!this.dirty && Math.hypot(cameraX - this.lastX, cameraZ - this.lastZ) < 6) return false;
    this.dirty = false;
    this.lastX = cameraX;
    this.lastZ = cameraZ;
    const counts = this.lods.map(() => [0, 0, 0]);
    const { near, mid, far } = this.distances;
    const write = (species: number, lod: Lod, trees: Float32Array, i: number) => {
      const target = this.lods[species]![lod]!;
      const n = counts[species]![lod]!;
      const offset = n * 4;
      if (offset + 4 > target.tree.array.length) {
        const grownTree = new Float32Array(target.tree.array.length * 2);
        grownTree.set(target.tree.array);
        const grownYaw = new Float32Array(target.yaw.array.length * 2);
        grownYaw.set(target.yaw.array);
        target.tree = new THREE.InstancedBufferAttribute(grownTree, 4).setUsage(THREE.DynamicDrawUsage);
        target.yaw = new THREE.InstancedBufferAttribute(grownYaw, 1).setUsage(THREE.DynamicDrawUsage);
        target.mesh.geometry.setAttribute('aTree', target.tree);
        target.mesh.geometry.setAttribute('aYaw', target.yaw);
      }
      const treeArr = target.tree.array as Float32Array;
      treeArr[offset] = trees[i]!;
      treeArr[offset + 1] = trees[i + 1]!;
      treeArr[offset + 2] = trees[i + 2]!;
      treeArr[offset + 3] = trees[i + 3]!;
      (target.yaw.array as Float32Array)[n] = trees[i + 4]!;
      counts[species]![lod] = n + 1;
    };
    for (const trees of this.chunks.values()) {
      for (let i = 0; i < trees.length; i += 6) {
        const d = Math.hypot(trees[i]! - cameraX, trees[i + 2]! - cameraZ);
        const rawSpecies = trees[i + 5]!;
        const species = rawSpecies >= 0 && rawSpecies < SPECIES ? rawSpecies : 0;
        // Bushes are small: gone sooner.
        const scale = species === 3 ? 0.35 : 1;
        if (d > far * scale) continue;
        write(species, d < near * scale ? 0 : d < mid * scale ? 1 : 2, trees, i);
      }
    }
    this.lods.forEach((lods, species) => lods.forEach((lod, level) => {
      lod.mesh.geometry.instanceCount = counts[species]![level]!;
      lod.tree.needsUpdate = true;
      lod.yaw.needsUpdate = true;
      lod.tree.clearUpdateRanges();
      lod.tree.addUpdateRange(0, counts[species]![level]! * 4);
      lod.yaw.clearUpdateRanges();
      lod.yaw.addUpdateRange(0, counts[species]![level]!);
    }));
    return true;
  }

  get count(): number {
    let total = 0;
    for (const lods of this.lods) for (const lod of lods) total += lod.mesh.geometry.instanceCount;
    return total;
  }

  dispose(): void {
    this.group.removeFromParent();
    for (const item of this.disposables) item.dispose();
  }
}

/** Two crossed upright cards with the picture's framing, for far trees. */
function crossedCards(shape: SpeciesShape): THREE.BufferGeometry {
  const halfWidth = Math.max(shape.crownRadius[0] + 0.5, shape.height / 4);
  const width = 256;
  const height = Math.round(width * Math.min(2, shape.height / (shape.crownRadius[0] * 2 + 0.5)));
  const top = shape.height + 0.2;
  const bottom = top - (halfWidth * 2 * height) / width;
  const positions: number[] = [];
  const normals: number[] = [];
  const uvs: number[] = [];
  const index: number[] = [];
  for (const angle of [0, Math.PI / 2]) {
    const c = Math.cos(angle);
    const s = Math.sin(angle);
    const base = positions.length / 3;
    for (const [u, v] of [[0, 0], [1, 0], [1, 1], [0, 1]] as const) {
      const x = (u * 2 - 1) * halfWidth;
      positions.push(x * c, bottom + v * (top - bottom), x * s);
      // Up and out, so a card is lit like a crown rather than like a sheet.
      normals.push(-s * 0.4, 0.9, c * 0.4);
      uvs.push(u, v);
    }
    index.push(base, base + 1, base + 2, base, base + 2, base + 3);
  }
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  geometry.setAttribute('normal', new THREE.Float32BufferAttribute(normals, 3));
  geometry.setAttribute('uv', new THREE.Float32BufferAttribute(uvs, 2));
  geometry.setIndex(index);
  geometry.addGroup(0, index.length, 0);
  return geometry;
}
