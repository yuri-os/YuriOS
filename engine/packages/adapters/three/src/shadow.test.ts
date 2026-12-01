import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { snapToShadowTexels } from './index.ts';

describe('snapToShadowTexels', () => {
  const toLight = new THREE.Vector3(-5, 14, -7);
  const texel = 28 / 2048;

  it('holds the shadow map still while the target moves within one texel', () => {
    const first = snapToShadowTexels(new THREE.Vector3(1.2345, 0.9, -3.21), toLight, texel);
    const nudged = snapToShadowTexels(new THREE.Vector3(1.2345 + texel * 0.2, 0.9, -3.21), toLight, texel);
    const moved = snapToShadowTexels(new THREE.Vector3(1.2345 + texel * 3, 0.9, -3.21), toLight, texel);
    // A nudge may cross one texel boundary at most, and a real move does shift it.
    expect(first.distanceTo(nudged)).toBeLessThanOrEqual(texel * 1.0001);
    expect(first.distanceTo(moved)).toBeGreaterThan(texel);
  });

  it('only moves the target across the light, never along it, and by under a texel', () => {
    const target = new THREE.Vector3(4.71, 1.3, 2.08);
    const snapped = snapToShadowTexels(target, toLight, texel);
    const shift = snapped.clone().sub(target);
    expect(Math.abs(shift.dot(toLight.clone().normalize()))).toBeLessThan(1e-9);
    expect(shift.length()).toBeLessThanOrEqual((texel * Math.SQRT2) / 2 + 1e-9);
  });

  it('copes with a sun straight overhead', () => {
    const snapped = snapToShadowTexels(new THREE.Vector3(0.3, 0, 0.7), new THREE.Vector3(0, 10, 0), texel);
    expect(Number.isFinite(snapped.x) && Number.isFinite(snapped.z)).toBe(true);
    expect(snapped.y).toBeCloseTo(0, 9);
  });
});
