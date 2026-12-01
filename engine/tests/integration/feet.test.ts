import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import type { AssetManifest } from '@yuri3d/schema';
import { describe, expect, it } from 'vitest';
import { measureGroundContact, type GroundRow } from '../support/feet.ts';

const PROJECT = resolve(import.meta.dirname, '../../examples/m0-fixture');

describe.each(['vrm.victoria', 'vrm.darkness', 'vrm.vita', 'vrm.seed-san', 'vrm.avatar-sample-d'])('%s on the ground', (assetId) => {
  const rows = async (): Promise<Record<GroundRow['state'], GroundRow>> => {
    const manifest = JSON.parse(await readFile(resolve(PROJECT, 'assets/manifest.json'), 'utf8')) as AssetManifest;
    const measured = await measureGroundContact(PROJECT, manifest, assetId);
    return Object.fromEntries(measured.map((row) => [row.state, row])) as Record<GroundRow['state'], GroundRow>;
  };

  it('keeps feet still and on the ground, standing and walking', async () => {
    const { idle, walk } = await rows();
    // Standing: both feet stay put, with soles at the ground.
    expect(idle.ankleTravelXZ).toBeLessThan(0.005);
    expect(idle.ankleTravelY).toBeLessThan(0.01);
    expect(Math.abs(idle.leftMean)).toBeLessThan(0.01);
    expect(Math.abs(idle.rightMean)).toBeLessThan(0.01);
    // Walking: something always touches the ground, nothing sinks far, and a planted foot barely slides.
    expect(walk.lowestMax).toBeLessThan(0.015);
    expect(walk.lowestMin).toBeGreaterThan(-0.025);
    expect(walk.plantedSlip).toBeLessThan(0.2);
  }, 60_000);
});
