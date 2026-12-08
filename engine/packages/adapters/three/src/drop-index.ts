/**
 * Finds the surfaces of a mesh straight below a point, fast (SPEC §40.7). The triangles are moved
 * into world space once and binned by where they lie on the floor plan, so a vertical ray tests the
 * few triangles over its cell instead of all of them: three.js's own raycast tests every triangle of
 * a model it reaches, a few milliseconds a ray for an ordinary piece of furniture.
 */
import type * as THREE from 'three';

const CELL = 0.05;
const MAX_CELLS = 96;

export class DropIndex {
  private readonly positions: Float32Array;
  private readonly triangles: Uint32Array;
  private readonly minX: number;
  private readonly minZ: number;
  private readonly cell: number;
  private readonly nx: number;
  private readonly nz: number;
  /** Start of each cell's run in `items`; one more entry than there are cells. */
  private readonly starts: Uint32Array;
  private readonly items: Uint32Array;

  constructor(geometry: THREE.BufferGeometry, matrixWorld: THREE.Matrix4) {
    const source = geometry.getAttribute('position');
    const count = source.count;
    const e = matrixWorld.elements;
    const positions = new Float32Array(count * 3);
    let minX = Infinity, maxX = -Infinity, minZ = Infinity, maxZ = -Infinity;
    for (let i = 0; i < count; i++) {
      const x = source.getX(i), y = source.getY(i), z = source.getZ(i);
      const w = 1 / (e[3]! * x + e[7]! * y + e[11]! * z + e[15]!);
      const wx = (e[0]! * x + e[4]! * y + e[8]! * z + e[12]!) * w;
      const wy = (e[1]! * x + e[5]! * y + e[9]! * z + e[13]!) * w;
      const wz = (e[2]! * x + e[6]! * y + e[10]! * z + e[14]!) * w;
      positions[i * 3] = wx;
      positions[i * 3 + 1] = wy;
      positions[i * 3 + 2] = wz;
      if (wx < minX) minX = wx;
      if (wx > maxX) maxX = wx;
      if (wz < minZ) minZ = wz;
      if (wz > maxZ) maxZ = wz;
    }
    const index = geometry.getIndex();
    const triangles = new Uint32Array(index ? index.count : count - (count % 3));
    for (let i = 0; i < triangles.length; i++) triangles[i] = index ? index.getX(i) : i;
    const span = Math.max(maxX - minX, maxZ - minZ, 1e-6);
    const cell = Math.max(CELL, span / MAX_CELLS);
    const nx = Math.max(1, Math.ceil((maxX - minX) / cell) || 1);
    const nz = Math.max(1, Math.ceil((maxZ - minZ) / cell) || 1);
    const cellOf = (v: number, min: number, n: number) => Math.min(n - 1, Math.max(0, Math.floor((v - min) / cell)));

    // Two passes: count each cell's triangles, then fill.
    const counts = new Uint32Array(nx * nz + 1);
    const each = (visit: (c: number, t: number) => void) => {
      for (let t = 0; t < triangles.length; t += 3) {
        const a = triangles[t]! * 3, b = triangles[t + 1]! * 3, c = triangles[t + 2]! * 3;
        const x0 = cellOf(Math.min(positions[a]!, positions[b]!, positions[c]!), minX, nx);
        const x1 = cellOf(Math.max(positions[a]!, positions[b]!, positions[c]!), minX, nx);
        const z0 = cellOf(Math.min(positions[a + 2]!, positions[b + 2]!, positions[c + 2]!), minZ, nz);
        const z1 = cellOf(Math.max(positions[a + 2]!, positions[b + 2]!, positions[c + 2]!), minZ, nz);
        for (let i = x0; i <= x1; i++) for (let j = z0; j <= z1; j++) visit(i * nz + j, t);
      }
    };
    each((c) => { counts[c + 1]!++; });
    for (let c = 0; c < nx * nz; c++) counts[c + 1]! += counts[c]!;
    const starts = counts.slice();
    const fill = counts.slice();
    const items = new Uint32Array(starts[nx * nz]!);
    each((c, t) => { items[fill[c]!++] = t; });

    this.positions = positions;
    this.triangles = triangles;
    this.minX = minX;
    this.minZ = minZ;
    this.cell = cell;
    this.nx = nx;
    this.nz = nz;
    this.starts = starts;
    this.items = items;
  }

  /** The highest surface over (x, z) with a height between `bottom` and `top`, or null. */
  highest(x: number, z: number, top: number, bottom: number): number | null {
    const i = Math.floor((x - this.minX) / this.cell);
    const j = Math.floor((z - this.minZ) / this.cell);
    if (i < 0 || j < 0 || i >= this.nx || j >= this.nz) return null;
    const p = this.positions;
    let best: number | null = null;
    const c = i * this.nz + j;
    for (let k = this.starts[c]!; k < this.starts[c + 1]!; k++) {
      const t = this.items[k]!;
      const a = this.triangles[t]! * 3, b = this.triangles[t + 1]! * 3, d = this.triangles[t + 2]! * 3;
      const ax = p[a]!, az = p[a + 2]!, bx = p[b]!, bz = p[b + 2]!, cx = p[d]!, cz = p[d + 2]!;
      // Where (x, z) falls in the triangle's floor plan, as barycentric weights.
      const det = (bz - cz) * (ax - cx) + (cx - bx) * (az - cz);
      if (Math.abs(det) < 1e-12) continue;
      const u = ((bz - cz) * (x - cx) + (cx - bx) * (z - cz)) / det;
      const v = ((cz - az) * (x - cx) + (ax - cx) * (z - cz)) / det;
      const w = 1 - u - v;
      if (u < -1e-6 || v < -1e-6 || w < -1e-6) continue;
      const y = u * p[a + 1]! + v * p[b + 1]! + w * p[d + 1]!;
      if (y <= top && y >= bottom && (best === null || y > best)) best = y;
    }
    return best;
  }
}
