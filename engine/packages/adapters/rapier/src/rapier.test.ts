import { afterEach, beforeAll, describe, expect, it } from 'vitest';
import { RapierPhysicsWorld, initRapier } from './index.ts';

describe('RapierPhysicsWorld', () => {
  let physics: RapierPhysicsWorld;
  beforeAll(() => initRapier());
  afterEach(() => physics.dispose());

  const groundWorld = () => {
    physics = new RapierPhysicsWorld();
    physics.addStaticBox('ground', [0, -0.5, 0], [50, 0.5, 50]);
    physics.step(1 / 60);
    return physics;
  };

  const walk = (id: string, dx: number, dz: number, ticks: number) => {
    let last = physics.moveCapsule(id, [0, 0, 0]);
    for (let i = 0; i < ticks; i++) {
      last = physics.moveCapsule(id, [dx, 0, dz]);
      physics.step(1 / 60);
    }
    return last;
  };

  it('settles a capsule on the ground with its feet at the floor', () => {
    groundWorld();
    physics.addCapsule('a', [0, 0.05, 0], 0.25, 1.5);
    physics.step(1 / 60);
    const result = walk('a', 0, 0, 20);
    expect(result.grounded).toBe(true);
    expect(Math.abs(result.position[1])).toBeLessThan(0.05);
  });

  // Guards against floor tunneling and stalls seen in Rapier 0.19-0.21's character controller.
  it('walks full speed on flat ground in every direction without sinking or stalling', () => {
    for (let degrees = 0; degrees < 360; degrees += 15) {
      const angle = (degrees * Math.PI) / 180;
      groundWorld();
      physics.addCapsule('a', [0, 0.02, 0], 0.25, 1.68);
      physics.step(1 / 60);
      const perTick = 1.4 / 60;
      for (let i = 0; i < 300; i++) {
        const { position, grounded } = physics.moveCapsule('a', [Math.sin(angle) * perTick, 0, Math.cos(angle) * perTick]);
        physics.step(1 / 60);
        expect(position[1], `feet at ${degrees} degrees, tick ${i}`).toBeGreaterThan(-0.001);
        expect(position[1], `feet at ${degrees} degrees, tick ${i}`).toBeLessThan(0.021);
        expect(grounded, `grounded at ${degrees} degrees, tick ${i}`).toBe(true);
        expect(Math.hypot(position[0], position[2]), `travel at ${degrees} degrees`).toBeCloseTo((i + 1) * perTick, 1);
      }
      physics.dispose();
    }
    physics = new RapierPhysicsWorld();
  });

  it('lands on the floor without tunneling, at any fall speed', () => {
    for (const speed of [0.01, 0.05, 0.2, 1, 3]) {
      groundWorld();
      physics.addCapsule('a', [0, 6, 0], 0.25, 1.68);
      physics.step(1 / 60);
      let last = physics.moveCapsule('a', [0, -speed, 0]);
      for (let i = 0; i < 800 && !last.grounded; i++) {
        physics.step(1 / 60);
        last = physics.moveCapsule('a', [0, -speed, 0]);
      }
      physics.step(1 / 60);
      expect(last.grounded, `grounded at fall speed ${speed}`).toBe(true);
      expect(last.position[1], `landing at fall speed ${speed}`).toBeGreaterThan(-0.001);
      expect(last.position[1], `landing at fall speed ${speed}`).toBeLessThan(0.02);
      physics.dispose();
    }
    physics = new RapierPhysicsWorld();
  });

  it('follows the floor down a small drop but not off a ledge', () => {
    physics = new RapierPhysicsWorld();
    physics.addStaticBox('upper', [-5, -0.5, 0], [5, 0.5, 5]);
    physics.addStaticBox('lower', [5, -0.65, 0], [5, 0.5, 5]);
    physics.addCapsule('a', [-1, 0.01, 0], 0.25, 1.68);
    physics.step(1 / 60);
    let result = walk('a', 0.02, 0, 150);
    expect(result.position[0]).toBeGreaterThan(1);
    expect(result.position[1]).toBeCloseTo(-0.15, 1);
    expect(result.grounded).toBe(true);

    result = walk('a', 0.05, 0, 400);
    expect(result.position[0]).toBeGreaterThan(10);
    expect(result.grounded).toBe(false);
  });

  it('walks up a step low enough to climb', () => {
    groundWorld();
    physics.addStaticBox('step', [3, 0.1, 0], [1, 0.1, 3]);
    physics.addCapsule('a', [0, 0.01, 0], 0.25, 1.68);
    physics.step(1 / 60);
    const result = walk('a', 0.02, 0, 150);
    expect(result.position[0]).toBeGreaterThan(2.5);
    expect(result.position[1]).toBeGreaterThan(0.15);
  });

  it('does not climb a step too high to walk up', () => {
    groundWorld();
    physics.addStaticBox('curb', [3, 0.2, 0], [1, 0.4, 3]);
    physics.addCapsule('a', [0, 0.01, 0], 0.25, 1.68);
    physics.step(1 / 60);
    const result = walk('a', 0.02, 0, 150);
    expect(result.position[0]).toBeLessThan(1.76);
    expect(result.position[1]).toBeLessThan(0.05);
    expect(result.collided).toBe(true);
  });

  it('stops a capsule at a wall', () => {
    groundWorld();
    physics.addStaticBox('wall', [2, 1, 0], [0.25, 1, 5]);
    physics.addCapsule('a', [0, 0.02, 0], 0.25, 1.5);
    physics.step(1 / 60);
    const result = walk('a', 0.05, 0, 120);
    expect(result.position[0]).toBeLessThan(1.51);
    expect(result.position[0]).toBeGreaterThan(1.3);
    expect(result.collided).toBe(true);
  });

  it('keeps capsules from passing through each other', () => {
    groundWorld();
    physics.addCapsule('a', [0, 0.02, 0], 0.25, 1.5);
    physics.addCapsule('b', [2, 0.02, 0], 0.25, 1.5);
    physics.step(1 / 60);
    // A walker may slide around another actor, but must never overlap it.
    let closest = Infinity;
    for (let i = 0; i < 120; i++) {
      const { position } = physics.moveCapsule('a', [0.05, 0, 0]);
      physics.step(1 / 60);
      closest = Math.min(closest, Math.hypot(position[0] - 2, position[2]));
    }
    expect(closest).toBeGreaterThan(0.49);
    expect(closest).toBeLessThan(0.6);
  });

  it('casts rays, can exclude a body, and reports the owner', () => {
    groundWorld();
    physics.addStaticBox('wall', [3, 1, 0], [0.5, 1, 1]);
    physics.addCapsule('a', [0, 0.02, 0], 0.25, 1.5);
    physics.step(1 / 60);
    expect(physics.raycast([0, 1, 0], [1, 0, 0], 10, 'a')).toMatchObject({ id: 'wall', distance: 2.5 });
    expect(physics.raycast([0, 1, 0], [1, 0, 0], 10)?.id).toBe('a');
    expect(physics.raycast([0, 1, 0], [-1, 0, 0], 10, 'a')).toBeNull();
  });

  it('rejects duplicate bodies and allows removal', () => {
    groundWorld();
    physics.addCapsule('a', [0, 0.02, 0], 0.25, 1.5);
    expect(() => physics.addCapsule('a', [0, 0.02, 0], 0.25, 1.5)).toThrow(/Duplicate/);
    physics.removeBody('a');
    expect(() => physics.moveCapsule('a', [0, 0, 0])).toThrow(/Unknown/);
  });
});
