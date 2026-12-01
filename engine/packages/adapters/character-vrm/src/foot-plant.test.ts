import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { FootPlanter, solveLeg } from './foot-plant.ts';

function makeLeg() {
  const root = new THREE.Group();
  const hips = new THREE.Group();
  hips.position.y = 0.9;
  const upper = new THREE.Group();
  const lower = new THREE.Group();
  const foot = new THREE.Group();
  lower.position.y = -0.4;
  foot.position.y = -0.4;
  root.add(hips);
  hips.add(upper);
  upper.add(lower);
  lower.add(foot);
  root.updateMatrixWorld(true);
  return { root, hips, upper, lower, foot };
}

const ankleOf = (foot: THREE.Object3D) => foot.getWorldPosition(new THREE.Vector3());
const FORWARD = new THREE.Vector3(0, 0, 1);

describe('solveLeg', () => {
  it('reaches a target and keeps the foot orientation', () => {
    const { root, upper, lower, foot } = makeLeg();
    const before = foot.getWorldQuaternion(new THREE.Quaternion());
    const target = new THREE.Vector3(0.1, 0.25, 0.15);
    solveLeg(upper, lower, foot, target, FORWARD);
    root.updateMatrixWorld(true);
    expect(ankleOf(foot).distanceTo(target)).toBeLessThan(1e-3);
    expect(foot.getWorldQuaternion(new THREE.Quaternion()).angleTo(before)).toBeLessThan(1e-3);
  });

  it('bends a straight leg forward, and keeps the bone lengths', () => {
    const { root, upper, lower, foot } = makeLeg();
    solveLeg(upper, lower, foot, new THREE.Vector3(0, 0.3, 0), FORWARD);
    root.updateMatrixWorld(true);
    const knee = lower.getWorldPosition(new THREE.Vector3());
    expect(knee.z).toBeGreaterThan(0.1);
    expect(knee.distanceTo(new THREE.Vector3(0, 0.9, 0))).toBeCloseTo(0.4, 4);
    expect(knee.distanceTo(ankleOf(foot))).toBeCloseTo(0.4, 4);
  });

  it('stops at full extension for a target out of reach', () => {
    const { root, upper, lower, foot } = makeLeg();
    solveLeg(upper, lower, foot, new THREE.Vector3(0, -3, 0), FORWARD);
    root.updateMatrixWorld(true);
    expect(ankleOf(foot).y).toBeCloseTo(0.1, 2);
  });
});

describe('FootPlanter', () => {
  const FRAME = 1 / 60;

  function planted() {
    const leg = makeLeg();
    const planter = new FootPlanter(leg.root, [leg]);
    const step = (hipsX: number, hipsY = 0.9, speed = 0) => {
      planter.restoreClipPose();
      leg.hips.position.set(hipsX, hipsY, 0);
      planter.apply(FRAME, speed);
      leg.root.updateMatrixWorld(true);
      return ankleOf(leg.foot);
    };
    return { ...leg, planter, step };
  }

  it('holds a foot still while the hips sway', () => {
    const { step } = planted();
    for (let i = 0; i < 30; i++) step(0);
    const held = step(0);
    for (let i = 0; i < 60; i++) {
      const ankle = step(Math.sin(i * 0.2) * 0.04);
      expect(Math.hypot(ankle.x - held.x, ankle.z - held.z)).toBeLessThan(1e-3);
    }
  });

  it('does not build up on a bone the clip leaves unchanged', () => {
    const { step, upper, lower } = planted();
    for (let i = 0; i < 30; i++) step(0);
    step(0.04);
    const upperBefore = upper.quaternion.clone();
    const lowerBefore = lower.quaternion.clone();
    for (let i = 0; i < 120; i++) step(0.04);
    expect(upper.quaternion.angleTo(upperBefore)).toBeLessThan(1e-3);
    expect(lower.quaternion.angleTo(lowerBefore)).toBeLessThan(1e-3);
  });

  it('lets go when the clip lifts the foot, and when the body has moved too far', () => {
    const { step, planter } = planted();
    for (let i = 0; i < 30; i++) step(0);
    let lifted = step(0);
    for (let i = 0; i < 30; i++) lifted = step(0, 0.9 + 0.3);
    expect(lifted.y).toBeCloseTo(0.1 + 0.3, 2);
    planter.release();
    for (let i = 0; i < 30; i++) step(0);
    let strayed = step(0);
    for (let i = 0; i < 40; i++) strayed = step(i * 0.02);
    expect(strayed.x).toBeCloseTo(39 * 0.02, 2);
  });

  it('never plants at running speed', () => {
    const { step } = planted();
    let ankle = step(0, 0.9, 3.2);
    for (let i = 0; i < 30; i++) ankle = step(i * 0.01, 0.9, 3.2);
    expect(ankle.x).toBeCloseTo(29 * 0.01, 3);
  });
});
