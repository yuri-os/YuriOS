import type { NavigationService, Waypoint } from '@yuri3d/core';
import type { NavGridInfo, StaticBox } from '@yuri3d/schema';
import { LAND } from '@yuri3d/schema/land';
import { wallPieces } from './buildings.ts';
import { fillPolygon, strokeLine, type Raster } from './geometry.ts';
import type { WorldModel } from './model.ts';

/**
 * Routes across a world on its ground floor: around buildings and through their doors, around
 * trunks, and not into water or up cliffs. The world is far too big for one grid, so each chunk's
 * grid is made the first time a route needs it and kept.
 */

const CELL = 0.5;
const MAX_EXPANDED = 250_000;
/** Off the street, what is steeper than this (radians) is no way to walk. */
const STEEP = 0.75;
/** On a street or path, only what the character controller cannot climb (50 degrees). */
const CLIMB = 0.87;

const NEIGHBORS: readonly (readonly [number, number, number])[] = [
  [1, 0, 1], [-1, 0, 1], [0, 1, 1], [0, -1, 1],
  [1, 1, Math.SQRT2], [1, -1, Math.SQRT2], [-1, 1, Math.SQRT2], [-1, -1, Math.SQRT2],
];

export class WorldNav implements NavigationService {
  private readonly world: WorldModel;
  private readonly radius: number;
  private readonly perChunk: number;
  private readonly columns: number;
  private readonly rows: number;
  private readonly grids = new Map<number, Uint8Array>();
  private boxes: readonly StaticBox[] = [];

  constructor(world: WorldModel, boxes: readonly StaticBox[] = [], options: { radius?: number } = {}) {
    this.world = world;
    this.radius = options.radius ?? 0.25;
    this.perChunk = Math.round(world.chunkSize / CELL);
    this.columns = world.columns * this.perChunk;
    this.rows = world.rows * this.perChunk;
    this.boxes = boxes;
  }

  setBoxes(boxes: readonly StaticBox[]): void {
    this.boxes = boxes;
    this.grids.clear();
  }

  /** A small window around the world's middle, for the inspector's overlay. */
  describeGrid(): NavGridInfo {
    const [cx, cz] = this.world.chunkAt(0, 0);
    const grid = this.grid(Math.max(0, Math.min(this.world.columns - 1, cx)), Math.max(0, Math.min(this.world.rows - 1, cz)));
    const { x0, z0 } = this.world.chunkBounds(cx, cz);
    return { cellSize: CELL, originX: x0, originZ: z0, width: this.perChunk, depth: this.perChunk, open: [...grid].map((v) => (v ? '1' : '0')).join('') };
  }

  /** Whether a point can be stood on. */
  isOpen(x: number, z: number): boolean {
    const [gx, gz] = this.cellOf(x, z);
    return this.open(gx, gz);
  }

  private cellOf(x: number, z: number): [number, number] {
    return [Math.floor((x - this.world.file.bounds.min[0]) / CELL), Math.floor((z - this.world.file.bounds.min[1]) / CELL)];
  }

  private centre(gx: number, gz: number): Waypoint {
    return [this.world.file.bounds.min[0] + (gx + 0.5) * CELL, this.world.file.bounds.min[1] + (gz + 0.5) * CELL];
  }

  private open(gx: number, gz: number): boolean {
    if (gx < 0 || gz < 0 || gx >= this.columns || gz >= this.rows) return false;
    const cx = Math.floor(gx / this.perChunk);
    const cz = Math.floor(gz / this.perChunk);
    return this.grid(cx, cz)[(gz - cz * this.perChunk) * this.perChunk + (gx - cx * this.perChunk)] === 1;
  }

  /** The open cells of one chunk: 1 open, 0 blocked. */
  private grid(cx: number, cz: number): Uint8Array {
    const key = cz * this.world.columns + cx;
    let grid = this.grids.get(key);
    if (grid) return grid;
    const n = this.perChunk;
    const { x0, z0 } = this.world.chunkBounds(cx, cz);
    grid = new Uint8Array(n * n).fill(1);
    const raster: Raster = { originX: x0, originZ: z0, cellSize: CELL, columns: n, rows: n, data: grid };
    const terrain = this.world.terrain;
    for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) {
      const x = x0 + (c + 0.5) * CELL;
      const z = z0 + (r + 0.5) * CELL;
      const cls = this.world.land.classAt(x, z);
      const paved = cls === LAND.road || cls === LAND.path || cls === LAND.paved || cls === LAND.rail;
      if (cls === LAND.water || cls < 0 || terrain.slope(x, z) > (paved ? CLIMB : STEEP)) grid[r * n + c] = 0;
    }
    // Bridges carry the way over water.
    for (const [ncx, ncz] of this.world.chunksNear(x0 + this.world.chunkSize / 2, z0 + this.world.chunkSize / 2, this.world.chunkSize * 0.75)) {
      for (const road of this.world.chunk(ncx, ncz)?.roads ?? []) if (road.bridge) strokeLine(raster, road.points, road.width, 1);
    }
    const margin = this.radius + 0.05;
    for (const building of this.world.buildingsNear(x0 + this.world.chunkSize / 2, z0 + this.world.chunkSize / 2, this.world.chunkSize * 0.75)) {
      const layout = this.world.layout(building);
      if ((building.minHeight ?? 0) > 2.2) continue;
      if (!layout.interior) {
        fillPolygon(raster, layout.outer, 0);
        for (const ring of layout.outer) strokeLine(raster, [...ring, ring[0]!, ring[1]!], margin * 2, 0);
        continue;
      }
      for (const wall of layout.walls) {
        if (wall.level > 0) continue;
        const dx = wall.bx - wall.ax;
        const dz = wall.bz - wall.az;
        const length = Math.hypot(dx, dz);
        if (length < 0.05) continue;
        const ux = dx / length;
        const uz = dz / length;
        const inset = wall.exterior ? wall.thickness / 2 : 0;
        const nx = uz * inset;
        const nz = -ux * inset;
        const doors = wall.openings.filter((opening) => opening.kind === 'door' && opening.y0 <= layout.floorY + 0.01);
        for (const piece of wallPieces(length, layout.floorY, layout.floorY + 2, doors)) {
          if (piece.y0 > layout.floorY + 0.3) continue;
          strokeLine(raster, [wall.ax + ux * piece.s0 + nx, wall.az + uz * piece.s0 + nz, wall.ax + ux * piece.s1 + nx, wall.az + uz * piece.s1 + nz], wall.thickness + margin * 2, 0);
        }
        // The walls' rounded ends nearly close a doorway at this grid's size; open two cells through it.
        for (const door of doors) {
          const mid = (door.s0 + door.s1) / 2;
          const half = Math.max(0.5, (door.s1 - door.s0) / 2 - 0.15);
          const depth = wall.thickness / 2 + 0.6;
          const cx = wall.ax + ux * mid + nx;
          const cz = wall.az + uz * mid + nz;
          fillPolygon(raster, [[
            cx - ux * half - uz * depth, cz - uz * half + ux * depth,
            cx + ux * half - uz * depth, cz + uz * half + ux * depth,
            cx + ux * half + uz * depth, cz + uz * half - ux * depth,
            cx - ux * half + uz * depth, cz - uz * half - ux * depth,
          ]], 1);
        }
      }
      if (layout.stairHole && layout.stairs.length) fillPolygon(raster, [layout.stairHole], 0);
    }
    for (const [ncx, ncz] of this.world.chunksNear(x0 + this.world.chunkSize / 2, z0 + this.world.chunkSize / 2, this.world.chunkSize * 0.6)) {
      for (const tree of this.world.trees(ncx, ncz)) {
        if (tree.species === 3) continue;
        strokeLine(raster, [tree.x, tree.z, tree.x + 0.01, tree.z], (0.22 * tree.scale + margin) * 2, 0);
      }
    }
    for (const box of this.boxes) {
      const ground = this.world.standingHeight(box.center[0], box.center[2]);
      const bottom = box.center[1] - box.halfExtents[1];
      const top = box.center[1] + box.halfExtents[1];
      if (top <= ground + 0.25 || bottom >= ground + 2) continue;
      const e = margin;
      fillPolygon(raster, [[
        box.center[0] - box.halfExtents[0] - e, box.center[2] - box.halfExtents[2] - e,
        box.center[0] + box.halfExtents[0] + e, box.center[2] - box.halfExtents[2] - e,
        box.center[0] + box.halfExtents[0] + e, box.center[2] + box.halfExtents[2] + e,
        box.center[0] - box.halfExtents[0] - e, box.center[2] + box.halfExtents[2] + e,
      ]], 0);
    }
    this.grids.set(key, grid);
    return grid;
  }

  private nearestOpen(gx: number, gz: number, reach: number, closed?: Set<number>): [number, number] | null {
    if (this.open(gx, gz) && !closed?.has(gz * this.columns + gx)) return [gx, gz];
    for (let d = 1; d <= reach; d++) {
      let best: [number, number] | null = null;
      let bestDistance = Infinity;
      for (let dz = -d; dz <= d; dz++) for (let dx = -d; dx <= d; dx++) {
        if (Math.max(Math.abs(dx), Math.abs(dz)) !== d) continue;
        const x = gx + dx;
        const z = gz + dz;
        if (!this.open(x, z) || closed?.has(z * this.columns + x)) continue;
        const distance = dx * dx + dz * dz;
        if (distance < bestDistance) {
          bestDistance = distance;
          best = [x, z];
        }
      }
      if (best) return best;
    }
    return null;
  }

  findPath(from: Waypoint, to: Waypoint, avoid: readonly { x: number; z: number; radius: number }[] = []): Waypoint[] | null {
    const closed = new Set<number>();
    for (const { x, z, radius } of avoid) {
      const [cx, cz] = this.cellOf(x, z);
      const reach = Math.ceil(radius / CELL);
      for (let dz = -reach; dz <= reach; dz++) for (let dx = -reach; dx <= reach; dx++) if (dx * dx + dz * dz <= reach * reach) closed.add((cz + dz) * this.columns + cx + dx);
    }
    const [sx0, sz0] = this.cellOf(from[0], from[1]);
    const [tx0, tz0] = this.cellOf(to[0], to[1]);
    const start = this.nearestOpen(sx0, sz0, 3);
    const goal = this.nearestOpen(tx0, tz0, 4, closed);
    if (!start || !goal) return null;
    const startKey = start[1] * this.columns + start[0];
    const goalKey = goal[1] * this.columns + goal[0];
    closed.delete(startKey);
    if (startKey === goalKey) return [to];
    const g = new Map<number, number>([[startKey, 0]]);
    const parent = new Map<number, number>();
    const heap = new Heap();
    const h = (x: number, z: number) => {
      const dx = Math.abs(x - goal[0]);
      const dz = Math.abs(z - goal[1]);
      return Math.max(dx, dz) + (Math.SQRT2 - 1) * Math.min(dx, dz);
    };
    heap.push(startKey, h(start[0], start[1]));
    const done = new Set<number>();
    let expanded = 0;
    while (heap.size) {
      const current = heap.pop();
      if (current === goalKey) break;
      if (done.has(current)) continue;
      done.add(current);
      if (++expanded > MAX_EXPANDED) return null;
      const cx = current % this.columns;
      const cz = Math.floor(current / this.columns);
      const base = g.get(current)!;
      for (const [dx, dz, cost] of NEIGHBORS) {
        const nx = cx + dx;
        const nz = cz + dz;
        const key = nz * this.columns + nx;
        if (done.has(key) || closed.has(key) || !this.open(nx, nz)) continue;
        if (dx !== 0 && dz !== 0 && (!this.open(cx + dx, cz) || !this.open(cx, cz + dz))) continue;
        const next = base + cost;
        if (next < (g.get(key) ?? Infinity)) {
          g.set(key, next);
          parent.set(key, current);
          heap.push(key, next + h(nx, nz));
        }
      }
    }
    if (!parent.has(goalKey)) return null;
    const cells: [number, number][] = [];
    for (let key: number | undefined = goalKey; key !== undefined; key = parent.get(key)) cells.push([key % this.columns, Math.floor(key / this.columns)]);
    cells.reverse();
    // Straighten: keep a corner only where the straight line to the next one is blocked.
    const points: Waypoint[] = [];
    let anchor = cells[0]!;
    for (let i = 1; i + 1 < cells.length; i++) {
      if (this.lineOpen(anchor, cells[i + 1]!, closed)) continue;
      points.push(this.centre(cells[i]![0], cells[i]![1]));
      anchor = cells[i]!;
    }
    points.push(to);
    return points;
  }

  private lineOpen(a: [number, number], b: [number, number], closed: Set<number>): boolean {
    const steps = Math.max(Math.abs(b[0] - a[0]), Math.abs(b[1] - a[1])) * 2;
    for (let i = 0; i <= steps; i++) {
      const t = steps === 0 ? 0 : i / steps;
      const x = a[0] + (b[0] - a[0]) * t;
      const z = a[1] + (b[1] - a[1]) * t;
      // The capsule's width: check the cells either side of the line too.
      for (const [ox, oz] of [[0, 0], [0.45, 0], [-0.45, 0], [0, 0.45], [0, -0.45]] as const) {
        const cx = Math.floor(x + 0.5 + ox);
        const cz = Math.floor(z + 0.5 + oz);
        if (!this.open(cx, cz) || closed.has(cz * this.columns + cx)) return false;
      }
    }
    return true;
  }
}

/** A binary heap of keys by priority, lowest first. */
class Heap {
  private readonly keys: number[] = [];
  private readonly priorities: number[] = [];

  get size(): number {
    return this.keys.length;
  }

  push(key: number, priority: number): void {
    const keys = this.keys;
    const priorities = this.priorities;
    let i = keys.length;
    keys.push(key);
    priorities.push(priority);
    while (i > 0) {
      const parent = (i - 1) >> 1;
      if (priorities[parent]! <= priority) break;
      keys[i] = keys[parent]!;
      priorities[i] = priorities[parent]!;
      i = parent;
    }
    keys[i] = key;
    priorities[i] = priority;
  }

  pop(): number {
    const keys = this.keys;
    const priorities = this.priorities;
    const top = keys[0]!;
    const lastKey = keys.pop()!;
    const lastPriority = priorities.pop()!;
    if (keys.length) {
      let i = 0;
      const n = keys.length;
      for (;;) {
        const l = i * 2 + 1;
        const r = l + 1;
        let smallest = i;
        let sp = lastPriority;
        if (l < n && priorities[l]! < sp) {
          smallest = l;
          sp = priorities[l]!;
        }
        if (r < n && priorities[r]! < sp) smallest = r;
        if (smallest === i) break;
        keys[i] = keys[smallest]!;
        priorities[i] = priorities[smallest]!;
        i = smallest;
      }
      keys[i] = lastKey;
      priorities[i] = lastPriority;
    }
    return top;
  }
}
