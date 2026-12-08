/**
 * Skin weights and the coat for the meshed sculpt (SPEC §6.1, §40.7). Pure math, no Three.js.
 *
 * A vertex belongs to the regions whose primitives it lies closest to, and within a region to the
 * bones of that region's chain, blended across each joint. The coat is painted per vertex from where
 * the vertex sits on the rest pose: a charcoal mackerel tabby with a pale bib, belly and socks.
 */
import { boneSpecs, FACE, REGION, regionSpecs, sculpt, SCULPT_BOUNDS, SPINE, type RegionSpec } from './anatomy.ts';
import { compileSculpt, finish, meshSculptSteps, primitiveDistance, type V3 } from './sdf.ts';

export interface CatSurface {
  positions: Float32Array;
  normals: Float32Array;
  indices: Uint32Array;
  /** Four bone indices per vertex, into `boneNames`. */
  skinIndex: Uint16Array;
  skinWeight: Float32Array;
  /** Linear RGB per vertex. */
  colors: Float32Array;
  boneNames: string[];
}

interface Projection {
  segment: number; t: number; arc: number; distance: number;
  /** How far behind (toward -Z) the projected point the vertex lies, metres. */
  behind: number;
}

function project(points: readonly V3[], x: number, y: number, z: number): Projection {
  let best: Projection = { segment: 0, t: 0, arc: 0, distance: Infinity, behind: 0 };
  let arc = 0;
  for (let s = 0; s < points.length - 1; s++) {
    const a = points[s]!;
    const b = points[s + 1]!;
    const bx = b[0] - a[0], by = b[1] - a[1], bz = b[2] - a[2];
    const len2 = bx * bx + by * by + bz * bz || 1e-9;
    const len = Math.sqrt(len2);
    let t = ((x - a[0]) * bx + (y - a[1]) * by + (z - a[2]) * bz) / len2;
    t = Math.max(0, Math.min(1, t));
    const d = Math.hypot(a[0] + bx * t - x, a[1] + by * t - y, a[2] + bz * t - z);
    if (d < best.distance) best = { segment: s, t, arc: arc + t * len, distance: d, behind: a[2] + bz * t - z };
    arc += len;
  }
  return best;
}

/** Bone weights inside one region, blending each bone into its neighbours near the joints. */
function regionBoneWeights(spec: RegionSpec, p: Projection, out: Map<string, number>, scale: number): void {
  const n = spec.bones.length;
  const s = Math.min(p.segment, n - 1);
  const bone = spec.bones[s]!;
  const blend = spec.blend;
  let own = 1;
  if (s === 1 && spec.rootShare) {
    // A long, soft hand-over from the parent: the top of the limb is still mostly body, and so is
    // the back of it.
    const k = 1 - p.t;
    const ham = spec.hamShare ? spec.hamShare * smooth(0.004, 0.028, p.behind) : 0;
    const w = Math.min(0.85, spec.rootShare * k * k * (3 - 2 * k) + ham * (1 - spec.rootShare * k));
    own -= w;
    add(out, spec.bones[0]!, w * scale);
  } else if (blend > 0 && p.t < blend && s > 0) {
    const k = (blend - p.t) / blend * 0.5;
    const w = k * k * (3 - 2 * k);
    own -= w;
    add(out, spec.bones[s - 1]!, w * scale);
  }
  if (blend > 0 && p.t > 1 - blend && s + 1 < n) {
    const k = (p.t - (1 - blend)) / blend * 0.5;
    const w = k * k * (3 - 2 * k) * own;
    own -= w;
    add(out, spec.bones[s + 1]!, w * scale);
  }
  add(out, bone, own * scale);
}

function add(out: Map<string, number>, bone: string, w: number): void {
  out.set(bone, (out.get(bone) ?? 0) + w);
}

const smooth = (a: number, b: number, x: number) => {
  const t = Math.max(0, Math.min(1, (x - a) / (b - a)));
  return t * t * (3 - 2 * t);
};
const mix = (a: number, b: number, t: number) => a + (b - a) * t;
const toLinear = (c: number) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
const hex = (h: number): V3 => [toLinear(((h >> 16) & 255) / 255), toLinear(((h >> 8) & 255) / 255), toLinear((h & 255) / 255)];

/** The coat's colours, linear RGB. */
export const COAT = {
  base: hex(0x5a5560),
  ticked: hex(0x6e6873),
  stripe: hex(0x26232a),
  pale: hex(0xcfc8cc),
  sock: hex(0xd8d2d4),
  rim: hex(0x1c1a1f),
};

/** Cheap deterministic value noise, for wobble in the stripes. */
function hash3(x: number, y: number, z: number): number {
  const h = Math.sin(x * 127.1 + y * 311.7 + z * 74.7) * 43758.5453;
  return h - Math.floor(h);
}
function noise3(x: number, y: number, z: number): number {
  const ix = Math.floor(x), iy = Math.floor(y), iz = Math.floor(z);
  const fx = x - ix, fy = y - iy, fz = z - iz;
  const ux = fx * fx * (3 - 2 * fx), uy = fy * fy * (3 - 2 * fy), uz = fz * fz * (3 - 2 * fz);
  let v = 0;
  for (let c = 0; c < 8; c++) {
    const dx = c & 1, dy = (c >> 1) & 1, dz = (c >> 2) & 1;
    const w = (dx ? ux : 1 - ux) * (dy ? uy : 1 - uy) * (dz ? uz : 1 - uz);
    v += w * hash3(ix + dx, iy + dy, iz + dz);
  }
  return v;
}

/** How dark a band of a periodic pattern is at `u` (in periods), with soft edges. */
function band(u: number, width: number): number {
  const f = u - Math.floor(u);
  const d = Math.abs(f - 0.5) * 2;
  return 1 - smooth(width - 0.18, width + 0.18, d);
}

/**
 * The coat at a rest-pose point. `region` is the vertex's main region and `p` its projection there.
 * Returns the stripe amount (0..1) and the pale amount (0..1).
 */
function coatAt(x: number, y: number, z: number, nx: number, ny: number, nz: number, region: number, p: Projection): { dark: number; pale: number; sock: number } {
  const ax = Math.abs(x);
  const wob = noise3(x * 55, y * 55, z * 55) - 0.5;
  let dark = 0;
  let pale = 0;
  let sock = 0;
  if (region === REGION.head) {
    // Muzzle, whisker pads and chin pale, measured from the (scaled) nose and mouth.
    const [, noseY, noseZ] = FACE.nose;
    const [, mouthY] = FACE.mouth;
    const muzzle = smooth(noseZ - 0.027, noseZ - 0.017, z) * (1 - smooth(noseY - 0.005, noseY + 0.001, y)) * (1 - smooth(0.020, 0.026, ax));
    const chin = smooth(0.198, 0.208, z) * (1 - smooth(mouthY - 0.002, mouthY + 0.002, y));
    pale = Math.max(pale, muzzle * 0.85, chin * 0.9, smooth(0.0, -0.6, ny) * smooth(0.19, 0.22, z));
    // A dark rim at the lids and one pale crescent under each eye.
    const ex = ax - FACE.eye[0], ey = y - FACE.eye[1], ez = z - FACE.eye[2];
    const eyeD = Math.hypot(ex, ey, ez);
    const rimR = FACE.socketRadius;
    const liner = 1 - smooth(rimR + 0.0004, rimR + 0.0014, eyeD);
    const crescent = smooth(rimR + 0.0010, rimR + 0.0020, eyeD) * (1 - smooth(rimR + 0.0035, rimR + 0.0055, eyeD)) * smooth(0.002, -0.003, ey);
    pale = Math.max(pale, crescent * 0.6);
    // Forehead "M": four fine lines rising from the brow, fading up into the crown.
    if (y > FACE.eye[1] + 0.006 && z > 0.176 && nz > -0.2) {
      const lines = band((ax - 0.0045) / 0.0125 + 0.5, 0.2);
      dark = Math.max(dark, lines * smooth(FACE.eye[1] + 0.007, FACE.eye[1] + 0.012, y) * (1 - smooth(0.022, 0.028, ax)) * (1 - smooth(0.6, 0.85, ny) * 0.6));
    }
    // Fine stripes over the crown running back to the neck.
    if (ny > 0.35 && z < 0.19) dark = Math.max(dark, band(ax / 0.0125 + 0.5, 0.24) * smooth(0.35, 0.6, ny));
    // The line from the outer corner of each eye back across the cheek.
    const lineY = FACE.eye[1] - 0.004 - (FACE.eye[2] - z) * 0.35;
    if (ax > FACE.eye[0] + 0.006 && z < FACE.eye[2] && z > 0.176) dark = Math.max(dark, 1 - smooth(0.0012, 0.0028, Math.abs(y - lineY)));
    dark = Math.max(dark * (1 - pale), liner);
    pale *= 1 - liner;
  } else if (region === REGION.tail) {
    const len = 0.0285 * 10 + 0.03;
    dark = band(p.arc / 0.031 + 0.25 + wob * 0.2, 0.44) * smooth(0.04, 0.07, p.arc);
    dark = Math.max(dark, smooth(len - 0.045, len - 0.03, p.arc));
    pale = 0.25 * smooth(-0.2, -0.8, ny) * (1 - dark);
  } else if (region === REGION.body) {
    // Belly, bib and throat pale; the rest striped, with a dark line down the spine.
    const under = smooth(-0.1, -0.75, ny);
    const bib = smooth(0.04, 0.105, z) * (1 - smooth(0.19, 0.25, y)) * smooth(-0.2, 0.5, nz);
    const throat = smooth(0.09, 0.13, z) * smooth(0.1, -0.5, ny) * (1 - smooth(0.255, 0.275, y));
    pale = Math.min(1, Math.max(under, bib, throat));
    const side = smooth(-0.35, 0.25, ny) * (1 - pale);
    const slant = (z + 0.32 * (SPINE.spine1[1] - y)) / 0.034 + wob * 0.5;
    const stripes = band(slant, 0.42) * side * smooth(0.135, 0.06, z);
    const spine = (1 - smooth(0.006, 0.016, ax)) * smooth(0.55, 0.85, ny) * smooth(0.14, 0.09, z);
    const neck = z > 0.09 ? band((z - 0.09) / 0.02 + 0.5 + wob * 0.3, 0.32) * smooth(0.3, 0.75, ny) : 0;
    dark = Math.max(stripes, spine, neck * (1 - pale));
  } else {
    // Legs: bars on the outside of the upper leg, pale inside and pale socks below the joint.
    const front = region === REGION.FL || region === REGION.FR;
    const outward = (x > 0 ? nx : -nx);
    // Chains run scapula/hip, upper, lower, pastern/hock, toes: white mittens in front, and a
    // little higher up the back of the hocks behind.
    const inSock = front
      ? (p.segment >= 4 ? 1 : p.segment === 3 ? smooth(0.2, 0.7, p.t) : 0)
      : (p.segment >= 4 ? 1 : p.segment === 3 ? smooth(0.35, 0.8, p.t) * (0.55 + 0.45 * smooth(0.2, -0.6, nz)) : 0);
    sock = inSock;
    pale = Math.max(smooth(0.1, -0.7, outward) * 0.55, smooth(-0.3, -0.8, ny) * 0.45) * (1 - sock);
    const bars = band(p.arc / 0.024 + wob * 0.4, 0.38) * smooth(-0.3, 0.3, outward) * (1 - sock) * smooth(0.02, 0.05, p.arc);
    dark = bars * (1 - pale);
  }
  return { dark: Math.max(0, Math.min(1, dark)), pale: Math.max(0, Math.min(1, pale)), sock };
}

/** The grid step the cat is meshed at, metres. */
export const CAT_MESH_STEP = 0.0036;

/** Meshes, skins and paints the cat at once. The result is the same every time. */
export function buildCatSurface(step = CAT_MESH_STEP): CatSurface {
  return finish(buildCatSurfaceSteps(step));
}

/**
 * `buildCatSurface` in slices: it yields every millisecond or two of work, so a page can build the
 * cat across frames (a few hundred milliseconds in all) instead of stalling on it.
 */
export function* buildCatSurfaceSteps(step = CAT_MESH_STEP): Generator<void, CatSurface> {
  const prims = sculpt();
  const compiled = compileSculpt(prims);
  const mesh = yield* meshSculptSteps(compiled, SCULPT_BOUNDS.min, SCULPT_BOUNDS.max, step);
  const regions = regionSpecs();
  const bones = boneSpecs();
  const boneIndex = new Map(bones.map((b, i) => [b.name, i]));
  const vertexCount = mesh.positions.length / 3;
  const skinIndex = new Uint16Array(vertexCount * 4);
  const skinWeight = new Float32Array(vertexCount * 4);
  const colors = new Float32Array(vertexCount * 3);
  const regionDist = new Float64Array(regions.length);
  const weights = new Map<string, number>();

  for (let v = 0; v < vertexCount; v++) {
    if (v % 1200 === 0) yield;
    const x = mesh.positions[v * 3]!, y = mesh.positions[v * 3 + 1]!, z = mesh.positions[v * 3 + 2]!;
    const nx = mesh.normals[v * 3]!, ny = mesh.normals[v * 3 + 1]!, nz = mesh.normals[v * 3 + 2]!;
    regionDist.fill(Infinity);
    for (let i = 0; i < compiled.count; i++) {
      if (compiled.carve[i]) continue;
      const r = compiled.regions[i]!;
      const d = primitiveDistance(compiled, i, x, y, z);
      if (d < regionDist[r]!) regionDist[r] = d;
    }
    let dMin = Infinity;
    for (let r = 0; r < regions.length; r++) dMin = Math.min(dMin, regionDist[r]!);
    weights.clear();
    let total = 0;
    const rw: number[] = [];
    for (let r = 0; r < regions.length; r++) {
      const w = Math.exp(-(regionDist[r]! - dMin) / regions[r]!.reach) - 0.03;
      rw.push(w > 0 ? w : 0);
      total += rw[r]!;
    }
    // Paint from every region the vertex belongs to, weighted, so the coat has no seam where
    // the skin passes from one region to the next.
    let dark = 0, pale = 0, sock = 0;
    for (let r = 0; r < regions.length; r++) {
      if (!rw[r]) continue;
      const proj = project(regions[r]!.points, x, y, z);
      regionBoneWeights(regions[r]!, proj, weights, rw[r]! / total);
      const coatPoints = regions[r]!.coatPoints;
      const coat = coatAt(x, y, z, nx, ny, nz, r, coatPoints ? project(coatPoints, x, y, z) : proj);
      const w = rw[r]! / total;
      dark += coat.dark * w;
      pale += coat.pale * w;
      sock += coat.sock * w;
    }
    // Let the ribcage and belly breathe: hand part of the spine's share to the breath bone.
    const ribs = smooth(-0.13, -0.06, z) * (1 - smooth(0.05, 0.11, z)) * (1 - smooth(0.2, 0.6, ny)) * 0.7;
    if (ribs > 0) {
      for (const name of ['pelvis', 'spine1', 'chest']) {
        const w = weights.get(name);
        if (!w) continue;
        weights.set(name, w * (1 - ribs));
        add(weights, 'breath', w * ribs);
      }
    }
    const top = [...weights.entries()].filter(([, w]) => w > 0.001).sort((a, b) => b[1] - a[1]).slice(0, 4);
    const sum = top.reduce((s, [, w]) => s + w, 0) || 1;
    top.forEach(([name, w], i) => {
      skinIndex[v * 4 + i] = boneIndex.get(name) ?? 0;
      skinWeight[v * 4 + i] = w / sum;
    });

    const tick = noise3(x * 120, y * 120, z * 120) * 0.7;
    for (let c = 0; c < 3; c++) {
      let col = mix(COAT.base[c]!, COAT.ticked[c]!, tick);
      col = mix(col, COAT.stripe[c]!, dark);
      col = mix(col, COAT.pale[c]!, pale);
      col = mix(col, COAT.sock[c]!, sock);
      colors[v * 3 + c] = col;
    }
  }
  return {
    positions: mesh.positions,
    normals: mesh.normals,
    indices: mesh.indices,
    skinIndex,
    skinWeight,
    colors,
    boneNames: bones.map((b) => b.name),
  };
}
