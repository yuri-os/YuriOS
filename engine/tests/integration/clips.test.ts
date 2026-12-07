import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { inspectVrma } from '@yuri3d/asset-pipeline';
import { loadProject } from '@yuri3d/runtime/node';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');

describe('locomotion clips', () => {
  it('have provenance and the metadata that keeps feet from skating', async () => {
    const { manifest } = await loadProject(FIXTURE, 'm1');
    for (const id of ['clip.walk', 'clip.run', 'clip.interact']) {
      const asset = manifest.assets.find((candidate) => candidate.id === id)!;
      expect(asset.source).toContain('opengameart.org');
      expect(asset.clip!.requiredBones).toContain('hips');
      expect(asset.clip!.durationSeconds).toBeGreaterThan(0);
    }
    const stride = (id: string) => manifest.assets.find((candidate) => candidate.id === id)!.clip!.strideHipHeights!;
    expect(stride('clip.walk')).toBeGreaterThan(0.8);
    expect(stride('clip.run')).toBeGreaterThan(stride('clip.walk'));
  });

  it('are valid VRMA whose rest pose is a level T-pose with human bones mapped', async () => {
    for (const file of ['walk', 'run', 'interact']) {
      const bytes = new Uint8Array(await readFile(resolve(FIXTURE, `assets/runtime/${file}.vrma`)));
      inspectVrma(bytes);
      const view = Buffer.from(bytes);
      const json = JSON.parse(view.subarray(20, 20 + view.readUInt32LE(12)).toString('utf8')) as {
        extensions: { VRMC_vrm_animation: { humanoid: { humanBones: Record<string, { node: number }> } } };
        animations: { channels: { target: { node: number; path: string } }[] }[];
      };
      const bones = json.extensions.VRMC_vrm_animation.humanoid.humanBones;
      for (const bone of ['hips', 'head', 'leftUpperLeg', 'rightFoot', 'leftHand']) expect(bones[bone]).toBeDefined();
      // Only the hips may translate. Any other translation would stretch a differently built VRM.
      const translating = json.animations[0]!.channels.filter((channel) => channel.target.path === 'translation');
      expect(translating.every((channel) => channel.target.node === bones['hips']!.node)).toBe(true);
    }
  });
});
