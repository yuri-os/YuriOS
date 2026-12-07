import type { GamePackage, SimContext, SimEvent, World } from '@yuri3d/core';
import { refreshNavigation, type Prop, type VerbHandler } from '@yuri3d/gameplay-interaction';
import { stopNavigation, type Capsule, type Locomotion, type Transform } from '@yuri3d/gameplay-locomotion';
import { Type, type Lift, type StaticBox, type Static, type Vec3 } from '@yuri3d/schema';

/**
 * Lifts between floors. A car is drawn only at its stops: each stop has its own car, closed by a door
 * prop. Calling the lift or choosing a floor closes the doors, waits as long as the trip would take,
 * moves whoever is in the car to the same place in the car at the other stop, and opens the doors.
 */

/** A lift's state, on the entity `lift.<id>`. */
export const LiftCar = Type.Object({
  /** The stop the car is at, or is leaving. */
  at: Type.Integer({ minimum: 0 }),
  /** Where it is going, once its doors have closed. */
  target: Type.Union([Type.Integer({ minimum: 0 }), Type.Null()]),
  phase: Type.Union([Type.Literal('idle'), Type.Literal('open'), Type.Literal('closing'), Type.Literal('moving')]),
  /** Ticks until the phase ends. */
  ticks: Type.Integer({ minimum: 0 }),
  /** Who is riding, from the moment the car leaves. */
  riders: Type.Array(Type.String()),
}, { additionalProperties: false });
export type LiftCar = Static<typeof LiftCar>;

const SECONDS_OPEN = 8;
const SECONDS_CLOSING = 1.2;
const DEFAULT_SPEED = 6;
/** Time spent starting and stopping, whatever the distance. */
const SECONDS_START_STOP = 2;
/** An actor nearer the doorway than this keeps the doors from closing on them. */
const DOORWAY_CLEARANCE = 0.45;

export const liftEntity = (lift: Lift) => `lift.${lift.id}`;
export const goVerb = (label: string) => `go to ${label}`;

const ticksFor = (seconds: number, dt: number) => Math.max(1, Math.round(seconds / dt));

/** Whether a point is inside a car at a stop, standing on its floor. */
function inCar(lift: Lift, stop: number, position: Vec3): boolean {
  const car = lift.stops[stop]!.car;
  const [hx, hy, hz] = lift.halfExtents;
  return Math.abs(position[0] - car[0]) <= hx && Math.abs(position[2] - car[2]) <= hz && position[1] >= car[1] - 0.3 && position[1] <= car[1] + hy * 2;
}

/** Actors in the car at a stop. */
function actorsIn(world: World, lift: Lift, stop: number): string[] {
  return world.query('transform', 'capsule').filter((id) => inCar(lift, stop, world.get<Transform>(id, 'transform')!.position));
}

function setDoor(ctx: SimContext, door: string, open: boolean, sceneBoxes: readonly StaticBox[]): void {
  const prop = ctx.world.get<Prop>(door, 'prop');
  const transform = ctx.world.get<Transform>(door, 'transform');
  if (!prop || !transform || (prop.opened === true) === open) return;
  prop.opened = open;
  if (open) ctx.physics?.removeBody(door);
  else ctx.physics?.addStaticBox(door, transform.position, prop.halfExtents);
  refreshNavigation(ctx, sceneBoxes);
}

/** Whether anyone stands in the doorway at a stop, where a closing door would shut on them. */
function doorwayBusy(ctx: SimContext, door: string): boolean {
  const prop = ctx.world.get<Prop>(door, 'prop');
  const center = ctx.world.get<Transform>(door, 'transform')?.position;
  if (!prop || !center) return false;
  return ctx.world.query('transform', 'capsule').some((id) => {
    const [x, y, z] = ctx.world.get<Transform>(id, 'transform')!.position;
    const radius = ctx.world.get<Capsule>(id, 'capsule')!.radius;
    const reach = radius + DOORWAY_CLEARANCE;
    return Math.abs(x - center[0]) <= prop.halfExtents[0] + reach && Math.abs(z - center[2]) <= prop.halfExtents[2] + reach && y < center[1] + prop.halfExtents[1] && y > center[1] - prop.halfExtents[1] - 0.5;
  });
}

/** Moves an actor at once, as the lift does. */
function carry(ctx: SimContext, actor: string, offset: Vec3): void {
  const transform = ctx.world.get<Transform>(actor, 'transform');
  const capsule = ctx.world.get<Capsule>(actor, 'capsule');
  if (!transform || !capsule) return;
  stopNavigation(ctx, actor);
  transform.position = [transform.position[0] + offset[0], transform.position[1] + offset[1], transform.position[2] + offset[2]];
  const locomotion = ctx.world.get<Locomotion>(actor, 'locomotion');
  if (locomotion) locomotion.fallSpeed = 0;
  if (ctx.physics) {
    ctx.physics.removeBody(actor);
    ctx.physics.addCapsule(actor, transform.position, capsule.radius, capsule.height);
  }
}

export interface LiftPackage {
  package: GamePackage;
  /** Verb handlers for the interaction package: `call`, and `go to <label>` for every stop. */
  verbs: Record<string, VerbHandler>;
}

/** `sceneBoxes` are the boxes no prop owns, for refreshing navigation when doors open and close. */
export function createLiftPackage(lifts: readonly Lift[], sceneBoxes: readonly StaticBox[]): LiftPackage {
  const byCall = new Map<string, { lift: Lift; stop: number }>();
  const byPanel = new Map<string, { lift: Lift; stop: number }>();
  for (const lift of lifts) {
    lift.stops.forEach((stop, index) => {
      byCall.set(stop.call, { lift, stop: index });
      byPanel.set(stop.panel, { lift, stop: index });
    });
  }
  const carOf = (world: World, lift: Lift) => world.get<LiftCar>(liftEntity(lift), 'lift');

  /** Sends the car to a stop: it closes its doors first, if they are open. */
  const send = (ctx: SimContext, lift: Lift, car: LiftCar, to: number) => {
    car.target = to;
    car.phase = 'closing';
    car.ticks = ticksFor(SECONDS_CLOSING, ctx.dt);
  };

  const open = (ctx: SimContext, lift: Lift, car: LiftCar) => {
    setDoor(ctx, lift.stops[car.at]!.door, true, sceneBoxes);
    car.phase = 'open';
    car.ticks = ticksFor(SECONDS_OPEN, ctx.dt);
  };

  const call: VerbHandler = (ctx, _actor, target) => {
    const found = byCall.get(target);
    if (!found) return { code: 'NOT_A_LIFT', message: `${target} does not call a lift` };
    const { lift, stop } = found;
    const car = carOf(ctx.world, lift);
    if (!car) return { code: 'NOT_A_LIFT', message: `${target} does not call a lift` };
    if (car.phase === 'moving' || (car.phase === 'closing' && car.target !== null && car.target !== stop)) return { code: 'LIFT_BUSY', message: 'The lift is on its way somewhere else' };
    if (car.at === stop) {
      if (car.phase === 'open') car.ticks = ticksFor(SECONDS_OPEN, ctx.dt);
      else open(ctx, lift, car);
      car.target = null;
      ctx.emit('lift.opened', { lift: lift.id, stop: lift.stops[stop]!.id, label: lift.stops[stop]!.label });
      return;
    }
    send(ctx, lift, car, stop);
    ctx.emit('lift.called', { lift: lift.id, stop: lift.stops[stop]!.id, label: lift.stops[stop]!.label });
  };

  const verbs: Record<string, VerbHandler> = { call };
  for (const lift of lifts) {
    lift.stops.forEach((destination, to) => {
      verbs[goVerb(destination.label)] = (ctx, _actor, target) => {
        const found = byPanel.get(target);
        if (!found || found.lift !== lift) return { code: 'NOT_A_LIFT', message: `${target} has no button for ${destination.label}` };
        const car = carOf(ctx.world, lift);
        if (!car || car.at !== found.stop || car.phase === 'moving') return { code: 'LIFT_BUSY', message: 'The lift is not here' };
        if (to === found.stop) return { code: 'ALREADY_HERE', message: `This is ${destination.label}` };
        send(ctx, lift, car, to);
        ctx.emit('lift.chosen', { lift: lift.id, label: destination.label });
      };
    });
  }

  const step = (ctx: SimContext) => {
    for (const lift of lifts) {
      const car = carOf(ctx.world, lift);
      if (!car || car.phase === 'idle') continue;
      if (car.ticks > 0) car.ticks -= 1;
      if (car.ticks > 0) continue;
      const here = lift.stops[car.at]!;
      if (car.phase === 'open') {
        // Doors close by themselves after a while, unless someone stands in the way.
        if (doorwayBusy(ctx, here.door)) car.ticks = ticksFor(1, ctx.dt);
        else {
          car.phase = 'closing';
          car.ticks = ticksFor(SECONDS_CLOSING, ctx.dt);
        }
      } else if (car.phase === 'closing') {
        if (doorwayBusy(ctx, here.door)) {
          car.ticks = ticksFor(1, ctx.dt);
          continue;
        }
        setDoor(ctx, here.door, false, sceneBoxes);
        if (car.target === null || car.target === car.at) {
          car.phase = 'idle';
          car.target = null;
          continue;
        }
        const there = lift.stops[car.target]!;
        const distance = Math.hypot(there.car[0] - here.car[0], there.car[1] - here.car[1], there.car[2] - here.car[2]);
        car.phase = 'moving';
        car.riders = actorsIn(ctx.world, lift, car.at);
        car.ticks = ticksFor(SECONDS_START_STOP + distance / (lift.speed ?? DEFAULT_SPEED), ctx.dt);
        ctx.emit('lift.departed', { lift: lift.id, from: here.label, to: there.label, up: there.car[1] > here.car[1], riders: [...car.riders] });
      } else if (car.phase === 'moving' && car.target !== null) {
        const there = lift.stops[car.target]!;
        const offset: Vec3 = [there.car[0] - here.car[0], there.car[1] - here.car[1], there.car[2] - here.car[2]];
        // Only those still inside ride: anyone who somehow left stays where they are.
        for (const rider of car.riders) {
          const position = ctx.world.get<Transform>(rider, 'transform')?.position;
          if (position && inCar(lift, car.at, position)) carry(ctx, rider, offset);
        }
        const riders = car.riders;
        car.riders = [];
        car.at = car.target;
        car.target = null;
        open(ctx, lift, car);
        ctx.emit('lift.arrived', { lift: lift.id, label: there.label, riders });
      }
    }
  };

  return {
    verbs,
    package: {
      id: 'gameplay.lift',
      version: '1.0.0',
      dependencies: { 'gameplay.interaction': '1.0.0', 'gameplay.locomotion': '1.0.0' },
      components: { lift: LiftCar },
      systems: [{ id: 'lift.run', phase: 'interaction', run: step }],
      state() {
        const out: Record<string, Record<string, unknown>> = {};
        for (const lift of lifts) out[liftEntity(lift)] = { lift: { at: 0, target: null, phase: 'idle', ticks: 0, riders: [] } satisfies LiftCar };
        return out;
      },
      checkState(world) {
        const problems: string[] = [];
        for (const lift of lifts) {
          const car = carOf(world, lift);
          if (!car) problems.push(`Lift ${lift.id} has no state`);
          else if (car.at >= lift.stops.length || (car.target !== null && car.target >= lift.stops.length)) problems.push(`Lift ${lift.id} is at a stop it does not have`);
        }
        return problems;
      },
      describe(event: SimEvent) {
        const label = String(event.data['label'] ?? '');
        if (event.type === 'lift.called') return `The lift is on its way to ${label}.`;
        if (event.type === 'lift.departed' && (event.data['riders'] as string[]).length) return `The doors close. Going ${event.data['up'] ? 'up' : 'down'} to ${String(event.data['to'])}.`;
        if (event.type === 'lift.arrived' && (event.data['riders'] as string[]).length) return `${label}. The doors open.`;
        return null;
      },
    },
  };
}

/** Problems with a scene's lifts: missing doors, buttons or verbs. */
export function checkLifts(lifts: readonly Lift[], entities: readonly { id: string; components: Record<string, unknown> }[]): string[] {
  const problems: string[] = [];
  const byId = new Map(entities.map((entity) => [entity.id, entity.components]));
  const labels = new Set<string>();
  for (const lift of lifts) {
    const stopIds = new Set<string>();
    for (const stop of lift.stops) {
      const where = `Lift ${lift.id} stop ${stop.id}`;
      if (stopIds.has(stop.id)) problems.push(`Lift ${lift.id} has a duplicate stop ${stop.id}`);
      stopIds.add(stop.id);
      if (labels.has(`${lift.id}/${stop.label}`)) problems.push(`Lift ${lift.id} has two stops called ${stop.label}`);
      labels.add(`${lift.id}/${stop.label}`);
      const door = byId.get(stop.door);
      if (!door?.['prop'] || !door['transform']) problems.push(`${where}: its door ${stop.door} must be a prop in the scene`);
      else if ((door['prop'] as Prop).opened) problems.push(`${where}: its door ${stop.door} must start closed`);
      const call = byId.get(stop.call)?.['interactable'] as { verbs?: string[] } | undefined;
      if (!call?.verbs?.includes('call')) problems.push(`${where}: ${stop.call} must be an interactable with the verb call`);
      const panel = byId.get(stop.panel)?.['interactable'] as { verbs?: string[] } | undefined;
      for (const other of lift.stops) {
        if (other !== stop && !panel?.verbs?.includes(goVerb(other.label))) problems.push(`${where}: ${stop.panel} must be an interactable with the verb "${goVerb(other.label)}"`);
      }
    }
  }
  return problems;
}
