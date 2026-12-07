import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { VrmLibrary } from '@yuri3d/adapter-character-vrm';
import type { AssetManifest } from '@yuri3d/schema';
import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { FIXTURE_ORIGIN, installBrowserStubs } from '../support/feet.ts';

const PROJECT = resolve(import.meta.dirname, '../../examples/m0-fixture');

describe('a character with only an idle clip', () => {
  // The character page plays idle alone. The mixer does not write a bone whose value is the same as
  // last frame's, as at the seam of a loop, so a body that reset its bones each frame showed a T-pose.
  it.each(['vrm.victoria', 'vrm.darkness'])('never holds %s\'s arms straight out', async (asset) => {
    installBrowserStubs(PROJECT);
    const manifest = JSON.parse(await readFile(resolve(PROJECT, 'assets/manifest.json'), 'utf8')) as AssetManifest;
    const url = (id: string) => `${FIXTURE_ORIGIN}${manifest.assets.find((entry) => entry.id === id)!.uri}`;
    const body = await new VrmLibrary().load({ url: url(asset), actorId: 'idle-only', idleClipUrl: url('clip.idle') });
    const shoulder = body.vrm.humanoid.getRawBoneNode('leftUpperArm')!;
    const hand = body.vrm.humanoid.getRawBoneNode('leftHand')!;
    const [s, h] = [new THREE.Vector3(), new THREE.Vector3()];
    /** How far down the arm points: 1 hanging, 0 straight out. */
    const hang = () => {
      body.root.updateMatrixWorld(true);
      shoulder.getWorldPosition(s);
      hand.getWorldPosition(h);
      return (s.y - h.y) / s.distanceTo(h);
    };
    let least = hang();
    // Long enough for the idle loop to come round several times.
    for (let frame = 0; frame < 60 * 15; frame++) {
      body.update({ position: [0, 0, 0], yaw: 0, speed: 0, mode: 'idle' }, 1 / 60);
      least = Math.min(least, hang());
    }
    body.dispose();
    expect(least).toBeGreaterThan(0.6);
  }, 120_000);
});
