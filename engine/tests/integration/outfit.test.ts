import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { VrmLibrary, partOf, type VrmBody } from '@yuri3d/adapter-character-vrm';
import { modelMaterials, partGroups, type AssetManifest, type PartGroup } from '@yuri3d/schema';
import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { FIXTURE_ORIGIN, installBrowserStubs } from '../support/feet.ts';

const PROJECT = resolve(import.meta.dirname, '../../examples/m0-fixture');

const manifest = async () => JSON.parse(await readFile(resolve(PROJECT, 'assets/manifest.json'), 'utf8')) as AssetManifest;
const urlOf = (entries: AssetManifest, id: string) => `${FIXTURE_ORIGIN}${entries.assets.find((asset) => asset.id === id)!.uri}`;
const groupsOf = async (entries: AssetManifest, id: string): Promise<PartGroup[]> => partGroups(modelMaterials(await readFile(resolve(PROJECT, entries.assets.find((asset) => asset.id === id)!.uri))));
const group = (groups: PartGroup[], id: string) => groups.find((candidate) => candidate.id === id)!;

const parts = (body: VrmBody) => {
  const found: string[] = [];
  body.root.traverse((object) => {
    if ((object as THREE.Mesh).isMesh && object.parent) found.push(partOf(object as THREE.Mesh));
  });
  return found;
};

/** Where a part's vertices are drawn now, in world space, as the GPU would skin them. */
function drawnBounds(body: VrmBody, name: string): THREE.Box3 {
  body.root.updateMatrixWorld(true);
  const box = new THREE.Box3();
  const point = new THREE.Vector3();
  body.root.traverse((object) => {
    const mesh = object as THREE.SkinnedMesh;
    if (!mesh.isSkinnedMesh || mesh.name !== name) return;
    mesh.skeleton.update();
    const positions = mesh.geometry.getAttribute('position');
    for (let i = 0; i < positions.count; i += 7) {
      mesh.applyBoneTransform(i, point.fromBufferAttribute(positions, i));
      box.expandByPoint(point.applyMatrix4(mesh.matrixWorld));
    }
  });
  return box;
}

describe('parts of a character model', () => {
  it('names VRoid garments, hair and the body, and groups other models by their materials', async () => {
    const entries = await manifest();
    const victoria = await groupsOf(entries, 'vrm.victoria');
    expect(victoria.map((part) => [part.id, part.label, part.kind])).toEqual([
      ['body', 'Body and face', 'body'],
      ['Tops-002_01', 'Top', 'clothing'],
      ['Shoes-002_01', 'Shoes', 'clothing'],
      ['hair-back', 'Back hair', 'hair'],
      ['hair', 'Hair', 'hair'],
    ]);
    const sample = await groupsOf(entries, 'vrm.avatar-sample-d');
    expect(group(sample, 'Tops-002_03').parts).toHaveLength(5);
    expect(group(sample, 'Accessory-FoxTail').label).toBe('Fox Tail');
    expect(group(await groupsOf(entries, 'vrm.seed-san'), 'backpack').parts).toEqual(['backpack_metal', 'backpack_nm', 'backpack_plastic']);
  });
});

describe('outfits on a loaded character', () => {
  it('takes parts off and puts another model\'s parts on, fitted to this skeleton', async () => {
    installBrowserStubs(PROJECT);
    // Images that remember being let go, so a borrowed part cannot lose its textures.
    (globalThis as unknown as { createImageBitmap: unknown }).createImageBitmap = async () => ({ width: 1, height: 1, closed: false, close() { this.closed = true; } });
    const entries = await manifest();
    const library = new VrmLibrary();
    const own = await groupsOf(entries, 'vrm.victoria');
    const sample = await groupsOf(entries, 'vrm.avatar-sample-d');
    const shoes = group(sample, 'Shoes-008_01').parts;
    const top = group(sample, 'Tops-002_03').parts;
    const plain = await library.load({ url: urlOf(entries, 'vrm.victoria'), actorId: 'plain' });
    const plainSkin = plain.root.getObjectsByProperty('isSkinnedMesh', true).find((mesh) => partOf(mesh as THREE.Mesh) === 'F00_002_02_Body_00_SKIN') as THREE.Mesh;
    const fullSkinIndices = plainSkin.geometry.getIndex()!.count;
    plain.dispose();
    const body = await library.load({
      url: urlOf(entries, 'vrm.victoria'),
      actorId: 'player',
      footOffset: entries.assets.find((asset) => asset.id === 'vrm.victoria')!.character!.footOffset,
      outfit: { hide: [...group(own, 'Shoes-002_01').parts, 'no such part'], wear: [{ url: urlOf(entries, 'vrm.avatar-sample-d'), parts: [...shoes, ...top] }] },
    });
    // Her skin under the borrowed top is not drawn, so it cannot show through it.
    const skin = (body.root.getObjectByName('Body') ?? body.root).getObjectsByProperty('isSkinnedMesh', true).find((mesh) => partOf(mesh as THREE.Mesh) === 'F00_002_02_Body_00_SKIN') as THREE.Mesh;
    expect(skin.geometry.getIndex()!.count).toBeLessThan(fullSkinIndices);
    const drawn = parts(body);
    expect(drawn).not.toContain('F00_002_01_Shoes_01_CLOTH');
    expect(drawn).toContain('F00_002_01_Tops_01_CLOTH');
    expect(drawn).toEqual(expect.arrayContaining([...shoes, ...top]));
    expect(body.capabilities.diagnostics).toContain("outfit: player's model has no part no such part to take off");

    // Parts skinned to the same bones of the other model share one skeleton.
    const worn = body.root.getObjectsByProperty('isSkinnedMesh', true).filter((mesh) => mesh.name.startsWith('worn ')) as THREE.SkinnedMesh[];
    expect(worn.length).toBeGreaterThan(1);
    expect(new Set(worn.map((mesh) => mesh.skeleton)).size).toBeLessThan(worn.length);

    // Standing still, the borrowed shoes are on the ground under her feet and the top is on her chest.
    body.update({ position: [0, 0, 0], yaw: 0, speed: 0, mode: 'idle' }, 0);
    const shoeBox = drawnBounds(body, `worn ${shoes[0]}`);
    const hips = body.vrm.humanoid.getRawBoneNode('hips')!.getWorldPosition(new THREE.Vector3());
    expect(shoeBox.min.y).toBeGreaterThan(-0.05);
    expect(shoeBox.max.y).toBeLessThan(0.25);
    const chest = body.vrm.humanoid.getRawBoneNode('chest')!.getWorldPosition(new THREE.Vector3());
    const shirt = new THREE.Box3();
    for (const part of top) shirt.union(drawnBounds(body, `worn ${part}`));
    expect(shirt.min.y).toBeLessThan(chest.y);
    expect(shirt.max.y).toBeGreaterThan(chest.y);
    expect(shirt.min.y).toBeGreaterThan(hips.y - 0.6);
    expect(Math.abs((shirt.min.x + shirt.max.x) / 2 - hips.x)).toBeLessThan(0.05);

    // A borrowed shoe goes where her foot goes.
    const before = drawnBounds(body, `worn ${shoes[0]}`).getCenter(new THREE.Vector3());
    body.vrm.humanoid.getRawBoneNode('leftUpperLeg')!.rotateX(-0.8);
    body.vrm.humanoid.getRawBoneNode('rightUpperLeg')!.rotateX(-0.8);
    const after = drawnBounds(body, `worn ${shoes[0]}`).getCenter(new THREE.Vector3());
    expect(after.distanceTo(before)).toBeGreaterThan(0.2);

    // The borrowed top still has its textures. The other model is parsed once for the next outfit
    // tried, and its textures go when nothing wears them and it is no longer kept.
    const imagesOf = (wearer: typeof body) => {
      const images: { closed: boolean }[] = [];
      wearer.root.traverse((object) => {
        const mesh = object as THREE.Mesh;
        if (!mesh.isMesh || !mesh.name.startsWith('worn ')) return;
        for (const material of [mesh.material].flat()) {
          const image = (material as THREE.Material & { map?: THREE.Texture | null }).map?.image as { closed: boolean } | undefined;
          if (image) images.push(image);
        }
      });
      return images;
    };
    const borrowedImages = imagesOf(body);
    expect(borrowedImages.length).toBeGreaterThan(0);
    expect(borrowedImages.every((image) => !image.closed)).toBe(true);
    const again = await library.load({ url: urlOf(entries, 'vrm.victoria'), actorId: 'again', outfit: { wear: [{ url: urlOf(entries, 'vrm.avatar-sample-d'), parts: top }] } });
    expect(library.donorCount).toBe(1);
    expect(imagesOf(again).every((image) => borrowedImages.includes(image))).toBe(true);
    body.dispose();
    library.forgetDonors();
    await Promise.resolve();
    expect(library.donorCount).toBe(0);
    // Still worn by the second body.
    expect(imagesOf(again).every((image) => !image.closed)).toBe(true);
    again.dispose();
    expect(library.textureSetCount).toBe(0);
    expect(borrowedImages.every((image) => image.closed)).toBe(true);
  });

  it('says so when another model cannot be read, and still loads the character', async () => {
    installBrowserStubs(PROJECT);
    const entries = await manifest();
    const body = await new VrmLibrary().load({ url: urlOf(entries, 'vrm.vita'), actorId: 'npc', outfit: { wear: [{ url: `${FIXTURE_ORIGIN}assets/runtime/missing.vrm`, parts: ['x'] }] } });
    expect(body.capabilities.diagnostics.some((line) => line.startsWith('outfit: could not put on parts of'))).toBe(true);
    body.dispose();
  });
});
