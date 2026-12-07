import type { CommandOutcome, GamePackage, SimContext, Waypoint } from '@yuri3d/core';
import { Outfit, Type, Vec3, type InputKey, type LocomotionMode, type Static } from '@yuri3d/schema';

export const Transform = Type.Object({
  position: Vec3, yaw: Type.Number(),
  /** Changes when the host explicitly places the actor at a new position. */
  teleportSeq: Type.Optional(Type.Integer({ minimum: 0 })),
}, { additionalProperties: false });
export type Transform = Static<typeof Transform>;

export const Capsule = Type.Object({ radius: Type.Number({ exclusiveMinimum: 0 }), height: Type.Number({ exclusiveMinimum: 0 }) }, { additionalProperties: false });
export type Capsule = Static<typeof Capsule>;

/** The character model an actor is drawn with, and which of its parts and other models' parts it wears. */
/** `character` names a character of the project, whose look, springs and outfit the body then takes. Its model should be `asset`. */
export const Avatar = Type.Object({ asset: Type.String(), outfit: Type.Optional(Outfit), character: Type.Optional(Type.String({ minLength: 1, maxLength: 64, pattern: '^[a-z0-9][a-z0-9-]*$' })) }, { additionalProperties: false });
export type Avatar = Static<typeof Avatar>;

export const Wander = Type.Object({
  radius: Type.Number({ exclusiveMinimum: 0 }),
  home: Type.Tuple([Type.Number(), Type.Number()]),
  nextTick: Type.Integer(),
}, { additionalProperties: false });
export type Wander = Static<typeof Wander>;

export const Locomotion = Type.Object({
  walkSpeed: Type.Number({ exclusiveMinimum: 0 }),
  runSpeed: Type.Number({ exclusiveMinimum: 0 }),
  input: Type.Tuple([Type.Number(), Type.Number()]),
  running: Type.Boolean(),
  goal: Type.Union([Type.Tuple([Type.Number(), Type.Number()]), Type.Null()]),
  /** Remaining points on the way to `goal`, ending with it. */
  path: Type.Array(Type.Tuple([Type.Number(), Type.Number()])),
  /** Yaw to hold under direct input, as in first person. Null turns the actor toward its movement. */
  facing: Type.Union([Type.Number(), Type.Null()]),
  /** How the latest navigation ended, for whoever started it. */
  finished: Type.Union([Type.Object({ actionId: Type.Union([Type.String(), Type.Null()]), result: Type.Union([Type.Literal('completed'), Type.Literal('blocked'), Type.Literal('cancelled')]) }, { additionalProperties: false }), Type.Null()]),
  actionId: Type.Union([Type.String(), Type.Null()]),
  speed: Type.Number(),
  mode: Type.Union([Type.Literal('idle'), Type.Literal('walk'), Type.Literal('run')]),
  grounded: Type.Boolean(),
  fallSpeed: Type.Number(),
  stuckTicks: Type.Integer(),
  /** Set by whatever incapacitates an actor. It stays where it is, and cannot act. */
  disabled: Type.Optional(Type.Boolean()),
  /** New routes tried on this walk after getting stuck. */
  replans: Type.Optional(Type.Integer({ minimum: 0 })),
}, { additionalProperties: false });
export type Locomotion = Static<typeof Locomotion>;

export function newLocomotion(walkSpeed = 1.4, runSpeed = 3.2): Locomotion {
  return { walkSpeed, runSpeed, input: [0, 0], running: false, goal: null, path: [], facing: null, finished: null, actionId: null, speed: 0, mode: 'idle', grounded: false, fallSpeed: 0, stuckTicks: 0 };
}

const TURN_RATE = 10; // rad/s
const GRAVITY = 9.81;
const ARRIVE_DISTANCE = 0.12;
const WAYPOINT_DISTANCE = 0.2;
const STUCK_TICKS = 45;
const MOVING_FRACTION = 0.15;
/** Another actor in the way gets this many routes around them before the walk counts as blocked. */
const MAX_REPLANS = 2;
const AVOID_WITHIN = 3;
const AVOID_MARGIN = 0.1;
const STEP_BACK = 0.35;

const MoveCommand = Type.Object({
  type: Type.Literal('Move'),
  actor: Type.String(),
  x: Type.Number({ minimum: -1, maximum: 1 }),
  z: Type.Number({ minimum: -1, maximum: 1 }),
  run: Type.Optional(Type.Boolean()),
  facing: Type.Optional(Type.Number()),
}, { additionalProperties: false });

const MoveToCommand = Type.Object({
  type: Type.Literal('MoveTo'),
  actor: Type.String(),
  x: Type.Number({ minimum: -1e5, maximum: 1e5 }),
  z: Type.Number({ minimum: -1e5, maximum: 1e5 }),
  run: Type.Optional(Type.Boolean()),
}, { additionalProperties: false });

const StopCommand = Type.Object({ type: Type.Literal('Stop'), actor: Type.String() }, { additionalProperties: false });

function actorLocomotion(ctx: SimContext, actor: string): Locomotion | CommandOutcome {
  const locomotion = ctx.world.get<Locomotion>(actor, 'locomotion');
  return locomotion ?? { status: 'rejected', code: 'UNKNOWN_ACTOR', message: `No movable actor: ${actor}` };
}

const isOutcome = (value: Locomotion | CommandOutcome): value is CommandOutcome => 'status' in value;

function finishAction(ctx: SimContext, actor: string, l: Locomotion, type: 'action.completed' | 'action.blocked' | 'action.cancelled'): void {
  ctx.emit(type, { actor, actionId: l.actionId });
  l.finished = { actionId: l.actionId, result: type === 'action.completed' ? 'completed' : type === 'action.blocked' ? 'blocked' : 'cancelled' };
  l.goal = null;
  l.path = [];
  l.actionId = null;
  l.stuckTicks = 0;
  l.replans = 0;
}

/** Looks for a way past the actors nearby. Navigation ignores them until one is actually in the way. */
function replanAround(ctx: SimContext, actor: string, l: Locomotion, position: Vec3): boolean {
  if (!ctx.navigation || !l.goal || (l.replans ?? 0) >= MAX_REPLANS) return false;
  const own = ctx.world.get<Capsule>(actor, 'capsule')?.radius ?? 0;
  const nearby = ctx.world.query('transform', 'capsule').filter((other) => other !== actor).flatMap((other) => {
    const [x, , z] = ctx.world.get<Transform>(other, 'transform')!.position;
    const distance = Math.hypot(x - position[0], z - position[2]);
    return distance > AVOID_WITHIN ? [] : [{ x, z, distance, radius: ctx.world.get<Capsule>(other, 'capsule')!.radius + own + AVOID_MARGIN }];
  });
  const closest = nearby.reduce<(typeof nearby)[number] | null>((best, other) => (!best || other.distance < best.distance ? other : best), null);
  if (!closest) return false;
  // Touching capsules can only separate: Rapier's controller refuses even a sideways move. So step back first.
  const away = closest.distance > 1e-3 ? 1 / closest.distance : 0;
  const back: Waypoint = [position[0] + (position[0] - closest.x) * away * STEP_BACK, position[2] + (position[2] - closest.z) * away * STEP_BACK];
  const find = (a: Waypoint, b: Waypoint, avoid?: readonly { x: number; z: number; radius: number }[]) => (
    ctx.navigation!.findPath3D
      ? ctx.navigation!.findPath3D([a[0], position[1], a[1]], [b[0], position[1], b[1]], avoid)
      : ctx.navigation!.findPath(a, b, avoid)
  );
  const path = find(back, l.goal, nearby);
  if (!path || !find([position[0], position[2]], back)) return false;
  l.path = [back, ...path];
  l.replans = (l.replans ?? 0) + 1;
  l.stuckTicks = 0;
  return true;
}

/** Starts a walk along a found path. Rejected if none exists, leaving any current walk alone. */
export function navigateTo(ctx: SimContext, actor: string, x: number, z: number, run = false): CommandOutcome {
  const l = actorLocomotion(ctx, actor);
  if (isOutcome(l)) return l;
  const position = ctx.world.get<Transform>(actor, 'transform')?.position;
  const goal: Waypoint = [x, z];
  const path = position && ctx.navigation
    ? (ctx.navigation.findPath3D
      ? ctx.navigation.findPath3D(position, [x, position[1], z])
      : ctx.navigation.findPath([position[0], position[2]], goal))
    : [goal];
  if (!path) return { status: 'rejected', code: 'NO_PATH', message: `No path to ${x.toFixed(2)}, ${z.toFixed(2)}` };
  if (l.goal) finishAction(ctx, actor, l, 'action.cancelled');
  l.input = [0, 0];
  l.facing = null;
  l.goal = goal;
  l.path = path;
  l.running = run;
  l.actionId = ctx.newActionId();
  return { status: 'accepted', actionId: l.actionId };
}

/** Ends any walk under way, reporting it as cancelled. */
export function stopNavigation(ctx: SimContext, actor: string): void {
  const l = ctx.world.get<Locomotion>(actor, 'locomotion');
  if (l?.goal) finishAction(ctx, actor, l, 'action.cancelled');
}

/** Sets direct movement. Pushing in a direction takes over from any walk under way. */
export function setDirectMove(ctx: SimContext, actor: string, x: number, z: number, run: boolean, facing: number | null): CommandOutcome {
  const l = actorLocomotion(ctx, actor);
  if (isOutcome(l)) return l;
  if (l.goal && (x !== 0 || z !== 0)) finishAction(ctx, actor, l, 'action.cancelled');
  l.input = [x, z];
  l.running = run;
  l.facing = facing;
  return { status: 'accepted' };
}

function shortestAngle(from: number, to: number): number {
  const delta = (to - from) % (Math.PI * 2);
  return delta > Math.PI ? delta - Math.PI * 2 : delta < -Math.PI ? delta + Math.PI * 2 : delta;
}

function decideWander(ctx: SimContext): void {
  for (const actor of ctx.world.query('wander', 'locomotion')) {
    const wander = ctx.world.get<Wander>(actor, 'wander')!;
    const locomotion = ctx.world.get<Locomotion>(actor, 'locomotion')!;
    if (locomotion.goal || ctx.tick < wander.nextTick) continue;
    const angle = ctx.rng.range(0, Math.PI * 2);
    const distance = ctx.rng.range(0.5, wander.radius);
    wander.nextTick = ctx.tick + Math.round(ctx.rng.range(30, 180));
    ctx.submit({ type: 'MoveTo', actor, x: wander.home[0] + Math.sin(angle) * distance, z: wander.home[1] + Math.cos(angle) * distance });
  }
}

function moveActors(ctx: SimContext): void {
  const physics = ctx.physics;
  if (!physics) return; // a story scene has no actors in space
  for (const actor of ctx.world.query('transform', 'capsule', 'locomotion')) {
    const transform = ctx.world.get<Transform>(actor, 'transform')!;
    const l = ctx.world.get<Locomotion>(actor, 'locomotion')!;

    let dirX = l.disabled ? 0 : l.input[0];
    let dirZ = l.disabled ? 0 : l.input[1];
    if (l.disabled && l.goal) finishAction(ctx, actor, l, 'action.cancelled');
    if (l.goal) {
      while (l.path.length > 1 && Math.hypot(l.path[0]![0] - transform.position[0], l.path[0]![1] - transform.position[2]) <= WAYPOINT_DISTANCE) l.path.shift();
      const next = l.path[0] ?? l.goal;
      const toX = next[0] - transform.position[0];
      const toZ = next[1] - transform.position[2];
      const distance = Math.hypot(toX, toZ);
      if (distance <= ARRIVE_DISTANCE && l.path.length <= 1) {
        finishAction(ctx, actor, l, 'action.completed');
        dirX = dirZ = 0;
      } else {
        dirX = toX / distance;
        dirZ = toZ / distance;
      }
    }
    const inputLength = Math.hypot(dirX, dirZ);
    if (inputLength > 1) {
      dirX /= inputLength;
      dirZ /= inputLength;
    }
    const wantsMove = inputLength > 1e-3;
    const wantedYaw = !l.goal && l.facing !== null ? l.facing : wantsMove ? Math.atan2(dirX, dirZ) : null;
    if (wantedYaw !== null) {
      const turn = shortestAngle(transform.yaw, wantedYaw);
      const maxTurn = TURN_RATE * ctx.dt;
      transform.yaw += Math.abs(turn) <= maxTurn ? turn : Math.sign(turn) * maxTurn;
    }

    const targetSpeed = l.running ? l.runSpeed : l.walkSpeed;
    const scale = Math.min(1, inputLength);
    l.fallSpeed = l.grounded ? 0 : l.fallSpeed + GRAVITY * ctx.dt;
    const wanted = targetSpeed * scale * ctx.dt;
    const before = transform.position;
    // Grounded actors stay down through the controller's ground snap. Pressing them into the
    // floor each tick makes Rapier 0.21's controller stall against it.
    const result = physics.moveCapsule(actor, [dirX * targetSpeed * ctx.dt, l.grounded ? 0 : -l.fallSpeed * ctx.dt, dirZ * targetSpeed * ctx.dt]);
    const moved = Math.hypot(result.position[0] - before[0], result.position[2] - before[2]);
    transform.position = result.position;
    l.grounded = result.grounded;
    l.speed = moved / ctx.dt;
    const mode: LocomotionMode = l.speed < 0.05 ? 'idle' : l.speed > (l.walkSpeed + l.runSpeed) / 2 ? 'run' : 'walk';
    l.mode = mode;

    if (l.goal) {
      l.stuckTicks = moved < wanted * MOVING_FRACTION ? l.stuckTicks + 1 : 0;
      if (l.stuckTicks >= STUCK_TICKS && !replanAround(ctx, actor, l, transform.position)) finishAction(ctx, actor, l, 'action.blocked');
    }
  }
}

export const locomotionPackage: GamePackage = {
  id: 'gameplay.locomotion',
  version: '1.0.0',
  components: { transform: Transform, capsule: Capsule, avatar: Avatar, locomotion: Locomotion, wander: Wander },
  systems: [
    { id: 'locomotion.wander', phase: 'decision', run: decideWander },
    { id: 'locomotion.move', phase: 'locomotion', run: moveActors },
  ],
  commands: [
    {
      type: 'Move',
      schema: MoveCommand,
      handle(command: Static<typeof MoveCommand>, ctx) {
        return setDirectMove(ctx, command.actor, command.x, command.z, command.run ?? false, command.facing ?? null);
      },
    },
    {
      type: 'MoveTo',
      schema: MoveToCommand,
      handle(command: Static<typeof MoveToCommand>, ctx) {
        return navigateTo(ctx, command.actor, command.x, command.z, command.run ?? false);
      },
    },
    {
      type: 'Stop',
      schema: StopCommand,
      handle(command: Static<typeof StopCommand>, ctx) {
        const l = actorLocomotion(ctx, command.actor);
        if (isOutcome(l)) return l;
        if (l.goal) finishAction(ctx, command.actor, l, 'action.cancelled');
        l.input = [0, 0];
        return { status: 'accepted' };
      },
    },
  ],
};

/** The M0 control scheme: movement is relative to the fixed follow camera, which looks toward -Z. */
export function keysToMove(keys: readonly InputKey[]): { x: number; z: number; run: boolean } {
  const held = new Set(keys);
  const x = (held.has('right') ? 1 : 0) - (held.has('left') ? 1 : 0);
  const z = (held.has('back') ? 1 : 0) - (held.has('forward') ? 1 : 0);
  const length = Math.hypot(x, z) || 1;
  return { x: x / length, z: z / length, run: held.has('run') };
}
