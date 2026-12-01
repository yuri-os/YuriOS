import type { StaticShape } from '@yuri3d/core';
import type { Vec3, WorldChunk } from '@yuri3d/schema';
import { PARTITION, wallPieces, type BuildingLayout } from './buildings.ts';
import { joinRings, reverseRing, ringArea2, ringsOf, triangulatePolygon } from './geometry.ts';
import type { WorldModel } from './model.ts';

/** A rotation about +y that turns +x toward `(dx, dz)`, then tips +x up by `pitch`. */
export function yawPitch(dx: number, dz: number, pitch = 0): [number, number, number, number] {
  const yaw = Math.atan2(-dz, dx);
  const sy = Math.sin(yaw / 2);
  const cy = Math.cos(yaw / 2);
  const sp = Math.sin(pitch / 2);
  const cp = Math.cos(pitch / 2);
  // q = yaw * pitch, pitch about +z.
  return [sy * sp, sy * cp, cy * sp, cy * cp];
}

/** The ground of one chunk as triangles, split the same way `Heightfield.sample` reads it. */
export function terrainShape(world: WorldModel, cx: number, cz: number): StaticShape {
  const { x0, z0, x1, z1 } = world.chunkBounds(cx, cz);
  const t = world.terrain;
  const c0 = Math.max(0, Math.floor((x0 - t.originX) / t.spacing));
  const r0 = Math.max(0, Math.floor((z0 - t.originZ) / t.spacing));
  const c1 = Math.min(t.columns - 1, Math.ceil((x1 - t.originX) / t.spacing));
  const r1 = Math.min(t.rows - 1, Math.ceil((z1 - t.originZ) / t.spacing));
  const columns = c1 - c0 + 1;
  const rows = r1 - r0 + 1;
  const positions = new Float32Array(columns * rows * 3);
  for (let r = 0; r < rows; r++) for (let c = 0; c < columns; c++) {
    const i = (r * columns + c) * 3;
    positions[i] = t.originX + (c0 + c) * t.spacing;
    positions[i + 1] = t.at(c0 + c, r0 + r);
    positions[i + 2] = t.originZ + (r0 + r) * t.spacing;
  }
  const indices = new Uint32Array((columns - 1) * (rows - 1) * 6);
  let k = 0;
  for (let r = 0; r + 1 < rows; r++) for (let c = 0; c + 1 < columns; c++) {
    const v00 = r * columns + c;
    const v10 = v00 + 1;
    const v01 = v00 + columns;
    const v11 = v01 + 1;
    indices[k++] = v00;
    indices[k++] = v11;
    indices[k++] = v10;
    indices[k++] = v00;
    indices[k++] = v01;
    indices[k++] = v11;
  }
  return { kind: 'mesh', positions, indices };
}

/** A flat polygon at a height, as a one-sided mesh facing up. */
export function flatShape(rings: readonly (readonly number[])[], y: number): StaticShape | null {
  const { points, holes } = joinRings(rings.map((ring) => [...ring]));
  const triangles = triangulatePolygon(points, holes);
  if (!triangles.length) return null;
  const positions = new Float32Array((points.length / 2) * 3);
  for (let i = 0; i < points.length / 2; i++) {
    positions[i * 3] = points[i * 2]!;
    positions[i * 3 + 1] = y;
    positions[i * 3 + 2] = points[i * 2 + 1]!;
  }
  const indices = new Uint32Array(triangles.length);
  for (let i = 0; i < triangles.length; i += 3) {
    const a = triangles[i]!;
    const b = triangles[i + 1]!;
    const c = triangles[i + 2]!;
    // Up-facing: (b - a) x (c - a) has +y when the triangle turns clockwise seen from above.
    const ax = points[a * 2]!;
    const az = points[a * 2 + 1]!;
    const cross = (points[b * 2]! - ax) * (points[c * 2 + 1]! - az) - (points[b * 2 + 1]! - az) * (points[c * 2]! - ax);
    indices[i] = a;
    indices[i + 1] = cross < 0 ? b : c;
    indices[i + 2] = cross < 0 ? c : b;
  }
  return { kind: 'mesh', positions, indices };
}

function box(center: Vec3, halfExtents: Vec3, rotation?: [number, number, number, number]): StaticShape {
  return rotation ? { kind: 'box', center, halfExtents, rotation } : { kind: 'box', center, halfExtents };
}

/** What a building collides with: its walls with doorways open, its floors and its stairs. Windows are solid. */
export function buildingShapes(layout: BuildingLayout): StaticShape[] {
  const shapes: StaticShape[] = [];
  if (layout.building.minHeight && layout.building.minHeight > 2.2) return shapes;
  for (const wall of layout.walls) {
    const dx = wall.bx - wall.ax;
    const dz = wall.bz - wall.az;
    const length = Math.hypot(dx, dz);
    if (length < 0.05) continue;
    const ux = dx / length;
    const uz = dz / length;
    const rotation = yawPitch(ux, uz);
    const doors = layout.interior ? wall.openings.filter((opening) => opening.kind === 'door') : [];
    // An outside wall's line is its outer face, so its middle is half its thickness inside.
    const inset = wall.exterior ? wall.thickness / 2 : 0;
    const nx = uz;
    const nz = -ux;
    const extend = wall.exterior ? wall.thickness / 2 : 0;
    for (const piece of wallPieces(length, wall.y0, wall.y1, doors)) {
      const s0 = piece.s0 <= 1e-4 ? -extend : piece.s0;
      const s1 = piece.s1 >= length - 1e-4 ? length + extend : piece.s1;
      const s = (s0 + s1) / 2;
      shapes.push(box(
        [wall.ax + ux * s + nx * inset, (piece.y0 + piece.y1) / 2, wall.az + uz * s + nz * inset],
        [(s1 - s0) / 2, (piece.y1 - piece.y0) / 2, (wall.exterior ? wall.thickness : PARTITION) / 2],
        rotation,
      ));
    }
  }
  if (!layout.interior) return shapes;
  const ground = flatShape(layout.inner, layout.floorY);
  if (ground) shapes.push(ground);
  for (const level of layout.levels.slice(1)) {
    const rings = layout.stairHole ? [...layout.inner, ringArea2(layout.stairHole) > 0 ? reverseRing(layout.stairHole) : layout.stairHole] : layout.inner;
    const floor = flatShape(rings, level.y);
    if (floor) shapes.push(floor);
  }
  for (const stair of layout.stairs) {
    const [fx, fy, fz] = stair.from;
    const [tx, ty, tz] = stair.to;
    const run = Math.hypot(tx - fx, tz - fz);
    const rise = ty - fy;
    const length = Math.hypot(run, rise);
    const pitch = Math.atan2(rise, run);
    const thick = 0.12;
    // The ramp's top surface runs from the bottom step to the top one; its body hangs below.
    const ny = Math.cos(pitch);
    const along = Math.sin(pitch);
    shapes.push(box(
      [(fx + tx) / 2 + ((tx - fx) / run) * along * thick, (fy + ty) / 2 - ny * thick, (fz + tz) / 2 + ((tz - fz) / run) * along * thick],
      [length / 2 + 0.12, thick, stair.width / 2],
      yawPitch((tx - fx) / run, (tz - fz) / run, pitch),
    ));
  }
  return shapes;
}

/** Bridge decks with low walls at their sides, and the shallow floor under water. */
export function chunkFeatureShapes(world: WorldModel, chunk: WorldChunk): StaticShape[] {
  const shapes: StaticShape[] = [];
  for (const road of chunk.roads) {
    if (!road.bridge || !road.heights) continue;
    for (let i = 0; i + 3 < road.points.length; i += 2) {
      const ax = road.points[i]!;
      const az = road.points[i + 1]!;
      const bx = road.points[i + 2]!;
      const bz = road.points[i + 3]!;
      const ha = road.heights[i / 2]!;
      const hb = road.heights[i / 2 + 1]!;
      const run = Math.hypot(bx - ax, bz - az);
      if (run < 0.05) continue;
      const pitch = Math.atan2(hb - ha, run);
      const ux = (bx - ax) / run;
      const uz = (bz - az) / run;
      const half = Math.hypot(run, hb - ha) / 2 + 0.1;
      const rotation = yawPitch(ux, uz, pitch);
      const mx = (ax + bx) / 2;
      const mz = (az + bz) / 2;
      const my = (ha + hb) / 2;
      shapes.push(box([mx, my - 0.2, mz], [half, 0.2, road.width / 2], rotation));
      for (const side of [1, -1]) {
        const ox = uz * side * (road.width / 2 + 0.1);
        const oz = -ux * side * (road.width / 2 + 0.1);
        shapes.push(box([mx + ox, my + 0.5, mz + oz], [half, 0.5, 0.1], rotation));
      }
    }
  }
  for (const water of chunk.water) {
    const floor = flatShape(ringsOf(water.points, water.holes), water.level - 1.05);
    if (floor) shapes.push(floor);
  }
  return shapes;
}

/** Everything in a chunk that an actor bumps into or stands on. */
export function chunkShapes(world: WorldModel, cx: number, cz: number): StaticShape[] {
  const shapes: StaticShape[] = [terrainShape(world, cx, cz)];
  const chunk = world.chunk(cx, cz);
  if (chunk) {
    for (const building of chunk.buildings) shapes.push(...buildingShapes(world.layout(building)));
    shapes.push(...chunkFeatureShapes(world, chunk));
  }
  for (const tree of world.trees(cx, cz)) {
    if (tree.species === 3) continue;
    shapes.push(box([tree.x, tree.y + 1.5, tree.z], [0.22 * tree.scale, 1.5, 0.22 * tree.scale]));
  }
  return shapes;
}
