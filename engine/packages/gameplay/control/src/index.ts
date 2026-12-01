import type { GamePackage, SimContext } from '@yuri3d/core';
import { keysToMove, setDirectMove, stopNavigation, type Locomotion, type Transform } from '@yuri3d/gameplay-locomotion';
import { clearActionQueue } from '@yuri3d/gameplay-interaction';
import { CameraMode, InputKey, Type, type CameraZone, type ControlScheme, type Static } from '@yuri3d/schema';

/** The one entity holding who is controlled and how. It saves with everything else. */
export const CONTROL_ENTITY = '_control';

export const Control = Type.Object({
  controlled: Type.Union([Type.String(), Type.Null()]),
  camera: CameraMode,
  lookYaw: Type.Number(),
  lookPitch: Type.Number(),
  keys: Type.Array(InputKey),
  /** The active zone of the `fixedZone` camera. */
  zone: Type.Optional(Type.Union([Type.String(), Type.Null()])),
  /** The view direction keys are read against, held from when they were pressed until released. */
  frameYaw: Type.Optional(Type.Union([Type.Number(), Type.Null()])),
}, { additionalProperties: false });
export type Control = Static<typeof Control>;

const InputCommand = Type.Object({ type: Type.Literal('Input'), keys: Type.Array(InputKey, { maxItems: 5 }) }, { additionalProperties: false });
const LookCommand = Type.Object({ type: Type.Literal('Look'), yaw: Type.Number({ minimum: -1e4, maximum: 1e4 }), pitch: Type.Number({ minimum: -3.2, maximum: 3.2 }) }, { additionalProperties: false });
const SetCamera = Type.Object({ type: Type.Literal('SetCamera'), camera: CameraMode }, { additionalProperties: false });
const SelectActor = Type.Object({ type: Type.Literal('SelectActor'), actor: Type.String() }, { additionalProperties: false });

const MAX_PITCH = 1.4;
const TWO_PI = Math.PI * 2;
const wrap = (angle: number) => ((angle % TWO_PI) + TWO_PI + Math.PI) % TWO_PI - Math.PI;

export function newControl(controlled: string | null, camera: CameraMode, yaw = 0): Control {
  return { controlled, camera, lookYaw: yaw, lookPitch: 0, keys: [] };
}

export const controlOf = (world: SimContext['world']) => world.get<Control>(CONTROL_ENTITY, 'control');

const inBox = (zone: CameraZone, x: number, y: number, z: number, margin: number) =>
  x >= zone.min[0] - margin && x <= zone.max[0] + margin &&
  y >= zone.min[1] - margin && y <= zone.max[1] + margin &&
  z >= zone.min[2] - margin && z <= zone.max[2] + margin;

/**
 * Which zone a point belongs to. The current zone holds until the point is past its hysteresis or
 * inside one of higher priority. With no zone around the point, the current one stays.
 */
export function selectCameraZone(zones: readonly CameraZone[], position: readonly [number, number, number], current: string | null): string | null {
  const [x, y, z] = position;
  const held = zones.find((zone) => zone.id === current);
  const best = zones.reduce<CameraZone | null>((winner, zone) => {
    if (!inBox(zone, x, y, z, 0)) return winner;
    return !winner || (zone.priority ?? 0) > (winner.priority ?? 0) ? zone : winner;
  }, null);
  if (held && inBox(held, x, y, z, held.hysteresis ?? 0) && (!best || (best.priority ?? 0) <= (held.priority ?? 0))) return held.id;
  return best?.id ?? current;
}

const TANK_TURN_RATE = 2.6; // rad/s

const DIRECTION_KEYS: readonly InputKey[] = ['forward', 'back', 'left', 'right'];
const holdsDirection = (keys: readonly InputKey[]) => keys.some((key) => DIRECTION_KEYS.includes(key));

export function createControlPackage(options: { zones?: readonly CameraZone[]; scheme?: ControlScheme } = {}): GamePackage {
  const zones = options.zones ?? [];
  const scheme = options.scheme ?? 'cameraRelative';

  /** The way a zone's camera looks across the ground, which is what forward means under it. */
  const zoneYaw = (ctx: SimContext, control: Control) => {
    const zone = zones.find((candidate) => candidate.id === control.zone);
    if (!zone) return null;
    const actor = control.controlled ? ctx.world.get<Transform>(control.controlled, 'transform') : undefined;
    const look = zone.track && actor ? actor.position : zone.target;
    return Math.atan2(look[0] - zone.position[0], look[2] - zone.position[2]);
  };

  /** Moves along a view direction. `facing` holds the body on that direction, even when strafing. */
  const moveAlong = (ctx: SimContext, actor: string, yaw: number, control: Control, facing: number | null) => {
    const held = keysToMove(control.keys);
    const forwardAmount = -held.z;
    const rightAmount = held.x;
    const x = Math.sin(yaw) * forwardAmount - Math.cos(yaw) * rightAmount;
    const z = Math.cos(yaw) * forwardAmount + Math.sin(yaw) * rightAmount;
    setDirectMove(ctx, actor, x, z, held.run, facing);
  };

  /** Turns held keys into world movement for the active camera. Life-sim keys belong to the camera. */
  const applyMovement = (ctx: SimContext, control: Control) => {
    const actor = control.controlled;
    if (!actor || !ctx.world.get<Locomotion>(actor, 'locomotion')) return;
    if (control.camera === 'lifeSim') return;
    if (control.camera === 'follow') {
      const held = keysToMove(control.keys);
      setDirectMove(ctx, actor, held.x, held.z, held.run, null);
    } else if (control.camera === 'firstPerson') {
      moveAlong(ctx, actor, control.lookYaw, control, control.lookYaw);
    } else if (control.camera === 'thirdPerson') {
      moveAlong(ctx, actor, control.lookYaw, control, null);
    } else if (scheme === 'cameraRelative') {
      // A cut must not turn a run around, so the direction stays what it was until the keys let go.
      if (!holdsDirection(control.keys)) control.frameYaw = null;
      else control.frameYaw ??= zoneYaw(ctx, control) ?? ctx.world.get<Transform>(actor, 'transform')?.yaw ?? 0;
      moveAlong(ctx, actor, control.frameYaw ?? 0, control, null);
    }
    // Tank controls turn a little every tick, so `driveTank` applies them.
  };

  const driveTank = (ctx: SimContext) => {
    const control = controlOf(ctx.world);
    if (scheme !== 'tank' || control?.camera !== 'fixedZone' || !control.controlled) return;
    const transform = ctx.world.get<Transform>(control.controlled, 'transform');
    if (!transform || !ctx.world.get<Locomotion>(control.controlled, 'locomotion')) return;
    const held = keysToMove(control.keys);
    // Keys turn the same way a pointer does: right lowers the yaw.
    const facing = transform.yaw - Math.sign(held.x) * TANK_TURN_RATE * ctx.dt;
    const along = -Math.sign(held.z);
    setDirectMove(ctx, control.controlled, Math.sin(facing) * along, Math.cos(facing) * along, held.run, facing);
  };

  const trackZone = (ctx: SimContext) => {
    const control = controlOf(ctx.world);
    if (control?.camera !== 'fixedZone' || !control.controlled) return;
    const transform = ctx.world.get<Transform>(control.controlled, 'transform');
    if (!transform) return;
    const before = control.zone ?? null;
    const zone = selectCameraZone(zones, transform.position, before);
    if (zone === before) return;
    control.zone = zone;
    ctx.emit('camera.zone', { actor: control.controlled, zone, from: before });
  };

  return {
    id: 'gameplay.control',
    version: '1.0.0',
    dependencies: { 'gameplay.locomotion': '1.0.0', 'gameplay.interaction': '1.0.0' },
    components: { control: Control },
    systems: [
      { id: 'control.tank', phase: 'decision', run: driveTank },
      { id: 'control.zone', phase: 'commit', run: trackZone },
    ],
    commands: [
      {
        type: 'Input',
        schema: InputCommand,
        handle(command: Static<typeof InputCommand>, ctx) {
          const control = controlOf(ctx.world);
          if (!control) return { status: 'rejected', code: 'NO_CONTROL', message: 'This world has no control state' };
          control.keys = [...command.keys];
          applyMovement(ctx, control);
          return { status: 'accepted' };
        },
      },
      {
        type: 'Look',
        schema: LookCommand,
        handle(command: Static<typeof LookCommand>, ctx) {
          const control = controlOf(ctx.world);
          if (!control) return { status: 'rejected', code: 'NO_CONTROL', message: 'This world has no control state' };
          control.lookYaw = wrap(command.yaw);
          control.lookPitch = Math.max(-MAX_PITCH, Math.min(MAX_PITCH, command.pitch));
          if (control.camera === 'firstPerson' || control.camera === 'thirdPerson') applyMovement(ctx, control);
          return { status: 'accepted' };
        },
      },
      {
        type: 'SetCamera',
        schema: SetCamera,
        handle(command: Static<typeof SetCamera>, ctx) {
          const control = controlOf(ctx.world);
          if (!control) return { status: 'rejected', code: 'NO_CONTROL', message: 'This world has no control state' };
          if (control.camera === command.camera) return { status: 'accepted' };
          if (command.camera === 'fixedZone' && zones.length === 0) return { status: 'rejected', code: 'NO_ZONES', message: 'This scene has no camera zones' };
          releaseInput(ctx, control);
          control.zone = null;
          control.frameYaw = null;
          const actor = control.controlled;
          if (actor && command.camera !== 'lifeSim') {
            // Taking direct control overrides whatever the actor was told to do.
            clearActionQueue(ctx, actor);
            stopNavigation(ctx, actor);
            const transform = ctx.world.get<Transform>(actor, 'transform');
            if (transform) control.lookYaw = wrap(transform.yaw);
            control.lookPitch = 0;
          }
          control.camera = command.camera;
          ctx.emit('camera.changed', { camera: command.camera, actor });
          return { status: 'accepted' };
        },
      },
      {
        type: 'SelectActor',
        schema: SelectActor,
        handle(command: Static<typeof SelectActor>, ctx) {
          const control = controlOf(ctx.world);
          if (!control) return { status: 'rejected', code: 'NO_CONTROL', message: 'This world has no control state' };
          if (!ctx.world.get<Locomotion>(command.actor, 'locomotion')) return { status: 'rejected', code: 'UNKNOWN_ACTOR', message: `No movable actor: ${command.actor}` };
          if (control.controlled === command.actor) return { status: 'accepted' };
          releaseInput(ctx, control);
          control.controlled = command.actor;
          control.frameYaw = null;
          const transform = ctx.world.get<Transform>(command.actor, 'transform');
          if (control.camera !== 'lifeSim' && transform) control.lookYaw = wrap(transform.yaw);
          ctx.emit('selection.changed', { actor: command.actor });
          return { status: 'accepted' };
        },
      },
    ],
  };
}

/** Whoever held control lets go: nothing keeps walking on a key nobody is holding. */
function releaseInput(ctx: SimContext, control: Control): void {
  control.keys = [];
  control.frameYaw = null;
  const actor = control.controlled;
  if (!actor) return;
  const locomotion = ctx.world.get<Locomotion>(actor, 'locomotion');
  if (!locomotion) return;
  locomotion.input = [0, 0];
  locomotion.facing = null;
}

