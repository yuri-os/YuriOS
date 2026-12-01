import type { Command, CommandOutcome, GamePackage, SimContext, Waypoint } from '@yuri3d/core';
import { navigateTo, stopNavigation, type Capsule, type Locomotion, type Transform } from '@yuri3d/gameplay-locomotion';
import { Type, Vec3, type StaticBox, type Static } from '@yuri3d/schema';

export const Interactable = Type.Object({
  label: Type.String(),
  verbs: Type.Array(Type.String(), { minItems: 1 }),
  /** Verbs that make no sense at the moment, such as harvesting bare soil. They can still be queued. */
  disabled: Type.Optional(Type.Array(Type.String())),
  /** Reach, from the actor's center to the target's surface. */
  range: Type.Number({ exclusiveMinimum: 0 }),
  uses: Type.Integer({ minimum: 0 }),
}, { additionalProperties: false });
export type Interactable = Static<typeof Interactable>;

/** An object in the scene. It has a collider and blocks navigation unless `solid` is false. */
export const Prop = Type.Object({
  halfExtents: Vec3,
  color: Type.Optional(Type.String()),
  solid: Type.Optional(Type.Boolean()),
  /** Opened during play, as an unlocked door is: no longer drawn, and nothing stops at it. */
  opened: Type.Optional(Type.Boolean()),
  /** Added during play, so the scene file does not know about it. */
  placed: Type.Optional(Type.Boolean()),
}, { additionalProperties: false });
export type Prop = Static<typeof Prop>;

const QueueItem = Type.Object({
  id: Type.String(),
  kind: Type.Union([Type.Literal('moveTo'), Type.Literal('interact')]),
  x: Type.Number(),
  z: Type.Number(),
  target: Type.Union([Type.String(), Type.Null()]),
  verb: Type.Union([Type.String(), Type.Null()]),
  run: Type.Boolean(),
  navId: Type.Union([Type.String(), Type.Null()]),
  retries: Type.Integer({ minimum: 0 }),
}, { additionalProperties: false });
type QueueItem = Static<typeof QueueItem>;

export const ActionQueue = Type.Object({ items: Type.Array(QueueItem) }, { additionalProperties: false });
export type ActionQueue = Static<typeof ActionQueue>;

const QueuedAction = Type.Union([
  Type.Object({ kind: Type.Literal('moveTo'), x: Type.Number({ minimum: -1e5, maximum: 1e5 }), z: Type.Number({ minimum: -1e5, maximum: 1e5 }), run: Type.Optional(Type.Boolean()) }, { additionalProperties: false }),
  Type.Object({ kind: Type.Literal('interact'), target: Type.String(), verb: Type.String(), run: Type.Optional(Type.Boolean()) }, { additionalProperties: false }),
]);

const InteractCommand = Type.Object({ type: Type.Literal('Interact'), actor: Type.String(), target: Type.String(), verb: Type.String() }, { additionalProperties: false });
const QueueAction = Type.Object({ type: Type.Literal('QueueAction'), actor: Type.String(), action: QueuedAction }, { additionalProperties: false });
const CancelAction = Type.Object({ type: Type.Literal('CancelAction'), actor: Type.String(), actionId: Type.Optional(Type.String()) }, { additionalProperties: false });
const ReorderAction = Type.Object({ type: Type.Literal('ReorderAction'), actor: Type.String(), actionId: Type.String(), index: Type.Integer({ minimum: 0 }) }, { additionalProperties: false });

export type InteractionCheck = { ok: true } | { ok: false; code: string; message: string };

const MAX_QUEUE = 16;
/** A target that moved away during the walk gets this many fresh approaches. */
const MAX_RETRIES = 2;
const APPROACH_ANGLES = 8;
const APPROACH_FRACTION = 0.6;
const SEE_TOLERANCE = 0.02;

export const Gesture = Type.Object({ name: Type.String(), tick: Type.Integer() }, { additionalProperties: false });
export type Gesture = Static<typeof Gesture>;

type WorldReader = Pick<SimContext, 'world' | 'physics'>;

/** Whether a prop stops actors and navigation at the moment. */
export const propBlocks = (prop: Prop) => prop.solid !== false && prop.opened !== true;

/** Tells navigation the props changed. `sceneBoxes` holds the boxes no prop owns. */
export function refreshNavigation(ctx: Pick<SimContext, 'world' | 'navigation'>, sceneBoxes: readonly StaticBox[]): void {
  if (!ctx.navigation) return;
  const props: StaticBox[] = ctx.world.query('prop', 'transform').flatMap((id) => {
    const prop = ctx.world.get<Prop>(id, 'prop')!;
    return propBlocks(prop) ? [{ id, center: ctx.world.get<Transform>(id, 'transform')!.position, halfExtents: prop.halfExtents }] : [];
  });
  ctx.navigation.setBoxes([...sceneBoxes, ...props]);
}

/** Horizontal distance from a point to the target's surface. */
function distanceToSurface(ctx: WorldReader, target: string, x: number, z: number): number {
  const center = ctx.world.get<Transform>(target, 'transform')!.position;
  const prop = ctx.world.get<Prop>(target, 'prop');
  if (prop) {
    const dx = Math.max(0, Math.abs(x - center[0]) - prop.halfExtents[0]);
    const dz = Math.max(0, Math.abs(z - center[2]) - prop.halfExtents[2]);
    return Math.hypot(dx, dz);
  }
  const radius = ctx.world.get<Capsule>(target, 'capsule')?.radius ?? 0;
  return Math.max(0, Math.hypot(x - center[0], z - center[2]) - radius);
}

/** How far apart an actor standing at `y` and the target are up or down, as on different floors. */
function verticalGap(ctx: WorldReader, actor: string, target: string, y: number): number {
  const center = ctx.world.get<Transform>(target, 'transform')!.position;
  const prop = ctx.world.get<Prop>(target, 'prop');
  const low = prop ? center[1] - prop.halfExtents[1] : center[1];
  const high = prop ? center[1] + prop.halfExtents[1] : center[1] + (ctx.world.get<Capsule>(target, 'capsule')?.height ?? 0);
  const top = y + (ctx.world.get<Capsule>(actor, 'capsule')?.height ?? 1.8);
  return Math.max(0, low - top, y - high);
}

function targetHeight(ctx: WorldReader, target: string): number {
  const center = ctx.world.get<Transform>(target, 'transform')!.position;
  if (ctx.world.get<Prop>(target, 'prop')) return center[1];
  return center[1] + (ctx.world.get<Capsule>(target, 'capsule')?.height ?? 1) * 0.5;
}

function canSee(ctx: WorldReader, actor: string, target: string, x: number, y: number, z: number): boolean {
  if (!ctx.physics) return true;
  const center = ctx.world.get<Transform>(target, 'transform')!.position;
  const height = ctx.world.get<Capsule>(actor, 'capsule')?.height ?? 1.5;
  const origin: Vec3 = [x, y + height * 0.9, z];
  const toX = center[0] - x;
  const toY = targetHeight(ctx, target) - origin[1];
  const toZ = center[2] - z;
  const length = Math.hypot(toX, toY, toZ);
  if (length < 1e-4) return true;
  const hit = ctx.physics.raycast(origin, [toX / length, toY / length, toZ / length], length, actor);
  // A target on the floor has the floor right where the line ends, and rounding decides which comes first.
  return !hit || hit.id === target || hit.distance >= length - SEE_TOLERANCE;
}

/** The one rule for whether an actor can use a target now. Every camera mode and driver uses it. */
export function checkInteraction(ctx: WorldReader, actor: string, target: string, verb: string): InteractionCheck {
  const transform = ctx.world.get<Transform>(actor, 'transform');
  if (!transform) return { ok: false, code: 'UNKNOWN_ACTOR', message: `No actor: ${actor}` };
  if (ctx.world.get<Locomotion>(actor, 'locomotion')?.disabled) return { ok: false, code: 'INCAPACITATED', message: `${actor} cannot do that now` };
  const interactable = ctx.world.get<Interactable>(target, 'interactable');
  if (!interactable || !ctx.world.get(target, 'transform')) return { ok: false, code: 'UNKNOWN_TARGET', message: `Cannot interact with ${target}` };
  if (actor === target) return { ok: false, code: 'INVALID_TARGET', message: 'An actor cannot interact with itself' };
  if (!interactable.verbs.includes(verb)) return { ok: false, code: 'UNKNOWN_VERB', message: `${target} does not support ${verb}` };
  if (interactable.disabled?.includes(verb)) return { ok: false, code: 'NOT_NOW', message: `${interactable.label} cannot ${verb} right now` };
  const [x, y, z] = transform.position;
  if (distanceToSurface(ctx, target, x, z) > interactable.range || verticalGap(ctx, actor, target, y) > interactable.range) return { ok: false, code: 'OUT_OF_RANGE', message: `${target} is out of range` };
  if (!canSee(ctx, actor, target, x, y, z)) return { ok: false, code: 'OBSTRUCTED', message: `Something is between ${actor} and ${target}` };
  return { ok: true };
}

/** What an actor could do right now, for prompts and play observations. */
export function availableInteractions(ctx: WorldReader, actor: string): { target: string; label: string; verbs: string[] }[] {
  const out: { target: string; label: string; verbs: string[] }[] = [];
  for (const target of ctx.world.query('interactable', 'transform')) {
    if (target === actor) continue;
    const interactable = ctx.world.get<Interactable>(target, 'interactable')!;
    const verbs = interactable.verbs.filter((verb) => checkInteraction(ctx, actor, target, verb).ok);
    if (verbs.length > 0) out.push({ target, label: interactable.label, verbs });
  }
  return out;
}

function cancelledOutcome(ctx: SimContext, actor: string, item: QueueItem, wasActive: boolean): void {
  if (wasActive && item.navId) stopNavigation(ctx, actor);
  ctx.emit('queue.cancelled', { actor, actionId: item.id });
}

/** Drops an actor's queued actions and stops any walk they started. */
export function clearActionQueue(ctx: SimContext, actor: string): void {
  const queue = ctx.world.get<ActionQueue>(actor, 'actionQueue');
  if (!queue) return;
  queue.items.forEach((item, index) => cancelledOutcome(ctx, actor, item, index === 0));
  queue.items.length = 0;
}

/** Points around a target that are in reach of it, ordered so the choice is repeatable. */
function approachPoints(ctx: SimContext, target: string): Waypoint[] {
  const center = ctx.world.get<Transform>(target, 'transform')!.position;
  const prop = ctx.world.get<Prop>(target, 'prop');
  const radius = ctx.world.get<Capsule>(target, 'capsule')?.radius ?? 0;
  const standoff = ctx.world.get<Interactable>(target, 'interactable')!.range * APPROACH_FRACTION;
  const points: Waypoint[] = [];
  for (let i = 0; i < APPROACH_ANGLES; i++) {
    const angle = (i / APPROACH_ANGLES) * Math.PI * 2;
    const dirX = Math.sin(angle);
    const dirZ = Math.cos(angle);
    // Distance from the center to the target's surface along this direction.
    const surface = prop
      ? Math.min(prop.halfExtents[0] / Math.max(1e-6, Math.abs(dirX)), prop.halfExtents[2] / Math.max(1e-6, Math.abs(dirZ)))
      : radius;
    points.push([center[0] + dirX * (surface + standoff), center[2] + dirZ * (surface + standoff)]);
  }
  return points;
}

function pathLength(from: Waypoint, path: Waypoint[]): number {
  let total = 0;
  let previous = from;
  for (const point of path) {
    total += Math.hypot(point[0] - previous[0], point[1] - previous[1]);
    previous = point;
  }
  return total;
}

/** Starts the walk to the best reachable point in reach of the target. */
function startApproach(ctx: SimContext, actor: string, item: QueueItem): CommandOutcome {
  const target = item.target!;
  const position = ctx.world.get<Transform>(actor, 'transform')!.position;
  const from: Waypoint = [position[0], position[2]];
  let best: Waypoint | null = null;
  let bestLength = Infinity;
  for (const point of approachPoints(ctx, target)) {
    const path = ctx.navigation
      ? (ctx.navigation.findPath3D
        ? ctx.navigation.findPath3D(position, [point[0], position[1], point[1]])
        : ctx.navigation.findPath(from, point))
      : [point];
    if (!path) continue;
    if (!canSee(ctx, actor, target, point[0], position[1], point[1])) continue;
    const length = pathLength(from, path);
    if (length < bestLength) {
      best = point;
      bestLength = length;
    }
  }
  if (!best) return { status: 'rejected', code: 'UNREACHABLE', message: `No reachable point near ${target}` };
  return navigateTo(ctx, actor, best[0], best[1], item.run);
}

/** Runs a verb. Returning a refusal means nothing happened, so it must change nothing before refusing. */
export type VerbHandler = (ctx: SimContext, actor: string, target: string) => void | { code: string; message: string };

/** Plays the one-shot interaction motion. */
export function playGesture(ctx: SimContext, actor: string): void {
  ctx.world.set<Gesture>(actor, 'gesture', { name: 'interact', tick: ctx.tick });
}

function faceTarget(ctx: SimContext, actor: string, target: string): void {
  const transform = ctx.world.get<Transform>(actor, 'transform');
  const center = ctx.world.get<Transform>(target, 'transform');
  if (!transform || !center) return;
  transform.yaw = Math.atan2(center.position[0] - transform.position[0], center.position[2] - transform.position[2]);
}

export function createInteractionPackage(handlers: Record<string, VerbHandler> = {}): GamePackage {
  const perform = (ctx: SimContext, actor: string, target: string, verb: string): InteractionCheck => {
    const refused = handlers[verb]?.(ctx, actor, target);
    if (refused) return { ok: false, ...refused };
    // Using something can use it up, as picking up an item does.
    const interactable = ctx.world.get<Interactable>(target, 'interactable');
    if (interactable) interactable.uses += 1;
    faceTarget(ctx, actor, target);
    if (!handlers[verb]) playGesture(ctx, actor);
    ctx.emit('interaction.completed', { actor, target, verb, uses: interactable?.uses ?? 1 });
    return { ok: true };
  };

  const finish = (ctx: SimContext, actor: string, queue: ActionQueue, event: 'queue.completed' | 'queue.failed', detail: Record<string, unknown> = {}) => {
    const item = queue.items.shift()!;
    ctx.emit(event, { actor, actionId: item.id, kind: item.kind, target: item.target, ...detail });
  };

  const runQueues = (ctx: SimContext) => {
    for (const actor of ctx.world.query('actionQueue', 'locomotion')) {
      const queue = ctx.world.get<ActionQueue>(actor, 'actionQueue')!;
      const item = queue.items[0];
      if (!item) continue;
      const locomotion = ctx.world.get<Locomotion>(actor, 'locomotion')!;

      if (item.navId === null) {
        if (item.kind === 'interact') {
          const check = checkInteraction(ctx, actor, item.target!, item.verb!);
          if (check.ok) {
            const done = perform(ctx, actor, item.target!, item.verb!);
            if (done.ok) finish(ctx, actor, queue, 'queue.completed');
            else finish(ctx, actor, queue, 'queue.failed', { code: done.code, message: done.message });
            continue;
          }
          if (check.code !== 'OUT_OF_RANGE' && check.code !== 'OBSTRUCTED') {
            finish(ctx, actor, queue, 'queue.failed', { code: check.code, message: check.message });
            continue;
          }
        }
        const started = item.kind === 'interact' ? startApproach(ctx, actor, item) : navigateTo(ctx, actor, item.x, item.z, item.run);
        if (started.status === 'rejected') finish(ctx, actor, queue, 'queue.failed', { code: started.code, message: started.message });
        else {
          item.navId = started.actionId ?? null;
          ctx.emit('queue.started', { actor, actionId: item.id, kind: item.kind, target: item.target });
        }
        continue;
      }

      if (locomotion.actionId === item.navId) continue; // still walking
      const result = locomotion.finished?.actionId === item.navId ? locomotion.finished.result : 'cancelled';
      if (result === 'blocked') {
        finish(ctx, actor, queue, 'queue.failed', { code: 'BLOCKED', message: 'The way was blocked' });
      } else if (result === 'cancelled') {
        ctx.emit('queue.cancelled', { actor, actionId: item.id });
        queue.items.shift();
      } else if (item.kind === 'moveTo') {
        finish(ctx, actor, queue, 'queue.completed');
      } else {
        const check = checkInteraction(ctx, actor, item.target!, item.verb!);
        if (check.ok) {
          const done = perform(ctx, actor, item.target!, item.verb!);
          if (done.ok) finish(ctx, actor, queue, 'queue.completed');
          else finish(ctx, actor, queue, 'queue.failed', { code: done.code, message: done.message });
        } else if (item.retries < MAX_RETRIES) {
          item.retries += 1;
          item.navId = null;
        } else {
          finish(ctx, actor, queue, 'queue.failed', { code: check.code, message: check.message });
        }
      }
    }
  };

  const queueOf = (ctx: SimContext, actor: string): ActionQueue | CommandOutcome =>
    ctx.world.get<ActionQueue>(actor, 'actionQueue') ?? { status: 'rejected', code: 'UNKNOWN_ACTOR', message: `No actor with a queue: ${actor}` };
  const isOutcome = (value: ActionQueue | CommandOutcome): value is CommandOutcome => 'status' in value;

  return {
    id: 'gameplay.interaction',
    version: '1.0.0',
    describe(event) {
      if (event.type === 'queue.failed') return String(event.data['message'] ?? 'That did not work');
      if (event.type === 'command.outcome' && event.data['status'] === 'rejected' && event.data['command'] === 'Interact') return String(event.data['message']);
      return null;
    },
    dependencies: { 'gameplay.locomotion': '1.0.0' },
    components: { interactable: Interactable, prop: Prop, actionQueue: ActionQueue, gesture: Gesture },
    systems: [{ id: 'interaction.queues', phase: 'decision', run: runQueues }],
    commands: [
      {
        type: 'Interact',
        schema: InteractCommand,
        handle(command: Static<typeof InteractCommand>, ctx) {
          const check = checkInteraction(ctx, command.actor, command.target, command.verb);
          if (!check.ok) return { status: 'rejected', code: check.code, message: check.message };
          const done = perform(ctx, command.actor, command.target, command.verb);
          if (!done.ok) return { status: 'rejected', code: done.code, message: done.message };
          return { status: 'accepted' };
        },
      },
      {
        type: 'QueueAction',
        schema: QueueAction,
        handle(command: Static<typeof QueueAction>, ctx) {
          const queue = queueOf(ctx, command.actor);
          if (isOutcome(queue)) return queue;
          if (queue.items.length >= MAX_QUEUE) return { status: 'rejected', code: 'QUEUE_FULL', message: `At most ${MAX_QUEUE} queued actions` };
          const action = command.action;
          if (action.kind === 'interact') {
            const interactable = ctx.world.get<Interactable>(action.target, 'interactable');
            if (!interactable) return { status: 'rejected', code: 'UNKNOWN_TARGET', message: `Cannot interact with ${action.target}` };
            if (!interactable.verbs.includes(action.verb)) return { status: 'rejected', code: 'UNKNOWN_VERB', message: `${action.target} does not support ${action.verb}` };
          }
          const id = ctx.newActionId();
          queue.items.push({
            id,
            kind: action.kind,
            x: action.kind === 'moveTo' ? action.x : 0,
            z: action.kind === 'moveTo' ? action.z : 0,
            target: action.kind === 'interact' ? action.target : null,
            verb: action.kind === 'interact' ? action.verb : null,
            run: action.run ?? false,
            navId: null,
            retries: 0,
          });
          return { status: 'accepted', actionId: id };
        },
      },
      {
        type: 'CancelAction',
        schema: CancelAction,
        handle(command: Static<typeof CancelAction>, ctx) {
          const queue = queueOf(ctx, command.actor);
          if (isOutcome(queue)) return queue;
          if (!command.actionId) {
            clearActionQueue(ctx, command.actor);
            return { status: 'accepted' };
          }
          const index = queue.items.findIndex((item) => item.id === command.actionId);
          if (index < 0) return { status: 'rejected', code: 'UNKNOWN_ACTION', message: `No queued action ${command.actionId}` };
          const [item] = queue.items.splice(index, 1);
          cancelledOutcome(ctx, command.actor, item!, index === 0);
          return { status: 'accepted' };
        },
      },
      {
        type: 'ReorderAction',
        schema: ReorderAction,
        handle(command: Static<typeof ReorderAction>, ctx) {
          const queue = queueOf(ctx, command.actor);
          if (isOutcome(queue)) return queue;
          const from = queue.items.findIndex((item) => item.id === command.actionId);
          if (from < 0) return { status: 'rejected', code: 'UNKNOWN_ACTION', message: `No queued action ${command.actionId}` };
          const to = Math.min(command.index, queue.items.length - 1);
          if (from === to) return { status: 'accepted' };
          // A walk already under way would otherwise keep going toward the old first action.
          for (const item of [queue.items[0]!, queue.items[to]!]) {
            if (item.navId) {
              stopNavigation(ctx, command.actor);
              item.navId = null;
            }
          }
          const [moved] = queue.items.splice(from, 1);
          queue.items.splice(to, 0, moved!);
          return { status: 'accepted' };
        },
      },
    ],
  };
}

export type { Command };
