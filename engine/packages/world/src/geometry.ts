/**
 * Plane geometry on `x, z` points, for footprints, roads and water. Flat lists hold points as
 * `x, z, x, z, ...`; rings are not closed (the last point does not repeat the first).
 */

export type Point = [number, number];

/** Twice the signed area: positive when the ring turns counter-clockwise seen from above (+y). */
export function ringArea2(flat: ArrayLike<number>, start = 0, end = flat.length): number {
  // Seen from above with x east and z south, counter-clockwise is the negative of the usual
  // shoelace sum, because the z axis points down the page.
  let sum = 0;
  for (let i = start, j = end - 2; i < end; j = i, i += 2) sum += flat[j]! * flat[i + 1]! - flat[i]! * flat[j + 1]!;
  return -sum;
}

export function ringPoints(flat: ArrayLike<number>, start = 0, end = flat.length): Point[] {
  const out: Point[] = [];
  for (let i = start; i < end; i += 2) out.push([flat[i]!, flat[i + 1]!]);
  return out;
}

/** The rings of a polygon stored as one flat list with hole starts in points. */
export function ringsOf(points: readonly number[], holes: readonly number[] = []): number[][] {
  const starts = [0, ...holes.map((hole) => hole * 2), points.length];
  const rings: number[][] = [];
  for (let i = 0; i + 1 < starts.length; i++) rings.push(points.slice(starts[i], starts[i + 1]));
  return rings;
}

/** Joins rings into one flat list and the hole starts earcut takes. */
export function joinRings(rings: readonly (readonly number[])[]): { points: number[]; holes: number[] } {
  const points: number[] = [];
  const holes: number[] = [];
  rings.forEach((ring, index) => {
    if (index > 0) holes.push(points.length / 2);
    points.push(...ring);
  });
  return { points, holes };
}

export function reverseRing(flat: readonly number[]): number[] {
  const out: number[] = [];
  for (let i = flat.length - 2; i >= 0; i -= 2) out.push(flat[i]!, flat[i + 1]!);
  return out;
}

export function centroid(flat: ArrayLike<number>, start = 0, end = flat.length): Point {
  let area = 0;
  let cx = 0;
  let cz = 0;
  for (let i = start, j = end - 2; i < end; j = i, i += 2) {
    const cross = flat[j]! * flat[i + 1]! - flat[i]! * flat[j + 1]!;
    area += cross;
    cx += (flat[j]! + flat[i]!) * cross;
    cz += (flat[j + 1]! + flat[i + 1]!) * cross;
  }
  if (Math.abs(area) < 1e-9) {
    let sx = 0;
    let sz = 0;
    const n = (end - start) / 2;
    for (let i = start; i < end; i += 2) {
      sx += flat[i]!;
      sz += flat[i + 1]!;
    }
    return [sx / n, sz / n];
  }
  return [cx / (3 * area), cz / (3 * area)];
}

export function bboxOf(flat: ArrayLike<number>): { minX: number; minZ: number; maxX: number; maxZ: number } {
  let minX = Infinity;
  let minZ = Infinity;
  let maxX = -Infinity;
  let maxZ = -Infinity;
  for (let i = 0; i + 1 < flat.length; i += 2) {
    minX = Math.min(minX, flat[i]!);
    maxX = Math.max(maxX, flat[i]!);
    minZ = Math.min(minZ, flat[i + 1]!);
    maxZ = Math.max(maxZ, flat[i + 1]!);
  }
  return { minX, minZ, maxX, maxZ };
}

/** Whether a point is inside a ring, by crossings. */
export function insideRing(x: number, z: number, flat: ArrayLike<number>, start = 0, end = flat.length): boolean {
  let inside = false;
  for (let i = start, j = end - 2; i < end; j = i, i += 2) {
    const xi = flat[i]!;
    const zi = flat[i + 1]!;
    const xj = flat[j]!;
    const zj = flat[j + 1]!;
    if (zi > z !== zj > z && x < ((xj - xi) * (z - zi)) / (zj - zi) + xi) inside = !inside;
  }
  return inside;
}

/** Inside the outer ring and outside every hole. */
export function insidePolygon(x: number, z: number, points: readonly number[], holes: readonly number[] = []): boolean {
  const starts = [0, ...holes.map((hole) => hole * 2), points.length];
  let inside = false;
  for (let i = 0; i + 1 < starts.length; i++) if (insideRing(x, z, points, starts[i], starts[i + 1])) inside = !inside;
  return inside;
}

/** Distance from a point to a segment. */
export function segmentDistance(px: number, pz: number, ax: number, az: number, bx: number, bz: number): number {
  const dx = bx - ax;
  const dz = bz - az;
  const length2 = dx * dx + dz * dz;
  const t = length2 > 0 ? Math.max(0, Math.min(1, ((px - ax) * dx + (pz - az) * dz) / length2)) : 0;
  return Math.hypot(px - (ax + t * dx), pz - (az + t * dz));
}

/** Drops points closer than `tolerance` to the line between their neighbours (Douglas-Peucker). */
export function simplifyLine(flat: readonly number[], tolerance: number): number[] {
  const n = flat.length / 2;
  if (n <= 2) return [...flat];
  const keep = new Uint8Array(n);
  keep[0] = keep[n - 1] = 1;
  const stack: [number, number][] = [[0, n - 1]];
  while (stack.length) {
    const [a, b] = stack.pop()!;
    let worst = -1;
    let at = -1;
    for (let i = a + 1; i < b; i++) {
      const d = segmentDistance(flat[i * 2]!, flat[i * 2 + 1]!, flat[a * 2]!, flat[a * 2 + 1]!, flat[b * 2]!, flat[b * 2 + 1]!);
      if (d > worst) {
        worst = d;
        at = i;
      }
    }
    if (worst > tolerance) {
      keep[at] = 1;
      stack.push([a, at], [at, b]);
    }
  }
  const out: number[] = [];
  for (let i = 0; i < n; i++) if (keep[i]) out.push(flat[i * 2]!, flat[i * 2 + 1]!);
  return out;
}

/** Simplifies a ring, keeping at least a triangle. Splits it at its farthest point so both halves keep their ends. */
export function simplifyRing(flat: readonly number[], tolerance: number): number[] {
  const n = flat.length / 2;
  if (n <= 4) return [...flat];
  let far = 0;
  let best = -1;
  for (let i = 1; i < n; i++) {
    const d = Math.hypot(flat[i * 2]! - flat[0]!, flat[i * 2 + 1]! - flat[1]!);
    if (d > best) {
      best = d;
      far = i;
    }
  }
  const first = simplifyLine(flat.slice(0, far * 2 + 2), tolerance);
  const second = simplifyLine([...flat.slice(far * 2), flat[0]!, flat[1]!], tolerance);
  const out = [...first, ...second.slice(2, -2)];
  return out.length >= 6 ? out : [...flat];
}

/** Clips a ring to an axis-aligned rectangle (Sutherland-Hodgman). Empty when nothing is inside. */
export function clipRing(flat: readonly number[], minX: number, minZ: number, maxX: number, maxZ: number): number[] {
  let points = flat as readonly number[];
  const edges: [(x: number, z: number) => boolean, (ax: number, az: number, bx: number, bz: number) => Point][] = [
    [(x) => x >= minX, (ax, az, bx, bz) => [minX, az + ((bz - az) * (minX - ax)) / (bx - ax)]],
    [(x) => x <= maxX, (ax, az, bx, bz) => [maxX, az + ((bz - az) * (maxX - ax)) / (bx - ax)]],
    [(_, z) => z >= minZ, (ax, az, bx, bz) => [ax + ((bx - ax) * (minZ - az)) / (bz - az), minZ]],
    [(_, z) => z <= maxZ, (ax, az, bx, bz) => [ax + ((bx - ax) * (maxZ - az)) / (bz - az), maxZ]],
  ];
  for (const [inside, cut] of edges) {
    const out: number[] = [];
    const n = points.length / 2;
    for (let i = 0; i < n; i++) {
      const cx = points[i * 2]!;
      const cz = points[i * 2 + 1]!;
      const p = (i + n - 1) % n;
      const px = points[p * 2]!;
      const pz = points[p * 2 + 1]!;
      const cIn = inside(cx, cz);
      const pIn = inside(px, pz);
      if (cIn) {
        if (!pIn) out.push(...cut(px, pz, cx, cz));
        out.push(cx, cz);
      } else if (pIn) out.push(...cut(px, pz, cx, cz));
    }
    points = out;
    if (points.length < 6) return [];
  }
  return dedupeRing(points as number[]);
}

/** Removes repeated points, which clipping leaves at corners. */
export function dedupeRing(flat: readonly number[], epsilon = 1e-6): number[] {
  const out: number[] = [];
  const n = flat.length / 2;
  for (let i = 0; i < n; i++) {
    const x = flat[i * 2]!;
    const z = flat[i * 2 + 1]!;
    const lx = out[out.length - 2];
    const lz = out[out.length - 1];
    if (lx !== undefined && lz !== undefined && Math.abs(lx - x) < epsilon && Math.abs(lz - z) < epsilon) continue;
    out.push(x, z);
  }
  while (out.length >= 4 && Math.abs(out[0]! - out[out.length - 2]!) < epsilon && Math.abs(out[1]! - out[out.length - 1]!) < epsilon) out.splice(-2);
  return out.length >= 6 ? out : [];
}

/** Clips a line to a rectangle, which can split it into several. */
export function clipLine(flat: readonly number[], minX: number, minZ: number, maxX: number, maxZ: number): number[][] {
  const lines: number[][] = [];
  let current: number[] = [];
  const n = flat.length / 2;
  for (let i = 0; i + 1 < n; i++) {
    const ax = flat[i * 2]!;
    const az = flat[i * 2 + 1]!;
    const bx = flat[i * 2 + 2]!;
    const bz = flat[i * 2 + 3]!;
    // Liang-Barsky.
    const dx = bx - ax;
    const dz = bz - az;
    let t0 = 0;
    let t1 = 1;
    let visible = true;
    for (const [p, q] of [[-dx, ax - minX], [dx, maxX - ax], [-dz, az - minZ], [dz, maxZ - az]] as const) {
      if (p === 0) {
        if (q < 0) visible = false;
      } else {
        const r = q / p;
        if (p < 0) t0 = Math.max(t0, r);
        else t1 = Math.min(t1, r);
      }
    }
    if (!visible || t0 > t1) {
      if (current.length >= 4) lines.push(current);
      current = [];
      continue;
    }
    const sx = ax + t0 * dx;
    const sz = az + t0 * dz;
    const ex = ax + t1 * dx;
    const ez = az + t1 * dz;
    if (current.length === 0 || t0 > 0) {
      if (current.length >= 4) lines.push(current);
      current = [sx, sz];
    }
    current.push(ex, ez);
    if (t1 < 1) {
      if (current.length >= 4) lines.push(current);
      current = [];
    }
  }
  if (current.length >= 4) lines.push(current);
  return lines.map((line) => dedupeLine(line)).filter((line) => line.length >= 4);
}

export function dedupeLine(flat: readonly number[], epsilon = 1e-6): number[] {
  const out: number[] = [];
  for (let i = 0; i + 1 < flat.length; i += 2) {
    const lx = out[out.length - 2];
    const lz = out[out.length - 1];
    if (lx !== undefined && lz !== undefined && Math.abs(lx - flat[i]!) < epsilon && Math.abs(lz - flat[i + 1]!) < epsilon) continue;
    out.push(flat[i]!, flat[i + 1]!);
  }
  return out;
}

export function lineLength(flat: ArrayLike<number>): number {
  let total = 0;
  for (let i = 2; i + 1 < flat.length; i += 2) total += Math.hypot(flat[i]! - flat[i - 2]!, flat[i + 1]! - flat[i - 1]!);
  return total;
}

/**
 * Where a line through `a` along `direction` lies inside a polygon, as ranges of distance along it.
 * Used to run interior walls across a footprint of any shape.
 */
export function insideSpans(ax: number, az: number, dx: number, dz: number, rings: readonly (readonly number[])[]): [number, number][] {
  const hits: number[] = [];
  for (const ring of rings) {
    const n = ring.length / 2;
    for (let i = 0; i < n; i++) {
      const j = (i + 1) % n;
      const px = ring[i * 2]!;
      const pz = ring[i * 2 + 1]!;
      const ex = ring[j * 2]! - px;
      const ez = ring[j * 2 + 1]! - pz;
      const denom = dx * ez - dz * ex;
      if (Math.abs(denom) < 1e-12) continue;
      const t = ((px - ax) * ez - (pz - az) * ex) / denom;
      const u = ((px - ax) * dz - (pz - az) * dx) / denom;
      if (u >= 0 && u < 1) hits.push(t);
    }
  }
  hits.sort((a, b) => a - b);
  const spans: [number, number][] = [];
  for (let i = 0; i + 1 < hits.length; i += 2) if (hits[i + 1]! - hits[i]! > 1e-6) spans.push([hits[i]!, hits[i + 1]!]);
  return spans;
}

/**
 * Moves every edge of a ring inward (for a counter-clockwise ring) by `distance`, mitred at corners
 * and limited at sharp ones. Good for the thin offsets of walls; not a general polygon offset.
 */
export function offsetRing(flat: readonly number[], distance: number, miterLimit = 3): number[] {
  const n = flat.length / 2;
  const out: number[] = [];
  const ccw = ringArea2(flat) > 0;
  const sign = ccw ? 1 : -1;
  for (let i = 0; i < n; i++) {
    const p = (i + n - 1) % n;
    const q = (i + 1) % n;
    const x = flat[i * 2]!;
    const z = flat[i * 2 + 1]!;
    const n1 = inwardNormal(flat[p * 2]!, flat[p * 2 + 1]!, x, z, sign);
    const n2 = inwardNormal(x, z, flat[q * 2]!, flat[q * 2 + 1]!, sign);
    let mx = n1[0] + n2[0];
    let mz = n1[1] + n2[1];
    const ml = Math.hypot(mx, mz);
    if (ml < 1e-9) {
      mx = n1[0];
      mz = n1[1];
    } else {
      mx /= ml;
      mz /= ml;
    }
    const cos = mx * n1[0] + mz * n1[1];
    const scale = Math.min(miterLimit, 1 / Math.max(1e-6, cos));
    out.push(x + mx * distance * scale, z + mz * distance * scale);
  }
  return out;
}

/** The unit normal of an edge pointing into a ring that turns the way `sign` says. */
export function inwardNormal(ax: number, az: number, bx: number, bz: number, sign = 1): Point {
  const dx = bx - ax;
  const dz = bz - az;
  const length = Math.hypot(dx, dz) || 1;
  // Counter-clockwise seen from above (x east, z south): the inside is to the left, which is (dz, -dx).
  return [(sign * dz) / length, (-sign * dx) / length];
}

/** The smallest rectangle around a ring, by rotating calipers over its hull: centre, half sizes and angle of the long side. */
export function orientedBox(flat: readonly number[]): { center: Point; half: Point; angle: number } {
  const hull = convexHull(ringPoints(flat));
  let best = { area: Infinity, center: [0, 0] as Point, half: [0, 0] as Point, angle: 0 };
  for (let i = 0; i < hull.length; i++) {
    const a = hull[i]!;
    const b = hull[(i + 1) % hull.length]!;
    const angle = Math.atan2(b[1] - a[1], b[0] - a[0]);
    const c = Math.cos(angle);
    const s = Math.sin(angle);
    let minU = Infinity;
    let maxU = -Infinity;
    let minV = Infinity;
    let maxV = -Infinity;
    for (const [x, z] of hull) {
      const u = x * c + z * s;
      const v = -x * s + z * c;
      minU = Math.min(minU, u);
      maxU = Math.max(maxU, u);
      minV = Math.min(minV, v);
      maxV = Math.max(maxV, v);
    }
    const area = (maxU - minU) * (maxV - minV);
    if (area < best.area - 1e-9) {
      const cu = (minU + maxU) / 2;
      const cv = (minV + maxV) / 2;
      const long = maxU - minU >= maxV - minV;
      best = {
        area,
        center: [cu * c - cv * s, cu * s + cv * c],
        half: long ? [(maxU - minU) / 2, (maxV - minV) / 2] : [(maxV - minV) / 2, (maxU - minU) / 2],
        angle: long ? angle : angle + Math.PI / 2,
      };
    }
  }
  return { center: best.center, half: best.half, angle: best.angle };
}

export function convexHull(points: Point[]): Point[] {
  const sorted = [...points].sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  if (sorted.length < 3) return sorted;
  const cross = (o: Point, a: Point, b: Point) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
  const lower: Point[] = [];
  for (const p of sorted) {
    while (lower.length >= 2 && cross(lower[lower.length - 2]!, lower[lower.length - 1]!, p) <= 0) lower.pop();
    lower.push(p);
  }
  const upper: Point[] = [];
  for (const p of sorted.reverse()) {
    while (upper.length >= 2 && cross(upper[upper.length - 2]!, upper[upper.length - 1]!, p) <= 0) upper.pop();
    upper.push(p);
  }
  return [...lower.slice(0, -1), ...upper.slice(0, -1)];
}

// ---------------------------------------------------------------------------------------------
// Triangulation with holes. A port of the ear-slicing method of mapbox/earcut (ISC licence,
// Copyright (c) 2016 Mapbox), without its z-order hashing, which polygons cut to a chunk do not need.

interface Node {
  i: number;
  x: number;
  y: number;
  prev: Node;
  next: Node;
  steiner: boolean;
}

function createNode(i: number, x: number, y: number): Node {
  const node = { i, x, y, steiner: false } as Node;
  node.prev = node;
  node.next = node;
  return node;
}

function insertNode(i: number, x: number, y: number, last: Node | null): Node {
  const p = createNode(i, x, y);
  if (last) {
    p.next = last.next;
    p.prev = last;
    last.next.prev = p;
    last.next = p;
  }
  return p;
}

function removeNode(p: Node): void {
  p.next.prev = p.prev;
  p.prev.next = p.next;
}

function earcutSignedArea(data: ArrayLike<number>, start: number, end: number): number {
  let sum = 0;
  for (let i = start, j = end - 2; i < end; i += 2) {
    sum += (data[j]! - data[i]!) * (data[i + 1]! + data[j + 1]!);
    j = i;
  }
  return sum;
}

function linkedList(data: ArrayLike<number>, start: number, end: number, clockwise: boolean): Node | null {
  let last: Node | null = null;
  if (clockwise === earcutSignedArea(data, start, end) > 0) {
    for (let i = start; i < end; i += 2) last = insertNode(i / 2, data[i]!, data[i + 1]!, last);
  } else {
    for (let i = end - 2; i >= start; i -= 2) last = insertNode(i / 2, data[i]!, data[i + 1]!, last);
  }
  if (last && equals(last, last.next)) {
    removeNode(last);
    last = last.next;
  }
  return last;
}

const area = (p: Node, q: Node, r: Node) => (q.y - p.y) * (r.x - q.x) - (q.x - p.x) * (r.y - q.y);
const equals = (a: Node, b: Node) => a.x === b.x && a.y === b.y;

function filterPoints(start: Node | null, end?: Node | null): Node | null {
  if (!start) return start;
  let last = end ?? start;
  let p = start;
  let again: boolean;
  do {
    again = false;
    if (!p.steiner && (equals(p, p.next) || area(p.prev, p, p.next) === 0)) {
      removeNode(p);
      p = last = p.prev;
      if (p === p.next) break;
      again = true;
    } else p = p.next;
  } while (again || p !== last);
  return last;
}

function pointInTriangle(ax: number, ay: number, bx: number, by: number, cx: number, cy: number, px: number, py: number): boolean {
  return (cx - px) * (ay - py) >= (ax - px) * (cy - py) && (ax - px) * (by - py) >= (bx - px) * (ay - py) && (bx - px) * (cy - py) >= (cx - px) * (by - py);
}

function isEar(ear: Node): boolean {
  const a = ear.prev;
  const b = ear;
  const c = ear.next;
  if (area(a, b, c) >= 0) return false;
  const x0 = Math.min(a.x, b.x, c.x);
  const y0 = Math.min(a.y, b.y, c.y);
  const x1 = Math.max(a.x, b.x, c.x);
  const y1 = Math.max(a.y, b.y, c.y);
  let p = c.next;
  while (p !== a) {
    if (p.x >= x0 && p.x <= x1 && p.y >= y0 && p.y <= y1 && !(a.x === p.x && a.y === p.y)
      && pointInTriangle(a.x, a.y, b.x, b.y, c.x, c.y, p.x, p.y) && area(p.prev, p, p.next) >= 0) return false;
    p = p.next;
  }
  return true;
}

const sign = (n: number) => (n > 0 ? 1 : n < 0 ? -1 : 0);
const onSegment = (p: Node, q: Node, r: Node) => q.x <= Math.max(p.x, r.x) && q.x >= Math.min(p.x, r.x) && q.y <= Math.max(p.y, r.y) && q.y >= Math.min(p.y, r.y);

function intersects(p1: Node, q1: Node, p2: Node, q2: Node): boolean {
  const o1 = sign(area(p1, q1, p2));
  const o2 = sign(area(p1, q1, q2));
  const o3 = sign(area(p2, q2, p1));
  const o4 = sign(area(p2, q2, q1));
  if (o1 !== o2 && o3 !== o4) return true;
  if (o1 === 0 && onSegment(p1, p2, q1)) return true;
  if (o2 === 0 && onSegment(p1, q2, q1)) return true;
  if (o3 === 0 && onSegment(p2, p1, q2)) return true;
  if (o4 === 0 && onSegment(p2, q1, q2)) return true;
  return false;
}

function intersectsPolygon(a: Node, b: Node): boolean {
  let p = a;
  do {
    if (p.i !== a.i && p.next.i !== a.i && p.i !== b.i && p.next.i !== b.i && intersects(p, p.next, a, b)) return true;
    p = p.next;
  } while (p !== a);
  return false;
}

function locallyInside(a: Node, b: Node): boolean {
  return area(a.prev, a, a.next) < 0 ? area(a, b, a.next) >= 0 && area(a, a.prev, b) >= 0 : area(a, b, a.prev) < 0 || area(a, a.next, b) < 0;
}

function middleInside(a: Node, b: Node): boolean {
  let p = a;
  let inside = false;
  const px = (a.x + b.x) / 2;
  const py = (a.y + b.y) / 2;
  do {
    if (p.y > py !== p.next.y > py && p.next.y !== p.y && px < ((p.next.x - p.x) * (py - p.y)) / (p.next.y - p.y) + p.x) inside = !inside;
    p = p.next;
  } while (p !== a);
  return inside;
}

function isValidDiagonal(a: Node, b: Node): boolean {
  return a.next.i !== b.i && a.prev.i !== b.i && !intersectsPolygon(a, b)
    && ((locallyInside(a, b) && locallyInside(b, a) && middleInside(a, b) && (area(a.prev, a, b.prev) !== 0 || area(a, b.prev, b) !== 0))
      || (equals(a, b) && area(a.prev, a, a.next) > 0 && area(b.prev, b, b.next) > 0));
}

function splitPolygon(a: Node, b: Node): Node {
  const a2 = createNode(a.i, a.x, a.y);
  const b2 = createNode(b.i, b.x, b.y);
  const an = a.next;
  const bp = b.prev;
  a.next = b;
  b.prev = a;
  a2.next = an;
  an.prev = a2;
  b2.next = a2;
  a2.prev = b2;
  bp.next = b2;
  b2.prev = bp;
  return b2;
}

function cureLocalIntersections(start: Node, triangles: number[]): Node | null {
  let p = start;
  do {
    const a = p.prev;
    const b = p.next.next;
    if (!equals(a, b) && intersects(a, p, p.next, b) && locallyInside(a, b) && locallyInside(b, a)) {
      triangles.push(a.i, p.i, b.i);
      removeNode(p);
      removeNode(p.next);
      p = start = b;
    }
    p = p.next;
  } while (p !== start);
  return filterPoints(p);
}

function splitEarcut(start: Node, triangles: number[]): void {
  let a = start;
  do {
    let b = a.next.next;
    while (b !== a.prev) {
      if (a.i !== b.i && isValidDiagonal(a, b)) {
        let c: Node | null = splitPolygon(a, b);
        const first = filterPoints(a, a.next);
        c = filterPoints(c, c.next);
        earcutLinked(first, triangles, 0);
        earcutLinked(c, triangles, 0);
        return;
      }
      b = b.next;
    }
    a = a.next;
  } while (a !== start);
}

function earcutLinked(start: Node | null, triangles: number[], pass: number): void {
  if (!start) return;
  let ear = start;
  let stop = ear;
  while (ear.prev !== ear.next) {
    const prev = ear.prev;
    const next = ear.next;
    if (isEar(ear)) {
      triangles.push(prev.i, ear.i, next.i);
      removeNode(ear);
      ear = next.next;
      stop = next.next;
      continue;
    }
    ear = next;
    if (ear === stop) {
      if (pass === 0) earcutLinked(filterPoints(ear), triangles, 1);
      else if (pass === 1) {
        const cured = cureLocalIntersections(filterPoints(ear)!, triangles);
        earcutLinked(cured, triangles, 2);
      } else splitEarcut(ear, triangles);
      break;
    }
  }
}

function sectorContainsSector(m: Node, p: Node): boolean {
  return area(m.prev, m, p.prev) < 0 && area(p.next, m, m.next) < 0;
}

function findHoleBridge(hole: Node, outer: Node): Node | null {
  let p = outer;
  const hx = hole.x;
  const hy = hole.y;
  let qx = -Infinity;
  let m: Node | null = null;
  if (equals(hole, p)) return p;
  do {
    if (equals(hole, p.next)) return p.next;
    if (hy <= p.y && hy >= p.next.y && p.next.y !== p.y) {
      const x = p.x + ((hy - p.y) * (p.next.x - p.x)) / (p.next.y - p.y);
      if (x <= hx && x > qx) {
        qx = x;
        m = p.x < p.next.x ? p : p.next;
        if (x === hx) return m;
      }
    }
    p = p.next;
  } while (p !== outer);
  if (!m) return null;
  const stop = m;
  const mx = m.x;
  const my = m.y;
  let tanMin = Infinity;
  p = m;
  do {
    if (hx >= p.x && p.x >= mx && hx !== p.x && pointInTriangle(hy < my ? hx : qx, hy, mx, my, hy < my ? qx : hx, hy, p.x, p.y)) {
      const tan = Math.abs(hy - p.y) / (hx - p.x);
      if (locallyInside(p, hole) && (tan < tanMin || (tan === tanMin && (p.x > m.x || (p.x === m.x && sectorContainsSector(m, p)))))) {
        m = p;
        tanMin = tan;
      }
    }
    p = p.next;
  } while (p !== stop);
  return m;
}

function eliminateHoles(data: ArrayLike<number>, holeIndices: readonly number[], outer: Node): Node {
  const queue: Node[] = [];
  for (let i = 0; i < holeIndices.length; i++) {
    const start = holeIndices[i]! * 2;
    const end = i < holeIndices.length - 1 ? holeIndices[i + 1]! * 2 : data.length;
    const list = linkedList(data, start, end, false);
    if (!list) continue;
    if (list === list.next) list.steiner = true;
    let left = list;
    let p = list;
    do {
      if (p.x < left.x || (p.x === left.x && p.y < left.y)) left = p;
      p = p.next;
    } while (p !== list);
    queue.push(left);
  }
  queue.sort((a, b) => a.x - b.x || a.y - b.y);
  for (const hole of queue) {
    const bridge = findHoleBridge(hole, outer);
    if (!bridge) continue;
    const reverse = splitPolygon(bridge, hole);
    filterPoints(reverse, reverse.next);
    outer = filterPoints(bridge, bridge.next)!;
  }
  return outer;
}

/** Triangles of a polygon given as a flat list with hole starts in points. Indices are point numbers. */
export function triangulatePolygon(points: ArrayLike<number>, holes: readonly number[] = []): number[] {
  const outerEnd = holes.length ? holes[0]! * 2 : points.length;
  let outer = linkedList(points, 0, outerEnd, true);
  const triangles: number[] = [];
  if (!outer || outer.next === outer.prev) return triangles;
  if (holes.length) outer = eliminateHoles(points, holes, outer);
  earcutLinked(outer, triangles, 0);
  return triangles;
}

// ---------------------------------------------------------------------------------------------
// Rasters.

/** A grid of values over the ground, cell `[0, 0]` starting at `originX, originZ`. */
export interface Raster<T extends Uint8Array | Float32Array = Uint8Array> {
  originX: number;
  originZ: number;
  cellSize: number;
  columns: number;
  rows: number;
  data: T;
}

/** Sets every cell whose centre is inside the polygon (even-odd over all rings). */
export function fillPolygon(raster: Raster<Uint8Array | Float32Array>, rings: readonly (readonly number[])[], value: number | ((index: number) => void)): void {
  const { originX, originZ, cellSize, columns, rows } = raster;
  let minZ = Infinity;
  let maxZ = -Infinity;
  for (const ring of rings) for (let i = 1; i < ring.length; i += 2) {
    minZ = Math.min(minZ, ring[i]!);
    maxZ = Math.max(maxZ, ring[i]!);
  }
  const r0 = Math.max(0, Math.floor((minZ - originZ) / cellSize));
  const r1 = Math.min(rows - 1, Math.ceil((maxZ - originZ) / cellSize));
  const crossings: number[] = [];
  for (let row = r0; row <= r1; row++) {
    const z = originZ + (row + 0.5) * cellSize;
    crossings.length = 0;
    for (const ring of rings) {
      const n = ring.length / 2;
      for (let i = 0, j = n - 1; i < n; j = i++) {
        const zi = ring[i * 2 + 1]!;
        const zj = ring[j * 2 + 1]!;
        if (zi > z !== zj > z) {
          const xi = ring[i * 2]!;
          const xj = ring[j * 2]!;
          crossings.push(xi + ((z - zi) * (xj - xi)) / (zj - zi));
        }
      }
    }
    crossings.sort((a, b) => a - b);
    for (let k = 0; k + 1 < crossings.length; k += 2) {
      const c0 = Math.max(0, Math.ceil((crossings[k]! - originX) / cellSize - 0.5));
      const c1 = Math.min(columns - 1, Math.floor((crossings[k + 1]! - originX) / cellSize - 0.5));
      for (let column = c0; column <= c1; column++) {
        const index = row * columns + column;
        if (typeof value === 'function') value(index);
        else raster.data[index] = value;
      }
    }
  }
}

/** Sets every cell whose centre is within `width / 2` of a line. */
export function strokeLine(raster: Raster<Uint8Array | Float32Array>, flat: readonly number[], width: number, value: number | ((index: number, distance: number) => void)): void {
  const { originX, originZ, cellSize, columns, rows } = raster;
  const half = width / 2;
  for (let i = 0; i + 3 < flat.length; i += 2) {
    const ax = flat[i]!;
    const az = flat[i + 1]!;
    const bx = flat[i + 2]!;
    const bz = flat[i + 3]!;
    const c0 = Math.max(0, Math.floor((Math.min(ax, bx) - half - originX) / cellSize));
    const c1 = Math.min(columns - 1, Math.ceil((Math.max(ax, bx) + half - originX) / cellSize));
    const r0 = Math.max(0, Math.floor((Math.min(az, bz) - half - originZ) / cellSize));
    const r1 = Math.min(rows - 1, Math.ceil((Math.max(az, bz) + half - originZ) / cellSize));
    for (let row = r0; row <= r1; row++) {
      const z = originZ + (row + 0.5) * cellSize;
      for (let column = c0; column <= c1; column++) {
        const x = originX + (column + 0.5) * cellSize;
        const d = segmentDistance(x, z, ax, az, bx, bz);
        if (d > half) continue;
        const index = row * columns + column;
        if (typeof value === 'function') value(index, d);
        else raster.data[index] = value;
      }
    }
  }
}

/**
 * Cuts a line where it crosses chunk edges, with an optional value per point (such as a height)
 * carried along. Each piece lies in one chunk, numbered from `originX, originZ`.
 */
export function splitByChunks(flat: readonly number[], values: readonly number[] | undefined, originX: number, originZ: number, size: number): { cx: number; cz: number; points: number[]; heights?: number[] }[] {
  const pieces: { cx: number; cz: number; points: number[]; heights?: number[] }[] = [];
  let current: { cx: number; cz: number; points: number[]; heights?: number[] } | null = null;
  const n = flat.length / 2;
  for (let i = 0; i + 1 < n; i++) {
    const ax = flat[i * 2]!;
    const az = flat[i * 2 + 1]!;
    const bx = flat[i * 2 + 2]!;
    const bz = flat[i * 2 + 3]!;
    const av = values?.[i] ?? 0;
    const bv = values?.[i + 1] ?? 0;
    const cuts = [0, 1];
    for (const [a, b, o] of [[ax, bx, originX], [az, bz, originZ]] as const) {
      const lo = Math.min(a, b);
      const hi = Math.max(a, b);
      for (let k = Math.ceil((lo - o) / size); o + k * size < hi; k++) {
        const t = (o + k * size - a) / (b - a);
        if (t > 0 && t < 1) cuts.push(t);
      }
    }
    cuts.sort((p, q) => p - q);
    for (let k = 0; k + 1 < cuts.length; k++) {
      const t0 = cuts[k]!;
      const t1 = cuts[k + 1]!;
      if (t1 - t0 < 1e-9) continue;
      const tm = (t0 + t1) / 2;
      const cx = Math.floor((ax + (bx - ax) * tm - originX) / size);
      const cz = Math.floor((az + (bz - az) * tm - originZ) / size);
      if (!current || current.cx !== cx || current.cz !== cz) {
        current = { cx, cz, points: [ax + (bx - ax) * t0, az + (bz - az) * t0], ...(values ? { heights: [av + (bv - av) * t0] } : {}) };
        pieces.push(current);
      }
      current.points.push(ax + (bx - ax) * t1, az + (bz - az) * t1);
      current.heights?.push(av + (bv - av) * t1);
    }
  }
  return pieces.filter((piece) => lineLength(piece.points) > 0.05);
}
