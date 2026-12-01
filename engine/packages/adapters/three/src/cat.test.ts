import type { SceneUnit } from '@yuri3d/schema';
import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { ProceduralCat, perchesFromUnit } from './cat.ts';

const SAMPLE_UNIT: SceneUnit = {
  id: 'unit-20a',
  label: 'Apt 20A',
  floor: 20,
  bounds: { min: [0.2, 66.0, 6.15], max: [8.0, 69.0, 23.85] },
  arrival: [4.1, 66.02, 7.75],
  spawn: [4.1, 66.02, 14.8],
  anchors: {
    door: [4.1, 66.02, 6.5],
    bed: [2.0, 66.02, 9.8],
    desk: [6.8, 66.02, 12.2],
    seat: [4.1, 66.02, 18.2],
    window: [4.1, 66.02, 22.75],
  },
};

describe('ProceduralCat (SPEC §6.1, §27, §40.7)', () => {
  it('derives apartment perches from a SceneUnit and starts sleeping on the first perch', () => {
    const derived = perchesFromUnit(SAMPLE_UNIT);
    expect(derived.perches.length).toBeGreaterThanOrEqual(4);
    expect(derived.floorY).toBeCloseTo(66.0);

    const cat = new ProceduralCat({
      ...derived,
      rng: () => 0.5,
    });
    expect(cat.currentPose).toBe('sleep');
    expect(cat.currentSpot.name).toBe('window');
    expect(cat.root.position.y).toBeGreaterThanOrEqual(66.0);
    cat.dispose();
  });

  it('travels between perches with walking and parabolic jump arcs, then settles', () => {
    const derived = perchesFromUnit(SAMPLE_UNIT);
    const cat = new ProceduralCat({
      ...derived,
      rng: () => 0.4,
    });
    const deskSpot = derived.perches.find((p) => p.name === 'desk')!;
    cat.goToSpot(deskSpot);
    expect(cat.currentMode).toBe('travel');

    let peakY = cat.root.position.y;
    for (let i = 0; i < 800 && cat.currentMode === 'travel'; i++) {
      cat.update(0.05);
      if (cat.root.position.y > peakY) peakY = cat.root.position.y;
    }

    expect(cat.currentMode).toBe('idle');
    expect(cat.currentSpot.name).toBe('desk');
    expect(peakY).toBeGreaterThan(deskSpot.pos[1]);
    expect(cat.root.position.x).toBeCloseTo(deskSpot.pos[0], 1);
    expect(cat.root.position.y).toBeCloseTo(deskSpot.pos[1], 1);
    cat.dispose();
  });

  it('toggles mesh shadow casting cleanly on low/mobile quality preset', () => {
    const derived = perchesFromUnit(SAMPLE_UNIT);
    const cat = new ProceduralCat({ ...derived, lowQuality: false, rng: () => 0.5 });
    const hasCastShadow = () => {
      let found = false;
      cat.root.traverse((obj) => {
        if ((obj as THREE.Mesh).isMesh && obj.castShadow) found = true;
      });
      return found;
    };
    expect(hasCastShadow()).toBe(true);
    cat.setLowQuality(true);
    expect(hasCastShadow()).toBe(false);
    cat.setRain(0.9);
    cat.update(0.05);
    cat.dispose();
  });
});
