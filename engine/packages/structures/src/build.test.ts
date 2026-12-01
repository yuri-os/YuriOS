import { describe, expect, it } from 'vitest';
import type { AssetEntry, BuildOp, ModelMetrics, SurfaceMaterial } from '@yuri3d/schema';
import { BuildError, footprintOf, placement, planBuild, scaleFor, wallSideAt, type BuildInput } from './build.ts';
import { structureBoxes, checkStructures } from './index.ts';

/** The generated bed: off-centre and below its origin, as image-to-3D makes them. */
const BED: ModelMetrics = { triangles: 19_000, primitives: 1, materials: 1, textures: 1, bounds: { min: [-0.79, -0.4287, -0.995], max: [0.79, 0.4213, 0.995] } };
const SHIFTED: ModelMetrics = { ...BED, bounds: { min: [0, 0, 0], max: [2, 1, 1] } };
const materials: Record<string, SurfaceMaterial> = { plaster: { name: 'Plaster', color: '#ffffff' }, brick: { name: 'Brick', color: '#ffffff' }, wood: { name: 'Wood', color: '#ffffff' } };
const assets: AssetEntry[] = [
  { id: 'prop.bed', kind: 'glb', uri: 'assets/bed.glb', sha256: '0'.repeat(64), bytes: 1, source: 'test', model: BED },
  { id: 'prop.shifted', kind: 'glb', uri: 'assets/s.glb', sha256: '1'.repeat(64), bytes: 1, source: 'test', model: SHIFTED },
  { id: 'texture.brick', kind: 'image', uri: 'assets/b.png', sha256: '2'.repeat(64), bytes: 1, source: 'test' },
];
const empty = (): BuildInput => ({ scene: { id: 'test', entities: [{ id: 'player', components: {} }] }, materials, assets });
const build = (ops: BuildOp[], input = empty()) => planBuild(input, ops);

describe('placing a model', () => {
  it('stands it on the floor, centred where asked, at the size asked', () => {
    const scale = scaleFor(BED, { size: 2.1 });
    expect(scale).toBeCloseTo(2.1 / 1.99, 6);
    const placed = placement(BED, [1, 0.02, -2], 0, scale);
    // Its lowest point is on the floor, so its origin is above it by how far the model reaches below.
    expect(placed.position[1]).toBeCloseTo(0.02 + 0.4287 * scale, 3);
    expect(placed.position[0]).toBeCloseTo(1, 3);
    expect(placed.collider!.halfExtents[2]).toBeCloseTo(2.1 / 2, 3);
    expect(placed.position[1] + placed.collider!.offset![1] - placed.collider!.halfExtents[1]).toBeCloseTo(0.02, 3);
  });

  it('turns the footprint and its collider with the yaw', () => {
    const turned = placement(SHIFTED, [0, 0, 0], Math.PI / 2, 1);
    // 2 m along x becomes 2 m along z.
    expect(turned.collider!.halfExtents).toEqual([0.5, 0.5, 1]);
    // Its footprint stays centred on the point, wherever its origin ends up.
    expect(turned.position[0] + turned.collider!.offset![0]).toBeCloseTo(0, 3);
    expect(turned.position[2] + turned.collider!.offset![2]).toBeCloseTo(0, 3);
    expect(footprintOf({ id: 'm', asset: 'prop.shifted', ...turned }, SHIFTED)).toEqual([0, 0, 0]);
  });

  it('places through a building step, with a fresh ID and a collider', () => {
    const output = build([{ op: 'place', asset: 'prop.bed', at: [2, 0.02, -1.5], size: 2 }, { op: 'place', asset: 'prop.bed', at: [0, 0, 0], collider: false }]);
    expect(output.built).toEqual(['bed-1', 'bed-2']);
    expect(output.scene.models![0]).toMatchObject({ id: 'bed-1', asset: 'prop.bed', collider: { halfExtents: [expect.any(Number), expect.any(Number), 1] } });
    expect(output.scene.models![1]!.collider).toBeUndefined();
    expect(() => build([{ op: 'place', asset: 'texture.brick', at: [0, 0, 0] }])).toThrow(BuildError);
  });

  it('moves a model by its footprint, keeping its size', () => {
    const placed = build([{ op: 'place', id: 'bed', asset: 'prop.bed', at: [0, 0, 0], size: 2 }]);
    const moved = build([{ op: 'move', id: 'bed', at: [3, 0, 1], yaw: Math.PI }], { ...empty(), scene: { ...empty().scene, models: placed.scene.models! } });
    const model = moved.scene.models![0]!;
    expect(model.scale).toBe(placed.scene.models![0]!.scale);
    expect(footprintOf(model, BED)).toEqual([3, 0, 1]);
  });
});

describe('building', () => {
  it('builds a closed room whose walls have the outside on their left', () => {
    const { scene, built } = build([{ op: 'room', id: 'den', min: [0, 0], max: [4, 3], outside: 'brick', inside: 'plaster', floor: 'wood' }]);
    expect(built).toEqual(['den']);
    const { walls, floors, ceilings } = scene.structures!;
    expect(walls.map((wall) => wall.id)).toEqual(['den-north', 'den-east', 'den-south', 'den-west']);
    for (const wall of walls) {
      expect(wallSideAt(wall, [2, 1.5])).toBe('right');
      expect(wallSideAt(wall, [-5, -5]).length + wallSideAt(wall, [9, 9]).length).toBeGreaterThan(0);
      expect(wall.materials).toEqual({ left: 'brick', right: 'plaster' });
    }
    expect(floors![0]).toMatchObject({ id: 'den-floor', material: 'wood' });
    expect(ceilings![0]).toMatchObject({ id: 'den-ceiling', y: 2.7 });
    expect(checkStructures(scene.structures!, materials)).toEqual([]);
    expect(structureBoxes(scene.structures).length).toBe(4);
  });

  it('cuts doors and windows centred where asked, kept inside the wall', () => {
    const room = build([{ op: 'room', id: 'den', min: [0, 0], max: [4, 3], ceiling: false }]);
    const input = { ...empty(), scene: { ...empty().scene, structures: room.scene.structures! } };
    const { scene, built } = build([
      { op: 'opening', wall: 'den-south', kind: 'door', at: 2 },
      { op: 'opening', wall: 'den-north', kind: 'window', at: 0.1 },
    ], input);
    expect(built).toEqual(['den-south-door-1', 'den-north-window-1']);
    const south = scene.structures!.walls.find((wall) => wall.id === 'den-south')!;
    expect(south.openings).toEqual([{ id: 'den-south-door-1', kind: 'door', offset: 1.55, width: 0.9, height: 2.1 }]);
    expect(scene.structures!.walls.find((wall) => wall.id === 'den-north')!.openings![0]!.offset).toBe(0);
    expect(scene.structures!.ceilings).toBeUndefined();
    // The door is a gap in the colliders: the south wall is now three pieces.
    expect(structureBoxes(scene.structures).filter((box) => box.id.startsWith('den-south.')).length).toBe(3);
    expect(() => build([{ op: 'opening', wall: 'den-east', kind: 'door', at: 1, width: 5 }], input)).toThrow(/does not fit/);
  });

  it('paints one side, both sides, or a floor, from the library only', () => {
    const room = build([{ op: 'room', id: 'den', min: [0, 0], max: [4, 3] }]);
    const input = { ...empty(), scene: { ...empty().scene, structures: room.scene.structures! } };
    const { scene } = build([
      { op: 'paint', target: 'den-east', side: 'right', material: 'plaster' },
      { op: 'paint', target: 'den-west', material: 'brick' },
      { op: 'paint', target: 'den-floor', material: 'wood' },
    ], input);
    const wall = (id: string) => scene.structures!.walls.find((candidate) => candidate.id === id)!;
    expect(wall('den-east').materials).toEqual({ right: 'plaster' });
    expect(wall('den-west').materials).toEqual({ left: 'brick', right: 'brick' });
    expect(scene.structures!.floors![0]!.material).toBe('wood');
    expect(() => build([{ op: 'paint', target: 'den-east', material: 'marble' }], input)).toThrow(/no material called marble/);
    expect(() => build([{ op: 'paint', target: 'nowhere', material: 'wood' }], input)).toThrow(/No wall/);
  });

  it('removes what it is asked to, and refuses IDs already in use', () => {
    const room = build([{ op: 'room', id: 'den', min: [0, 0], max: [4, 3] }]);
    const input = { ...empty(), scene: { ...empty().scene, structures: room.scene.structures! } };
    const { scene } = build([{ op: 'remove', id: 'den-north' }, { op: 'remove', id: 'den-ceiling' }], input);
    expect(scene.structures!.walls.length).toBe(3);
    expect(scene.structures!.ceilings).toEqual([]);
    expect(() => build([{ op: 'wall', id: 'player', from: [0, 0], to: [1, 0] }])).toThrow(/already has something called player/);
    expect(() => build([{ op: 'remove', id: 'ghost' }])).toThrow(/Nothing removable/);
  });

  it('adds materials to the library without touching the scene', () => {
    const output = build([{ op: 'material', id: 'gen-brick', material: { name: 'Red brick', color: '#ffffff', texture: 'texture.brick', tileSize: 1.5 } }]);
    expect(output.scene).toEqual({});
    expect(output.materials!['gen-brick']).toMatchObject({ texture: 'texture.brick' });
    expect(Object.keys(output.materials!)).toEqual(['plaster', 'brick', 'wood', 'gen-brick']);
  });
});
