import type { Structures, Wall } from '@yuri3d/schema';
import { describe, expect, it } from 'vitest';
import { WALL_HEIGHT, WINDOW_SILL, checkStructures, structureBoxes, structureParts, triangulate } from './index.ts';

const wall = (overrides: Partial<Wall> = {}): Wall => ({ id: 'w', from: [0, 0], to: [4, 0], ...overrides });
const only = (walls: Wall[]): Structures => ({ walls });

describe('structureBoxes', () => {
  it('makes one box for a plain wall, reaching half its thickness past each end', () => {
    const [box] = structureBoxes(only([wall()]));
    expect(box).toEqual({ id: 'w.0', center: [2, WALL_HEIGHT / 2, 0], halfExtents: [2.075, WALL_HEIGHT / 2, 0.075], invisible: true });
  });

  it('leaves a door open to the floor, with wall above it', () => {
    const boxes = structureBoxes(only([wall({ openings: [{ id: 'd', kind: 'door', offset: 1, width: 1, height: 2.1 }] })]));
    // Left column, the lintel above the door, and the right column. Nothing below a door.
    expect(boxes.map((box) => box.id)).toEqual(['w.0', 'w.1', 'w.2']);
    const lintel = boxes[1]!;
    expect(lintel.center[0]).toBeCloseTo(1.5);
    expect(lintel.center[1] - lintel.halfExtents[1]).toBeCloseTo(2.1);
    const blocksDoorway = boxes.some((box) => Math.abs(box.center[0] - 1.5) < box.halfExtents[0] && box.center[1] - box.halfExtents[1] < 1);
    expect(blocksDoorway).toBe(false);
  });

  it('keeps wall below and above a window', () => {
    const boxes = structureBoxes(only([wall({ openings: [{ id: 'v', kind: 'window', offset: 1, width: 1.2, height: 1.2 }] })]));
    const middle = boxes.filter((box) => Math.abs(box.center[0] - 1.6) < 1e-9);
    expect(middle).toHaveLength(2);
    expect(middle[0]!.center[1] + middle[0]!.halfExtents[1]).toBeCloseTo(WINDOW_SILL);
    expect(middle[1]!.center[1] - middle[1]!.halfExtents[1]).toBeCloseTo(WINDOW_SILL + 1.2);
  });

  it('runs along z, and in either direction', () => {
    const [box] = structureBoxes(only([wall({ from: [1, 3], to: [1, -1] })]));
    expect(box!.center).toEqual([1, WALL_HEIGHT / 2, 1]);
    expect(box!.halfExtents).toEqual([0.075, WALL_HEIGHT / 2, 2.075]);
  });
});

describe('checkStructures', () => {
  const problems = (structures: Structures, materials: Record<string, unknown> = {}) => checkStructures(structures, materials);

  it('accepts a sound room', () => {
    expect(problems({
      walls: [wall({ materials: { left: 'plaster' }, openings: [{ id: 'd', kind: 'door', offset: 0.5, width: 0.9, height: 2.1 }, { id: 'v', kind: 'window', offset: 2, width: 1.2, height: 1.2 }] })],
      floors: [{ id: 'f', points: [[0, 0], [4, 0], [4, 3], [0, 3]], material: 'plaster' }],
      ceilings: [{ id: 'c', points: [[0, 0], [4, 0], [4, 3], [0, 3]], y: 2.7 }],
    }, { plaster: {} })).toEqual([]);
  });

  it('refuses diagonal walls, openings that do not fit, overlaps, unknown materials and bad polygons', () => {
    const found = problems({
      walls: [
        wall({ id: 'slant', to: [3, 3] }),
        wall({ id: 'a', materials: { right: 'nope' }, openings: [
          { id: 'long', kind: 'door', offset: 3.5, width: 1, height: 2 },
          { id: 'tall', kind: 'window', offset: 0, width: 1, height: 2.5 },
          { id: 'over', kind: 'window', offset: 0.5, width: 1, height: 1 },
          { id: 'raised', kind: 'door', offset: 2, width: 0.5, height: 1, sill: 0.3 },
        ] }),
        wall({ id: 'a', from: [0, 5], to: [2, 5] }),
      ],
      floors: [{ id: 'line', points: [[0, 0], [1, 0], [2, 0]] }],
      ceilings: [{ id: 'c', points: [[0, 0], [1, 0], [1, 1]] }],
    });
    expect(found).toEqual(expect.arrayContaining([
      'Wall slant must run along the x or z axis, and have a length',
      'Wall a uses unknown material nope',
      'Opening long in wall a runs past the end of the wall',
      'Opening tall in wall a is taller than the wall',
      'Opening over in wall a overlaps another opening',
      'Opening raised in wall a is a door, so it starts at the floor',
      'Structures have a duplicate ID a',
      'Floor line must be a simple polygon with an area',
      'Ceiling c must say how high it is',
    ]));
  });
});

describe('triangulate', () => {
  it('splits an L-shaped room, whichever way it winds', () => {
    const l: [number, number][] = [[0, 0], [4, 0], [4, 2], [2, 2], [2, 4], [0, 4]];
    for (const points of [l, [...l].reverse()]) {
      const triangles = triangulate(points)!;
      expect(triangles).toHaveLength(4);
      const area = triangles.reduce((total, [a, b, c]) => {
        const [pa, pb, pc] = [points[a]!, points[b]!, points[c]!];
        return total + Math.abs((pb[0] - pa[0]) * (pc[1] - pa[1]) - (pb[1] - pa[1]) * (pc[0] - pa[0])) / 2;
      }, 0);
      expect(area).toBeCloseTo(12);
    }
  });
});

describe('structureParts', () => {
  it('paints each side of a wall with its own material, and faces every triangle outwards', () => {
    const [part] = structureParts(only([wall({ materials: { left: 'paper', right: 'brick' } })]));
    const byMaterial = new Map(part!.groups.map((group) => [group.material, group]));
    // Walking from x=0 to x=4, the left is -z.
    const paper = byMaterial.get('paper')!;
    const brick = byMaterial.get('brick')!;
    const sideNormals = (group: typeof paper) => [...new Set(Array.from({ length: group.normals.length / 3 }, (_, i) => group.normals.slice(i * 3, i * 3 + 3).join(',')))];
    expect(sideNormals(brick)).toEqual(['0,0,1']);
    expect(sideNormals(paper)).toContain('0,0,-1');
    for (const group of part!.groups) {
      for (let i = 0; i < group.indices.length; i += 3) {
        const p = (k: number) => group.positions.slice(group.indices[i + k]! * 3, group.indices[i + k]! * 3 + 3);
        const [a, b, c] = [p(0), p(1), p(2)];
        const e1 = [b[0]! - a[0]!, b[1]! - a[1]!, b[2]! - a[2]!];
        const e2 = [c[0]! - a[0]!, c[1]! - a[1]!, c[2]! - a[2]!];
        const n = [e1[1]! * e2[2]! - e1[2]! * e2[1]!, e1[2]! * e2[0]! - e1[0]! * e2[2]!, e1[0]! * e2[1]! - e1[1]! * e2[0]!];
        const stored = group.normals.slice(group.indices[i]! * 3, group.indices[i]! * 3 + 3);
        expect(n[0]! * stored[0]! + n[1]! * stored[1]! + n[2]! * stored[2]!).toBeGreaterThan(0);
      }
    }
  });

  it('measures texture coordinates in metres along the wall, so textures tile instead of stretching', () => {
    const [part] = structureParts(only([wall({ to: [8, 0], materials: { right: 'brick' } })]));
    const brick = part!.groups.find((group) => group.material === 'brick')!;
    const us = Array.from({ length: brick.uvs.length / 2 }, (_, i) => brick.uvs[i * 2]!);
    expect(Math.max(...us) - Math.min(...us)).toBeCloseTo(8.15);
  });

  /** Where a wall's drawn pieces reach along x and z, and the material of its face pointing along `normal`. */
  const reach = (part: ReturnType<typeof structureParts>[number]) => {
    const xs: number[] = [];
    const zs: number[] = [];
    for (const group of part.groups) for (let i = 0; i < group.positions.length; i += 3) { xs.push(group.positions[i]!); zs.push(group.positions[i + 2]!); }
    return { x: [Math.min(...xs), Math.max(...xs)], z: [Math.min(...zs), Math.max(...zs)] };
  };
  const faceAt = (part: ReturnType<typeof structureParts>[number], normal: string, axis: number, at: number) => part.groups.filter((group) =>
    Array.from({ length: group.normals.length / 3 }, (_, i) => i).some((i) => group.normals.slice(i * 3, i * 3 + 3).join(',') === normal && Math.abs(group.positions[i * 3 + axis]! - at) < 1e-9)).map((group) => group.material);

  it('turns a corner once: one wall runs through, dressed as the other outside, and the other stops at it', () => {
    // A room's south-east corner: the south wall runs east, the east wall runs north from the same point. Logs outside.
    const south = wall({ id: 'south', from: [0, 0], to: [4, 0], thickness: 0.2, materials: { left: 'pine', right: 'logs' } });
    const east = wall({ id: 'east', from: [4, 0], to: [4, -3], thickness: 0.2, materials: { left: 'pine', right: 'logs' } });
    const [s, e] = structureParts(only([south, east]));
    // The south wall, listed first, runs through to the east wall's outer face, and its end there is logs like that face.
    expect(reach(s!).x[1]).toBeCloseTo(4.1);
    expect(faceAt(s!, '1,0,0', 0, 4.1)).toEqual(['logs']);
    // The east wall starts at the south wall's inner face, so nothing of it lies in the corner's square.
    expect(reach(e!).z[1]).toBeCloseTo(-0.1);
    // Listed the other way round, the east wall runs through instead.
    const [e2, s2] = structureParts(only([east, south]));
    expect(reach(e2!).z[1]).toBeCloseTo(0.1);
    expect(reach(s2!).x[1]).toBeCloseTo(3.9);
  });

  it('stops a wall against the middle of another, and lets the taller of two run through a corner', () => {
    const long = wall({ id: 'long', from: [0, 0], to: [6, 0] });
    const partition = wall({ id: 'partition', from: [3, 0], to: [3, -2] });
    const [, p] = structureParts(only([long, partition]));
    expect(reach(p!).z[1]).toBeCloseTo(-0.075);
    // A low wall at a corner stops at a tall one, wherever it is listed, and a taller one never stops at a low one.
    const tall = wall({ id: 'tall', from: [0, 0], to: [4, 0], height: 6 });
    const low = wall({ id: 'low', from: [4, 0], to: [4, -2], height: 2 });
    const [l, t] = structureParts(only([low, tall]));
    expect(reach(l!).z[1]).toBeCloseTo(-0.075);
    expect(reach(t!).x[1]).toBeCloseTo(4.075);
    // A wall of a storey above does not meet one below.
    const [, upstairs] = structureParts(only([tall, { ...low, y: 6 }]));
    expect(reach(upstairs!).z[1]).toBeCloseTo(0.075);
  });

  it('fills a point three walls meet at once, and starts a wall carrying another on where that one ends', () => {
    // Two room walls turn a corner where a lower corridor wall carries one of them on.
    const north = wall({ id: 'north', from: [0, 0], to: [4, 0], height: 6 });
    const corridor = wall({ id: 'corridor', from: [4, 0], to: [4, 3], height: 3 });
    const east = wall({ id: 'east', from: [4, 0], to: [4, -5], height: 6 });
    const [n, c, e] = structureParts(only([north, corridor, east]));
    // The north wall runs through; the east wall and the corridor wall both stop at its faces.
    expect(reach(n!).x[1]).toBeCloseTo(4.075);
    expect(reach(e!).z[1]).toBeCloseTo(-0.075);
    expect(reach(c!).z[0]).toBeCloseTo(0.075);
    // In a line: a short wall on the end of a taller one starts where the taller one's end stops.
    const tower = wall({ id: 'tower', from: [0, 0], to: [0, 3], height: 9 });
    const room = wall({ id: 'room', from: [0, 3], to: [0, 6], height: 3 });
    const [, r] = structureParts(only([tower, room]));
    expect(reach(r!).z[0]).toBeCloseTo(3.075);
  });

  it('faces floors up and ceilings down', () => {
    const square: [number, number][] = [[0, 0], [2, 0], [2, 2], [0, 2]];
    const parts = structureParts({ walls: [], floors: [{ id: 'f', points: square }], ceilings: [{ id: 'c', points: square, y: 2.5 }] });
    for (const part of parts) {
      const group = part.groups[0]!;
      const [a, b, c] = [0, 1, 2].map((k) => group.positions.slice(group.indices[k]! * 3, group.indices[k]! * 3 + 3));
      const y = (b![2]! - a![2]!) * (c![0]! - a![0]!) - (b![0]! - a![0]!) * (c![2]! - a![2]!);
      expect(Math.sign(y)).toBe(part.kind === 'floor' ? 1 : -1);
    }
  });
});
