import { Box3, Frustum, Plane, Vector3 } from 'three';
import type { SceneUnit, StaticBox, Structures } from '@yuri3d/schema';
import { structureBoxes } from '@yuri3d/structures';

type Rect = [number, number, number, number];
type Portal = { bounds: Box3; corners: Vector3[]; outward: Plane };
type Cell = { bounds: Box3; reach: Box3; portals: Portal[] };

/**
 * How far past a room's bounds a piece still counts as part of it. A floor laid with its top on the
 * bounds' bottom ends a hair below it once measured from its mesh, whose vertices are 32-bit (a 0.06
 * half height is 0.0599999987), and without this the room stood on nothing whenever no window or door
 * was in view: look down, and the floor went.
 */
const TOUCHING_M = 0.05;

function subtract(rect: Rect, cover: Rect): Rect[] {
  const [x, y, X, Y] = rect;
  const l = Math.max(x, cover[0]), r = Math.min(X, cover[2]);
  const b = Math.max(y, cover[1]), t = Math.min(Y, cover[3]);
  if (l >= r || b >= t) return [rect];
  const pieces: Rect[] = [[x, y, l, Y], [r, y, X, Y], [l, y, r, b], [l, t, r, Y]];
  return pieces.filter(([u, v, U, V]) => U > u && V > v);
}

/** Cut real wall solids out of each unit face. Missing walls, doors and windows all transmit sight. */
function cellOf(unit: SceneUnit, solids: Box3[]): Cell {
  const bounds = new Box3(new Vector3(...unit.bounds.min), new Vector3(...unit.bounds.max));
  // Unit bounds stop just inside the wall. Sample the partition centre; uncovered strips stay open.
  const shell = bounds.clone().expandByVector(new Vector3(0.08, 0, 0.08));
  const portals: Portal[] = [];
  for (const axis of [0, 1, 2]) for (const sign of [-1, 1]) {
    const u = (axis + 1) % 3, v = (axis + 2) % 3;
    const at = (sign < 0 ? shell.min : shell.max).getComponent(axis);
    let rects: Rect[] = [[shell.min.getComponent(u), shell.min.getComponent(v), shell.max.getComponent(u), shell.max.getComponent(v)]];
    for (const { min, max } of solids) {
      if (min.getComponent(axis) > at || max.getComponent(axis) < at) continue;
      const cover: Rect = [min.getComponent(u), min.getComponent(v), max.getComponent(u), max.getComponent(v)];
      rects = rects.flatMap(rect => subtract(rect, cover));
    }
    for (const [l, b, r, t] of rects) {
      const corners = [[l,b],[r,b],[r,t],[l,t]].map(([x,y]) =>
        new Vector3().setComponent(axis, at).setComponent(u, x!).setComponent(v, y!));
      const normal = new Vector3().setComponent(axis, sign);
      portals.push({ corners, bounds: new Box3().setFromPoints(corners), outward: new Plane(normal, -at * sign) });
    }
  }
  return { bounds: shell, reach: shell.clone().expandByScalar(TOUCHING_M), portals };
}

export class RoomVisibility {
  private cells: Cell[] = [];
  private cell: Cell | undefined;
  private cones: Plane[][] = [];
  private active = 0;
  private readonly hiddenCells: Box3[] = [];
  private readonly corner = new Vector3();
  private readonly centre = new Vector3();

  configure(units: readonly SceneUnit[], boxes: readonly StaticBox[], structures?: Structures): void {
    const solids = [...boxes.filter(b => !b.invisible), ...structureBoxes(structures)].map(b => {
      const c = new Vector3(...b.center), h = new Vector3(...b.halfExtents);
      return new Box3(c.clone().sub(h), c.add(h));
    });
    // Only rectangular slabs are safe occluders. Concave or sloped surfaces stay conservative.
    for (const slab of [...structures?.ceilings ?? [], ...structures?.floors ?? []]) {
      if (slab.points.length !== 4 || !slab.points.every(([x,z], i) => {
        const next = slab.points[(i + 1) % 4]!;
        return (next[0] === x) !== (next[1] === z);
      })) continue;
      solids.push(new Box3().setFromPoints(slab.points.map(([x,z]) => new Vector3(x, slab.y ?? 0.02, z))));
    }
    this.cells = units.map(unit => cellOf(unit, solids));
    this.cell = undefined;
  }

  update(eye: Vector3, frustum: Frustum, cutaway: boolean): void {
    this.cell = cutaway ? undefined : this.cells.find(c => c.bounds.containsPoint(eye));
    this.active = 0;
    this.hiddenCells.length = 0;
    if (cutaway) return;
    for (const cell of this.cells) {
      if (cell === this.cell) continue;
      if (!cell.portals.some(p => p.outward.distanceToPoint(eye) >= -0.001 && frustum.intersectsBox(p.bounds)))
        this.hiddenCells.push(cell.bounds);
    }
    if (!this.cell) return;
    for (const portal of this.cell.portals) {
      if (!frustum.intersectsBox(portal.bounds)) continue;
      const planes = this.cones[this.active] ??= Array.from({ length: 5 }, () => new Plane());
      this.active++;
      planes[4]!.copy(portal.outward);
      portal.bounds.getCenter(this.centre);
      for (let i = 0; i < 4; i++) {
        const p = planes[i]!.setFromCoplanarPoints(eye, portal.corners[i]!, portal.corners[(i+1)%4]!);
        if (p.distanceToPoint(this.centre) < 0) p.negate();
      }
    }
  }

  get indoors(): boolean { return this.cell !== undefined; }

  get culling(): boolean { return !!this.cell || this.hiddenCells.length > 0; }

  get exteriorVisible(): boolean { return !this.cell || this.active > 0; }

  sees(box: Box3): boolean {
    for (const cell of this.hiddenCells) if (cell.containsBox(box)) return false;
    if (!this.cell || this.cell.reach.intersectsBox(box)) return true;
    for (let i = 0; i < this.active; i++) {
      if (this.cones[i]!.every(p => {
        this.corner.set(p.normal.x < 0 ? box.min.x : box.max.x, p.normal.y < 0 ? box.min.y : box.max.y, p.normal.z < 0 ? box.min.z : box.max.z);
        return p.distanceToPoint(this.corner) >= -0.001;
      })) return true;
    }
    return false;
  }
}
