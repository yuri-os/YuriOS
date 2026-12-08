import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { structureBoxes, structureParts } from '@yuri3d/structures';
import type { Structures } from '@yuri3d/schema';

const SCENES = join(import.meta.dirname, '../../examples/m0-fixture/scenes');

interface Face { wall: string; material: string | null; axis: number; sign: number; at: number; lo: [number, number]; hi: [number, number] }

/**
 * Faces of two walls that lie in one plane, face the same way and overlap where something could see
 * them: those flicker between the two as the depth buffer picks one or the other. A wall's underside
 * is left out, because walls stand on floors.
 */
function fights(structures: Structures): string[] {
  const faces: Face[] = [];
  for (const part of structureParts(structures)) {
    if (part.kind !== 'wall') continue;
    for (const group of part.groups) {
      for (let q = 0; q < group.positions.length / 3; q += 4) {
        const normal = group.normals.slice(q * 3, q * 3 + 3);
        const axis = normal.findIndex((n) => Math.abs(n) > 0.5);
        const sign = Math.sign(normal[axis]!);
        if (axis === 1 && sign < 0) continue;
        const b = (axis + 1) % 3;
        const c = (axis + 2) % 3;
        const corners = [0, 1, 2, 3].map((k) => group.positions.slice((q + k) * 3, (q + k) * 3 + 3));
        faces.push({
          wall: part.id, material: group.material, axis, sign, at: corners[0]![axis]!,
          lo: [Math.min(...corners.map((p) => p[b]!)), Math.min(...corners.map((p) => p[c]!))],
          hi: [Math.max(...corners.map((p) => p[b]!)), Math.max(...corners.map((p) => p[c]!))],
        });
      }
    }
  }
  const solids = structureBoxes(structures).map((box) => ({ min: box.center.map((v, i) => v - box.halfExtents[i]!), max: box.center.map((v, i) => v + box.halfExtents[i]!) }));
  const hidden = (point: number[]) => solids.some((s) => point.every((v, i) => v > s.min[i]! + 1e-6 && v < s.max[i]! - 1e-6));
  const found: string[] = [];
  for (const [i, f] of faces.entries()) {
    for (const g of faces.slice(i + 1)) {
      if (g.wall === f.wall || g.axis !== f.axis || g.sign !== f.sign || Math.abs(g.at - f.at) > 1e-4) continue;
      const lo = [Math.max(f.lo[0], g.lo[0]), Math.max(f.lo[1], g.lo[1])];
      const hi = [Math.min(f.hi[0], g.hi[0]), Math.min(f.hi[1], g.hi[1])];
      if (hi[0]! - lo[0]! < 1e-4 || hi[1]! - lo[1]! < 1e-4) continue;
      // Seen from just in front of the plane, somewhere across the overlap.
      for (let u = 0.1; u < 1; u += 0.2) {
        for (let v = 0.1; v < 1; v += 0.2) {
          const point = [0, 0, 0];
          point[f.axis] = f.at + f.sign * 0.003;
          point[(f.axis + 1) % 3] = lo[0]! + (hi[0]! - lo[0]!) * u;
          point[(f.axis + 2) % 3] = lo[1]! + (hi[1]! - lo[1]!) * v;
          if (!hidden(point)) {
            found.push(`${f.wall} (${f.material}) and ${g.wall} (${g.material}) at ${point.map((n) => n.toFixed(2)).join(', ')}`);
            u = v = 1;
          }
        }
      }
    }
  }
  return found;
}

/**
 * Corners of wall faces that lie partway along another face's edge. Two faces meeting along a line
 * cover it without a gap only where they share their corners on it; a corner partway along an edge
 * leaves a line of pixels open, and what lies behind glitters through as the view moves. Only upright
 * faces are looked at: a wall's top is under a slab, a ceiling or a roof, and its underside on a floor.
 */
function cracks(structures: Structures): string[] {
  const key = (n: number) => Math.round(n * 1e4);
  const edges = new Map<string, [number, number][]>();
  const corners: number[][] = [];
  for (const part of structureParts(structures)) {
    if (part.kind !== 'wall') continue;
    for (const group of part.groups) {
      for (let q = 0; q < group.positions.length / 3; q += 4) {
        if (group.normals[q * 3 + 1] !== 0) continue;
        const quad = [0, 1, 2, 3].map((k) => group.positions.slice((q + k) * 3, (q + k) * 3 + 3));
        corners.push(...quad);
        for (let k = 0; k < 4; k++) {
          const a = quad[k]!;
          const b = quad[(k + 1) % 4]!;
          const axis = [0, 1, 2].find((i) => a[i] !== b[i])!;
          const fixed = [0, 1, 2].filter((i) => i !== axis).map((i) => key(a[i]!));
          const id = `${axis}:${fixed.join(',')}`;
          edges.set(id, [...(edges.get(id) ?? []), [Math.min(a[axis]!, b[axis]!), Math.max(a[axis]!, b[axis]!)]]);
        }
      }
    }
  }
  const found = new Set<string>();
  for (const corner of corners) {
    for (let axis = 0; axis < 3; axis++) {
      const fixed = [0, 1, 2].filter((i) => i !== axis).map((i) => key(corner[i]!));
      for (const [lo, hi] of edges.get(`${axis}:${fixed.join(',')}`) ?? []) {
        if (corner[axis]! > lo + 1e-4 && corner[axis]! < hi - 1e-4) found.add(corner.map((n) => n.toFixed(3)).join(', '));
      }
    }
  }
  return [...found];
}

describe('where walls meet', () => {
  const scenes = readdirSync(SCENES).filter((name) => name.endsWith('.scene.json'));

  it.each(scenes)('%s: no two walls draw a face in the same place', (name) => {
    const scene = JSON.parse(readFileSync(join(SCENES, name), 'utf8')) as { structures?: Structures };
    if (!scene.structures) return;
    expect(fights(scene.structures)).toEqual([]);
  });

  it.each(scenes)('%s: walls meet at shared corners, with no crack between their faces', (name) => {
    const scene = JSON.parse(readFileSync(join(SCENES, name), 'utf8')) as { structures?: Structures };
    if (!scene.structures) return;
    expect(cracks(scene.structures).slice(0, 5)).toEqual([]);
  });

  it('finds the fight a corner of two plain boxes makes, so the check above can fail', () => {
    // Walls left to reach half their thickness past each end, as they were drawn before joints: the
    // corner's square holds the end of each in the plane of the other's outer face.
    const south = { id: 'south', from: [0, 0] as [number, number], to: [4, 0] as [number, number] };
    const east = { id: 'east', from: [4, 0] as [number, number], to: [4, -3] as [number, number] };
    expect(fights({ walls: [south, east] })).toEqual([]);
    expect(fights({ walls: [south, { ...east, y: 0.5 }] }).length).toBeGreaterThan(0);
  });
});
