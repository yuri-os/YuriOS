import { describe, expect, it } from 'vitest';
import type { PhysicsWorld, StaticShape } from '@yuri3d/core';
import type { EnvironmentState } from '@yuri3d/schema';
import { insidePolygon, ringArea2, TREE_SPECIES, wallPieces, WorldNav, WorldStreamer, blendWeather, moonPhase, skyLight, sunDirection } from './index.ts';
import { flatWorld, house } from './testing/flat-world.ts';

const environment = (time: number, weather: EnvironmentState['weather'] = 'clear'): EnvironmentState => ({ time, day: 0, dayOfYear: 172, latitude: 47.5, weather, previous: weather, intensity: 1, wind: [2, 0], wetness: 0, snow: 0 });

describe('world buildings', () => {
  const world = flatWorld({ buildings: [house('h1', 0, 0)] });
  const layout = world.layout(world.chunk(...world.chunkAt(1, 1))!.buildings[0]!);

  it('lays out a house to be entered: storeys, a front door at street level and stairs', () => {
    expect(ringArea2(layout.outer[0]!)).toBeGreaterThan(0);
    expect(layout.interior).toBe(true);
    expect(layout.levels).toHaveLength(2);
    expect(layout.floorY).toBeGreaterThan(100);
    expect(layout.entrance).not.toBeNull();
    expect(layout.entrance!.nz).toBeCloseTo(1);
    expect(layout.stairs).toHaveLength(1);
    expect(layout.stairs[0]!.to[1]).toBeCloseTo(layout.levels[1]!.y, 1);
  });

  it('leaves its doorways open in the solid parts of its walls', () => {
    const front = layout.walls.find((wall) => wall.exterior && wall.openings.some((opening) => opening.kind === 'door'))!;
    const door = front.openings.find((opening) => opening.kind === 'door')!;
    const length = Math.hypot(front.bx - front.ax, front.bz - front.az);
    const pieces = wallPieces(length, front.y0, front.y1, front.openings);
    const middle = (door.s0 + door.s1) / 2;
    const blocked = pieces.some((piece) => middle > piece.s0 && middle < piece.s1 && layout.floorY + 1 > piece.y0 && layout.floorY + 1 < piece.y1);
    expect(blocked).toBe(false);
  });

  it('stands people on the floor inside and on the ground outside', () => {
    expect(world.standingHeight(5, 4)).toBeCloseTo(layout.floorY);
    expect(world.standingHeight(30, 30)).toBeCloseTo(100);
    expect(world.buildingAt(5, 4)?.id).toBe('h1');
    expect(insidePolygon(5, 4, layout.outer[0]!)).toBe(true);
  });
});

describe('world navigation', () => {
  const world = flatWorld({ buildings: [house('h1', 0, 0)] });
  const nav = new WorldNav(world);
  const layout = world.layout(world.chunk(...world.chunkAt(1, 1))!.buildings[0]!);

  it('walks from the street through the front door into the house', () => {
    const e = layout.entrance!;
    const inside: [number, number] = [e.x - e.nx * 2, e.z - e.nz * 2];
    const path = nav.findPath([e.x + 3, e.z + 12], inside);
    expect(path).not.toBeNull();
    expect(path!.at(-1)).toEqual(inside);
    // The way in crosses the front wall at its door.
    const crossing = path!.findIndex((point, i) => i > 0 && (path![i - 1]![1] - e.z) * (point[1] - e.z) <= 0);
    expect(crossing).toBeGreaterThan(0);
  });

  it('does not walk through walls', () => {
    expect(nav.isOpen(0, 4)).toBe(false);
    expect(nav.isOpen(-3, 4)).toBe(true);
  });

  it('refuses a slope too steep to climb', () => {
    const cliff = new WorldNav(flatWorld({ slope: 1.5 }));
    expect(cliff.isOpen(10, 10)).toBe(false);
  });
});

describe('world streaming', () => {
  it('keeps colliders only for the chunks someone is near, a few at a time', () => {
    const world = flatWorld({ size: 768, buildings: [house('h1', 0, 0), house('h2', -300, -300)] });
    const bodies = new Map<string, readonly StaticShape[]>();
    const physics = {
      addStaticShapes: (id: string, shapes: readonly StaticShape[]) => bodies.set(id, shapes),
      removeBody: (id: string) => bodies.delete(id),
    } as unknown as PhysicsWorld;
    const streamer = new WorldStreamer(world, 40);
    expect(streamer.update(physics, [[5, 100, 4]], 1)).toBeGreaterThan(0);
    // The chunk under the actor came first, whatever the budget.
    expect(bodies.has(`world.${world.chunkAt(5, 4).join('_')}`)).toBe(true);
    streamer.update(physics, [[5, 100, 4]], Infinity);
    const near = bodies.size;
    streamer.update(physics, [[-300, 100, -300]], Infinity);
    expect(bodies.has(`world.${world.chunkAt(-300, -300).join('_')}`)).toBe(true);
    expect(bodies.has(`world.${world.chunkAt(5, 4).join('_')}`)).toBe(false);
    expect(near).toBeGreaterThan(0);
  });
});

describe('sky', () => {
  it('puts the sun up at noon and down at midnight, east in the morning', () => {
    expect(sunDirection(12, 172, 47.5)[1]).toBeGreaterThan(0.8);
    expect(sunDirection(0, 172, 47.5)[1]).toBeLessThan(0);
    expect(sunDirection(7, 172, 47.5)[0]).toBeGreaterThan(0);
  });

  it('lights the day by the sun and the night dimly by the moon', () => {
    const noon = skyLight(environment(12));
    const midnight = skyLight(environment(0));
    expect(noon.directIntensity).toBeGreaterThan(2);
    expect(noon.night).toBe(0);
    expect(midnight.night).toBeCloseTo(1);
    expect(midnight.directIntensity).toBeLessThan(0.3);
    expect(midnight.ambientIntensity).toBeLessThan(noon.ambientIntensity);
  });

  it('darkens and fogs the air for rain, part way through a change', () => {
    const rain = skyLight(environment(12, 'rain'));
    expect(rain.rain).toBeGreaterThan(0.5);
    expect(rain.fogDensity).toBeGreaterThan(skyLight(environment(12)).fogDensity);
    const half = blendWeather({ weather: 'rain', previous: 'clear', intensity: 0.5 });
    expect(half.rain).toBeCloseTo(0.35);
    expect(moonPhase(1)).toBeGreaterThanOrEqual(0);
    expect(moonPhase(1)).toBeLessThan(1);
  });
});

describe('climate-aware vegetation', () => {
  it('places subtropical palms at low latitudes and keeps alpine species at high latitudes', () => {
    expect(TREE_SPECIES).toContain('palm');
    const tropical = flatWorld({ size: 256 });
    tropical.land.data.fill(5);
    (tropical.file.origin as { lat: number; lon: number }).lat = 22.28;
    const tropicalTrees = tropical.trees(0, 0).concat(tropical.trees(1, 0), tropical.trees(0, 1), tropical.trees(1, 1));
    expect(tropicalTrees.some((tree) => tree.species === 4)).toBe(true);

    const alpine = flatWorld({ size: 256 });
    alpine.land.data.fill(5);
    (alpine.file.origin as { lat: number; lon: number }).lat = 47.56;
    const alpineTrees = alpine.trees(0, 0).concat(alpine.trees(1, 0), alpine.trees(0, 1), alpine.trees(1, 1));
    expect(alpineTrees.some((tree) => tree.species === 4)).toBe(false);
  });

  it('grounds orphan or air-gapped building parts so upper floors never float in mid-air', () => {
    const world = flatWorld({
      size: 256,
      buildings: [
        // Orphan floating part with no base underneath.
        { id: 'orphan', kind: 'commercial', points: [10, 10, 26, 10, 26, 26, 10, 26], base: 0, minHeight: 24, height: 60 },
        // Podium + gapped upper tower (12m gap above podium roof at 12m).
        { id: 'podium', kind: 'commercial', points: [-40, -40, -10, -40, -10, -10, -40, -10], base: 0, height: 12 },
        { id: 'upper', kind: 'commercial', points: [-34, -34, -16, -34, -16, -16, -34, -16], base: 0, minHeight: 24, height: 70 },
      ],
    });
    const all = [...world.chunksNear(0, 0, 200)].flatMap(([cx, cz]) => world.chunk(cx, cz)?.buildings ?? []);
    const orphan = all.find((b) => b.id === 'orphan')!;
    const upper = all.find((b) => b.id === 'upper')!;
    expect(orphan.minHeight).toBe(0);
    expect(upper.minHeight).toBe(12);
  });
});
