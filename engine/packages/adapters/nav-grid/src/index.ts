import type { NavigationService, Waypoint } from '@yuri3d/core';
import type { NavGridInfo, StaticBox } from '@yuri3d/schema';

export interface NavGridOptions {
  /** Capsule radius that paths must clear. */
  radius?: number;
  cellSize?: number;
  /** Boxes with a top at or below this height are walked on; capsules can step up to it. */
  floorTop?: number;
  /** Boxes starting above this height pass over a capsule's head. */
  headroom?: number;
}

const NEIGHBORS: readonly (readonly [number, number, number])[] = [
  [1, 0, 1], [-1, 0, 1], [0, 1, 1], [0, -1, 1],
  [1, 1, Math.SQRT2], [1, -1, Math.SQRT2], [-1, 1, Math.SQRT2], [-1, -1, Math.SQRT2],
];
/** How far a start point may be from open space, since a capsule can hug a wall inside the margin. */
const START_SNAP_CELLS = 3;

/**
 * Grid navigation over static boxes on one floor level. Built from scene data, so headless worlds
 * need no navmesh file, and rebuilt on load rather than saved. Actors are not obstacles unless a
 * search names them in `avoid`, which locomotion does after getting stuck behind one.
 */
export class NavGrid implements NavigationService {
  private readonly cell: number;
  private originX = 0;
  private originZ = 0;
  private width = 0;
  private depth = 0;
  private open = new Uint8Array(0);
  private readonly radius: number;
  private readonly floorTop: number;
  private readonly headroom: number;
  /** How far along a line closed cells are forgiven. Tighter around actors, or a route cuts back through them. */
  private forgiven = START_SNAP_CELLS;

  constructor(boxes: readonly StaticBox[], options: NavGridOptions = {}) {
    this.radius = options.radius ?? 0.25;
    this.floorTop = options.floorTop ?? 0.25;
    this.headroom = options.headroom ?? 2;
    this.cell = options.cellSize ?? 0.25;
    this.setBoxes(boxes);
  }

  setBoxes(boxes: readonly StaticBox[]): void {
    const { radius, floorTop, headroom } = this;
    const floors = boxes.filter((box) => box.center[1] + box.halfExtents[1] <= floorTop);
    const walls = boxes.filter((box) => box.center[1] + box.halfExtents[1] > floorTop && box.center[1] - box.halfExtents[1] < headroom);
    const minX = Math.min(...floors.map((box) => box.center[0] - box.halfExtents[0]));
    const maxX = Math.max(...floors.map((box) => box.center[0] + box.halfExtents[0]));
    const minZ = Math.min(...floors.map((box) => box.center[2] - box.halfExtents[2]));
    const maxZ = Math.max(...floors.map((box) => box.center[2] + box.halfExtents[2]));
    this.originX = floors.length ? minX : 0;
    this.originZ = floors.length ? minZ : 0;
    this.width = floors.length ? Math.ceil((maxX - minX) / this.cell) : 0;
    this.depth = floors.length ? Math.ceil((maxZ - minZ) / this.cell) : 0;
    this.open = new Uint8Array(this.width * this.depth);

    const onFloor = (x: number, z: number) => floors.some((box) => Math.abs(x - box.center[0]) <= box.halfExtents[0] && Math.abs(z - box.center[2]) <= box.halfExtents[2]);
    const margin = radius + 0.05;
    for (let row = 0; row < this.depth; row++) {
      for (let column = 0; column < this.width; column++) {
        const x = this.originX + (column + 0.5) * this.cell;
        const z = this.originZ + (row + 0.5) * this.cell;
        const supported = onFloor(x - radius, z) && onFloor(x + radius, z) && onFloor(x, z - radius) && onFloor(x, z + radius);
        const clear = !walls.some((box) => Math.abs(x - box.center[0]) < box.halfExtents[0] + margin && Math.abs(z - box.center[2]) < box.halfExtents[2] + margin);
        this.open[row * this.width + column] = supported && clear ? 1 : 0;
      }
    }
  }

  describeGrid(): NavGridInfo {
    return { cellSize: this.cell, originX: this.originX, originZ: this.originZ, width: this.width, depth: this.depth, open: this.open.join('') };
  }

  isOpen(x: number, z: number): boolean {
    const column = Math.floor((x - this.originX) / this.cell);
    const row = Math.floor((z - this.originZ) / this.cell);
    return this.openCell(column, row);
  }

  /** Tells whether a point can be walked to from `from`, by the same moves as a path. */
  reachableFrom(from: Waypoint): (x: number, z: number) => boolean {
    const reached = new Uint8Array(this.width * this.depth);
    const start = this.nearestOpen(from);
    if (start !== null) {
      const stack = [start];
      reached[start] = 1;
      while (stack.length) {
        const current = stack.pop()!;
        const column = current % this.width;
        const row = Math.floor(current / this.width);
        for (const [dx, dz] of NEIGHBORS) {
          if (!this.openCell(column + dx, row + dz)) continue;
          if (dx !== 0 && dz !== 0 && (!this.openCell(column + dx, row) || !this.openCell(column, row + dz))) continue;
          const next = (row + dz) * this.width + column + dx;
          if (reached[next]) continue;
          reached[next] = 1;
          stack.push(next);
        }
      }
    }
    return (x, z) => {
      const column = Math.floor((x - this.originX) / this.cell);
      const row = Math.floor((z - this.originZ) / this.cell);
      return this.openCell(column, row) && reached[row * this.width + column] === 1;
    };
  }

  findPath(from: Waypoint, to: Waypoint, avoid: readonly { x: number; z: number; radius: number }[] = []): Waypoint[] | null {
    if (avoid.length === 0) return this.route(from, to);
    const closed: number[] = [];
    for (const { x, z, radius } of avoid) {
      const reach = Math.ceil(radius / this.cell);
      const middleColumn = Math.floor((x - this.originX) / this.cell);
      const middleRow = Math.floor((z - this.originZ) / this.cell);
      for (let row = middleRow - reach; row <= middleRow + reach; row++) {
        for (let column = middleColumn - reach; column <= middleColumn + reach; column++) {
          if (!this.openCell(column, row)) continue;
          const index = row * this.width + column;
          const [cellX, cellZ] = this.cellCenter(index);
          if (Math.hypot(cellX - x, cellZ - z) > radius) continue;
          this.open[index] = 0;
          closed.push(index);
        }
      }
    }
    this.forgiven = 1;
    try {
      return this.route(from, to);
    } finally {
      this.forgiven = START_SNAP_CELLS;
      for (const index of closed) this.open[index] = 1;
    }
  }

  private route(from: Waypoint, to: Waypoint): Waypoint[] | null {
    if (!this.isOpen(to[0], to[1])) return null;
    const start = this.nearestOpen(from);
    if (start === null) return null;
    const goal = this.cellIndex(to);
    if (start === goal || this.lineClear(from, to)) return [to];

    const cells = this.search(start, goal);
    if (!cells) return null;
    return this.simplify(from, cells.map((index) => this.cellCenter(index)), to);
  }

  private openCell(column: number, row: number): boolean {
    return column >= 0 && row >= 0 && column < this.width && row < this.depth && this.open[row * this.width + column] === 1;
  }

  private cellIndex(point: Waypoint): number {
    return Math.floor((point[1] - this.originZ) / this.cell) * this.width + Math.floor((point[0] - this.originX) / this.cell);
  }

  private cellCenter(index: number): Waypoint {
    return [this.originX + ((index % this.width) + 0.5) * this.cell, this.originZ + (Math.floor(index / this.width) + 0.5) * this.cell];
  }

  private nearestOpen(point: Waypoint): number | null {
    const column = Math.floor((point[0] - this.originX) / this.cell);
    const row = Math.floor((point[1] - this.originZ) / this.cell);
    for (let ring = 0; ring <= START_SNAP_CELLS; ring++) {
      let best: number | null = null;
      let bestDistance = Infinity;
      for (let dz = -ring; dz <= ring; dz++) {
        for (let dx = -ring; dx <= ring; dx++) {
          if (Math.max(Math.abs(dx), Math.abs(dz)) !== ring || !this.openCell(column + dx, row + dz)) continue;
          const index = (row + dz) * this.width + column + dx;
          const [x, z] = this.cellCenter(index);
          const distance = Math.hypot(x - point[0], z - point[1]);
          if (distance < bestDistance) {
            best = index;
            bestDistance = distance;
          }
        }
      }
      if (best !== null) return best;
    }
    return null;
  }

  /** A* with deterministic tie-breaking, so the same request always returns the same path. */
  private search(start: number, goal: number): number[] | null {
    const count = this.width * this.depth;
    const cost = new Float64Array(count).fill(Infinity);
    const parent = new Int32Array(count).fill(-1);
    const closed = new Uint8Array(count);
    const goalColumn = goal % this.width;
    const goalRow = Math.floor(goal / this.width);
    const estimate = (index: number) => {
      const dx = Math.abs(index % this.width - goalColumn);
      const dz = Math.abs(Math.floor(index / this.width) - goalRow);
      return Math.max(dx, dz) + (Math.SQRT2 - 1) * Math.min(dx, dz);
    };

    const heap = new OpenSet();
    cost[start] = 0;
    heap.push(start, estimate(start));
    while (heap.size > 0) {
      const current = heap.pop();
      if (closed[current]) continue;
      closed[current] = 1;
      if (current === goal) {
        const out: number[] = [];
        for (let at = goal; at !== -1; at = parent[at]!) out.push(at);
        return out.reverse();
      }
      const column = current % this.width;
      const row = Math.floor(current / this.width);
      for (const [dx, dz, step] of NEIGHBORS) {
        if (!this.openCell(column + dx, row + dz)) continue;
        // A diagonal must not cut a corner the capsule cannot fit past.
        if (dx !== 0 && dz !== 0 && (!this.openCell(column + dx, row) || !this.openCell(column, row + dz))) continue;
        const next = (row + dz) * this.width + column + dx;
        const total = cost[current]! + step;
        if (total >= cost[next]!) continue;
        cost[next] = total;
        parent[next] = current;
        heap.push(next, total + estimate(next));
      }
    }
    return null;
  }

  private lineClear(a: Waypoint, b: Waypoint): boolean {
    const length = Math.hypot(b[0] - a[0], b[1] - a[1]);
    const steps = Math.max(1, Math.ceil(length / (this.cell / 2)));
    for (let i = 0; i <= steps; i++) {
      const t = i / steps;
      if (!this.isOpen(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)) {
        // The first few samples may sit in a wall's margin when the actor starts against it.
        if (Math.hypot(b[0] - a[0], b[1] - a[1]) * t > this.cell * this.forgiven) return false;
      }
    }
    return true;
  }

  /** Drops waypoints that a straight line can skip. */
  private simplify(from: Waypoint, points: Waypoint[], to: Waypoint): Waypoint[] {
    const all = [...points, to];
    const out: Waypoint[] = [];
    let anchor = from;
    let index = 0;
    while (index < all.length - 1) {
      let furthest = index;
      for (let candidate = all.length - 1; candidate > index; candidate--) {
        if (this.lineClear(anchor, all[candidate]!)) {
          furthest = candidate;
          break;
        }
      }
      out.push(all[furthest]!);
      anchor = all[furthest]!;
      index = furthest === index ? index + 1 : furthest;
    }
    if (out.at(-1) !== to) out.push(to);
    return out;
  }
}

/** Binary min-heap. Equal priorities pop in insertion order. */
class OpenSet {
  private readonly items: { value: number; priority: number; order: number }[] = [];
  private counter = 0;

  get size(): number {
    return this.items.length;
  }

  push(value: number, priority: number): void {
    const items = this.items;
    items.push({ value, priority, order: this.counter++ });
    let at = items.length - 1;
    while (at > 0) {
      const up = (at - 1) >> 1;
      if (!this.before(at, up)) break;
      [items[at], items[up]] = [items[up]!, items[at]!];
      at = up;
    }
  }

  pop(): number {
    const items = this.items;
    const top = items[0]!;
    const last = items.pop()!;
    if (items.length > 0) {
      items[0] = last;
      let at = 0;
      for (;;) {
        const left = at * 2 + 1;
        const right = left + 1;
        let best = at;
        if (left < items.length && this.before(left, best)) best = left;
        if (right < items.length && this.before(right, best)) best = right;
        if (best === at) break;
        [items[at], items[best]] = [items[best]!, items[at]!];
        at = best;
      }
    }
    return top.value;
  }

  private before(a: number, b: number): boolean {
    const x = this.items[a]!;
    const y = this.items[b]!;
    return x.priority < y.priority || (x.priority === y.priority && x.order < y.order);
  }
}
