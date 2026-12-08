import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { WALL_DEPTH_OFFSET, yieldToBoxes } from './index.ts';
import { BATCHED_LAYER, StaticBatches, freezeTransforms } from './static-batches.ts';

function box(scene: THREE.Object3D, color: string, x: number, parent: THREE.Object3D = scene): THREE.Mesh {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(1, 1, 1), new THREE.MeshStandardMaterial({ color, transparent: true }));
  mesh.position.set(x, 2, 0);
  mesh.castShadow = true;
  mesh.receiveShadow = true;
  parent.add(mesh);
  return mesh;
}

describe('static batches', () => {
  it('batches pieces by look, and swaps them for the batches while active', () => {
    const scene = new THREE.Scene();
    const ceiling = new THREE.Group();
    scene.add(ceiling);
    const red = [box(scene, '#ff0000', 0), box(scene, '#ff0000', 3), box(scene, '#ff0000', 6, ceiling)];
    const blue = box(scene, '#0000ff', 9);
    const alone = new THREE.Mesh(new THREE.BoxGeometry(), new THREE.MeshBasicMaterial());
    scene.add(alone);
    const batches = new StaticBatches(scene, 'boxes');
    batches.build([...red, blue, alone]);

    const root = scene.getObjectByName('boxes')!;
    const drawn = (root.children as THREE.BatchedMesh[]).filter((batch) => batch.name !== 'boxes: shadows');
    const shadows = root.getObjectByName('boxes: shadows') as THREE.BatchedMesh;
    expect(drawn).toHaveLength(2);
    expect(drawn.map((batch) => batch.instanceCount).sort()).toEqual([1, 3]);
    expect(drawn.every((batch) => !batch.castShadow && batch.receiveShadow)).toBe(true);
    // Every piece casts from the one shadow batch, which draws nothing into the view.
    expect(shadows.castShadow).toBe(true);
    expect(shadows.visible).toBe(false);
    batches.showCasters(true);
    expect(shadows.visible).toBe(true);
    batches.showCasters(false);
    expect(shadows.instanceCount).toBe(4);
    expect((shadows.material as THREE.Material).colorWrite).toBe(false);
    const redBatch = drawn.find((batch) => batch.instanceCount === 3)!;
    expect((redBatch.material as THREE.MeshStandardMaterial).transparent).toBe(false);
    expect(redBatch.getMatrixAt(1, new THREE.Matrix4()).elements[12]).toBe(3);
    expect(root.visible).toBe(false);
    expect(red[0]!.layers.isEnabled(0)).toBe(true);

    batches.setActive(true);
    expect(root.visible).toBe(true);
    expect(red[0]!.layers.isEnabled(0)).toBe(false);
    expect(red[0]!.layers.isEnabled(BATCHED_LAYER)).toBe(true);
    expect(alone.layers.isEnabled(0)).toBe(true);

    red[1]!.visible = false;
    ceiling.visible = false;
    batches.sync();
    expect([0, 1, 2].map((instance) => redBatch.getVisibleAt(instance))).toEqual([true, false, false]);
    // The red pieces went into the shadow batch first, in the same order.
    expect([0, 1, 2, 3].map((instance) => shadows.getVisibleAt(instance))).toEqual([true, false, false, true]);
    ceiling.visible = true;
    batches.sync();
    expect(redBatch.getVisibleAt(2)).toBe(true);

    batches.setActive(false);
    expect(root.visible).toBe(false);
    expect(red[0]!.layers.isEnabled(0)).toBe(true);
    expect(red[0]!.layers.isEnabled(BATCHED_LAYER)).toBe(false);
  });

  it('puts pieces built while active straight onto the batched layer, and lets them go when rebuilt', () => {
    const scene = new THREE.Scene();
    const batches = new StaticBatches(scene, 'structures');
    batches.setActive(true);
    const first = box(scene, '#808080', 0);
    batches.build([first]);
    expect(first.layers.isEnabled(0)).toBe(false);
    const second = box(scene, '#808080', 2);
    batches.build([second]);
    expect(first.layers.isEnabled(0)).toBe(true);
    expect(second.layers.isEnabled(0)).toBe(false);
    expect(scene.getObjectByName('structures')!.children).toHaveLength(2);
    batches.dispose();
    expect(second.layers.isEnabled(0)).toBe(true);
    expect(scene.getObjectByName('structures')).toBeUndefined();
  });

  it('keeps a wall behind a box laid in its plane once batched, and never batches the two together', () => {
    const scene = new THREE.Scene();
    const slab = box(scene, '#808080', 0);
    const wall = box(scene, '#808080', 3);
    yieldToBoxes(wall.material as THREE.Material);
    const batches = new StaticBatches(scene, 'pieces');
    batches.build([slab, wall]);
    const drawn = (scene.getObjectByName('pieces')!.children as THREE.BatchedMesh[]).filter((batch) => batch.name !== 'pieces: shadows');
    expect(drawn).toHaveLength(2);
    const offsets = drawn.map((batch) => batch.material as THREE.Material).map((m) => [m.polygonOffset, m.polygonOffsetFactor, m.polygonOffsetUnits]);
    expect(offsets).toContainEqual([true, WALL_DEPTH_OFFSET.factor, WALL_DEPTH_OFFSET.units]);
    expect(offsets).toContainEqual([false, 0, 0]);
  });

  it('builds batches whose own transforms are frozen', () => {
    const scene = new THREE.Scene();
    const batches = new StaticBatches(scene, 'boxes');
    batches.build([box(scene, '#808080', 0)]);
    scene.getObjectByName('boxes')!.traverse((object) => expect(object.matrixAutoUpdate).toBe(false));
  });
});

describe('freezeTransforms', () => {
  it('fixes where a placed subtree is once, so rendering stops recomposing it every frame', () => {
    const scene = new THREE.Scene();
    const root = new THREE.Group();
    root.position.set(10, 0, 0);
    const child = box(scene, '#808080', 2, root);
    child.rotation.y = Math.PI / 2;
    scene.add(root);
    freezeTransforms(root);

    root.traverse((object) => expect(object.matrixAutoUpdate).toBe(false));
    expect(child.getWorldPosition(new THREE.Vector3()).toArray()).toEqual([12, 2, 0]);
    // A position written later is not composed in: frozen objects are moved by updateMatrix() only.
    child.position.x = 50;
    scene.updateMatrixWorld();
    expect(child.matrixWorld.elements[12]).toBe(12);
    // Hiding still works, and a parent that is made to move still carries its frozen children.
    child.visible = false;
    root.position.x = 20;
    root.updateMatrix();
    scene.updateMatrixWorld();
    expect(child.matrixWorld.elements[12]).toBe(22);
  });
});
