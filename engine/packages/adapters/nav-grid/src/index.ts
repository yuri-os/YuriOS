import type { NavigationService, Waypoint } from '@yuri3d/core';
import type { NavGridInfo, StaticBox, Vec3 } from '@yuri3d/schema';

export interface NavGridOptions {
  /** Capsule radius that paths must clear. */
  radius?: number;
  cellSize?: number;
  /** When set, slices static boxes around this storey elevation (SPEC §40.8). */
  floorElevation?: number;
  /** Boxes with a top at or below this height are walked on; capsules can step up to it. */
  floorTop?: number;
  /** Boxes starting above this height pass over a capsule's head. */
  headroom?: number;
}

export interface StairPortal {
  kind: 'stair';
  id: string;
  from: Vec3;
  to: Vec3;
}

export interface LiftPortal {
  kind: 'lift';
  id: string;
  liftId: string;
  fromStop: number;
  toStop: number;
  fromLabel: string;
  toLabel: string;
  callEntity: string;
  panelEntity: string;
  goVerb: string;
  callPos: Vec3;
  carPos: Vec3;
  exitPos: Vec3;
}

export type NavPortal = StairPortal | LiftPortal;

export type MultiLevelLeg =
  | { kind: 'walk'; floorY: number; to: Waypoint }
  | { kind: 'stair'; id: string; from: Vec3; to: Vec3 }
  | {
    kind: 'lift';
    liftId: string;
    fromStop: number;
    toStop: number;
    fromLabel: string;
    toLabel: string;
    callEntity: string;
    panelEntity: string;
    goVerb: string;
    callPos: Vec3;
    carPos: Vec3;
    exitPos: Vec3;
  };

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
  private readonly floorElevation: number | undefined;
  private readonly floorTop: number;
  private readonly headroom: number;
  /** How far along a line closed cells are forgiven. Tighter around actors, or a route cuts back through them. */
  private forgiven = START_SNAP_CELLS;

  constructor(boxes: readonly StaticBox[], options: NavGridOptions = {}) {
    this.radius = options.radius ?? 0.25;
    this.floorElevation = options.floorElevation;
    const base = options.floorElevation ?? 0;
    this.floorTop = base + (options.floorTop ?? 0.25);
    this.headroom = base + (options.headroom ?? 2);
    this.cell = options.cellSize ?? 0.25;
    this.setBoxes(boxes);
  }

  setBoxes(boxes: readonly StaticBox[]): void {
    const { radius, floorElevation, floorTop, headroom } = this;
    const floorMinTop = floorElevation !== undefined ? floorElevation - 0.35 : -Infinity;
    const floors = boxes.filter((box) => {
      const top = box.center[1] + box.halfExtents[1];
      return top >= floorMinTop && top <= floorTop;
    });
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

  /** Nearest walkable point to `point` within `maxRings` grid cells, or null if none. */
  nearestOpenPoint(point: Waypoint, maxRings = 4): Waypoint | null {
    if (this.isOpen(point[0], point[1])) return point;
    const column = Math.floor((point[0] - this.originX) / this.cell);
    const row = Math.floor((point[1] - this.originZ) / this.cell);
    for (let ring = 1; ring <= maxRings; ring++) {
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
      if (best !== null) return this.cellCenter(best);
    }
    return null;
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

export interface MultiLevelNavOptions {
  radius?: number;
  cellSize?: number;
  headroom?: number;
  /** Optional ground-level NavigationService (e.g. WorldNav for city terrain). */
  groundNav?: NavigationService;
  /** Ground elevation handled by `groundNav` when present, for ground that is flat. */
  groundElevation?: number;
  /**
   * Where the ground is under a point, for ground that is not flat, such as a world's terrain. With it,
   * a point is on a storey when that storey's floor is under it, and otherwise on the ground when it is
   * near the ground under it, whatever its height; `groundElevation` is not used.
   */
  groundHeight?: (x: number, z: number) => number;
  /** Explicit storey floor elevations to register alongside slab-derived floors. */
  elevations?: readonly number[];
  /** Stair and lift portals joining storey levels (SPEC §40.8). */
  portals?: readonly NavPortal[];
}

const LEVEL_TOLERANCE = 0.55;
/** The level that stands for sloping ground, far from any storey. */
const SLOPING_GROUND = -1e6;

function clusterElevations(raw: readonly number[]): number[] {
  const sorted = [...raw].filter((y) => Number.isFinite(y)).sort((a, b) => a - b);
  const clusters: number[] = [];
  for (const y of sorted) {
    const prev = clusters.at(-1);
    if (prev === undefined || Math.abs(y - prev) > LEVEL_TOLERANCE) clusters.push(y);
  }
  return clusters.length ? clusters : [0];
}

function waypointLength(from: Waypoint, path: readonly Waypoint[]): number {
  let total = 0;
  let prev = from;
  for (const pt of path) {
    total += Math.hypot(pt[0] - prev[0], pt[1] - prev[1]);
    prev = pt;
  }
  return total;
}

/**
 * Hierarchical multi-storey navigation service (SPEC §40.8).
 *
 * Maintains lazy per-floor 2D `NavGrid` slices connected by stair and lift portal edges,
 * optionally delegating the ground floor to `WorldNav` on open-world terrain.
 */
export class MultiLevelNav implements NavigationService {
  private readonly radius: number;
  private readonly cellSize: number;
  private readonly headroom: number;
  private readonly groundNav: NavigationService | undefined;
  private readonly groundElevation: number;
  private readonly groundHeight: ((x: number, z: number) => number) | undefined;
  private readonly explicitElevations: readonly number[];
  private boxes: readonly StaticBox[];
  private portals: readonly NavPortal[];
  private elevations: number[] = [0];
  private readonly grids = new Map<number, NavGrid>();

  constructor(boxes: readonly StaticBox[], options: MultiLevelNavOptions = {}) {
    this.radius = options.radius ?? 0.25;
    this.cellSize = options.cellSize ?? 0.25;
    this.headroom = options.headroom ?? 2.0;
    this.groundNav = options.groundNav;
    this.groundHeight = options.groundNav ? options.groundHeight : undefined;
    this.groundElevation = this.groundHeight ? SLOPING_GROUND : options.groundElevation ?? 0;
    this.explicitElevations = options.elevations ?? [];
    this.portals = options.portals ?? [];
    this.boxes = boxes;
    this.rebuildLevels();
  }

  setBoxes(boxes: readonly StaticBox[]): void {
    this.boxes = boxes;
    this.grids.clear();
    this.groundNav?.setBoxes(boxes);
    this.rebuildLevels();
  }

  setPortals(portals: readonly NavPortal[]): void {
    this.portals = portals;
    this.rebuildLevels();
  }

  getLevels(): readonly number[] {
    return this.elevations;
  }

  describeGrid(): NavGridInfo {
    if (this.groundNav?.describeGrid) return this.groundNav.describeGrid();
    return this.gridFor(this.elevations[0] ?? 0).describeGrid();
  }

  findPath(from: Waypoint, to: Waypoint, avoid: readonly { x: number; z: number; radius: number }[] = []): Waypoint[] | null {
    if (this.groundHeight) return this.groundNav!.findPath(from, to, avoid);
    return this.findPath3D([from[0], this.groundElevation, from[1]], [to[0], this.groundElevation, to[1]], avoid);
  }

  findPath3D(from: Vec3, to: Vec3, avoid: readonly { x: number; z: number; radius: number }[] = []): Waypoint[] | null {
    if (Math.abs(from[1] - to[1]) > 1.2) return null;
    const level = this.levelOf(from);
    if (this.groundNav && Math.abs(level - this.groundElevation) <= LEVEL_TOLERANCE) {
      return this.groundNav.findPath([from[0], from[2]], [to[0], to[2]], avoid);
    }
    return this.gridFor(level).findPath([from[0], from[2]], [to[0], to[2]], avoid);
  }

  /**
   * Plans a hierarchical route across storeys, stairs, and lifts from `from` to `to`.
   * Returns an ordered list of walk/stair/lift legs, or null if unreachable.
   */
  planMultiLevel(from: Vec3, to: Vec3, options: { snapTarget?: boolean } = {}): MultiLevelLeg[] | null {
    const startLevel = this.levelOf(from);
    const goalLevel = this.levelOf(to);
    const goalPoint = this.resolvePointOnLevel(goalLevel, [to[0], to[2]], options.snapTarget ?? false);
    if (!goalPoint) return null;

    // Fast path: same floor direct route.
    if (Math.abs(startLevel - goalLevel) <= LEVEL_TOLERANCE) {
      const direct = this.routeOnLevel(startLevel, [from[0], from[2]], goalPoint);
      if (direct) return [{ kind: 'walk', floorY: startLevel, to: goalPoint }];
    }

    // Build deduplicated portal graph: node 0 = start, node 1 = goal, followed by unique portal endpoints.
    interface GraphNode {
      level: number;
      pos: Vec3;
    }
    interface GraphEdge {
      to: number;
      cost: number;
      leg: MultiLevelLeg;
    }

    const nodes: GraphNode[] = [
      { level: startLevel, pos: [from[0], startLevel, from[2]] },
      { level: goalLevel, pos: [goalPoint[0], goalLevel, goalPoint[1]] },
    ];
    const edges: GraphEdge[][] = [[], []];
    const byKey = new Map<string, number>();
    const addPortalNode = (level: number, pos: Vec3): number => {
      const key = `${Math.round(level * 10)}:${Math.round(pos[0] * 10)}:${Math.round(pos[2] * 10)}`;
      const existing = byKey.get(key);
      if (existing !== undefined) return existing;
      const idx = nodes.length;
      nodes.push({ level, pos });
      edges.push([]);
      byKey.set(key, idx);
      return idx;
    };

    for (const portal of this.portals) {
      if (portal.kind === 'stair') {
        const aLevel = this.levelOf(portal.from);
        const bLevel = this.levelOf(portal.to);
        const aIdx = addPortalNode(aLevel, portal.from);
        const bIdx = addPortalNode(bLevel, portal.to);
        const cost = Math.hypot(
          portal.to[0] - portal.from[0],
          portal.to[1] - portal.from[1],
          portal.to[2] - portal.from[2],
        ) * 1.4 + 0.5;
        edges[aIdx]!.push({ to: bIdx, cost, leg: { kind: 'stair', id: portal.id, from: portal.from, to: portal.to } });
        edges[bIdx]!.push({ to: aIdx, cost, leg: { kind: 'stair', id: portal.id, from: portal.to, to: portal.from } });
      } else {
        const aLevel = this.levelOf(portal.callPos);
        const bLevel = this.levelOf(portal.exitPos);
        const aIdx = addPortalNode(aLevel, portal.callPos);
        const bIdx = addPortalNode(bLevel, portal.exitPos);
        const vertical = Math.abs(portal.exitPos[1] - portal.callPos[1]);
        const cost = 6.0 + vertical / 3.0;
        edges[aIdx]!.push({
          to: bIdx,
          cost,
          leg: {
            kind: 'lift',
            liftId: portal.liftId,
            fromStop: portal.fromStop,
            toStop: portal.toStop,
            fromLabel: portal.fromLabel,
            toLabel: portal.toLabel,
            callEntity: portal.callEntity,
            panelEntity: portal.panelEntity,
            goVerb: portal.goVerb,
            callPos: portal.callPos,
            carPos: portal.carPos,
            exitPos: portal.exitPos,
          },
        });
      }
    }

    // Lazily expand same-floor walk edges only when Dijkstra visits a node (avoids building unused floor grids).
    const expandedWalk = new Uint8Array(nodes.length);
    const expandSameFloor = (i: number): void => {
      if (expandedWalk[i] || i === 1) return;
      expandedWalk[i] = 1;
      const a = nodes[i]!;
      const aPt = this.resolvePointOnLevel(a.level, [a.pos[0], a.pos[2]], true);
      if (!aPt) return;
      for (let j = 1; j < nodes.length; j++) {
        if (i === j) continue;
        const b = nodes[j]!;
        if (Math.abs(a.level - b.level) > LEVEL_TOLERANCE) continue;
        const bPt = this.resolvePointOnLevel(b.level, [b.pos[0], b.pos[2]], true);
        if (!bPt) continue;
        const path = this.routeOnLevel(a.level, aPt, bPt);
        if (!path) continue;
        edges[i]!.push({
          to: j,
          cost: waypointLength(aPt, path),
          leg: { kind: 'walk', floorY: a.level, to: bPt },
        });
      }
    };

    // Dijkstra from node 0 (start) to node 1 (goal).
    const dist = new Float64Array(nodes.length).fill(Infinity);
    const prevNode = new Int32Array(nodes.length).fill(-1);
    const prevLeg: (MultiLevelLeg | null)[] = new Array(nodes.length).fill(null);
    const visited = new Uint8Array(nodes.length);
    dist[0] = 0;

    for (let iter = 0; iter < nodes.length; iter++) {
      let best = -1;
      let bestDist = Infinity;
      for (let n = 0; n < nodes.length; n++) {
        if (!visited[n] && dist[n]! < bestDist) {
          best = n;
          bestDist = dist[n]!;
        }
      }
      if (best < 0 || best === 1) break;
      visited[best] = 1;
      expandSameFloor(best);
      for (const edge of edges[best]!) {
        const cand = bestDist + edge.cost;
        if (cand < dist[edge.to]!) {
          dist[edge.to] = cand;
          prevNode[edge.to] = best;
          prevLeg[edge.to] = edge.leg;
        }
      }
    }

    if (!Number.isFinite(dist[1]!)) return null;
    const legs: MultiLevelLeg[] = [];
    for (let at = 1; at > 0; at = prevNode[at]!) {
      const leg = prevLeg[at];
      if (leg) legs.push(leg);
    }
    legs.reverse();
    return legs;
  }

  private rebuildLevels(): void {
    const ys: number[] = [this.groundElevation, ...this.explicitElevations];
    // An end of a stair or lift on sloping ground is on the ground, not on a storey of its own.
    const storey = (at: Vec3) => {
      if (!this.groundHeight || this.hasFloor(at[1], at[0], at[2]) || Math.abs(at[1] - this.groundHeight(at[0], at[2])) > LEVEL_TOLERANCE) ys.push(at[1]);
    };
    for (const portal of this.portals) {
      if (portal.kind === 'stair') {
        storey(portal.from);
        storey(portal.to);
      } else {
        storey(portal.callPos);
        storey(portal.exitPos);
      }
    }
    for (const box of this.boxes) {
      // Wide, thin horizontal slabs are floor decks, but not ones lying on sloping ground, such as a bed of soil.
      if (box.halfExtents[0] >= 0.8 && box.halfExtents[2] >= 0.8 && box.halfExtents[1] <= 0.4) {
        const top = box.center[1] + box.halfExtents[1];
        if (!this.groundHeight || Math.abs(top - this.groundHeight(box.center[0], box.center[2])) > LEVEL_TOLERANCE) ys.push(top);
      }
    }
    this.elevations = clusterElevations(ys);
  }

  /**
   * The level a point is on: the nearest storey when its floor is under the point, or else, on sloping
   * ground, the ground when the point is near it. A porch a step above the grass is a storey on its
   * deck and ground beside it.
   */
  private levelOf(at: Vec3): number {
    if (!this.groundHeight) return this.nearestLevel(at[1]);
    const storey = this.nearestLevel(at[1], true);
    if (storey !== null && Math.abs(at[1] - storey) <= LEVEL_TOLERANCE && this.hasFloor(storey, at[0], at[2])) return storey;
    if (Math.abs(at[1] - this.groundHeight(at[0], at[2])) <= LEVEL_TOLERANCE) return this.groundElevation;
    return storey ?? this.groundElevation;
  }

  /**
   * Whether a box whose top a person at `y` stands on, as a storey's grid counts its floors, is under a
   * point or within a stride of it: a stair's climb ends on its top step, short of the floor it leads to.
   */
  private hasFloor(y: number, x: number, z: number): boolean {
    const reach = this.radius + 0.25;
    return this.boxes.some((box) => {
      const top = box.center[1] + box.halfExtents[1];
      return top >= y - 0.35 && top <= y + 0.25 && Math.abs(x - box.center[0]) <= box.halfExtents[0] + reach && Math.abs(z - box.center[2]) <= box.halfExtents[2] + reach;
    });
  }

  /** The storey nearest a height; with `storeysOnly`, not the sloping ground, and null when there is no storey. */
  private nearestLevel(y: number): number;
  private nearestLevel(y: number, storeysOnly: true): number | null;
  private nearestLevel(y: number, storeysOnly = false): number | null {
    const levels = storeysOnly ? this.elevations.filter((level) => level !== SLOPING_GROUND) : this.elevations;
    if (!levels.length) return null;
    let best = levels[0]!;
    let bestDiff = Math.abs(y - best);
    for (const level of levels) {
      const diff = Math.abs(y - level);
      if (diff < bestDiff) {
        best = level;
        bestDiff = diff;
      }
    }
    return best;
  }

  private gridFor(level: number): NavGrid {
    const key = Math.round(level * 100);
    let grid = this.grids.get(key);
    if (!grid) {
      grid = new NavGrid(this.boxes, {
        radius: this.radius,
        cellSize: this.cellSize,
        floorElevation: level,
        headroom: this.headroom,
      });
      this.grids.set(key, grid);
    }
    return grid;
  }

  private resolvePointOnLevel(level: number, point: Waypoint, snap: boolean): Waypoint | null {
    if (this.groundNav && Math.abs(level - this.groundElevation) <= LEVEL_TOLERANCE) {
      return point;
    }
    const grid = this.gridFor(level);
    if (grid.isOpen(point[0], point[1])) return point;
    if (!snap) return null;
    return grid.nearestOpenPoint(point, 3);
  }

  private routeOnLevel(level: number, from: Waypoint, to: Waypoint): Waypoint[] | null {
    if (this.groundNav && Math.abs(level - this.groundElevation) <= LEVEL_TOLERANCE) {
      return this.groundNav.findPath(from, to);
    }
    return this.gridFor(level).findPath(from, to);
  }
}
