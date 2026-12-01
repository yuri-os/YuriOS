import { VRM } from '@pixiv/three-vrm';
import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { boneRotation, mergePrimitives, stripRootTravel } from './index.ts';

describe('SDK update order', () => {
  // The spec relies on this order. If an SDK upgrade changes it, this must fail first.
  it('runs humanoid, look-at, expressions, constraints, springs, then materials', () => {
    const calls: string[] = [];
    const recorder = (name: string) => ({ update: () => calls.push(name) });
    const fake = {
      humanoid: recorder('humanoid'),
      lookAt: recorder('lookAt'),
      expressionManager: recorder('expressions'),
      nodeConstraintManager: recorder('constraints'),
      springBoneManager: recorder('springs'),
      materials: [recorder('materials')],
    };
    VRM.prototype.update.call(fake as unknown as VRM, 1 / 60);
    expect(calls).toEqual(['humanoid', 'lookAt', 'expressions', 'constraints', 'springs', 'materials']);
  });
});

describe('mergePrimitives', () => {
  const bone = new THREE.Bone();
  const skeleton = new THREE.Skeleton([bone]);
  const primitive = (material: THREE.Material | THREE.Material[], x: number, morph = false) => {
    const geometry = new THREE.BoxGeometry(1, 1, 1);
    geometry.translate(x, 0, 0);
    geometry.setAttribute('skinIndex', new THREE.Uint16BufferAttribute(new Uint16Array(geometry.attributes['position']!.count * 4), 4));
    geometry.setAttribute('skinWeight', new THREE.Float32BufferAttribute(new Float32Array(geometry.attributes['position']!.count * 4), 4));
    if (morph) geometry.morphAttributes['position'] = [geometry.attributes['position']!.clone()];
    const mesh = new THREE.SkinnedMesh(geometry, material);
    mesh.bind(skeleton, new THREE.Matrix4());
    return mesh;
  };
  const meshes = (root: THREE.Object3D) => {
    const found: THREE.Mesh[] = [];
    root.traverse((o) => { if ((o as THREE.Mesh).isMesh) found.push(o as THREE.Mesh); });
    return found;
  };

  it('merges primitives sharing materials into one draw, keeping every vertex', () => {
    const material = new THREE.MeshBasicMaterial();
    const root = new THREE.Group();
    const vertices = [0, 1, 2].map((x) => { const m = primitive(material, x); root.add(m); return m.geometry.attributes['position']!.count; });
    const result = mergePrimitives(root);
    expect(result).toMatchObject({ before: 3, after: 1 });
    const [mesh] = meshes(root);
    expect(mesh!.geometry.attributes['position']!.count).toBe(vertices[0]! * 3);
    mesh!.geometry.computeBoundingBox();
    expect(mesh!.geometry.boundingBox!.max.x).toBeCloseTo(2.5);
  });

  it('keeps one draw group per material for surface-and-outline meshes', () => {
    const pair = [new THREE.MeshBasicMaterial(), new THREE.MeshBasicMaterial()];
    const root = new THREE.Group();
    root.add(primitive(pair, 0), primitive(pair, 1));
    mergePrimitives(root);
    const [mesh] = meshes(root);
    expect(mesh!.geometry.groups.map((g) => g.materialIndex)).toEqual([0, 1]);
    expect(mesh!.geometry.groups[0]!.count).toBe(mesh!.geometry.index!.count);
  });

  it('leaves different materials, morph targets and different parents separate', () => {
    const a = new THREE.MeshBasicMaterial();
    const b = new THREE.MeshBasicMaterial();
    const root = new THREE.Group();
    const other = new THREE.Group();
    root.add(primitive(a, 0), primitive(b, 1), primitive(a, 2, true), other);
    other.add(primitive(a, 3));
    expect(mergePrimitives(root)).toMatchObject({ before: 4, after: 4 });
  });
});

describe('stripRootTravel', () => {
  it('removes horizontal hips travel, keeps height, and leaves other tracks alone', () => {
    const hips = new THREE.VectorKeyframeTrack('Hips.position', [0, 1], [1, 0.9, 2, 5, 1.1, 7]);
    const other = new THREE.VectorKeyframeTrack('Foot.position', [0, 1], [1, 0, 1, 2, 0, 2]);
    stripRootTravel(new THREE.AnimationClip('walk', 1, [hips, other]), 'Hips');
    expect([...hips.values]).toEqual([1, expect.closeTo(0.9), 2, 1, expect.closeTo(1.1), 2]);
    expect([...other.values]).toEqual([1, 0, 1, 2, 0, 2]);
  });
});

describe('boneRotation', () => {
  it('mirrors X and Z rotation for VRM 0.x only', () => {
    const v1 = boneRotation('1', 0.5, 0.2, 0.1, new THREE.Quaternion());
    const v0 = boneRotation('0', 0.5, 0.2, 0.1, new THREE.Quaternion());
    const expected = new THREE.Quaternion().setFromEuler(new THREE.Euler(-0.5, 0.2, -0.1));
    expect(v0.angleTo(expected)).toBeLessThan(1e-6);
    expect(v1.angleTo(expected)).toBeGreaterThan(0.1);
  });
});
