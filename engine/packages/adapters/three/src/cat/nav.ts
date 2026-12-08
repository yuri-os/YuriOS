/**
 * Where the cat can walk on one floor (SPEC §40.7): a fine grid over its unit, closed wherever a
 * wall, box or piece of furniture stands at cat height, planned with A* and straightened by line
 * of sight. The cat lives in the view, so it plans for itself rather than through the simulation.
 */

export interface FloorBox {
  minX: number; maxX: number; minZ: number; maxZ: number;
  /** Vertical extent, world Y. */
  minY: number; maxY: number;
}

export type XZ = [number, number];

const DIAG = Math.SQRT2;
const NEIGHBOURS: readonly [number, number, number][] = [
  [1, 0, 1], [-1, 0, 1], [0, 1, 1], [0, -1, 1], [1, 1, DIAG], [1, -1, DIAG], [-1, 1, DIAG], [-1, -1, DIAG],
];

export class CatNav {
  readonly cell: number;
  readonly originX: number;
  readonly originZ: number;
  readonly width: number;
  readonly depth: number;
  readonly floorY: number;
  private readonly open: Uint8Array;

  constructor(bounds: { minX: number; maxX: number; minZ: number; maxZ: number }, floorY: number, boxes: readonly FloorBox[], options: { cell?: number; radius?: number; height?: number } = {}) {
    this.cell = options.cell ?? 0.08;
    const radius = options.radius ?? 0.1;
    const height = options.height ?? 0.3;
    this.floorY = floorY;
    this.originX = bounds.minX;
    this.originZ = bounds.minZ;
    this.width = Math.max(1, Math.ceil((bounds.maxX - bounds.minX) / this.cell));
    this.depth = Math.max(1, Math.ceil((bounds.maxZ - bounds.minZ) / this.cell));
    this.open = new Uint8Array(this.width * this.depth).fill(1);
    for (const b of boxes) {
      // Floors and rugs underfoot, and anything a cat walks under, do not block.
      if (b.maxY <= floorY + 0.035 || b.minY >= floorY + height) continue;
      const i0 = Math.max(0, Math.floor((b.minX - radius - this.originX) / this.cell));
      const i1 = Math.min(this.width - 1, Math.floor((b.maxX + radius - this.originX) / this.cell));
      const j0 = Math.max(0, Math.floor((b.minZ - radius - this.originZ) / this.cell));
      const j1 = Math.min(this.depth - 1, Math.floor((b.maxZ + radius - this.originZ) / this.cell));
      for (let j = j0; j <= j1; j++) for (let i = i0; i <= i1; i++) {
        // Round the inflated corners, so a cat can cut close round a table leg.
        const cx = this.originX + (i + 0.5) * this.cell;
        const cz = this.originZ + (j + 0.5) * this.cell;
        const dx = Math.max(b.minX - cx, 0, cx - b.maxX);
        const dz = Math.max(b.minZ - cz, 0, cz - b.maxZ);
        if (dx * dx + dz * dz <= radius * radius) this.open[i + j * this.width] = 0;
      }
    }
    // The unit's own edge is a wall too.
    for (let i = 0; i < this.width; i++) { this.open[i] = 0; this.open[i + (this.depth - 1) * this.width] = 0; }
    for (let j = 0; j < this.depth; j++) { this.open[j * this.width] = 0; this.open[this.width - 1 + j * this.width] = 0; }
  }

  private cellOf(x: number, z: number): [number, number] {
    return [Math.floor((x - this.originX) / this.cell), Math.floor((z - this.originZ) / this.cell)];
  }

  private centre(i: number, j: number): XZ {
    return [this.originX + (i + 0.5) * this.cell, this.originZ + (j + 0.5) * this.cell];
  }

  private openAt(i: number, j: number): boolean {
    return i >= 0 && j >= 0 && i < this.width && j < this.depth && this.open[i + j * this.width] === 1;
  }

  isOpen(x: number, z: number): boolean {
    const [i, j] = this.cellOf(x, z);
    return this.openAt(i, j);
  }

  /** The open point nearest to (x, z), searching rings out to `maxR` metres. */
  nearestOpen(x: number, z: number, maxR = 1.2): XZ | null {
    const [ci, cj] = this.cellOf(x, z);
    if (this.openAt(ci, cj)) return [x, z];
    const rings = Math.ceil(maxR / this.cell);
    let best: XZ | null = null;
    let bestD = Infinity;
    for (let r = 1; r <= rings; r++) {
      for (let dj = -r; dj <= r; dj++) for (let di = -r; di <= r; di++) {
        if (Math.max(Math.abs(di), Math.abs(dj)) !== r || !this.openAt(ci + di, cj + dj)) continue;
        const c = this.centre(ci + di, cj + dj);
        const d = (c[0] - x) ** 2 + (c[1] - z) ** 2;
        if (d < bestD) { bestD = d; best = c; }
      }
      if (best) return best;
    }
    return null;
  }

  /** A uniformly random open point. */
  randomOpen(rng: () => number, tries = 60): XZ | null {
    for (let t = 0; t < tries; t++) {
      const i = Math.floor(rng() * this.width);
      const j = Math.floor(rng() * this.depth);
      if (this.openAt(i, j)) return this.centre(i, j);
    }
    return null;
  }

  /** True when a straight walk from a to b stays on open cells. */
  clear(a: XZ, b: XZ): boolean {
    const dx = b[0] - a[0];
    const dz = b[1] - a[1];
    const steps = Math.ceil(Math.hypot(dx, dz) / (this.cell * 0.5));
    for (let s = 0; s <= steps; s++) {
      const t = steps === 0 ? 0 : s / steps;
      if (!this.isOpen(a[0] + dx * t, a[1] + dz * t)) return false;
    }
    return true;
  }

  /** A walkable polyline from `from` to `to` (both snapped onto open floor), or null. */
  findPath(from: XZ, to: XZ): XZ[] | null {
    const start = this.nearestOpen(from[0], from[1], 0.5);
    const goal = this.nearestOpen(to[0], to[1], 0.8);
    if (!start || !goal) return null;
    if (this.clear(start, goal)) return [start, goal];
    const [si, sj] = this.cellOf(start[0], start[1]);
    const [gi, gj] = this.cellOf(goal[0], goal[1]);
    const n = this.width * this.depth;
    const g = new Float32Array(n).fill(Infinity);
    const came = new Int32Array(n).fill(-1);
    const closed = new Uint8Array(n);
    const heap: [number, number][] = [];
    const push = (f: number, idx: number) => {
      heap.push([f, idx]);
      let c = heap.length - 1;
      while (c > 0) {
        const p = (c - 1) >> 1;
        if (heap[p]![0] <= heap[c]![0]) break;
        [heap[p], heap[c]] = [heap[c]!, heap[p]!];
        c = p;
      }
    };
    const pop = (): [number, number] => {
      const top = heap[0]!;
      const last = heap.pop()!;
      if (heap.length) {
        heap[0] = last;
        let c = 0;
        for (;;) {
          const l = c * 2 + 1, r = l + 1;
          let m = c;
          if (l < heap.length && heap[l]![0] < heap[m]![0]) m = l;
          if (r < heap.length && heap[r]![0] < heap[m]![0]) m = r;
          if (m === c) break;
          [heap[m], heap[c]] = [heap[c]!, heap[m]!];
          c = m;
        }
      }
      return top;
    };
    const h = (i: number, j: number) => {
      const dx = Math.abs(i - gi), dz = Math.abs(j - gj);
      return Math.max(dx, dz) + (DIAG - 1) * Math.min(dx, dz);
    };
    const s = si + sj * this.width;
    const goalIdx = gi + gj * this.width;
    g[s] = 0;
    push(h(si, sj), s);
    let found = false;
    while (heap.length) {
      const [, idx] = pop();
      if (closed[idx]) continue;
      if (idx === goalIdx) { found = true; break; }
      closed[idx] = 1;
      const i = idx % this.width;
      const j = (idx - i) / this.width;
      for (const [di, dj, cost] of NEIGHBOURS) {
        const ni = i + di, nj = j + dj;
        if (!this.openAt(ni, nj)) continue;
        // No cutting corners past a closed cell.
        if (di && dj && (!this.openAt(i + di, j) || !this.openAt(i, j + dj))) continue;
        const nIdx = ni + nj * this.width;
        const ng = g[idx]! + cost;
        if (ng < g[nIdx]!) {
          g[nIdx] = ng;
          came[nIdx] = idx;
          push(ng + h(ni, nj), nIdx);
        }
      }
    }
    if (!found) return null;
    const cells: XZ[] = [];
    for (let idx = goalIdx; idx !== -1; idx = came[idx]!) {
      const i = idx % this.width;
      cells.push(this.centre(i, (idx - i) / this.width));
    }
    cells.reverse();
    cells[0] = start;
    cells[cells.length - 1] = goal;
    // String-pull: keep only the corners line of sight needs.
    const path: XZ[] = [cells[0]!];
    let anchor = 0;
    for (let k = 2; k < cells.length; k++) {
      if (!this.clear(cells[anchor]!, cells[k]!)) {
        anchor = k - 1;
        path.push(cells[anchor]!);
      }
    }
    path.push(cells[cells.length - 1]!);
    return path;
  }
}
