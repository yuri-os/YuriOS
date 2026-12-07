import * as THREE from 'three';

/** The physics capsule rests this far above the ground (`GROUND_SKIN` in the Rapier adapter). */
const GROUND_SKIN = 0.005;
/** A foot can take hold when its ankle is within this height of lying flat on the ground. */
const PLANT_HEIGHT = 0.03;
/** A planted foot lets go when the clip has lifted its ankle this far, as the heel leaves the ground. */
const RELEASE_HEIGHT = 0.07;
/** A foot moving faster than this over the ground is swinging through, not landing. */
const PLANT_MAX_FOOT_SPEED = 1;
/** Running contact is too brief to hold, and the run clip's stance does not match its stride. */
const PLANT_MAX_BODY_SPEED = 2.2;
/** How far a planted foot may fall behind the clip before it lets go, standing and per m/s of speed. */
const STANDING_REACH = 0.12;
const REACH_PER_SPEED = 0.15;
const FADE_IN_S = 0.08;
const FADE_OUT_S = 0.12;
const STRAIGHT_LEG = 1e-4;

const a = new THREE.Vector3();
const b = new THREE.Vector3();
const c = new THREE.Vector3();
const ab = new THREE.Vector3();
const bc = new THREE.Vector3();
const ac = new THREE.Vector3();
const axis = new THREE.Vector3();
const reached = new THREE.Vector3();
const wanted = new THREE.Vector3();
const hipTurn = new THREE.Quaternion();
const kneeTurn = new THREE.Quaternion();
const aim = new THREE.Quaternion();
const parentWorld = new THREE.Quaternion();
const upperWorld = new THREE.Quaternion();
const lowerWorld = new THREE.Quaternion();
const footWorld = new THREE.Quaternion();
const inverse = new THREE.Quaternion();

const clampedAngle = (cosine: number) => Math.acos(Math.max(-1, Math.min(1, cosine)));

/**
 * Bends a leg so its ankle reaches `target`, or as close as the leg allows. The foot keeps its
 * orientation. Needs current world matrices on the chain, which must have no scale.
 */
export function solveLeg(upper: THREE.Object3D, lower: THREE.Object3D, foot: THREE.Object3D, target: THREE.Vector3, kneeForward: THREE.Vector3): void {
  a.setFromMatrixPosition(upper.matrixWorld);
  b.setFromMatrixPosition(lower.matrixWorld);
  c.setFromMatrixPosition(foot.matrixWorld);
  ab.subVectors(b, a);
  bc.subVectors(c, b);
  ac.subVectors(c, a);
  const thigh = ab.length();
  const shin = bc.length();
  const toAnkle = ac.length();
  wanted.subVectors(target, a);
  const reach = Math.max(Math.abs(thigh - shin) + STRAIGHT_LEG, Math.min(thigh + shin - STRAIGHT_LEG, wanted.length()));

  const hipNow = clampedAngle(ac.dot(ab) / (toAnkle * thigh));
  const hipGoal = clampedAngle((reach * reach + thigh * thigh - shin * shin) / (2 * reach * thigh));
  // The knee's angle between the thigh (back up to the hip) and the shin.
  const kneeNow = clampedAngle(-ab.dot(bc) / (thigh * shin));
  const kneeGoal = clampedAngle((thigh * thigh + shin * shin - reach * reach) / (2 * thigh * shin));

  axis.crossVectors(ac, ab);
  // A straight leg does not say which way it bends, so knees bend the way the body faces.
  if (axis.lengthSq() < 1e-8) axis.crossVectors(ac, kneeForward);
  axis.normalize();
  hipTurn.setFromAxisAngle(axis, hipGoal - hipNow);
  kneeTurn.setFromAxisAngle(axis, kneeGoal - kneeNow);

  ab.applyQuaternion(hipTurn);
  bc.applyQuaternion(kneeTurn).applyQuaternion(hipTurn);
  reached.addVectors(ab, bc).normalize();
  aim.setFromUnitVectors(reached, wanted.normalize());
  hipTurn.premultiply(aim);

  parentWorld.setFromRotationMatrix(upper.parent!.matrixWorld);
  upperWorld.setFromRotationMatrix(upper.matrixWorld);
  lowerWorld.setFromRotationMatrix(lower.matrixWorld);
  footWorld.setFromRotationMatrix(foot.matrixWorld);
  upperWorld.premultiply(hipTurn);
  lowerWorld.premultiply(kneeTurn).premultiply(hipTurn);
  upper.quaternion.copy(inverse.copy(parentWorld).invert()).multiply(upperWorld);
  lower.quaternion.copy(inverse.copy(upperWorld).invert()).multiply(lowerWorld);
  foot.quaternion.copy(inverse.copy(lowerWorld).invert()).multiply(footWorld);
}

export interface LegNodes {
  upper: THREE.Object3D;
  lower: THREE.Object3D;
  foot: THREE.Object3D;
  toes?: THREE.Object3D;
}

interface PlantedLeg extends LegNodes {
  /** The ankle's height above the root with the foot flat on the ground. */
  flatHeight: number;
  /** The same for the toes, which reach the ground first on a foot tipped forward. */
  flatToeHeight: number;
  clipUpper: THREE.Quaternion;
  clipLower: THREE.Quaternion;
  clipFoot: THREE.Quaternion;
  clipPrevious: THREE.Vector3;
  hasPrevious: boolean;
  planted: boolean;
  weight: number;
  holdX: number;
  holdZ: number;
}

const clipAnkle = new THREE.Vector3();
const target = new THREE.Vector3();
const forward = new THREE.Vector3();

/**
 * Keeps feet still on the ground while the clips move the rest of the body. The clips come from
 * another rig, and swaying hips or a stride of a different length would otherwise carry the feet.
 * Only the view is affected: the simulation still decides where a character is.
 */
export class FootPlanter {
  private readonly root: THREE.Object3D;
  private readonly legs: PlantedLeg[];
  private hasClipPose = false;

  /** Call with the legs in their rest pose. */
  constructor(root: THREE.Object3D, legs: readonly LegNodes[]) {
    this.root = root;
    root.updateWorldMatrix(true, false);
    const rootY = root.matrixWorld.elements[13]!;
    this.legs = legs.map((leg) => {
      leg.upper.updateWorldMatrix(true, true);
      return {
        ...leg,
        flatHeight: leg.foot.matrixWorld.elements[13]! - rootY,
        flatToeHeight: (leg.toes?.matrixWorld.elements[13] ?? 0) - rootY,
        clipUpper: leg.upper.quaternion.clone(),
        clipLower: leg.lower.quaternion.clone(),
        clipFoot: leg.foot.quaternion.clone(),
        clipPrevious: new THREE.Vector3(),
        hasPrevious: false,
        planted: false,
        weight: 0,
        holdX: 0,
        holdZ: 0,
      };
    });
  }

  /**
   * Puts back the pose the clips produced. The mixer only writes values that changed, so a
   * correction left in place would otherwise build up on a bone the clip is holding still.
   */
  restoreClipPose(): void {
    if (!this.hasClipPose) return;
    for (const leg of this.legs) {
      leg.upper.quaternion.copy(leg.clipUpper);
      leg.lower.quaternion.copy(leg.clipLower);
      leg.foot.quaternion.copy(leg.clipFoot);
    }
  }

  /** Lets go of the ground, for a body not being corrected, such as a distant one. */
  release(): void {
    for (const leg of this.legs) {
      leg.planted = false;
      leg.weight = 0;
      leg.hasPrevious = false;
    }
  }

  /** Call after the clips have posed the body, with the root already placed for this frame. */
  apply(dt: number, bodySpeed: number): void {
    if (dt <= 0) return;
    this.hasClipPose = true;
    const yaw = this.root.rotation.y;
    forward.set(Math.sin(yaw), 0, Math.cos(yaw));
    const rootY = this.root.position.y;
    const mayPlant = bodySpeed <= PLANT_MAX_BODY_SPEED;
    const reach = STANDING_REACH + REACH_PER_SPEED * bodySpeed;
    for (const leg of this.legs) {
      leg.clipUpper.copy(leg.upper.quaternion);
      leg.clipLower.copy(leg.lower.quaternion);
      leg.clipFoot.copy(leg.foot.quaternion);
      leg.upper.updateWorldMatrix(true, true);
      clipAnkle.setFromMatrixPosition(leg.foot.matrixWorld);

      const height = clipAnkle.y - rootY - leg.flatHeight;
      const footSpeed = leg.hasPrevious ? Math.hypot(clipAnkle.x - leg.clipPrevious.x, clipAnkle.z - leg.clipPrevious.z) / dt : Infinity;
      leg.clipPrevious.copy(clipAnkle);
      leg.hasPrevious = true;

      if (leg.planted) {
        const strayed = Math.hypot(clipAnkle.x - leg.holdX, clipAnkle.z - leg.holdZ) > reach;
        if (!mayPlant || height > RELEASE_HEIGHT || strayed) leg.planted = false;
      } else if (mayPlant && height < PLANT_HEIGHT && footSpeed < PLANT_MAX_FOOT_SPEED) {
        leg.planted = true;
        // From wherever the foot is shown now, so landing during a fade does not jump.
        leg.holdX = clipAnkle.x + (leg.holdX - clipAnkle.x) * leg.weight;
        leg.holdZ = clipAnkle.z + (leg.holdZ - clipAnkle.z) * leg.weight;
      }
      const fade = dt / (leg.planted ? FADE_IN_S : FADE_OUT_S);
      leg.weight = leg.planted ? Math.min(1, leg.weight + fade) : Math.max(0, leg.weight - fade);
      if (leg.weight === 0) continue;

      // Never pushed below flat, and raised if that would put the toes underground. The clip's own
      // height is otherwise kept, so a rising heel stays risen and the ankle does not step on release.
      const toeSink = leg.toes ? Math.max(0, leg.flatToeHeight - (leg.toes.matrixWorld.elements[13]! - clipAnkle.y + leg.flatHeight)) : 0;
      const onGround = rootY - GROUND_SKIN + leg.flatHeight + Math.max(Math.max(0, height), toeSink);
      target.set(
        clipAnkle.x + (leg.holdX - clipAnkle.x) * leg.weight,
        clipAnkle.y + (onGround - clipAnkle.y) * leg.weight,
        clipAnkle.z + (leg.holdZ - clipAnkle.z) * leg.weight,
      );
      solveLeg(leg.upper, leg.lower, leg.foot, target, forward);
    }
  }
}
