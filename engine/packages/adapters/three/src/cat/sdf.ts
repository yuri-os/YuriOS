/**
 * The cat's body as a signed-distance sculpt (SPEC §6.1, §40.7), meshed once into a single smooth
 * surface. Primitives are blended with a smooth union, so the haunch flows into the flank and the
 * neck into the skull the way capsules and spheres glued together never do.
 *
 * No Three.js here: the mesher returns flat arrays, so it runs and is tested in Node.
 */

export type V3 = readonly [number, number, number];

/** A sculpt primitive. `region` names the skin region that owns it (see `skin.ts`). */
export type Primitive =
  | { kind: 'ellipsoid'; center: V3; radii: V3; /** Rotation of the radii axes, as yaw/pitch/roll. */ turn?: V3; blend: number; region: number; carve?: boolean }
  | { kind: 'cone'; a: V3; b: V3; ra: number; rb: number; blend: number; region: number; carve?: boolean };

const ELLIPSOID = 0;
const CONE = 1;
/** Floats per compiled primitive. */
const STRIDE = 20;

/** Primitives packed into one array, with a bounding sphere each, for a tight evaluation loop. */
export interface CompiledSculpt {
  readonly data: Float64Array;
  readonly count: number;
  readonly regions: Int32Array;
  readonly carve: Uint8Array;
}

export function compileSculpt(primitives: readonly Primitive[]): CompiledSculpt {
  const data = new Float64Array(primitives.length * STRIDE);
  const regions = new Int32Array(primitives.length);
  const carve = new Uint8Array(primitives.length);
  primitives.forEach((p, i) => {
    const o = i * STRIDE;
    regions[i] = p.region;
    carve[i] = p.carve ? 1 : 0;
    data[o + 1] = p.blend;
    if (p.kind === 'ellipsoid') {
      data[o] = ELLIPSOID;
      data.set(p.center, o + 2);
      data.set(p.radii, o + 5);
      // Inverse rotation (world -> ellipsoid frame) as a row-major 3x3.
      const [yaw, pitch, roll] = p.turn ?? [0, 0, 0];
      const m = rotationYXZ(yaw, pitch, roll);
      // Transpose of m is its inverse.
      data.set([m[0]!, m[3]!, m[6]!, m[1]!, m[4]!, m[7]!, m[2]!, m[5]!, m[8]!], o + 8);
      const r = Math.max(...p.radii);
      data[o + 17] = r;
    } else {
      data[o] = CONE;
      data.set(p.a, o + 2);
      data.set(p.b, o + 5);
      data[o + 8] = p.ra;
      data[o + 9] = p.rb;
      // Bounding sphere around the segment midpoint.
      const len = Math.hypot(p.b[0] - p.a[0], p.b[1] - p.a[1], p.b[2] - p.a[2]);
      data[o + 10] = (p.a[0] + p.b[0]) / 2;
      data[o + 11] = (p.a[1] + p.b[1]) / 2;
      data[o + 12] = (p.a[2] + p.b[2]) / 2;
      data[o + 17] = len / 2 + Math.max(p.ra, p.rb);
    }
  });
  return { data, count: primitives.length, regions, carve };
}

/** Row-major rotation matrix for yaw (Y), then pitch (X), then roll (Z). */
function rotationYXZ(yaw: number, pitch: number, roll: number): number[] {
  const cy = Math.cos(yaw), sy = Math.sin(yaw);
  const cx = Math.cos(pitch), sx = Math.sin(pitch);
  const cz = Math.cos(roll), sz = Math.sin(roll);
  // R = Ry * Rx * Rz
  return [
    cy * cz + sy * sx * sz, -cy * sz + sy * sx * cz, sy * cx,
    cx * sz, cx * cz, -sx,
    -sy * cz + cy * sx * sz, sy * sz + cy * sx * cz, cy * cx,
  ];
}

/** Distance to one compiled primitive. */
export function primitiveDistance(s: CompiledSculpt, i: number, x: number, y: number, z: number): number {
  const d = s.data;
  const o = i * STRIDE;
  if (d[o] === ELLIPSOID) {
    const px = x - d[o + 2]!, py = y - d[o + 3]!, pz = z - d[o + 4]!;
    const lx = d[o + 8]! * px + d[o + 9]! * py + d[o + 10]! * pz;
    const ly = d[o + 11]! * px + d[o + 12]! * py + d[o + 13]! * pz;
    const lz = d[o + 14]! * px + d[o + 15]! * py + d[o + 16]! * pz;
    const rx = d[o + 5]!, ry = d[o + 6]!, rz = d[o + 7]!;
    // Inigo Quilez's bound for an ellipsoid: exact on the surface, close near it.
    const ax = lx / rx, ay = ly / ry, az = lz / rz;
    const bx = ax / rx, by = ay / ry, bz = az / rz;
    const k0 = Math.sqrt(ax * ax + ay * ay + az * az);
    const k1 = Math.sqrt(bx * bx + by * by + bz * bz);
    if (k1 < 1e-12) return -Math.min(rx, ry, rz);
    return (k0 * (k0 - 1)) / k1;
  }
  return roundCone(x, y, z, d[o + 2]!, d[o + 3]!, d[o + 4]!, d[o + 5]!, d[o + 6]!, d[o + 7]!, d[o + 8]!, d[o + 9]!);
}

/** Exact distance to a capsule whose radius runs from `r1` at `a` to `r2` at `b` (after Quilez). */
function roundCone(px: number, py: number, pz: number, ax: number, ay: number, az: number, bx: number, by: number, bz: number, r1: number, r2: number): number {
  const bax = bx - ax, bay = by - ay, baz = bz - az;
  const l2 = bax * bax + bay * bay + baz * baz;
  const rr = r1 - r2;
  const a2 = l2 - rr * rr;
  const il2 = 1 / l2;
  const pax = px - ax, pay = py - ay, paz = pz - az;
  const y = pax * bax + pay * bay + paz * baz;
  const zz = y - l2;
  const xx = pax * l2 - bax * y, xy = pay * l2 - bay * y, xz = paz * l2 - baz * y;
  const x2 = xx * xx + xy * xy + xz * xz;
  const y2 = y * y * l2;
  const z2 = zz * zz * l2;
  const k = Math.sign(rr) * rr * rr * x2;
  if (Math.sign(zz) * a2 * z2 > k) return Math.sqrt(x2 + z2) * il2 - r2;
  if (Math.sign(y) * a2 * y2 < k) return Math.sqrt(x2 + y2) * il2 - r1;
  return (Math.sqrt(x2 * a2 * il2) + y * rr) * il2 - r1;
}

/** Polynomial smooth minimum: a union that rounds the crease over a width of `k`. */
export function smin(a: number, b: number, k: number): number {
  if (k <= 0) return Math.min(a, b);
  const h = Math.max(k - Math.abs(a - b), 0) / k;
  return Math.min(a, b) - h * h * k * 0.25;
}

/** Smooth subtraction of `b` from `a`. */
function smax(a: number, b: number, k: number): number {
  return -smin(-a, -b, k);
}

/** The sculpt's distance at a point, using only the primitives listed in `subset`. */
export function sculptDistance(s: CompiledSculpt, x: number, y: number, z: number, subset?: ArrayLike<number>): number {
  let d = Infinity;
  const n = subset ? subset.length : s.count;
  // Unions first, then carves, so a carve never depends on primitive order.
  for (let j = 0; j < n; j++) {
    const i = subset ? subset[j]! : j;
    if (s.carve[i]) continue;
    const di = primitiveDistance(s, i, x, y, z);
    d = d === Infinity ? di : smin(d, di, s.data[i * STRIDE + 1]!);
  }
  for (let j = 0; j < n; j++) {
    const i = subset ? subset[j]! : j;
    if (!s.carve[i]) continue;
    d = smax(d, -primitiveDistance(s, i, x, y, z), s.data[i * STRIDE + 1]!);
  }
  return d;
}

export interface SurfaceMesh {
  positions: Float32Array;
  normals: Float32Array;
  indices: Uint32Array;
}

/**
 * Meshes the zero surface with naive surface nets over a grid of spacing `step`, sampling densely
 * only near the surface. Vertices are then pulled onto the surface and given gradient normals.
 */
export function meshSculpt(s: CompiledSculpt, min: V3, max: V3, step: number): SurfaceMesh {
  return finish(meshSculptSteps(s, min, max, step));
}

/** Runs a sliced job to the end at once. */
export function finish<T>(job: Generator<void, T>): T {
  for (;;) {
    const next = job.next();
    if (next.done) return next.value;
  }
}

/** `meshSculpt`, yielding every few milliseconds' work so a page can spread it over frames. */
export function* meshSculptSteps(s: CompiledSculpt, min: V3, max: V3, step: number): Generator<void, SurfaceMesh> {
  const nx = Math.ceil((max[0] - min[0]) / step) + 1;
  const ny = Math.ceil((max[1] - min[1]) / step) + 1;
  const nz = Math.ceil((max[2] - min[2]) / step) + 1;
  const field = new Float32Array(nx * ny * nz).fill(NaN);
  const at = (i: number, j: number, k: number) => i + nx * (j + ny * k);

  // Coarse pass: blocks of `B` cells. A block whose corners are all far from the surface is filled
  // by interpolation; the rest are sampled at full resolution with the primitives near them.
  const B = 4;
  const cnx = Math.ceil((nx - 1) / B) + 1;
  const cny = Math.ceil((ny - 1) / B) + 1;
  const cnz = Math.ceil((nz - 1) / B) + 1;
  const coarse = new Float32Array(cnx * cny * cnz);
  const cAt = (i: number, j: number, k: number) => i + cnx * (j + cny * k);
  for (let k = 0; k < cnz; k++) for (let j = 0; j < cny; j++) for (let i = 0; i < cnx; i++) {
    coarse[cAt(i, j, k)] = sculptDistance(s, min[0] + i * B * step, min[1] + j * B * step, min[2] + k * B * step);
  }
  const blockDiag = B * step * Math.sqrt(3);
  const near: number[] = [];
  // The primitives near each sampled block, kept for pulling vertices onto the surface later.
  const blockLists: (Int32Array | undefined)[] = new Array((cnx - 1) * (cny - 1) * (cnz - 1));
  const blockAt = (i: number, j: number, k: number) => i + (cnx - 1) * (j + (cny - 1) * k);
  let sliced = 0;
  for (let k = 0; k < cnz - 1; k++) for (let j = 0; j < cny - 1; j++) for (let i = 0; i < cnx - 1; i++) {
    if (++sliced % 1024 === 0) yield;
    let minAbs = Infinity;
    let c000 = 0, c100 = 0, c010 = 0, c110 = 0, c001 = 0, c101 = 0, c011 = 0, c111 = 0;
    c000 = coarse[cAt(i, j, k)]!; c100 = coarse[cAt(i + 1, j, k)]!;
    c010 = coarse[cAt(i, j + 1, k)]!; c110 = coarse[cAt(i + 1, j + 1, k)]!;
    c001 = coarse[cAt(i, j, k + 1)]!; c101 = coarse[cAt(i + 1, j, k + 1)]!;
    c011 = coarse[cAt(i, j + 1, k + 1)]!; c111 = coarse[cAt(i + 1, j + 1, k + 1)]!;
    for (const c of [c000, c100, c010, c110, c001, c101, c011, c111]) minAbs = Math.min(minAbs, Math.abs(c));
    const i0 = i * B, j0 = j * B, k0 = k * B;
    const i1 = Math.min(nx - 1, i0 + B), j1 = Math.min(ny - 1, j0 + B), k1 = Math.min(nz - 1, k0 + B);
    if (minAbs > blockDiag * 1.1) {
      for (let kk = k0; kk <= k1; kk++) for (let jj = j0; jj <= j1; jj++) for (let ii = i0; ii <= i1; ii++) {
        const idx = at(ii, jj, kk);
        if (!Number.isNaN(field[idx]!)) continue;
        const u = (ii - i0) / B, v = (jj - j0) / B, w = (kk - k0) / B;
        const x00 = c000 + (c100 - c000) * u, x10 = c010 + (c110 - c010) * u;
        const x01 = c001 + (c101 - c001) * u, x11 = c011 + (c111 - c011) * u;
        const y0 = x00 + (x10 - x00) * v, y1 = x01 + (x11 - x01) * v;
        field[idx] = y0 + (y1 - y0) * w;
      }
      continue;
    }
    // Primitives that can matter inside this block: by the Lipschitz bound, one whose distance at
    // the centre exceeds the union's there by more than the block's span plus its blend cannot.
    const cx = min[0] + (i0 + B / 2) * step, cy = min[1] + (j0 + B / 2) * step, cz = min[2] + (k0 + B / 2) * step;
    const union = sculptDistance(s, cx, cy, cz);
    const span = blockDiag * 1.25 + 0.002;
    near.length = 0;
    for (let p = 0; p < s.count; p++) {
      const dp = primitiveDistance(s, p, cx, cy, cz);
      const k = s.data[p * STRIDE + 1]!;
      if (s.carve[p] ? dp < span + k : dp < union + span + k) near.push(p);
    }
    blockLists[blockAt(i, j, k)] = Int32Array.from(near);
    for (let kk = k0; kk <= k1; kk++) for (let jj = j0; jj <= j1; jj++) for (let ii = i0; ii <= i1; ii++) {
      const idx = at(ii, jj, kk);
      if (!Number.isNaN(field[idx]!)) continue;
      field[idx] = near.length
        ? sculptDistance(s, min[0] + ii * step, min[1] + jj * step, min[2] + kk * step, near)
        : minAbs;
    }
  }

  // Surface nets: one vertex per cell the surface crosses, at the mean of its edge crossings.
  const cellVertex = new Int32Array((nx - 1) * (ny - 1) * (nz - 1)).fill(-1);
  const cellAt = (i: number, j: number, k: number) => i + (nx - 1) * (j + (ny - 1) * k);
  const pos: number[] = [];
  const corners = [[0, 0, 0], [1, 0, 0], [0, 1, 0], [1, 1, 0], [0, 0, 1], [1, 0, 1], [0, 1, 1], [1, 1, 1]] as const;
  const edges = [[0, 1], [2, 3], [4, 5], [6, 7], [0, 2], [1, 3], [4, 6], [5, 7], [0, 4], [1, 5], [2, 6], [3, 7]] as const;
  const val = new Float64Array(8);
  const cornerOffset = corners.map(([di, dj, dk]) => di + nx * (dj + ny * dk));
  for (let k = 0; k < nz - 1; k++) for (let j = 0; j < ny - 1; j++) {
    const row = at(0, j, k);
    for (let i = 0; i < nx - 1; i++) {
      const base = row + i;
      let inside = 0;
      for (let c = 0; c < 8; c++) {
        const f = field[base + cornerOffset[c]!]!;
        val[c] = f;
        if (f < 0) inside++;
      }
      if (inside === 0 || inside === 8) continue;
      let sx = 0, sy = 0, sz = 0, n = 0;
      for (let e = 0; e < 12; e++) {
        const a = edges[e]![0], b = edges[e]![1];
        const va = val[a]!, vb = val[b]!;
        if ((va < 0) === (vb < 0)) continue;
        const t = va / (va - vb);
        const ca = corners[a]!, cb = corners[b]!;
        sx += ca[0] + (cb[0] - ca[0]) * t;
        sy += ca[1] + (cb[1] - ca[1]) * t;
        sz += ca[2] + (cb[2] - ca[2]) * t;
        n++;
      }
      cellVertex[cellAt(i, j, k)] = pos.length / 3;
      pos.push(min[0] + (i + sx / n) * step, min[1] + (j + sy / n) * step, min[2] + (k + sz / n) * step);
    }
  }

  // One quad per grid edge with a sign change, joining the four cells around it.
  const idx: number[] = [];
  const quad = (a: number, b: number, c: number, d: number, flip: boolean) => {
    if (a < 0 || b < 0 || c < 0 || d < 0) return;
    if (flip) idx.push(a, c, b, a, d, c);
    else idx.push(a, b, c, a, c, d);
  };
  for (let k = 1; k < nz - 1; k++) for (let j = 1; j < ny - 1; j++) for (let i = 0; i < nx - 1; i++) {
    const v0 = field[at(i, j, k)]!, v1 = field[at(i + 1, j, k)]!;
    if ((v0 < 0) === (v1 < 0)) continue;
    quad(cellVertex[cellAt(i, j - 1, k - 1)]!, cellVertex[cellAt(i, j, k - 1)]!, cellVertex[cellAt(i, j, k)]!, cellVertex[cellAt(i, j - 1, k)]!, v0 >= 0);
  }
  for (let k = 1; k < nz - 1; k++) for (let j = 0; j < ny - 1; j++) for (let i = 1; i < nx - 1; i++) {
    const v0 = field[at(i, j, k)]!, v1 = field[at(i, j + 1, k)]!;
    if ((v0 < 0) === (v1 < 0)) continue;
    quad(cellVertex[cellAt(i - 1, j, k - 1)]!, cellVertex[cellAt(i - 1, j, k)]!, cellVertex[cellAt(i, j, k)]!, cellVertex[cellAt(i, j, k - 1)]!, v0 >= 0);
  }
  for (let k = 0; k < nz - 1; k++) for (let j = 1; j < ny - 1; j++) for (let i = 1; i < nx - 1; i++) {
    const v0 = field[at(i, j, k)]!, v1 = field[at(i, j, k + 1)]!;
    if ((v0 < 0) === (v1 < 0)) continue;
    quad(cellVertex[cellAt(i - 1, j - 1, k)]!, cellVertex[cellAt(i, j - 1, k)]!, cellVertex[cellAt(i, j, k)]!, cellVertex[cellAt(i - 1, j, k)]!, v0 >= 0);
  }

  // Pull each vertex onto the true surface and take the gradient as its normal.
  const positions = new Float32Array(pos.length);
  const normals = new Float32Array(pos.length);
  const e = step * 0.25;
  const listFor = (x: number, y: number, z: number): Int32Array | undefined => {
    const bi = Math.max(0, Math.min(cnx - 2, Math.floor((x - min[0]) / (B * step))));
    const bj = Math.max(0, Math.min(cny - 2, Math.floor((y - min[1]) / (B * step))));
    const bk = Math.max(0, Math.min(cnz - 2, Math.floor((z - min[2]) / (B * step))));
    return blockLists[blockAt(bi, bj, bk)];
  };
  yield;
  for (let v = 0; v < pos.length; v += 3) {
    if (v % 6000 === 0) yield;
    let x = pos[v]!, y = pos[v + 1]!, z = pos[v + 2]!;
    const list = listFor(x, y, z);
    // One Newton step from a forward-difference gradient, then a central one for the normal.
    const f = sculptDistance(s, x, y, z, list);
    let gx = (sculptDistance(s, x + e, y, z, list) - f) / e;
    let gy = (sculptDistance(s, x, y + e, z, list) - f) / e;
    let gz = (sculptDistance(s, x, y, z + e, list) - f) / e;
    const g2 = gx * gx + gy * gy + gz * gz;
    if (g2 > 1e-8) {
      // Clamped, so a bad gradient never throws a vertex out of its cell.
      const k = Math.max(-step * 0.5, Math.min(step * 0.5, f / g2));
      x -= gx * k; y -= gy * k; z -= gz * k;
    }
    gx = sculptDistance(s, x + e, y, z, list) - sculptDistance(s, x - e, y, z, list);
    gy = sculptDistance(s, x, y + e, z, list) - sculptDistance(s, x, y - e, z, list);
    gz = sculptDistance(s, x, y, z + e, list) - sculptDistance(s, x, y, z - e, list);
    const gl = Math.sqrt(gx * gx + gy * gy + gz * gz) || 1;
    positions[v] = x; positions[v + 1] = y; positions[v + 2] = z;
    normals[v] = gx / gl; normals[v + 1] = gy / gl; normals[v + 2] = gz / gl;
  }
  return { positions, normals, indices: Uint32Array.from(idx) };
}
