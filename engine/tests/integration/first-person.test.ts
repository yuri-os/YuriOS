import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { VrmLibrary, type VrmBody } from '@yuri3d/adapter-character-vrm';
import { FIRST_PERSON_ONLY_LAYER, THIRD_PERSON_ONLY_LAYER } from '@yuri3d/adapter-three';
import type { AssetManifest } from '@yuri3d/schema';
import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { FIXTURE_ORIGIN, installBrowserStubs } from '../support/feet.ts';

const PROJECT = resolve(import.meta.dirname, '../../examples/m0-fixture');

/** The layers `ThreeStage` gives its camera in each mode. */
function cameraLayers(firstPerson: boolean): THREE.Layers {
  const layers = new THREE.Layers();
  layers.enable(firstPerson ? FIRST_PERSON_ONLY_LAYER : THIRD_PERSON_ONLY_LAYER);
  return layers;
}

/**
 * Counts head triangles the renderer would draw, using the same tests as its colour and shadow passes.
 * Skips meshes the model's author marked as always visible: Seed-san's clothing has a few triangles
 * weighted to the head, and the author chose to keep them.
 */
function headTriangles(body: VrmBody, camera: THREE.Layers): { drawn: number; shadow: number } {
  const headBones = new Set<THREE.Object3D>();
  body.vrm.humanoid.getRawBoneNode('head')!.traverse((bone) => headBones.add(bone));
  const alwaysVisible = new Set<THREE.Object3D>();
  for (const annotation of body.vrm.firstPerson!.meshAnnotations) {
    if (annotation.type === 'both') annotation.meshes.forEach((node) => node.traverse((child) => alwaysVisible.add(child)));
  }
  const count = { drawn: 0, shadow: 0 };
  const visit = (object: THREE.Object3D) => {
    if (!object.visible) return;
    const mesh = object as THREE.SkinnedMesh;
    if (mesh.isSkinnedMesh && mesh.layers.test(camera) && !alwaysVisible.has(mesh)) {
      const material = mesh.material as THREE.Material & { colorWrite?: boolean };
      const skinIndex = mesh.geometry.getAttribute('skinIndex');
      const skinWeight = mesh.geometry.getAttribute('skinWeight');
      const onHead = (vertex: number) => {
        for (let k = 0; k < 4; k++) {
          if (skinWeight.getComponent(vertex, k) > 0 && headBones.has(mesh.skeleton.bones[skinIndex.getComponent(vertex, k)]!)) return true;
        }
        return false;
      };
      const index = mesh.geometry.getIndex()!;
      let triangles = 0;
      for (let i = 0; i < index.count; i += 3) {
        if (onHead(index.getX(i)) || onHead(index.getX(i + 1)) || onHead(index.getX(i + 2))) triangles++;
      }
      if (material.colorWrite !== false) count.drawn += triangles;
      if (mesh.castShadow) count.shadow += triangles;
    }
    object.children.forEach(visit);
  };
  visit(body.root);
  return count;
}

async function loadBody(library: VrmLibrary, manifest: AssetManifest, assetId: string, actorId: string): Promise<VrmBody> {
  const entry = manifest.assets.find((asset) => asset.id === assetId)!;
  return library.load({ url: `${FIXTURE_ORIGIN}${entry.uri}`, actorId, footOffset: entry.character!.footOffset });
}

describe.each(['vrm.victoria', 'vrm.darkness', 'vrm.vita', 'vrm.seed-san', 'vrm.avatar-sample-d'])('%s under the first-person camera', (assetId) => {
  it('hides the head only on the body the camera is looking out of', async () => {
    installBrowserStubs(PROJECT);
    const manifest = JSON.parse(await readFile(resolve(PROJECT, 'assets/manifest.json'), 'utf8')) as AssetManifest;
    const library = new VrmLibrary();
    const body = await loadBody(library, manifest, assetId, 'first');
    const other = await loadBody(library, manifest, 'vrm.vita', 'second');
    const firstPerson = cameraLayers(true);
    const thirdPerson = cameraLayers(false);
    const prepare = (target: VrmBody) => expect(target.enableFirstPerson(FIRST_PERSON_ONLY_LAYER, THIRD_PERSON_ONLY_LAYER)).toBe(true);

    // The headless copies are skinned by their originals' skeletons, not copies of them: three.js
    // computes bone matrices once a frame per skeleton object.
    const skeletons = (target: VrmBody) => new Set(target.root.getObjectsByProperty('isSkinnedMesh', true).map((mesh) => (mesh as THREE.SkinnedMesh).skeleton));
    const skeletonsBefore = skeletons(body);
    prepare(body);
    expect(skeletons(body)).toEqual(skeletonsBefore);
    const whole = headTriangles(body, thirdPerson);
    expect(whole.drawn).toBeGreaterThan(0);
    expect(whole.shadow).toBe(whole.drawn);

    // Preparing a body changes nothing until the camera is inside it.
    expect(headTriangles(body, firstPerson)).toEqual(whole);

    // Looking out of this body: no head in view, but its shadow keeps one.
    body.setFirstPersonActive(true);
    expect(headTriangles(body, firstPerson)).toEqual({ drawn: 0, shadow: whole.drawn });
    expect(headTriangles(body, thirdPerson).drawn).toBe(whole.drawn);

    // Tab moves the camera to another actor, and the first one is seen from outside.
    body.setFirstPersonActive(false);
    prepare(other);
    other.setFirstPersonActive(true);
    expect(headTriangles(body, firstPerson)).toEqual(whole);
    expect(headTriangles(other, firstPerson).drawn).toBe(0);

    // Tab back again.
    other.setFirstPersonActive(false);
    body.setFirstPersonActive(true);
    expect(headTriangles(body, firstPerson)).toEqual({ drawn: 0, shadow: whole.drawn });
    expect(headTriangles(other, firstPerson).drawn).toBeGreaterThan(0);

    // Leaving first person returns the normal camera's whole view.
    body.setFirstPersonActive(false);
    expect(headTriangles(body, thirdPerson)).toEqual(whole);

    body.dispose();
    other.dispose();
  }, 60_000);
});
