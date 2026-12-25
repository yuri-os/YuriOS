import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { VrmLibrary, analyserLevelSource, type VrmBody } from '@yuri3d/adapter-character-vrm';
import { describeMaterials } from '@yuri3d/adapter-three';
import { validateWorldData } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import { DEFAULT_ART_PROFILE, type AssetManifest } from '@yuri3d/schema';
import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { FIXTURE_ORIGIN, installBrowserStubs } from '../support/feet.ts';

const PROJECT = resolve(import.meta.dirname, '../../examples/m0-fixture');
const STILL = { position: [0, 0, 0] as [number, number, number], yaw: 0, speed: 0, mode: 'idle' as const };
const FRAME = 1 / 60;

const loadBody = async (assetId: string, actorId: string, art?: Parameters<VrmBody['applyArt']>[0]): Promise<VrmBody> => {
  installBrowserStubs(PROJECT);
  const manifest = JSON.parse(await readFile(resolve(PROJECT, 'assets/manifest.json'), 'utf8')) as AssetManifest;
  const entry = manifest.assets.find((asset) => asset.id === assetId)!;
  return new VrmLibrary().load({ url: `${FIXTURE_ORIGIN}${entry.uri}`, actorId, footOffset: entry.character!.footOffset, ...(art ? { art } : {}) });
};

const materialsOf = (body: VrmBody) => {
  const materials = new Set<THREE.Material & { isOutline?: boolean; isMToonMaterial?: boolean; giEqualizationFactor?: number }>();
  body.root.traverse((object) => {
    const mesh = object as THREE.Mesh;
    if (mesh.isMesh) for (const material of [mesh.material].flat()) materials.add(material);
  });
  return [...materials];
};

describe('art profiles in a project', () => {
  it('loads the shipped profiles, and the default one keeps the look M1 was reviewed in', async () => {
    const data = await loadProject(PROJECT, 'm1');
    expect(data.artProfile).toBe('anime-life-sim');
    expect(data.artProfiles.map((profile) => profile.id).sort()).toEqual(['anime-life-sim', 'atmospheric-horror', 'cozy-painted', 'kowloon-night', 'lakeside-evening', 'manhattan-dusk', 'neon-night', 'skyreach']);
    const { id: _a, name: _b, ...anime } = data.artProfiles.find((profile) => profile.id === 'anime-life-sim')!;
    const { id: _c, name: _d, ...fallback } = DEFAULT_ART_PROFILE;
    expect(anime).toEqual(fallback);
  });

  it('falls back to the engine default, and refuses broken references before anything loads', async () => {
    const good = await loadProject(PROJECT, 'm1');
    const base = { project: { ...good.project }, scene: good.scene, manifest: good.manifest };
    delete base.project.artProfile;
    delete base.project.artProfiles;
    const plain = validateWorldData(base);
    expect(plain.artProfile).toBe(DEFAULT_ART_PROFILE.id);
    expect(plain.artProfiles).toEqual([DEFAULT_ART_PROFILE]);

    expect(() => validateWorldData({ ...base, project: { ...base.project, artProfile: 'missing' } })).toThrow(/unknown art profile missing/);
    const named = { ...base.project, artProfiles: { mood: 'x.json' } };
    expect(() => validateWorldData({ ...base, project: named, artProfiles: { mood: { ...DEFAULT_ART_PROFILE } } })).toThrow(/has the ID/);
    expect(() => validateWorldData({ ...base, project: named, artProfiles: { mood: { ...DEFAULT_ART_PROFILE, id: 'mood', sky: 'blue' } } })).toThrow(/art profile mood/);
  });
});

describe.each(['vrm.vita', 'vrm.seed-san'])('%s under an art profile', (assetId) => {
  it('takes the MToon policy on its own materials, and a tier change cannot bring outlines back', async () => {
    const authored = await loadBody(assetId, 'authored');
    const authoredGi = materialsOf(authored).find((material) => material.isMToonMaterial)!.giEqualizationFactor;
    expect(materialsOf(authored).some((material) => material.isOutline && material.visible)).toBe(true);

    const body = await loadBody(assetId, 'styled', { outlines: false, toneMapped: false, giEqualization: 0.25 });
    const materials = materialsOf(body);
    const outlines = materials.filter((material) => material.isOutline);
    expect(outlines.length).toBeGreaterThan(0);
    expect(outlines.every((material) => !material.visible)).toBe(true);
    expect(materials.every((material) => material.toneMapped === false)).toBe(true);
    expect(materials.filter((material) => material.isMToonMaterial).every((material) => material.giEqualizationFactor === 0.25)).toBe(true);
    body.setTier('reduced');
    body.setTier('full');
    expect(outlines.every((material) => !material.visible)).toBe(true);

    // Another actor's copy of the model is untouched, and null keeps what the model authored.
    expect(materialsOf(authored).some((material) => material.isOutline && material.visible)).toBe(true);
    authored.applyArt({ outlines: true, toneMapped: true, giEqualization: null });
    expect(materialsOf(authored).find((material) => material.isMToonMaterial)!.giEqualizationFactor).toBe(authoredGi);
    authored.dispose();
    body.dispose();
  }, 60_000);

  it('moves only the speaking actor\'s mouth, then closes it', async () => {
    const speaker = await loadBody(assetId, 'speaker');
    const listener = await loadBody(assetId, 'listener');
    const mouth = (body: VrmBody) => body.vrm.expressionManager!.getValue('aa');
    const frames = (count: number) => {
      for (let i = 0; i < count; i++) {
        speaker.update(STILL, FRAME);
        listener.update(STILL, FRAME);
      }
    };
    let loud = 0.8;
    speaker.setAudioLevelSource({ level: () => loud });
    frames(30);
    expect(mouth(speaker)).toBeCloseTo(0.8, 2);
    expect(mouth(listener)).toBe(0);

    // A bad reading must not break the face.
    loud = Number.NaN;
    frames(60);
    expect(mouth(speaker)).toBeLessThan(0.01);
    loud = 5;
    frames(30);
    expect(mouth(speaker)).toBeLessThanOrEqual(1);
    expect(mouth(speaker)).toBeGreaterThan(0.95);

    speaker.setAudioLevelSource(null);
    frames(120);
    expect(mouth(speaker)).toBe(0);

    // The distant tier has no face, so it must not hold a mouth open.
    loud = 1;
    speaker.setAudioLevelSource({ level: () => loud });
    frames(30);
    speaker.setTier('distant');
    for (let i = 0; i < 12; i++) speaker.update(STILL, FRAME);
    expect(mouth(speaker)).toBe(0);
    speaker.dispose();
    listener.dispose();
  }, 60_000);
});

describe('describeMaterials', () => {
  it('reports MToon materials as they are, including textures kept in uniforms', async () => {
    const body = await loadBody('vrm.vita', 'described');
    const materials = describeMaterials(body.root);
    expect(materials.some((material) => material.type === 'MToon')).toBe(true);
    expect(materials.some((material) => material.outline)).toBe(true);
    expect(materials.every((material) => material.type !== 'ShaderMaterial')).toBe(true);
    expect(materials.some((material) => material.textures > 0)).toBe(true);
    body.dispose();
  }, 60_000);
});

describe('analyserLevelSource', () => {
  it('reports silence as 0 and a louder signal as a higher level', () => {
    let amplitude = 0;
    const analyser = { fftSize: 32, getFloatTimeDomainData: (samples: Float32Array) => samples.fill(amplitude) };
    const source = analyserLevelSource(analyser as unknown as AnalyserNode);
    expect(source.level()).toBe(0);
    amplitude = 0.1;
    const quiet = source.level();
    amplitude = 0.2;
    expect(source.level()).toBeGreaterThan(quiet);
    expect(quiet).toBeGreaterThan(0);
  });
});

describe('the cinematic character policy', () => {
  it('eases the light on toon materials, writes no shade, and goes back when the profile has neither', async () => {
    const policy = { outlines: true, toneMapped: true, giEqualization: null };
    const body = await loadBody('vrm.victoria', 'eased', { ...policy, light: 0.6, clean: true });
    const toon = materialsOf(body).filter((material) => material.isMToonMaterial);
    expect(toon.length).toBeGreaterThan(0);
    for (const material of toon) {
      const shader = { uniforms: {} as Record<string, { value: number }>, vertexShader: '', fragmentShader: (material as unknown as THREE.ShaderMaterial).fragmentShader };
      material.onBeforeCompile(shader as never, null as never);
      // The line it is put before is three-vrm's: this fails if an upgrade changes it.
      expect(shader.fragmentShader).toContain('uTakeLight, smoothstep');
      expect(shader.uniforms['uTakeLight']!.value).toBe(0.6);
      if (!material.transparent) expect(material.blendDstAlpha).toBe(THREE.ZeroFactor);
      body.applyArt(policy);
      expect(shader.uniforms['uTakeLight']!.value).toBe(0);
      expect(material.blending).toBe(THREE.NormalBlending);
      body.applyArt({ ...policy, light: 0.6, clean: true });
    }
    body.dispose();
  }, 60_000);
});
