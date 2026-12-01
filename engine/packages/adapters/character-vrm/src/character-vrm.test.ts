import { VRM } from '@pixiv/three-vrm';
import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { EXPRESSION_PALETTE, VrmBody, boneRotation, mergePrimitives, shareCopiedSkeletons, stripRootTravel } from './index.ts';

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

describe('VrmBody §4 presentation extensions (SPEC §40.7)', () => {
  function makeStubBody(): { body: VrmBody; values: Map<string, number>; head: THREE.Object3D; mat: THREE.MeshStandardMaterial } {
    const scene = new THREE.Group();
    const mat = new THREE.MeshStandardMaterial({ color: '#ffffff' });
    mat.name = 'HairMat';
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(0.2, 0.2, 0.2), mat);
    scene.add(mesh);
    const head = new THREE.Object3D();
    const values = new Map<string, number>([
      ['happy', 0], ['sad', 0], ['angry', 0], ['surprised', 0], ['neutral', 0], ['relaxed', 0],
      ['ee', 0], ['oh', 0], ['aa', 0], ['blink', 0],
    ]);
    const fakeVrm = {
      meta: { metaVersion: '1' },
      scene,
      humanoid: {
        getNormalizedBoneNode: (name: string) => (name === 'head' ? head : null),
        normalizedRestPose: {},
        update: () => undefined,
      },
      expressionManager: {
        expressions: [...values.keys()].map((expressionName) => ({ expressionName })),
        getValue: (k: string) => values.get(k) ?? 0,
        setValue: (k: string, v: number) => { values.set(k, v); },
        update: () => undefined,
      },
      lookAt: { target: undefined as THREE.Object3D | undefined, update: () => undefined },
      nodeConstraintManager: { update: () => undefined },
      springBoneManager: { joints: new Set(), reset: () => undefined },
      update: () => undefined,
    } as unknown as VRM;

    const body = new VrmBody(
      fakeVrm,
      { idle: null, walk: null, run: null, interact: null },
      { url: '/api/bodies/vrm/test.vrm', actorId: 'yuri' },
      () => undefined,
    );
    return { body, values, head, mat };
  }

  it('realises the full §3.4 / §4 palette without touching aa or blink', () => {
    for (const name of ['happy', 'sad', 'angry', 'surprised', 'neutral', 'relaxed', 'shy', 'thinking', 'playful', 'tender']) {
      expect(EXPRESSION_PALETTE[name]).toBeDefined();
    }
    const { body, values } = makeStubBody();
    body.setAudioLevelSource({ level: () => 0.8 });
    body.setExpression('tender', 1.0, 0);
    for (let i = 0; i < 40; i++) {
      body.update({ position: [0, 0, 0], yaw: 0, speed: 0, mode: 'idle' }, 0.03);
    }
    expect(values.get('relaxed')).toBeCloseTo(0.6, 1);
    expect(values.get('happy')).toBeCloseTo(0.25, 1);
    expect(values.get('aa') ?? 0).toBeGreaterThan(0.5);
    body.dispose();
  });

  it('applies bone overrides, material color tints, and scripted mouth via applyPresentation', () => {
    const { body, values, head, mat } = makeStubBody();
    body.applyPresentation({
      seq: 1,
      bones: { head: [15, 20, 0] },
      materialColors: { HairMat: '#ff3366' },
      mouth: 0.65,
      expressionRaw: { ee: 0.4 },
    });
    body.update({ position: [0, 0, 0], yaw: 0, speed: 0, mode: 'idle' }, 0.1);
    expect(head.quaternion.angleTo(new THREE.Quaternion())).toBeGreaterThan(0.1);
    expect(`#${mat.color.getHexString()}`).toBe('#ff3366');
    expect(values.get('ee')).toBeCloseTo(0.4, 2);
    expect(values.get('aa') ?? 0).toBeGreaterThan(0.4);

    body.resetBoneOverride('head');
    body.update({ position: [0, 0, 0], yaw: 0, speed: 0, mode: 'idle' }, 0.05);
    expect(head.quaternion.angleTo(new THREE.Quaternion())).toBeCloseTo(0, 4);
    body.dispose();
  });
});

describe('shareCopiedSkeletons', () => {
  const skinned = (skeleton: THREE.Skeleton) => {
    const mesh = new THREE.SkinnedMesh(new THREE.BufferGeometry(), new THREE.MeshBasicMaterial());
    mesh.bind(skeleton, new THREE.Matrix4());
    return mesh;
  };

  it('points copies made the way three-vrm makes headless meshes at their source skeleton', () => {
    const bones = [new THREE.Bone(), new THREE.Bone()];
    bones[0]!.add(bones[1]!);
    const source = skinned(new THREE.Skeleton(bones));
    // As VRMFirstPerson._createErasedMesh binds a copy: new skeleton, same bones and inverse array.
    const copy = skinned(new THREE.Skeleton(source.skeleton.bones, source.skeleton.boneInverses));
    const unrelated = skinned(new THREE.Skeleton([new THREE.Bone()]));
    // Same inverses but different bones is not a copy, and is left alone.
    const rebound = skinned(new THREE.Skeleton([bones[1]!, bones[0]!], source.skeleton.boneInverses));
    const unrelatedSkeleton = unrelated.skeleton;
    const reboundSkeleton = rebound.skeleton;

    expect(shareCopiedSkeletons([source], [copy, unrelated, rebound])).toBe(1);
    expect(copy.skeleton).toBe(source.skeleton);
    expect(unrelated.skeleton).toBe(unrelatedSkeleton);
    expect(rebound.skeleton).toBe(reboundSkeleton);
    // Sharing again changes nothing.
    expect(shareCopiedSkeletons([source], [copy])).toBe(0);
  });
});
