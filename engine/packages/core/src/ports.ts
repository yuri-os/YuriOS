import type { LocomotionMode, NavGridInfo, StaticBox, Vec3 } from '@yuri3d/schema';

export interface CapsuleMoveResult {
  /** Feet position after collision response. */
  position: Vec3;
  grounded: boolean;
  collided: boolean;
}

export interface RayHit {
  id: string;
  distance: number;
}

/** A fixed collider of any shape. Rotations are quaternions `[x, y, z, w]`. */
export type StaticShape =
  | { kind: 'box'; center: Vec3; halfExtents: Vec3; rotation?: [number, number, number, number] }
  | { kind: 'mesh'; positions: Float32Array; indices: Uint32Array };

export interface PhysicsWorld {
  addStaticBox(id: string, center: Vec3, halfExtents: Vec3): void;
  /** One fixed body made of several shapes, removed together by `removeBody`. */
  addStaticShapes?(id: string, shapes: readonly StaticShape[]): void;
  /** `position` is the capsule's feet. `height` is its full height. */
  addCapsule(id: string, position: Vec3, radius: number, height: number): void;
  removeBody(id: string): void;
  moveCapsule(id: string, delta: Vec3): CapsuleMoveResult;
  raycast(origin: Vec3, direction: Vec3, maxDistance: number, excludeId?: string): RayHit | null;
  step(dtSeconds: number): void;
  dispose(): void;
}

export type Waypoint = [x: number, z: number];

/** Finds walkable routes. Returns the points to walk through, ending at `to`, or null if there is no way. */
export interface NavigationService {
  /** `avoid` closes circles for this one search, such as other actors standing in the way. */
  findPath(from: Waypoint, to: Waypoint, avoid?: readonly { x: number; z: number; radius: number }[]): Waypoint[] | null;
  /** Optional storey-aware pathfinder for multi-level scenes (SPEC §40.8). */
  findPath3D?(from: Vec3, to: Vec3, avoid?: readonly { x: number; z: number; radius: number }[]): Waypoint[] | null;
  /** Replaces what blocks the way, when props open or are placed during play. */
  setBoxes(boxes: readonly StaticBox[]): void;
  /** For authoring tools. A service that is not a grid can leave this out. */
  describeGrid?(): NavGridInfo;
}

export type BodyTier = 'full' | 'reduced' | 'distant';

export interface BodyPresentationState {
  position: Vec3;
  yaw: number;
  speed: number;
  mode: LocomotionMode;
  gesture?: { name: string; tick: number } | undefined;
}

export interface CharacterCapabilities {
  version: string;
  expressions: string[];
  missingOptionalBones: string[];
  springs: boolean;
  diagnostics: string[];
}

/** A rendered character. Implementations read simulation state and never change it. */
/** One speaker's loudness, from 0 to 1. Sharing a source would make two mouths follow one voice. */
export interface AudioLevelSource {
  level(): number;
}

export interface CharacterBody {
  readonly capabilities: CharacterCapabilities;
  setTier(tier: BodyTier): void;
  setAudioLevelSource(source: AudioLevelSource | null): void;
  update(state: BodyPresentationState, dtSeconds: number): void;
  dispose(): void;
}

export interface TierThresholds {
  fullDistance: number;
  reducedDistance: number;
}

export const DEFAULT_TIER_THRESHOLDS: TierThresholds = { fullDistance: 4, reducedDistance: 14 };

export function selectBodyTier(
  input: { controlled: boolean; inConversation?: boolean; visible: boolean; distance: number },
  thresholds: TierThresholds = DEFAULT_TIER_THRESHOLDS,
): BodyTier {
  if (input.controlled || input.inConversation) return 'full';
  if (!input.visible) return 'distant';
  if (input.distance <= thresholds.fullDistance) return 'full';
  return input.distance <= thresholds.reducedDistance ? 'reduced' : 'distant';
}
