import RAPIER from '@dimforge/rapier3d-compat';
import type { CapsuleMoveResult, PhysicsWorld, RayHit, StaticShape } from '@yuri3d/core';
import type { Vec3 } from '@yuri3d/schema';

/** A grounded capsule follows the floor down steps and slopes within this drop. */
const GROUND_SNAP = 0.2;
const STEP_HEIGHT = 0.25;
/** Gap left under a capsule, so it never starts a move in contact with the floor. */
const GROUND_SKIN = 0.005;
const GROUND_TOLERANCE = 0.02;

let ready: Promise<void> | null = null;

/** Rapier's WASM must initialize once before any world exists. */
export function initRapier(): Promise<void> {
  ready ??= RAPIER.init();
  return ready;
}

interface CapsuleBody {
  body: RAPIER.RigidBody;
  collider: RAPIER.Collider;
  halfTotal: number;
}

export class RapierPhysicsWorld implements PhysicsWorld {
  private readonly world: RAPIER.World;
  private readonly controller: RAPIER.KinematicCharacterController;
  private readonly capsules = new Map<string, CapsuleBody>();
  private readonly statics = new Map<string, RAPIER.RigidBody>();
  private readonly owners = new Map<number, string>();

  /** Call `initRapier()` first. */
  constructor(gravity: Vec3 = [0, -9.81, 0]) {
    this.world = new RAPIER.World({ x: gravity[0], y: gravity[1], z: gravity[2] });
    this.controller = this.world.createCharacterController(0.01);
    this.controller.setMaxSlopeClimbAngle((50 * Math.PI) / 180);
    this.controller.setMinSlopeSlideAngle((30 * Math.PI) / 180);
  }

  addStaticBox(id: string, center: Vec3, halfExtents: Vec3): void {
    this.assertFree(id);
    const body = this.world.createRigidBody(RAPIER.RigidBodyDesc.fixed().setTranslation(center[0], center[1], center[2]));
    const collider = this.world.createCollider(RAPIER.ColliderDesc.cuboid(halfExtents[0], halfExtents[1], halfExtents[2]), body);
    this.statics.set(id, body);
    this.owners.set(collider.handle, id);
  }

  addStaticShapes(id: string, shapes: readonly StaticShape[]): void {
    this.assertFree(id);
    const body = this.world.createRigidBody(RAPIER.RigidBodyDesc.fixed());
    for (const shape of shapes) {
      let desc: RAPIER.ColliderDesc;
      if (shape.kind === 'box') {
        desc = RAPIER.ColliderDesc.cuboid(shape.halfExtents[0], shape.halfExtents[1], shape.halfExtents[2]).setTranslation(shape.center[0], shape.center[1], shape.center[2]);
        if (shape.rotation) desc.setRotation({ x: shape.rotation[0], y: shape.rotation[1], z: shape.rotation[2], w: shape.rotation[3] });
      } else {
        if (shape.indices.length < 3) continue;
        desc = RAPIER.ColliderDesc.trimesh(shape.positions, shape.indices);
      }
      const collider = this.world.createCollider(desc, body);
      this.owners.set(collider.handle, id);
    }
    this.statics.set(id, body);
  }

  addCapsule(id: string, position: Vec3, radius: number, height: number): void {
    this.assertFree(id);
    const halfTotal = height / 2;
    const halfSegment = Math.max(0.01, halfTotal - radius);
    const body = this.world.createRigidBody(
      RAPIER.RigidBodyDesc.kinematicPositionBased().setTranslation(position[0], position[1] + halfTotal, position[2]),
    );
    const collider = this.world.createCollider(RAPIER.ColliderDesc.capsule(halfSegment, radius), body);
    this.capsules.set(id, { body, collider, halfTotal });
    this.owners.set(collider.handle, id);
  }

  removeBody(id: string): void {
    const capsule = this.capsules.get(id);
    if (capsule) {
      this.owners.delete(capsule.collider.handle);
      this.world.removeRigidBody(capsule.body);
      this.capsules.delete(id);
      return;
    }
    const fixed = this.statics.get(id);
    if (fixed) {
      for (let i = 0; i < fixed.numColliders(); i++) this.owners.delete(fixed.collider(i).handle);
      this.world.removeRigidBody(fixed);
      this.statics.delete(id);
    }
  }

  moveCapsule(id: string, delta: Vec3): CapsuleMoveResult {
    const capsule = this.capsules.get(id);
    if (!capsule) throw new Error(`Unknown capsule: ${id}`);
    // The controller only resolves horizontal and upward motion. Asked to move down into a floor,
    // Rapier 0.19-0.21 can tunnel through it, so downward motion is resolved by the shape cast below.
    this.controller.computeColliderMovement(capsule.collider, { x: delta[0], y: Math.max(0, delta[1]), z: delta[2] });
    let move = this.controller.computedMovement();
    let collided = this.controller.numComputedCollisions() > 0;
    let lifted = 0;

    // Blocked while walking: retry from step height, and keep it only if that gets past the obstacle.
    const wanted = Math.hypot(delta[0], delta[2]);
    if (delta[1] === 0 && collided && wanted > 0 && Math.hypot(move.x, move.z) < wanted * 0.5) {
      this.controller.computeColliderMovement(capsule.collider, { x: delta[0], y: STEP_HEIGHT, z: delta[2] });
      const stepped = this.controller.computedMovement();
      if (stepped.y > 0 && Math.hypot(stepped.x, stepped.z) >= wanted * 0.9) {
        move = stepped;
        lifted = stepped.y;
        collided = false;
      }
    }

    const at = capsule.body.translation();
    const next = { x: at.x + move.x, y: at.y + move.y, z: at.z + move.z };

    const falling = Math.max(0, -delta[1]);
    const clearance = this.groundClearance(capsule, next, falling + lifted + GROUND_SNAP);
    if (falling > 0) next.y -= Math.min(falling, Math.max(0, clearance - GROUND_SKIN));
    else if (delta[1] === 0 && clearance <= lifted + GROUND_SNAP) next.y -= Math.max(0, clearance - GROUND_SKIN);

    capsule.body.setNextKinematicTranslation(next);
    const remaining = clearance - (at.y + move.y - next.y);
    return {
      position: [next.x, next.y - capsule.halfTotal, next.z],
      grounded: delta[1] <= 0 && remaining <= GROUND_TOLERANCE,
      collided,
    };
  }

  /** Distance a capsule at `center` can drop before touching something, or Infinity within `range`. */
  private groundClearance(capsule: CapsuleBody, center: RAPIER.Vector, range: number): number {
    const hit = this.world.castShape(
      center,
      { x: 0, y: 0, z: 0, w: 1 },
      { x: 0, y: -1, z: 0 },
      capsule.collider.shape,
      0,
      range,
      true,
      undefined,
      undefined,
      capsule.collider,
    );
    return hit ? hit.time_of_impact : Infinity;
  }

  raycast(origin: Vec3, direction: Vec3, maxDistance: number, excludeId?: string): RayHit | null {
    const ray = new RAPIER.Ray({ x: origin[0], y: origin[1], z: origin[2] }, { x: direction[0], y: direction[1], z: direction[2] });
    const excluded = excludeId ? this.capsules.get(excludeId)?.collider : undefined;
    const hit = this.world.castRay(ray, maxDistance, true, undefined, undefined, excluded);
    if (!hit) return null;
    return { id: this.owners.get(hit.collider.handle) ?? 'unknown', distance: hit.timeOfImpact };
  }

  step(dtSeconds: number): void {
    this.world.timestep = dtSeconds;
    this.world.step();
  }

  dispose(): void {
    this.world.removeCharacterController(this.controller);
    this.world.free();
    this.capsules.clear();
    this.statics.clear();
    this.owners.clear();
  }

  private assertFree(id: string): void {
    if (this.capsules.has(id) || this.statics.has(id)) throw new Error(`Duplicate physics body: ${id}`);
  }
}
