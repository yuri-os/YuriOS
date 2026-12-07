import { describe, expect, it } from 'vitest';
import type { StaticBox } from '@yuri3d/schema';
import type { NavigationService, Waypoint } from '@yuri3d/core';
import { MultiLevelNav, NavGrid, type NavPortal } from './index.ts';

const ground: StaticBox = { id: 'ground', center: [0, -0.5, 0], halfExtents: [10, 0.5, 10] };
const wall: StaticBox = { id: 'wall', center: [0, 1, 0], halfExtents: [5, 1, 0.2] };

const crossesWall = (path: [number, number][], from: [number, number]) => {
  let previous = from;
  for (const point of path) {
    for (let t = 0; t <= 1; t += 0.02) {
      const x = previous[0] + (point[0] - previous[0]) * t;
      const z = previous[1] + (point[1] - previous[1]) * t;
      if (Math.abs(x) < 5 && Math.abs(z) < 0.2) return true;
    }
    previous = point;
  }
  return false;
};

describe('NavGrid', () => {
  it('goes straight when nothing is in the way', () => {
    expect(new NavGrid([ground]).findPath([0, 0], [3, 4])).toEqual([[3, 4]]);
  });

  it('routes around an obstacle and ends exactly at the goal', () => {
    const path = new NavGrid([ground, wall]).findPath([0, -3], [0, 3])!;
    expect(path.length).toBeGreaterThan(1);
    expect(path.at(-1)).toEqual([0, 3]);
    expect(crossesWall(path, [0, -3])).toBe(false);
  });

  it('returns no path into a sealed space, or to a point inside a wall or off the floor', () => {
    const sealed: StaticBox[] = [
      ground,
      { id: 'a', center: [5, 1, 3], halfExtents: [2, 1, 0.2] },
      { id: 'b', center: [5, 1, 7], halfExtents: [2, 1, 0.2] },
      { id: 'c', center: [3, 1, 5], halfExtents: [0.2, 1, 2.2] },
      { id: 'd', center: [7, 1, 5], halfExtents: [0.2, 1, 2.2] },
    ];
    const grid = new NavGrid(sealed);
    expect(grid.findPath([0, 0], [5, 5])).toBeNull();
    expect(grid.findPath([0, 0], [3, 5])).toBeNull();
    expect(grid.findPath([0, 0], [50, 0])).toBeNull();
  });

  it('starts from an actor pressed against a wall, inside the clearance margin', () => {
    const path = new NavGrid([ground, wall]).findPath([0, 0.46], [0, 4]);
    expect(path).not.toBeNull();
    expect(new NavGrid([ground, wall]).findPath([0, -0.46], [0, 4])).not.toBeNull();
  });

  it('ignores boxes overhead and low steps', () => {
    const overhead: StaticBox = { id: 'beam', center: [0, 3, 0], halfExtents: [5, 0.5, 0.5] };
    const step: StaticBox = { id: 'step', center: [0, 0.1, 0], halfExtents: [5, 0.1, 0.5] };
    expect(new NavGrid([ground, overhead, step]).findPath([0, -3], [0, 3])).toEqual([[0, 3]]);
  });

  it('returns the same path every time', () => {
    const grid = new NavGrid([ground, wall]);
    expect(grid.findPath([1, -3], [-1, 3])).toEqual(new NavGrid([ground, wall]).findPath([1, -3], [-1, 3]));
  });

  it('does not cut corners a capsule cannot fit past', () => {
    const blocks: StaticBox[] = [ground, { id: 'a', center: [-2, 1, 0], halfExtents: [2, 1, 0.3] }, { id: 'b', center: [2, 1, 0], halfExtents: [2, 1, 0.3] }];
    // The gap between them is closed, once capsule clearance is counted, so it must go around.
    const path = new NavGrid(blocks).findPath([0, -3], [0, 3])!;
    expect(Math.max(...path.map((point) => Math.abs(point[0])))).toBeGreaterThan(3.9);
  });
});

describe('avoiding actors', () => {
  const ground: StaticBox = { id: 'ground', center: [0, -0.5, 0], halfExtents: [10, 0.5, 10] };

  it('routes around a circle for that search only', () => {
    const grid = new NavGrid([ground]);
    const avoid = [{ x: 0, z: 0, radius: 0.6 }];
    const around = grid.findPath([-3, 0], [3, 0], avoid)!;
    expect(around.length).toBeGreaterThan(1);
    expect(around.every(([x, z]) => Math.hypot(x, z) > 0.5)).toBe(true);
    expect(grid.findPath([-3, 0], [3, 0])).toEqual([[3, 0]]);
    expect(grid.isOpen(0, 0)).toBe(true);
  });

  it('finds nothing when the goal is the part that is closed', () => {
    const grid = new NavGrid([ground]);
    expect(grid.findPath([-3, 0], [0, 0], [{ x: 0, z: 0, radius: 0.6 }])).toBeNull();
  });
});

describe('MultiLevelNav (SPEC §40.8)', () => {
  const floor0: StaticBox = { id: 'f0', center: [0, -0.2, 0], halfExtents: [8, 0.2, 8] };
  const floor1: StaticBox = { id: 'f1', center: [0, 3.1, 0], halfExtents: [8, 0.2, 8] };
  const floor2: StaticBox = { id: 'f2', center: [0, 6.4, 0], halfExtents: [8, 0.2, 8] };
  const upperWall: StaticBox = { id: 'w1', center: [0, 4.3, 0], halfExtents: [4, 1.0, 0.2] };

  it('plans across stairs and lifts while respecting per-floor walls', () => {
    const portals: NavPortal[] = [
      { kind: 'stair', id: 'stair-0-1', from: [-4, 0, 0], to: [-4, 3.3, 4] },
      {
        kind: 'lift',
        id: 'lift:1->2',
        liftId: 'main',
        fromStop: 1,
        toStop: 2,
        fromLabel: '1',
        toLabel: '2',
        callEntity: 'call-1',
        panelEntity: 'panel-1',
        goVerb: 'go to 2',
        callPos: [4, 3.3, 4],
        carPos: [4, 3.3, 2],
        exitPos: [4, 6.6, 4],
      },
    ];
    const nav = new MultiLevelNav([floor0, floor1, floor2, upperWall], { portals });

    // Same-floor upper path routes around upperWall (which sits on floor 1 only).
    const sameUpper = nav.findPath3D([0, 3.3, -3], [0, 3.3, 3]);
    expect(sameUpper).not.toBeNull();
    expect(sameUpper!.length).toBeGreaterThan(1);

    // Ground floor is unaffected by upperWall.
    expect(nav.findPath3D([0, 0, -3], [0, 0, 3])).toEqual([[0, 3]]);

    // Floor 0 -> Floor 2 chains stair leg (0->1) and lift leg (1->2) plus walks.
    const legs = nav.planMultiLevel([0, 0, -2], [0, 6.6, -2]);
    expect(legs).not.toBeNull();
    expect(legs!.some((l) => l.kind === 'stair')).toBe(true);
    expect(legs!.some((l) => l.kind === 'lift' && l.toStop === 2)).toBe(true);

    // Without portals, another floor is unreachable.
    const isolated = new MultiLevelNav([floor0, floor1]);
    expect(isolated.planMultiLevel([0, 0, 0], [0, 3.3, 0])).toBeNull();
  });

  it('walks sloping ground through the ground service, and climbs from it to a floor raised a little above it', () => {
    // A hillside a hundred metres up, rising one metre in ten toward +x, and a deck 0.45 m above the
    // ground at x = 0, as a cabin's floor is: its steps run up from the ground at x = 6.
    const groundHeight = (x: number) => 100 + 0.1 * x;
    const asked: [Waypoint, Waypoint][] = [];
    const groundNav: NavigationService = {
      findPath(from, to) {
        asked.push([from, to]);
        return [to];
      },
      setBoxes() {},
    };
    const deck: StaticBox = { id: 'deck', center: [0, 100.25, 0], halfExtents: [3, 0.2, 3] };
    // A bed of soil on the ground beside it, wide and thin like a floor, is still the ground.
    const soil: StaticBox = { id: 'soil', center: [-6, 99.45, 0], halfExtents: [2, 0.05, 2] };
    const portals: NavPortal[] = [{ kind: 'stair', id: 'steps', from: [6, 100.6, 0], to: [2.8, 100.45, 0] }];
    const nav = new MultiLevelNav([deck, soil], { groundNav, groundHeight: (x) => groundHeight(x), elevations: [100.45], portals });

    // On the hillside, well up it and well down it, the ground service plans.
    expect(nav.findPath3D([12, 101.2, 0], [20, 102, 0])).toEqual([[20, 0]]);
    expect(nav.findPath3D([-12, 98.8, 0], [-20, 98, 0])).toEqual([[-20, 0]]);
    expect(asked).toHaveLength(2);

    // On the deck, nearer it than the ground under it, the deck's own grid does.
    expect(nav.findPath3D([0, 100.45, -1], [0, 100.45, 1])).not.toBeNull();
    expect(asked).toHaveLength(2);

    expect(nav.getLevels().filter((level) => level > 0)).toEqual([100.45]);

    // On the top step, short of the deck's edge and above the ground under it, the deck's grid plans.
    expect(nav.findPath3D([3.3, 100.38, 0], [0, 100.45, 0])).not.toBeNull();
    expect(asked).toHaveLength(2);

    // From the hillside to the deck: along the ground to the steps, up them, and across.
    const legs = nav.planMultiLevel([14, 101.4, 0], [-1, 100.45, 0]);
    expect(legs?.map((leg) => leg.kind)).toEqual(['walk', 'stair', 'walk']);
  });
});
