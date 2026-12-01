import type { Stair, StaticBox, Structures, Surface, Vec3, Wall, WallOpening } from '@yuri3d/schema';

/**
 * Turns buildings described as data into what the engine needs: boxes to collide with and route
 * around, and mesh data to draw. Pure, so the simulation and the view derive exactly the same walls.
 */

export const WALL_HEIGHT = 2.7;
export const WALL_THICKNESS = 0.15;
export const WINDOW_SILL = 0.9;
/** Just above the ground, so a floor never fights with it for the same pixels. */
export const FLOOR_Y = 0.02;
const EPSILON = 1e-6;

export const EMPTY_STRUCTURES: Structures = { walls: [] };

interface WallFrame {
  /** 0 when the wall runs along x, 2 when it runs along z. */
  axis: 0 | 2;
  /** +1 or -1: which way along `axis` the wall runs from `from` to `to`. */
  sign: 1 | -1;
  length: number;
  height: number;
  thickness: number;
}

/** Null when the wall is not along an axis, or has no length. */
export function wallFrame(wall: Wall): WallFrame | null {
  const dx = wall.to[0] - wall.from[0];
  const dz = wall.to[1] - wall.from[1];
  const height = wall.height ?? WALL_HEIGHT;
  const thickness = wall.thickness ?? WALL_THICKNESS;
  if (Math.abs(dz) < EPSILON && Math.abs(dx) > EPSILON) return { axis: 0, sign: dx > 0 ? 1 : -1, length: Math.abs(dx), height, thickness };
  if (Math.abs(dx) < EPSILON && Math.abs(dz) > EPSILON) return { axis: 2, sign: dz > 0 ? 1 : -1, length: Math.abs(dz), height, thickness };
  return null;
}

/** Where an opening starts above the floor. */
export const sillOf = (opening: WallOpening): number => (opening.kind === 'door' ? 0 : opening.sill ?? WINDOW_SILL);

/** A solid part of a wall, in metres along it from `from` (`s`) and above the ground (`y`). */
interface Piece {
  s0: number;
  s1: number;
  y0: number;
  y1: number;
}

/** The solid parts of a wall: full-height columns between openings, and the parts above and below them. */
function piecesOf(wall: Wall, frame: WallFrame): Piece[] {
  const half = frame.thickness / 2;
  const openings = [...(wall.openings ?? [])].sort((a, b) => a.offset - b.offset);
  const pieces: Piece[] = [];
  const push = (piece: Piece) => {
    if (piece.s1 - piece.s0 > EPSILON && piece.y1 - piece.y0 > EPSILON) pieces.push(piece);
  };
  let cursor = -half;
  for (const opening of openings) {
    const start = opening.offset;
    const end = opening.offset + opening.width;
    const sill = sillOf(opening);
    push({ s0: cursor, s1: start, y0: 0, y1: frame.height });
    push({ s0: start, s1: end, y0: 0, y1: sill });
    push({ s0: start, s1: end, y0: Math.min(frame.height, sill + opening.height), y1: frame.height });
    cursor = end;
  }
  push({ s0: cursor, s1: frame.length + half, y0: 0, y1: frame.height });
  return pieces;
}

function pieceBox(wall: Wall, frame: WallFrame, piece: Piece): { center: Vec3; halfExtents: Vec3 } {
  const along = (piece.s0 + piece.s1) / 2;
  const center: Vec3 = [wall.from[0], (wall.y ?? 0) + (piece.y0 + piece.y1) / 2, wall.from[1]];
  center[frame.axis] += frame.sign * along;
  const halfExtents: Vec3 = [frame.thickness / 2, (piece.y1 - piece.y0) / 2, frame.thickness / 2];
  halfExtents[frame.axis] = (piece.s1 - piece.s0) / 2;
  return { center, halfExtents };
}

/** The whole wall as one box, for picking and cutting away. */
export function wallBounds(wall: Wall): { center: Vec3; halfExtents: Vec3 } | null {
  const frame = wallFrame(wall);
  if (!frame) return null;
  return pieceBox(wall, frame, { s0: -frame.thickness / 2, s1: frame.length + frame.thickness / 2, y0: 0, y1: frame.height });
}

/** Boxes for physics and navigation, named `<wall>.<n>`. They are invisible, because structures draw themselves. */
export function structureBoxes(structures: Structures | undefined): StaticBox[] {
  const boxes: StaticBox[] = [];
  for (const wall of structures?.walls ?? []) {
    const frame = wallFrame(wall);
    if (!frame) continue;
    piecesOf(wall, frame).forEach((piece, index) => boxes.push({ id: `${wall.id}.${index}`, ...pieceBox(wall, frame, piece), invisible: true }));
  }
  return boxes;
}

/** Steps are as near this height as a whole number of them allows. */
export const STEP_RISE = 0.17;
/** How thick a flight is under its steps, so a flight above another leaves headroom. */
const STAIR_SLAB = 0.15;
const RAMP_THICKNESS = 0.12;

interface StairFrame {
  axis: 0 | 2;
  sign: 1 | -1;
  run: number;
  rise: number;
  steps: number;
}

/** Null when the flight is not along an axis, does not rise, or is steeper than 45 degrees. */
export function stairFrame(stair: Stair): StairFrame | null {
  const dx = stair.to[0] - stair.from[0];
  const dz = stair.to[2] - stair.from[2];
  const rise = stair.to[1] - stair.from[1];
  let frame: Pick<StairFrame, 'axis' | 'sign' | 'run'> | null = null;
  if (Math.abs(dz) < EPSILON && Math.abs(dx) > EPSILON) frame = { axis: 0, sign: dx > 0 ? 1 : -1, run: Math.abs(dx) };
  if (Math.abs(dx) < EPSILON && Math.abs(dz) > EPSILON) frame = { axis: 2, sign: dz > 0 ? 1 : -1, run: Math.abs(dz) };
  if (!frame || rise <= EPSILON || rise > frame.run + EPSILON) return null;
  return { ...frame, rise, steps: Math.max(1, Math.round(rise / STEP_RISE)) };
}

/** Each step of a flight as a box, from its tread down to the slab under it. */
function stepBoxes(stair: Stair, frame: StairFrame): { min: Vec3; max: Vec3 }[] {
  const tread = frame.run / frame.steps;
  const riser = frame.rise / frame.steps;
  const across = frame.axis === 0 ? 2 : 0;
  const boxes: { min: Vec3; max: Vec3 }[] = [];
  for (let i = 0; i < frame.steps; i++) {
    const a = stair.from[frame.axis] + frame.sign * i * tread;
    const b = stair.from[frame.axis] + frame.sign * (i + 1) * tread;
    const top = stair.from[1] + (i + 1) * riser;
    const min: Vec3 = [0, top - riser - STAIR_SLAB, 0];
    const max: Vec3 = [0, top, 0];
    min[frame.axis] = Math.min(a, b);
    max[frame.axis] = Math.max(a, b);
    min[across] = stair.from[across] - stair.width / 2;
    max[across] = stair.from[across] + stair.width / 2;
    boxes.push({ min, max });
  }
  return boxes;
}

/** A turned box: a flight's ramp. Rotations are quaternions `[x, y, z, w]`. */
export interface StructureRamp {
  id: string;
  center: Vec3;
  halfExtents: Vec3;
  rotation: [number, number, number, number];
}

/**
 * What people walk up a flight on: a ramp from its foot to its head, because a step's edge is too
 * high for a walking capsule to climb. Its top runs along the front edges of the steps.
 */
export function structureRamps(structures: Structures | undefined): StructureRamp[] {
  const ramps: StructureRamp[] = [];
  for (const stair of structures?.stairs ?? []) {
    const frame = stairFrame(stair);
    if (!frame) continue;
    const [fx, fy, fz] = stair.from;
    const [tx, ty, tz] = stair.to;
    const ux = (tx - fx) / frame.run;
    const uz = (tz - fz) / frame.run;
    const pitch = Math.atan2(frame.rise, frame.run);
    const length = Math.hypot(frame.run, frame.rise);
    // The ramp's top surface runs from the foot to the head; its body hangs below it.
    const along = Math.sin(pitch) * RAMP_THICKNESS;
    const yaw = Math.atan2(-uz, ux);
    const [sy, cy, sp, cp] = [Math.sin(yaw / 2), Math.cos(yaw / 2), Math.sin(pitch / 2), Math.cos(pitch / 2)];
    ramps.push({
      id: stair.id,
      center: [(fx + tx) / 2 + ux * along, (fy + ty) / 2 - Math.cos(pitch) * RAMP_THICKNESS, (fz + tz) / 2 + uz * along],
      halfExtents: [length / 2 + 0.12, RAMP_THICKNESS, stair.width / 2],
      // Yaw about +y, then pitch about the ramp's own +z.
      rotation: [sy * sp, sy * cp, cy * sp, cy * cp],
    });
  }
  return ramps;
}

const cross2 = (ax: number, az: number, bx: number, bz: number) => ax * bz - az * bx;

/** Twice the signed area of a ground polygon. */
function signedArea(points: readonly (readonly [number, number])[]): number {
  let total = 0;
  for (let i = 0; i < points.length; i++) {
    const a = points[i]!;
    const b = points[(i + 1) % points.length]!;
    total += cross2(a[0], a[1], b[0], b[1]);
  }
  return total;
}

function insideTriangle(p: readonly [number, number], a: readonly [number, number], b: readonly [number, number], c: readonly [number, number]): boolean {
  const d1 = cross2(b[0] - a[0], b[1] - a[1], p[0] - a[0], p[1] - a[1]);
  const d2 = cross2(c[0] - b[0], c[1] - b[1], p[0] - b[0], p[1] - b[1]);
  const d3 = cross2(a[0] - c[0], a[1] - c[1], p[0] - c[0], p[1] - c[1]);
  return d1 >= -EPSILON && d2 >= -EPSILON && d3 >= -EPSILON;
}

/** Splits a simple polygon into triangles by clipping ears. Null if it is not simple or has no area. */
export function triangulate(points: readonly (readonly [number, number])[]): [number, number, number][] | null {
  if (points.length < 3 || Math.abs(signedArea(points)) < EPSILON) return null;
  const order = points.map((_, index) => index);
  if (signedArea(points) < 0) order.reverse();
  const triangles: [number, number, number][] = [];
  let guard = 0;
  while (order.length > 3) {
    if (guard++ > points.length * points.length) return null;
    let clipped = false;
    for (let i = 0; i < order.length; i++) {
      const ia = order[(i + order.length - 1) % order.length]!;
      const ib = order[i]!;
      const ic = order[(i + 1) % order.length]!;
      const a = points[ia]!;
      const b = points[ib]!;
      const c = points[ic]!;
      if (cross2(b[0] - a[0], b[1] - a[1], c[0] - b[0], c[1] - b[1]) <= EPSILON) continue;
      if (order.some((other) => other !== ia && other !== ib && other !== ic && insideTriangle(points[other]!, a, b, c))) continue;
      triangles.push([ia, ib, ic]);
      order.splice(i, 1);
      clipped = true;
      break;
    }
    if (!clipped) return null;
  }
  triangles.push([order[0]!, order[1]!, order[2]!]);
  return triangles;
}

/** Problems that stop a scene's structures loading. Empty when they are fine. */
export function checkStructures(structures: Structures | undefined, materials: Record<string, unknown>): string[] {
  if (!structures) return [];
  const problems: string[] = [];
  const ids = new Set<string>();
  const claim = (id: string) => {
    if (ids.has(id)) problems.push(`Structures have a duplicate ID ${id}`);
    ids.add(id);
  };
  const material = (id: string | undefined, where: string) => {
    if (id !== undefined && !(id in materials)) problems.push(`${where} uses unknown material ${id}`);
  };
  for (const wall of structures.walls) {
    claim(wall.id);
    const frame = wallFrame(wall);
    if (!frame) {
      problems.push(`Wall ${wall.id} must run along the x or z axis, and have a length`);
      continue;
    }
    material(wall.materials?.left, `Wall ${wall.id}`);
    material(wall.materials?.right, `Wall ${wall.id}`);
    const openings = [...(wall.openings ?? [])].sort((a, b) => a.offset - b.offset);
    const openingIds = new Set<string>();
    let end = -Infinity;
    for (const opening of openings) {
      if (openingIds.has(opening.id)) problems.push(`Wall ${wall.id} has a duplicate opening ${opening.id}`);
      openingIds.add(opening.id);
      const where = `Opening ${opening.id} in wall ${wall.id}`;
      if (opening.kind === 'door' && (opening.sill ?? 0) !== 0) problems.push(`${where} is a door, so it starts at the floor`);
      if (opening.offset + opening.width > frame.length + EPSILON) problems.push(`${where} runs past the end of the wall`);
      if (sillOf(opening) + opening.height > frame.height + EPSILON) problems.push(`${where} is taller than the wall`);
      if (opening.offset < end - EPSILON) problems.push(`${where} overlaps another opening`);
      end = Math.max(end, opening.offset + opening.width);
    }
  }
  for (const [list, kind] of [[structures.floors ?? [], 'Floor'], [structures.ceilings ?? [], 'Ceiling']] as const) {
    for (const surface of list) {
      claim(surface.id);
      material(surface.material, `${kind} ${surface.id}`);
      if (!triangulate(surface.points)) problems.push(`${kind} ${surface.id} must be a simple polygon with an area`);
      if (kind === 'Ceiling' && surface.y === undefined) problems.push(`Ceiling ${surface.id} must say how high it is`);
    }
  }
  for (const stair of structures.stairs ?? []) {
    claim(stair.id);
    material(stair.material, `Stair ${stair.id}`);
    if (!stairFrame(stair)) problems.push(`Stair ${stair.id} must run along the x or z axis and rise from its foot to its head, no steeper than 45 degrees`);
  }
  return problems;
}

/** Triangles sharing one material. UVs are in metres, so a texture's tile size scales them. */
export interface MeshGroup {
  material: string | null;
  positions: number[];
  normals: number[];
  uvs: number[];
  indices: number[];
}

/** One wall, floor or ceiling, ready to draw. */
export interface StructurePart {
  id: string;
  kind: 'wall' | 'floor' | 'ceiling' | 'stair';
  bounds: { center: Vec3; halfExtents: Vec3 };
  groups: MeshGroup[];
}

class GroupBuilder {
  private readonly groups = new Map<string | null, MeshGroup>();

  group(material: string | null): MeshGroup {
    let group = this.groups.get(material);
    if (!group) {
      group = { material, positions: [], normals: [], uvs: [], indices: [] };
      this.groups.set(material, group);
    }
    return group;
  }

  list(): MeshGroup[] {
    return [...this.groups.values()];
  }
}

/** Appends one box's faces. `uvOf` maps a corner to texture coordinates, given the face's normal axis. */
function addBox(builder: GroupBuilder, min: Vec3, max: Vec3, materialOf: (axis: number, sign: number) => string | null, uvOf: (point: Vec3, axis: number) => [number, number]): void {
  for (let axis = 0; axis < 3; axis++) {
    for (const sign of [1, -1]) {
      const group = builder.group(materialOf(axis, sign));
      const b = (axis + 1) % 3;
      const c = (axis + 2) % 3;
      // Counter-clockwise seen from outside: (b, c, axis) is right-handed for +axis, so reverse for -axis.
      const corners: [number, number][] = [[0, 0], [1, 0], [1, 1], [0, 1]];
      if (sign < 0) corners.reverse();
      const base = group.positions.length / 3;
      for (const [cb, cc] of corners) {
        const point: Vec3 = [0, 0, 0];
        point[axis] = sign > 0 ? max[axis]! : min[axis]!;
        point[b] = cb ? max[b]! : min[b]!;
        point[c] = cc ? max[c]! : min[c]!;
        group.positions.push(...point);
        const normal: Vec3 = [0, 0, 0];
        normal[axis] = sign;
        group.normals.push(...normal);
        group.uvs.push(...uvOf(point, axis));
      }
      group.indices.push(base, base + 1, base + 2, base, base + 2, base + 3);
    }
  }
}

function wallPart(wall: Wall): StructurePart | null {
  const frame = wallFrame(wall);
  if (!frame) return null;
  const across = frame.axis === 0 ? 2 : 0;
  // The left side, walking from `from` to `to`, faces along cross(up, direction).
  const leftSign = frame.axis === 0 ? -frame.sign : frame.sign;
  const left = wall.materials?.left ?? null;
  const right = wall.materials?.right ?? null;
  const builder = new GroupBuilder();
  for (const piece of piecesOf(wall, frame)) {
    const { center, halfExtents } = pieceBox(wall, frame, piece);
    const min: Vec3 = [center[0] - halfExtents[0], center[1] - halfExtents[1], center[2] - halfExtents[2]];
    const max: Vec3 = [center[0] + halfExtents[0], center[1] + halfExtents[1], center[2] + halfExtents[2]];
    addBox(builder, min, max,
      (axis, sign) => (axis === across ? (sign === leftSign ? left : right) : left ?? right),
      (point, axis) => (axis === across ? [point[frame.axis], point[1]] : axis === 1 ? [point[frame.axis], point[across]] : [point[across], point[1]]));
  }
  return { id: wall.id, kind: 'wall', bounds: wallBounds(wall)!, groups: builder.list() };
}

function surfacePart(surface: Surface, kind: 'floor' | 'ceiling'): StructurePart | null {
  const triangles = triangulate(surface.points);
  if (!triangles) return null;
  const y = surface.y ?? FLOOR_Y;
  const facing = kind === 'floor' ? 1 : -1;
  const group: MeshGroup = { material: surface.material ?? null, positions: [], normals: [], uvs: [], indices: [] };
  for (const [x, z] of surface.points) {
    group.positions.push(x, y, z);
    group.normals.push(0, facing, 0);
    group.uvs.push(x, z);
  }
  for (const [a, b, c] of triangles) {
    const pa = surface.points[a]!;
    const pb = surface.points[b]!;
    const pc = surface.points[c]!;
    // A triangle faces +y when (b - a) x (c - a) has a positive y component.
    const up = (pb[1] - pa[1]) * (pc[0] - pa[0]) - (pb[0] - pa[0]) * (pc[1] - pa[1]) > 0;
    group.indices.push(...(up === (facing > 0) ? [a, b, c] : [a, c, b]));
  }
  const xs = surface.points.map((point) => point[0]);
  const zs = surface.points.map((point) => point[1]);
  const minX = Math.min(...xs);
  const maxX = Math.max(...xs);
  const minZ = Math.min(...zs);
  const maxZ = Math.max(...zs);
  return { id: surface.id, kind, bounds: { center: [(minX + maxX) / 2, y, (minZ + maxZ) / 2], halfExtents: [(maxX - minX) / 2, 0, (maxZ - minZ) / 2] }, groups: [group] };
}

function stairPart(stair: Stair): StructurePart | null {
  const frame = stairFrame(stair);
  if (!frame) return null;
  const builder = new GroupBuilder();
  const material = stair.material ?? null;
  const across = frame.axis === 0 ? 2 : 0;
  for (const { min, max } of stepBoxes(stair, frame)) {
    addBox(builder, min, max, () => material, (point, axis) => (axis === 1 ? [point[0], point[2]] : axis === frame.axis ? [point[across], point[1]] : [point[frame.axis], point[1]]));
  }
  const center: Vec3 = [(stair.from[0] + stair.to[0]) / 2, (stair.from[1] + stair.to[1]) / 2, (stair.from[2] + stair.to[2]) / 2];
  const halfExtents: Vec3 = [Math.abs(stair.to[0] - stair.from[0]) / 2, frame.rise / 2, Math.abs(stair.to[2] - stair.from[2]) / 2];
  halfExtents[across] = stair.width / 2;
  return { id: stair.id, kind: 'stair', bounds: { center, halfExtents }, groups: builder.list() };
}

/** Everything to draw. Structures that fail `checkStructures` are skipped, not drawn wrong. */
export function structureParts(structures: Structures | undefined): StructurePart[] {
  if (!structures) return [];
  return [
    ...structures.walls.map(wallPart),
    ...(structures.floors ?? []).map((surface) => surfacePart(surface, 'floor')),
    ...(structures.ceilings ?? []).map((surface) => surfacePart(surface, 'ceiling')),
    ...(structures.stairs ?? []).map(stairPart),
  ].filter((part): part is StructurePart => part !== null);
}
export * from './build.ts';
