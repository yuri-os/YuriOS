import { readFileSync } from 'node:fs';
import type { SceneModel, SceneUnit, StaticBox, Structures } from '@yuri3d/schema';
import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { LEG_CHAIN, LEGS } from './anatomy.ts';
import { CatBody, restMotion } from './body.ts';
import { CatBrain, nightness, twilight, type CatPerson } from './brain.ts';
import { ProceduralCat, catWorldFromScene, surveyFurniture, type CatWorld, type SurfaceProbe } from './index.ts';
import { CatAnimator } from './motion.ts';
import { CatMover } from './mover.ts';
import { CatNav } from './nav.ts';
import { POSES, type BodyPose } from './pose.ts';
import { compileSculpt, meshSculpt } from './sdf.ts';
import { buildCatSurface, type CatSurface } from './skin.ts';

const cottage = JSON.parse(readFileSync(new URL('../../../../../examples/m0-fixture/scenes/cottage.scene.json', import.meta.url), 'utf8')) as {
  units: SceneUnit[]; models: SceneModel[]; staticBoxes: StaticBox[]; structures: Structures;
};
const unit = cottage.units[0]!;
const cottageWorld = (): CatWorld => catWorldFromScene(unit, cottage.models, cottage.staticBoxes, cottage.structures);

/** Stands in for the drawn models: the top of each piece of furniture's collider. */
const colliderProbe = (world: CatWorld): SurfaceProbe => (x, z, top, bottom) => {
  let best: number | null = null;
  for (const { box } of world.furniture) {
    if (x >= box.minX && x <= box.maxX && z >= box.minZ && z <= box.maxZ && box.maxY <= top && box.maxY >= bottom) best = Math.max(best ?? -Infinity, box.maxY);
  }
  return best;
};

const seeded = (seed: number) => () => ((seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296);

let surface: CatSurface | null = null;
const catSurface = () => (surface ??= buildCatSurface());

/** Counts each undirected edge's triangles: [edges on other than two, edges on an odd number]. */
function edgeFaults(indices: Uint32Array): [number, number] {
  const count = new Map<string, number>();
  for (let t = 0; t < indices.length; t += 3) {
    for (let e = 0; e < 3; e++) {
      const a = indices[t + e]!, b = indices[t + (e + 1) % 3]!;
      const key = a < b ? `${a},${b}` : `${b},${a}`;
      count.set(key, (count.get(key) ?? 0) + 1);
    }
  }
  let nonManifold = 0, open = 0;
  for (const n of count.values()) {
    if (n !== 2) nonManifold++;
    if (n % 2) open++;
  }
  return [nonManifold, open];
}

/** Off the floor and not in a jump, the cat must be standing on a piece of furniture. */
function expectOnSomething(cat: ProceduralCat, world: CatWorld): void {
  const p = cat.root.position;
  if (p.y <= world.floorY + 0.05 || (cat as unknown as { mover: CatMover }).mover.airborne) return;
  const on = world.furniture.some(({ box }) => p.x > box.minX - 0.12 && p.x < box.maxX + 0.12 && p.z > box.minZ - 0.12 && p.z < box.maxZ + 0.12);
  expect(on, `at ${p.x.toFixed(2)}, ${p.y.toFixed(2)}, ${p.z.toFixed(2)} doing ${cat.currentActivity}`).toBe(true);
}

describe('the cat\'s body (SPEC §6.1, §40.7)', () => {
  it('meshes a sculpt into a closed surface whose triangles face outward', () => {
    const sculpt = compileSculpt([
      { kind: 'ellipsoid', center: [0, 0, 0], radii: [0.05, 0.04, 0.06], blend: 0, region: 0 },
      { kind: 'cone', a: [0, 0, 0.05], b: [0, 0.03, 0.11], ra: 0.02, rb: 0.01, blend: 0.01, region: 0 },
    ]);
    const mesh = meshSculpt(sculpt, [-0.08, -0.08, -0.08], [0.08, 0.08, 0.16], 0.004);
    expect(mesh.indices.length).toBeGreaterThan(300);
    expect(edgeFaults(mesh.indices)).toEqual([0, 0]);
    // Every triangle's winding agrees with the surface normal at its corners.
    let disagree = 0;
    const p = mesh.positions, n = mesh.normals;
    for (let t = 0; t < mesh.indices.length; t += 3) {
      const [a, b, c] = [mesh.indices[t]! * 3, mesh.indices[t + 1]! * 3, mesh.indices[t + 2]! * 3];
      const e1 = [p[b]! - p[a]!, p[b + 1]! - p[a + 1]!, p[b + 2]! - p[a + 2]!];
      const e2 = [p[c]! - p[a]!, p[c + 1]! - p[a + 1]!, p[c + 2]! - p[a + 2]!];
      const cross = [e1[1]! * e2[2]! - e1[2]! * e2[1]!, e1[2]! * e2[0]! - e1[0]! * e2[2]!, e1[0]! * e2[1]! - e1[1]! * e2[0]!];
      if (cross[0]! * n[a]! + cross[1]! * n[a + 1]! + cross[2]! * n[a + 2]! < 0) disagree++;
    }
    expect(disagree).toBe(0);
  });

  it('is one closed skin, every vertex on at most four bones whose weights sum to one', () => {
    const s = catSurface();
    // No holes. Surface nets can pinch two sheets through one cell, which leaves an edge on four
    // triangles: at the rim of the eye sockets, behind the eyes, a handful of those are allowed.
    const [pinched, open] = edgeFaults(s.indices);
    expect(open).toBe(0);
    expect(pinched).toBeLessThanOrEqual(6);
    const vertices = s.positions.length / 3;
    for (let v = 0; v < vertices; v++) {
      let sum = 0;
      for (let k = 0; k < 4; k++) sum += s.skinWeight[v * 4 + k]!;
      expect(sum).toBeCloseTo(1, 4);
    }
  });

  it('puts every paw where the pose asks for it', () => {
    const body = new CatBody(catSurface(), true);
    body.group.updateWorldMatrix(true, true);
    for (const name of ['stand', 'sit', 'loaf'] as const) {
      const pose: BodyPose = structuredClone(POSES[name]);
      body.apply(pose, restMotion());
      for (const leg of LEGS) {
        if (pose.legBody > 0) continue;
        const chain = LEG_CHAIN[leg];
        const paw = body.jointNow(chain[chain.length - 1]!);
        const want = pose[leg];
        expect(Math.hypot(paw.x - want.x, paw.y - want.y, paw.z - want.z), `${name} ${leg}`).toBeLessThan(0.004);
      }
    }
    body.dispose();
  });

  it('keeps the skin whole when a hind leg reaches back', () => {
    // The back of the ham once followed the shin and stood out from the thigh as a blade.
    const s = catSurface();
    const body = new CatBody(s, true);
    const pose: BodyPose = structuredClone(POSES.walk);
    pose.RL = { x: 0.040, y: 0.016, z: -0.24, meta: 0.75, toe: 0.4 };
    pose.RR = { x: -0.040, y: 0.014, z: -0.07, meta: 0.4, toe: 0.2 };
    body.group.updateWorldMatrix(true, true);
    body.apply(pose, restMotion());
    body.mesh.skeleton.update();
    const vertices = s.positions.length / 3;
    const skinned = new Float32Array(vertices * 3);
    const v = new THREE.Vector3();
    for (let i = 0; i < vertices; i++) {
      body.mesh.applyBoneTransform(i, v.fromArray(s.positions, i * 3));
      v.toArray(skinned, i * 3);
    }
    let longest = 0;
    for (let t = 0; t < s.indices.length; t += 3) {
      for (let e = 0; e < 3; e++) {
        const a = s.indices[t + e]! * 3, b = s.indices[t + (e + 1) % 3]! * 3;
        longest = Math.max(longest, Math.hypot(skinned[a]! - skinned[b]!, skinned[a + 1]! - skinned[b + 1]!, skinned[a + 2]! - skinned[b + 2]!));
      }
    }
    expect(longest).toBeLessThan(0.045);
    body.dispose();
  });

  it('casts no shadow on low quality', () => {
    const cat = new ProceduralCat({ world: cottageWorld(), buildBudgetMs: Infinity, rng: seeded(1) });
    const casts = () => {
      let found = false;
      cat.root.traverse((o) => { if ((o as THREE.Mesh).isMesh && o.castShadow) found = true; });
      return found;
    };
    expect(casts()).toBe(true);
    cat.setLowQuality(true);
    expect(casts()).toBe(false);
    cat.dispose();
  });
});

describe('the cat\'s room (SPEC §40.7)', () => {
  it('finds a way round furniture and never through it', () => {
    const box = { minX: -0.5, maxX: 0.5, minY: 0, maxY: 0.8, minZ: -0.5, maxZ: 0.5 };
    const nav = new CatNav({ minX: -3, maxX: 3, minZ: -3, maxZ: 3 }, 0, [box]);
    expect(nav.isOpen(0, 0)).toBe(false);
    const path = nav.findPath([-1.5, 0], [1.5, 0])!;
    expect(path.length).toBeGreaterThan(2);
    for (let i = 0; i + 1 < path.length; i++) {
      const [a, b] = [path[i]!, path[i + 1]!];
      for (let t = 0; t <= 1; t += 0.05) {
        const x = a[0] + (b[0] - a[0]) * t, z = a[1] + (b[1] - a[1]) * t;
        expect(x > box.minX - 0.05 && x < box.maxX + 0.05 && z > box.minZ - 0.05 && z < box.maxZ + 0.05).toBe(false);
      }
    }
    // A rug lies flat on the floor and is walked over.
    const rug = { minX: -0.5, maxX: 0.5, minY: 0, maxY: 0.01, minZ: 1, maxZ: 2 };
    expect(new CatNav({ minX: -3, maxX: 3, minZ: -3, maxZ: 3 }, 0, [rug]).isOpen(0, 1.5)).toBe(true);
  });

  it('reads the cottage for warm, window and rug places, all reachable', () => {
    const world = cottageWorld();
    const tags = new Set(world.places.flatMap((p) => p.tags));
    for (const tag of ['warm', 'window', 'rug'] as const) expect(tags.has(tag), tag).toBe(true);
    expect(world.windows.length).toBeGreaterThan(0);
    for (const p of world.places) {
      expect(world.nav.isOpen(p.approach[0], p.approach[1]), p.id).toBe(true);
      expect(p.pos[1]).toBeCloseTo(world.floorY, 3);
    }
    // The sofa and the bed are furniture to lie on; the stove is not.
    const ids = world.furniture.map((f) => f.id);
    expect(ids).toEqual(expect.arrayContaining(['sofa', 'bed']));
    expect(ids.some((id) => /stove/.test(id))).toBe(false);
  });

  it('reads Skyreach, the home YuriOS gives first, and finds its way about it', () => {
    const scene = JSON.parse(readFileSync(new URL('../../../../../examples/m0-fixture/scenes/skyreach.scene.json', import.meta.url), 'utf8')) as typeof cottage;
    const world = catWorldFromScene(scene.units[0]!, scene.models, scene.staticBoxes, scene.structures);
    const tags = new Set(world.places.flatMap((p) => p.tags));
    for (const tag of ['warm', 'window', 'rug'] as const) expect(tags.has(tag), tag).toBe(true);
    for (const p of world.places) expect(world.nav.isOpen(p.approach[0], p.approach[1]), p.id).toBe(true);
    expect(world.furniture.map((f) => f.id)).toEqual(expect.arrayContaining(['sofa', 'bed']));
    const sofa = world.furniture.find((f) => f.id === 'sofa')!;
    expect(surveyFurniture(world, sofa, colliderProbe(world)).length).toBeGreaterThan(0);
  });

  it('finds flat tops on furniture, each with clear floor within a jump', () => {
    const world = cottageWorld();
    const probe = colliderProbe(world);
    const sofa = world.furniture.find((f) => f.id === 'sofa')!;
    const places = surveyFurniture(world, sofa, probe);
    expect(places.length).toBeGreaterThan(0);
    for (const p of places) {
      expect(p.raised).toBe(true);
      expect(p.tags).toContain('soft');
      expect(world.nav.isOpen(p.approach[0], p.approach[1])).toBe(true);
      expect(Math.hypot(p.approach[0] - p.pos[0], p.approach[1] - p.pos[2])).toBeLessThan(0.96);
    }
    // Nothing is found where the probe sees nothing (a model not loaded yet).
    expect(surveyFurniture(world, sofa, () => null)).toEqual([]);
  });
});

describe('the cat\'s ways (SPEC §27, §40.7)', () => {
  it('knows dusk and night', () => {
    expect(nightness(13)).toBe(0);
    expect(nightness(23)).toBe(1);
    expect(twilight(19)).toBeGreaterThan(0.9);
    expect(twilight(13)).toBe(0);
  });

  it('watches the window more when it rains', () => {
    const world = cottageWorld();
    const count = (rain: number) => {
      const brain = new CatBrain(seeded(5));
      let watched = 0;
      for (let i = 0; i < 300; i++) {
        const a = brain.next({ world, places: world.places, people: [], weather: { hour: 14, rain, snow: 0 }, at: [world.center[0], world.floorY, world.center[1]], place: null, now: i * 60 });
        if (a.kind === 'watch') watched++;
      }
      return watched;
    };
    expect(count(1)).toBeGreaterThan(count(0) * 1.5);
  });

  it('goes to see someone who has come in, and leaves them be for a while after', () => {
    const world = cottageWorld();
    const brain = new CatBrain(seeded(9));
    brain.energy = 1;
    const person: CatPerson = { id: 'yuri', position: [unit.anchors['seat']![0], world.floorY, unit.anchors['seat']![2]], speed: 0, controlled: true };
    const visits: number[] = [];
    for (let i = 0; i < 40; i++) {
      const a = brain.next({ world, places: world.places, people: [person], weather: { hour: 14, rain: 0, snow: 0 }, at: [world.center[0], world.floorY, world.center[1]], place: null, now: i * 10 });
      if (a.kind === 'visit') visits.push(i * 10);
      brain.energy = 1;
    }
    expect(visits.length).toBeGreaterThan(0);
    for (let i = 1; i < visits.length; i++) expect(visits[i]! - visits[i - 1]!).toBeGreaterThan(240);
  });

  it('faces the landing before it jumps', () => {
    const body = new CatBody(catSurface(), true);
    const root = new THREE.Group();
    root.add(body.group);
    root.updateWorldMatrix(true, true);
    const animator = new CatAnimator(body, root, seeded(2));
    const mover = new CatMover(root, animator, 0);
    mover.start({ kind: 'jump', to: [1, 0.45, 0] });
    let worst = 0;
    for (let i = 0; i < 240 && mover.update(1 / 60); i++) {
      animator.update(1 / 60, { speed: mover.speed, turn: mover.turn, ground: mover.ground, lookAt: null, dark: 0, arousal: 0 });
      if (mover.airborne) worst = Math.max(worst, Math.abs(root.rotation.y - Math.PI / 2));
    }
    expect(worst).toBeLessThan(0.06);
    expect(root.position.y).toBeCloseTo(0.45, 3);
    expect(mover.ground).toBeCloseTo(0.45, 3);
    body.dispose();
  });

  it('jumps down before it walks off a perch', () => {
    const world = cottageWorld();
    const cat = new ProceduralCat({ world, buildBudgetMs: Infinity, rng: seeded(3) });
    const sofa = surveyFurniture(world, world.furniture.find((f) => f.id === 'sofa')!, colliderProbe(world))[0]!;
    const seat = unit.anchors['seat']!;
    const person: CatPerson = { id: 'yuri', position: [seat[0] + 1.4, world.floorY, seat[2] + 1.2], speed: 0, controlled: true };
    cat.setPeople([person]);
    cat.goTo(sofa, 'loaf', 2);
    let up = false;
    for (let i = 0; i < 20 * 40 && !up; i++) {
      cat.update(1 / 20);
      up = cat.currentPlace === sofa;
    }
    expect(up).toBe(true);
    // From up there, it is sent off across the room and then to see someone.
    const plans = [{ kind: 'wander', to: world.nav.nearestOpen(world.center[0] + 2, world.center[1], 2)! }, { kind: 'visit', person: 'yuri' }];
    const brain = (cat as unknown as { brain: CatBrain }).brain;
    const next = brain.next.bind(brain);
    brain.next = (ctx) => (plans.shift() as ReturnType<CatBrain['next']> | undefined) ?? next(ctx);
    for (let i = 0; i < 20 * 40; i++) {
      cat.update(1 / 20);
      expectOnSomething(cat, world);
    }
    expect(plans).toEqual([]);
    cat.dispose();
  });

  it('lives in the cottage: rests, gets about, and is never up in the air off its furniture', () => {
    const world = cottageWorld();
    const cat = new ProceduralCat({ world, buildBudgetMs: Infinity, rng: seeded(7), probe: colliderProbe(world) });
    const seat = unit.anchors['seat']!;
    const person: CatPerson = { id: 'yuri', position: [seat[0] + 0.6, world.floorY, seat[2]], speed: 0, controlled: true };
    const kinds = new Set<string>();
    const places = new Set<string>();
    const dt = 1 / 20;
    for (let i = 0; i < 20 * 60 * 6; i++) {
      cat.setWeather({ hour: 18, rain: 0.5, snow: 0 });
      cat.setPeople([person]);
      cat.update(dt);
      const p = cat.root.position;
      expect(Number.isFinite(p.x + p.y + p.z)).toBe(true);
      expect(p.y).toBeGreaterThan(world.floorY - 0.001);
      expect(p.x).toBeGreaterThan(world.bounds.minX);
      expect(p.x).toBeLessThan(world.bounds.maxX);
      expectOnSomething(cat, world);
      if (cat.currentActivity) kinds.add(cat.currentActivity);
      if (cat.currentPlace) places.add(cat.currentPlace.id);
    }
    expect(kinds.has('rest')).toBe(true);
    expect(kinds.size).toBeGreaterThanOrEqual(3);
    expect(places.size).toBeGreaterThanOrEqual(2);
    expect(cat.knownPlaces.some((p) => p.raised)).toBe(true);
    cat.dispose();
  }, 60_000);
});
