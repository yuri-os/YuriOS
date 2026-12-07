import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { copyFixture } from '../support/fixture.ts';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { VRMLoaderPlugin, VRMUtils, type VRM } from '@pixiv/three-vrm';
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { afterEach, describe, expect, it } from 'vitest';
import { ClipPlayer, FACE_SHAPES, GESTURES, LOOK_DEFAULTS, Performer, REACTIONS, applySprings, boneDegrees, piecesFor, wrapPatchFits } from '@yuri3d/adapter-companion';
import { CharacterError, CharacterStore, validateProject } from '@yuri3d/authoring';
import { loadProject } from '@yuri3d/runtime/node';
import { Character, CompanionCommand, validate, type AssetManifest, type CharacterAnimation, type CompanionEvent } from '@yuri3d/schema';
import { CompanionRelay, characterOperations, checkedCommand } from '@yuri3d/world-host';
import { VrmLibrary } from '@yuri3d/adapter-character-vrm';
import { dressBody } from '@yuri3d/adapter-companion';
import { duplicateAnimation, keyAt, newAnimation, setBone, setDuration, setFace, setKeyTime, setPose, withKey, withoutKey } from '../../apps/preview/src/studio/animation-model.ts';
import { FIXTURE_ORIGIN, installBrowserStubs } from '../support/feet.ts';

const PROJECT = resolve(import.meta.dirname, '../../examples/m0-fixture');
const cleanups: (() => Promise<void> | void)[] = [];
afterEach(async () => {
  for (const cleanup of cleanups.splice(0).reverse()) await cleanup();
});

const manifest = JSON.parse(await readFile(resolve(PROJECT, 'assets/manifest.json'), 'utf8')) as AssetManifest;
const character = async (id: string) => JSON.parse(await readFile(resolve(PROJECT, 'characters', id, 'character.json'), 'utf8')) as Character;

/** A model as the studio loads it, with no textures and no renderer. */
async function loadVrm(asset: string): Promise<VRM> {
  const loader = new GLTFLoader();
  loader.register((parser) => new VRMLoaderPlugin(parser));
  loader.register(() => ({ name: 'HeadlessTextures', loadTexture: () => Promise.resolve(new THREE.Texture()) }) as never);
  const bytes = await readFile(resolve(PROJECT, manifest.assets.find((entry) => entry.id === asset)!.uri));
  const gltf = await loader.parseAsync(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength) as ArrayBuffer, '');
  const vrm = gltf.userData['vrm'] as VRM;
  VRMUtils.removeUnnecessaryVertices(gltf.scene);
  VRMUtils.rotateVRM0(vrm);
  const root = new THREE.Group();
  root.add(vrm.scene);
  root.updateMatrixWorld(true);
  return vrm;
}

const stage = async (id: string) => {
  const definition = await character(id);
  const vrm = await loadVrm(definition.model.asset);
  const performer = new Performer({ vrm, character: definition, test: true });
  const locomotion = { phase: 0, amount: 0, speed: 1 };
  const run = (seconds: number, each?: () => void) => {
    for (let i = 0; i < Math.round(seconds * 60); i++) {
      performer.update(1 / 60, locomotion);
      each?.();
    }
  };
  return { definition, vrm, performer, run, locomotion };
};
const finite = (vrm: VRM) => {
  vrm.scene.updateMatrixWorld(true);
  let ok = true;
  vrm.scene.traverse((o) => { if ((o as THREE.Bone).isBone && !o.matrixWorld.elements.every(Number.isFinite)) ok = false; });
  return ok;
};

describe('every character of the project performs', () => {
  const ids = ['yuri', 'victoria', 'darkness', 'vita', 'seed-san', 'avatar-sample-d'];
  it.each(ids)('%s: definition is valid and the companion layer runs on its model', async (id) => {
    const { definition, vrm, performer, run, locomotion } = await stage(id);
    expect(validate(Character, definition).ok).toBe(true);
    run(1);
    // speech opens the mouth, whatever the model calls its mouth shapes
    let open = 0;
    expect(performer.command({ type: 'say', text: 'Hello! My big blue bubble pops.' })).toEqual({ ok: true });
    run(2, () => { open = Math.max(open, performer.companion.face.mouthOpen); });
    expect(open).toBeGreaterThan(0.2);
    // a face that the rig can drive: brows, eyes and the five vowels at least
    const driven = FACE_SHAPES.filter((shape) => performer.companion.face.names.includes(shape));
    expect(driven).toEqual(expect.arrayContaining(['EYE_Close', 'MTH_A', 'MTH_I', 'MTH_U', 'MTH_E', 'MTH_O', 'BRW_Angry', 'MTH_Fun']));
    for (const name of Object.keys(REACTIONS)) {
      performer.command({ type: 'react', name });
      run(0.4);
    }
    locomotion.amount = 1;
    run(1, () => { locomotion.phase += 0.1; });
    expect(finite(vrm)).toBe(true);
  }, 60_000);

  it('an older VRoid model gets the shapes it lacks from the ones it has, and a mapped model from its map', async () => {
    const victoria = await stage('victoria');
    expect(victoria.performer.companion.face.native).toBeGreaterThan(30);
    expect(victoria.performer.companion.face.names).toContain('EYE_Fun');
    const seed = await stage('seed-san');
    expect(seed.performer.companion.face.native).toBe(0);
    seed.performer.command({ type: 'emotion', emotion: { angry: 1 } });
    seed.run(1.5);
    let brow = 0;
    seed.vrm.scene.traverse((o) => {
      const mesh = o as THREE.Mesh;
      const index = mesh.morphTargetDictionary?.['eye_brow_down'];
      if (index !== undefined) brow = Math.max(brow, mesh.morphTargetInfluences![index]!);
    });
    expect(brow).toBeGreaterThan(0.5);
  }, 60_000);
});

describe('Yuri in the engine', () => {
  it('has her pieces, spring groups and saved look, and gives the same definition back', async () => {
    const { definition, performer, run } = await stage('yuri');
    expect(performer.wardrobe.list().map((piece) => piece.id)).toEqual(['top', 'shorts', 'belt', 'boots', 'strap', 'tail', 'ears']);
    expect(performer.springGroups).toEqual(expect.arrayContaining(['bust', 'hair', 'tail', 'ears']));
    expect(performer.look.S.shadeColor).toBe('#ec9f8e');
    expect(performer.look.skins.length).toBe(2);
    expect(wrapPatchFits()).toBe(true);
    const saved = performer.definition();
    expect(saved.look).toEqual(definition.look);
    expect(saved.outfit).toEqual({});
    expect(saved.physics).toEqual({});
    // taking the top off is saved as the piece and as the materials a world scene hides
    expect(performer.command({ type: 'outfit', piece: 'top', on: false })).toEqual({ ok: true });
    run(1.2);
    const off = performer.definition().outfit!;
    expect(off.off).toEqual(['top']);
    expect(off.hide!.length).toBeGreaterThan(0);
    performer.setSpring('bust', { stiffness: 2, gravity: 0.1 });
    expect(performer.definition().physics).toEqual({ bust: { stiffness: 2, gravity: 0.1 } });
    // and a definition puts all of it back on a fresh body
    const again = new Performer({ vrm: await loadVrm(definition.model.asset), character: { ...definition, ...performer.definition() }, test: true });
    expect(again.wardrobe.isOn('top')).toBe(false);
    expect(again.wardrobe.springInfo('bust')!.set.stiffness).toBe(2);
  }, 60_000);

  it('the look with no changes is the model as built', async () => {
    const { definition } = await stage('yuri');
    const vrm = await loadVrm(definition.model.asset);
    const skin = () => {
      const out: unknown[] = [];
      vrm.scene.traverse((o) => {
        for (const m of [(o as THREE.Mesh).material].flat()) if (m && /_SKIN/.test(m.name)) out.push([m.name, (m as never as { shadingToonyFactor: number }).shadingToonyFactor, (m as never as { shadeColorFactor: THREE.Color }).shadeColorFactor?.getHexString()]);
      });
      return out;
    };
    const built = skin();
    const performer = new Performer({ vrm, test: true });
    expect(performer.look.changed()).toEqual({});
    expect(skin()).toEqual(built);
    performer.look.set({ shadeColor: '#112233', soft: 0.9 });
    expect(skin()).not.toEqual(built);
    performer.look.set({ ...LOOK_DEFAULTS });
    expect(skin()).toEqual(built);
  }, 60_000);

  it('refuses a command it does not know by naming what there is, and reports what finished', async () => {
    const { performer, run } = await stage('yuri');
    const events: CompanionEvent[] = [];
    performer.on((event) => events.push(event));
    const refused = performer.command({ type: 'react', name: 'somersault' });
    expect(refused.ok).toBe(false);
    expect(!refused.ok && refused.reason).toContain('wave');
    expect(performer.command({ type: 'gesture', name: Object.keys(GESTURES)[0]!, side: 'both' })).toEqual({ ok: true });
    expect(performer.command({ type: 'react', name: 'nod' })).toEqual({ ok: true });
    expect(performer.command({ type: 'say', text: 'Hi.', visemes: [{ t: 0, v: 'aa', d: 0.2 }, { t: 0.2, v: 'ih', d: 0.2 }] })).toEqual({ ok: true });
    run(3);
    expect(events).toContainEqual({ type: 'rejected', command: 'react', reason: expect.stringContaining('wave') });
    expect(events).toContainEqual({ type: 'reactionend', name: 'nod', finished: true });
    expect(events).toContainEqual({ type: 'speechend', interrupted: false });
    expect(() => checkedCommand({ type: 'fly' })).toThrow(/Not a companion command/);
    expect(validate(CompanionCommand, { type: 'context', music: { bpm: 112, energy: 0.5 } }).ok).toBe(true);
  }, 60_000);
});

describe('custom animations', () => {
  const nodAside: CharacterAnimation = { id: 'aside', name: 'Aside', duration: 1, fade: 0.1, additive: false, keys: [{ t: 0, bones: { head: [0, 0, 0] } }, { t: 0.5, bones: { head: [0, 40, 0] }, face: { MTH_A: 0.5 } }, { t: 1, bones: { head: [0, 0, 0] } }] };

  it('plays keys over the pose, reports its end, and reads the same on VRM 0 and VRM 1', async () => {
    for (const id of ['yuri', 'avatar-sample-d']) {
      const { vrm, performer } = await stage(id);
      const ended: [string, boolean][] = [];
      performer.setAnimations([nodAside]);
      performer.clips.onEnd = (name, finished) => ended.push([name, finished]);
      expect(performer.command({ type: 'animation', name: 'aside' })).toEqual({ ok: true });
      let turned = 0;
      let mouth = 0;
      for (let i = 0; i < 90; i++) {
        performer.companion.update(1 / 60, { phase: 0, amount: 0 });
        const before = boneDegrees(vrm, 'head')![1];
        performer.clips.update(1 / 60);
        turned = Math.max(turned, Math.abs(boneDegrees(vrm, 'head')![1] - before));
        performer.finish(1 / 60);
        mouth = Math.max(mouth, performer.companion.face.value['MTH_A'] ?? 0);
      }
      expect(turned).toBeGreaterThan(25);
      expect(mouth).toBeGreaterThan(0.2);
      expect(ended).toEqual([['aside', true]]);
      expect(performer.command({ type: 'animation', name: 'missing' }).ok).toBe(false);
    }
  }, 60_000);

  it('a captured pose plays back as the pose it was captured from', async () => {
    const vrm = await loadVrm('vrm.victoria');
    const arm = vrm.humanoid.getNormalizedBoneNode('leftUpperArm')!;
    arm.quaternion.setFromEuler(new THREE.Euler(0.3, -0.2, 0.9));
    const wanted = arm.quaternion.clone();
    const degrees = boneDegrees(vrm, 'leftUpperArm')!;
    arm.quaternion.identity();
    new ClipPlayer(vrm).preview({ id: 'pose', name: 'Pose', duration: 1, additive: false, keys: [{ t: 0, bones: { leftUpperArm: degrees } }] }, 0);
    expect(arm.quaternion.angleTo(wanted)).toBeLessThan(0.01);
  }, 60_000);
});

describe('pieces and springs of a model with no definition', () => {
  it('finds a VRoid model\'s clothes by material and its spring groups by bone name', async () => {
    const vrm = await loadVrm('vrm.victoria');
    const pieces = piecesFor(vrm);
    expect(Object.keys(pieces).length).toBeGreaterThan(1);
    expect(Object.values(pieces).every((piece) => piece.materials?.length)).toBe(true);
    const performer = new Performer({ vrm, test: true });
    expect(performer.wardrobe.list().length).toBe(Object.keys(pieces).length);
    expect(performer.springGroups).toContain('hair');
    const first = performer.wardrobe.list()[0]!;
    performer.wardrobe.set(first.id, false, { animate: false });
    expect(performer.definition().outfit!.off).toEqual([first.id]);
  }, 60_000);

  it('applies spring settings to a body someone else animates', async () => {
    const vrm = await loadVrm('vrm.victoria');
    const hair = [...vrm.springBoneManager!.joints].filter((joint) => /_Sec_Hair|HairJoint/.test(joint.bone.name));
    const before = hair.map((joint) => joint.settings.stiffness);
    const changed = applySprings(vrm, { ...(await character('victoria')), physics: { hair: { stiffness: 2 } } });
    expect(changed).toBe(hair.length);
    expect(hair.map((joint) => joint.settings.stiffness)).toEqual(before.map((value) => value * 2));
  }, 60_000);
});

describe('the character store', () => {
  async function project() {
    const dir = await mkdtemp(join(tmpdir(), 'yuri3d-characters-'));
    cleanups.push(() => rm(dir, { recursive: true, force: true }));
    await mkdir(join(dir, 'assets'), { recursive: true });
    await mkdir(join(dir, 'scenes'), { recursive: true });
    await writeFile(join(dir, 'project.json'), JSON.stringify({ schemaVersion: 1, id: 'p', name: 'P', entryScene: 'main', scenes: { main: 'scenes/main.scene.json' }, assetManifest: 'assets/manifest.json' }));
    await writeFile(join(dir, 'assets/manifest.json'), JSON.stringify({ assets: [{ id: 'vrm.one', kind: 'vrm' }, { id: 'vrm.two', kind: 'vrm' }, { id: 'prop.box', kind: 'glb' }] }));
    const scene = (characterId?: string) => writeFile(join(dir, 'scenes/main.scene.json'), JSON.stringify({ entities: [{ id: 'player', components: { avatar: { asset: 'vrm.one', ...(characterId ? { character: characterId } : {}) } } }] }));
    await scene();
    let clock = Date.parse('2026-11-13T10:00:00.000Z');
    return { dir, scene, store: new CharacterStore({ projectDir: dir, now: () => new Date(clock += 1000) }) };
  }
  const code = async (run: Promise<unknown>) => run.then(() => 'ok', (error: unknown) => (error instanceof CharacterError ? error.code : String(error)));

  it('creates, saves, versions, restores, clones, deletes and puts back', async () => {
    const { store, scene } = await project();
    expect(await code(store.create({ name: 'Box', asset: 'prop.box' }))).toBe('NOT_A_CHARACTER_MODEL');
    const made = await store.create({ name: 'Mia Rose', asset: 'vrm.one' });
    expect(made).toMatchObject({ id: 'mia-rose', version: 0, model: { asset: 'vrm.one' } });
    expect((await store.create({ name: 'Mia Rose', asset: 'vrm.one' })).id).toBe('mia-rose-2');

    await store.save({ ...made, look: { preset: 'warm', set: { soft: 0.5 } }, version: 99 });
    expect((await store.get('mia-rose')).version).toBe(0); // the store keeps the version, not the page
    const v1 = await store.saveVersion('mia-rose', 'first');
    expect(v1).toMatchObject({ version: 1, note: 'first' });
    // a new model is a change like any other, kept as the next version
    await store.save({ ...(await store.get('mia-rose')), model: { asset: 'vrm.two' }, look: { set: {} } });
    expect(await code(store.save({ ...(await store.get('mia-rose')), model: { asset: 'vrm.three' } }))).toBe('NOT_A_CHARACTER_MODEL');
    await store.saveVersion('mia-rose');
    expect((await store.list()).find((entry) => entry.id === 'mia-rose')).toMatchObject({ asset: 'vrm.two', version: 2, versions: [{ version: 1, note: 'first', asset: 'vrm.one' }, { version: 2, asset: 'vrm.two' }] });

    const back = await store.restoreVersion('mia-rose', 1);
    expect(back).toMatchObject({ version: 1, model: { asset: 'vrm.one' }, look: { preset: 'warm' } });
    expect(await code(store.restoreVersion('mia-rose', 7))).toBe('NO_VERSION');

    const copy = await store.clone('mia-rose', { name: 'Mia in winter', version: 2 });
    expect(copy).toMatchObject({ id: 'mia-in-winter', version: 0, parent: { id: 'mia-rose', version: 2 }, model: { asset: 'vrm.two' } });
    expect(await code(store.clone('mia-rose', { name: 'x', id: 'mia-rose' }))).toBe('CHARACTER_EXISTS');
    expect(await code(store.save({ ...copy, animations: [{ id: 'a', name: 'A', duration: 1, keys: [{ t: 0 }] }, { id: 'a', name: 'B', duration: 1, keys: [{ t: 0 }] }] }))).toBe('DUPLICATE_ANIMATION');

    await scene('mia-rose');
    expect((await store.list()).find((entry) => entry.id === 'mia-rose')!.usedBy).toEqual(['main']);
    expect(await code(store.remove('mia-rose'))).toBe('CHARACTER_IN_USE');
    await scene();
    const gone = await store.remove('mia-rose');
    expect((await store.list()).map((entry) => entry.id)).toEqual(['mia-in-winter', 'mia-rose-2']);
    expect(await store.deleted()).toMatchObject([{ id: 'mia-rose', name: 'Mia Rose', entry: gone.entry }]);
    expect((await store.restore(gone.entry)).id).toBe('mia-rose');
    expect((await store.list()).find((entry) => entry.id === 'mia-rose')!.versions.length).toBe(2);
    expect(await code(store.get('../project'))).toBe('BAD_ID');
  });

  it('serves the same operations to the page and the bridge, and relays commands to a stage', async () => {
    const { store } = await project();
    const operations = characterOperations(store);
    const { character: made } = await operations['create']!({ name: 'Ren', asset: 'vrm.one' }) as { character: Character };
    await expect(operations['save']!({ character: { ...made, look: { set: { soft: 'very' } }, extra: 1 } })).rejects.toThrow(/Not a valid character/);
    expect(await operations['list']!({})).toMatchObject({ characters: [{ id: 'ren' }], deleted: [] });
    const relay = new CompanionRelay();
    expect(relay.send({ type: 'react', name: 'wave' }).stages).toBe(0);
    const got: unknown[] = [];
    const stop = relay.listen((command) => got.push(command));
    expect(relay.send({ type: 'react', name: 'wave' }, 'ren')).toMatchObject({ stages: 1 });
    expect(got).toEqual([{ seq: 2, character: 'ren', command: { type: 'react', name: 'wave' } }]);
    relay.report('ren', { type: 'reactionend', name: 'wave', finished: true });
    expect(relay.eventsSince(0)).toMatchObject({ next: 1, events: [{ seq: 1, character: 'ren', event: { type: 'reactionend' } }] });
    expect(relay.eventsSince(1).events).toEqual([]);
    stop();
    expect(relay.stageCount).toBe(0);
  });
});

describe('a character in a world scene', () => {
  it('gives the actor its model and definition, and a missing character fails validation', async () => {
    const dir = await copyFixture('yuri3d-character-scene-');
    cleanups.push(() => rm(dir, { recursive: true, force: true }));
    const sceneFile = join(dir, 'scenes/main.scene.json');
    const scene = JSON.parse(await readFile(sceneFile, 'utf8')) as { entities: { id: string; components: { avatar?: { asset: string; character?: string } } }[] };
    scene.entities[0]!.components.avatar = { asset: 'vrm.victoria', character: 'yuri' };
    await writeFile(sceneFile, JSON.stringify(scene));
    const data = await loadProject(dir, 'main');
    expect((data.scene.entities[0]!.components['avatar'] as { asset: string }).asset).toBe('vrm.yuri-r20');
    expect(data.characters?.['yuri']?.look?.preset).toBe('recommended');
    scene.entities[0]!.components.avatar = { asset: 'vrm.victoria', character: 'nobody' };
    await writeFile(sceneFile, JSON.stringify(scene));
    await expect(loadProject(dir, 'main')).rejects.toThrow(/character nobody/);
    const report = await validateProject(dir);
    expect(report.problems.some((problem) => /character nobody/.test(problem.message))).toBe(true);
  });
});

describe('a character on a body the world animates', () => {
  it('puts Yuri\'s skin look and spring settings on the merged body, and hides the pieces she has off', async () => {
    installBrowserStubs(PROJECT);
    const definition = await character('yuri');
    const url = `${FIXTURE_ORIGIN}${manifest.assets.find((entry) => entry.id === definition.model.asset)!.uri}`;
    const skins = (root: THREE.Object3D) => {
      const out: { name: string; shade: string; toony: number }[] = [];
      root.traverse((o) => {
        for (const m of [(o as THREE.Mesh).material].flat()) {
          const toon = m as never as { name: string; isOutline?: boolean; shadeColorFactor?: THREE.Color; shadingToonyFactor: number } | undefined;
          if (toon?.shadeColorFactor && /_SKIN/.test(toon.name) && !toon.isOutline) out.push({ name: toon.name, shade: toon.shadeColorFactor.getHexString(), toony: toon.shadingToonyFactor });
        }
      });
      return out;
    };
    const plain = await new VrmLibrary().load({ url, actorId: 'plain' });
    const before = skins(plain.root);
    expect(before.length).toBe(2);
    const dressed = dressBody(plain.vrm, { ...definition, physics: { bust: { stiffness: 2 } } });
    expect(dressed.look!.skins.length).toBe(2);
    expect(dressed.springs).toBeGreaterThan(0);
    const after = skins(plain.root);
    expect(after.every((skin) => skin.shade === 'ec9f8e')).toBe(true);
    expect(after.map((skin) => skin.toony)).not.toEqual(before.map((skin) => skin.toony));
    // each skin's outline is its own, not another material's that happens to share the merged mesh
    for (const skin of dressed.look!.skins) expect(skin.edge === null || skin.edge.name === `${skin.toon.name} (Outline)`).toBe(true);
    plain.dispose();

    // pieces that are off reach a world scene as the materials to hide
    const vrm = await loadVrm(definition.model.asset);
    const performer = new Performer({ vrm, character: definition, test: true });
    performer.wardrobe.set('top', false, { animate: false });
    const hide = performer.definition().outfit!.hide!;
    const bare = await new VrmLibrary().load({ url, actorId: 'bare', outfit: { hide } });
    const drawn = new Set<string>();
    bare.root.traverse((o) => { if ((o as THREE.Mesh).isMesh && o.visible) for (const m of [(o as THREE.Mesh).material].flat()) drawn.add(m.name); });
    for (const name of hide) expect(drawn.has(name)).toBe(false);
    bare.dispose();
  }, 120_000);
});

describe('editing an animation', () => {
  it('adds, moves and removes keys in order, and never leaves an animation without one', () => {
    let animation = newAnimation('Wave hello', ['wave-hello']);
    expect(animation).toMatchObject({ id: 'wave-hello-2', duration: 2, additive: true });
    expect(animation.keys.map((key) => key.t)).toEqual([0, 1, 2]);
    animation = setBone(animation, 1, 'head', [10.04, 0, -5]);
    const added = withKey(animation, 1.5);
    expect(added.index).toBe(2);
    expect(added.animation.keys[2]).toEqual({ t: 1.5, bones: { head: [10, 0, -5] } }); // starts as the key before it
    expect(withKey(added.animation, 1.505).index).toBe(2); // one already there is kept
    const moved = setKeyTime(added.animation, 2, 0.4);
    expect(moved.index).toBe(1);
    expect(moved.animation.keys.map((key) => key.t)).toEqual([0, 0.4, 1, 2]);
    expect(keyAt(moved.animation, 0.41)).toBe(1);
    expect(keyAt(moved.animation, 0.7)).toBe(-1);
    let short = setDuration(moved.animation, 0.9);
    expect(short.keys.map((key) => key.t)).toEqual([0, 0.4, 0.9, 0.9]);
    for (let i = 0; i < 6; i++) short = withoutKey(short, 0);
    expect(short.keys.length).toBe(1);
  });

  it('keeps keys tidy, and its results are valid animations', () => {
    let animation = newAnimation('Pose', []);
    animation = setFace(setBone(animation, 0, 'spine', [20, 0, 0]), 0, 'MTH_Fun', 0.6);
    expect(animation.keys[0]).toEqual({ t: 0, bones: { spine: [20, 0, 0] }, face: { MTH_Fun: 0.6 } });
    animation = setFace(setBone(animation, 0, 'spine', null), 0, 'MTH_Fun', null);
    expect(animation.keys[0]).toEqual({ t: 0 });
    animation = setPose(animation, 1, { head: [0, 0, 0], chest: [5, 0, 0] });
    expect(animation.keys[1]).toEqual({ t: 1, bones: { chest: [5, 0, 0] } });
    const copy = duplicateAnimation(animation, [animation.id]);
    expect(copy.id).not.toBe(animation.id);
    copy.keys[1]!.bones!['chest'] = [9, 9, 9];
    expect(animation.keys[1]!.bones!['chest']).toEqual([5, 0, 0]);
    const yuri = { schemaVersion: 1, id: 'x', name: 'X', model: { asset: 'vrm.x' }, version: 0, animations: [animation, copy] };
    expect(validate(Character, yuri).ok).toBe(true);
  });
});
