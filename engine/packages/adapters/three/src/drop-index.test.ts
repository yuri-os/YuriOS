import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { DropIndex } from './drop-index.ts';

describe('DropIndex (SPEC §40.7)', () => {
  it('finds the same highest surface as a downward ray, for a turned and moved model', () => {
    const geometry = new THREE.TorusKnotGeometry(0.4, 0.12, 96, 12);
    const mesh = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({ side: THREE.DoubleSide }));
    mesh.position.set(3, 1.2, -2);
    mesh.rotation.set(0.7, 0.4, -0.3);
    mesh.scale.setScalar(1.3);
    mesh.updateMatrixWorld(true);
    const index = new DropIndex(geometry, mesh.matrixWorld);
    const ray = new THREE.Raycaster();
    let seed = 11;
    const rand = () => ((seed = (seed * 1664525 + 1013904223) >>> 0) / 4294967296);
    let hits = 0;
    for (let i = 0; i < 300; i++) {
      const x = 3 + (rand() - 0.5) * 1.6, z = -2 + (rand() - 0.5) * 1.6;
      ray.set(new THREE.Vector3(x, 4, z), new THREE.Vector3(0, -1, 0));
      const expected = ray.intersectObject(mesh)[0]?.point.y ?? null;
      const found = index.highest(x, z, 4, -2);
      if (expected === null) expect(found).toBeNull();
      else {
        hits++;
        expect(found).toBeCloseTo(expected, 4);
      }
    }
    expect(hits).toBeGreaterThan(50);
  });

  it('keeps to the heights asked for, and is empty off the model', () => {
    const geometry = new THREE.BoxGeometry(1, 0.5, 1);
    const index = new DropIndex(geometry, new THREE.Matrix4().makeTranslation(0, 0.25, 0));
    expect(index.highest(0, 0, 2, 0)).toBeCloseTo(0.5, 6);
    // Below the top, only the bottom face is left.
    expect(index.highest(0, 0, 0.4, -1)).toBeCloseTo(0, 6);
    expect(index.highest(2, 0, 2, 0)).toBeNull();
  });
});
