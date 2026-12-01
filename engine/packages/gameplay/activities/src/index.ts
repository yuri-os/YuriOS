import type { CommandOutcome, GamePackage, SimContext } from '@yuri3d/core';
import { playGesture, type VerbHandler } from '@yuri3d/gameplay-interaction';
import { inventoryOf, type InventoryPackage } from '@yuri3d/gameplay-inventory';
import { Type, type Static } from '@yuri3d/schema';

/** A timing game: stop a sweeping marker inside a window, before the time or the tries run out. */
export const ActivityDef = Type.Object({
  id: Type.String({ minLength: 1 }),
  name: Type.String(),
  durationTicks: Type.Integer({ minimum: 1 }),
  /** Ticks for the marker to cross and come back. Shorter is harder. */
  sweepTicks: Type.Integer({ minimum: 2 }),
  /** The window's width, as a share of the track. Narrower is harder. */
  window: Type.Number({ exclusiveMinimum: 0, maximum: 1 }),
  tries: Type.Integer({ minimum: 1 }),
  reward: Type.Object({ money: Type.Optional(Type.Integer({ minimum: 0 })), item: Type.Optional(Type.String()), count: Type.Optional(Type.Integer({ minimum: 1 })) }, { additionalProperties: false }),
}, { additionalProperties: false });
export type ActivityDef = Static<typeof ActivityDef>;

const ActivityRef = Type.Object({ id: Type.String() }, { additionalProperties: false });

const Session = Type.Union([Type.Null(), Type.Object({
  id: Type.String(),
  target: Type.String(),
  started: Type.Integer({ minimum: 0 }),
  windowAt: Type.Number(),
  triesLeft: Type.Integer({ minimum: 0 }),
}, { additionalProperties: false })]);
type Session = Static<typeof Session>;

const ActivityAct = Type.Object({ type: Type.Literal('ActivityAct'), actor: Type.String() }, { additionalProperties: false });

export interface ActivityView {
  current: { id: string; name: string; marker: number; windowFrom: number; windowTo: number; inWindow: boolean; ticksLeft: number; triesLeft: number } | null;
  completed: number;
}

const COMPLETED_ENTITY = '_activities';
const ActivityLog = Type.Object({ completed: Type.Integer({ minimum: 0 }) }, { additionalProperties: false });
type ActivityLog = Static<typeof ActivityLog>;

const reject = (code: string, message: string): CommandOutcome => ({ status: 'rejected', code, message });

export function createActivitiesPackage(defs: readonly ActivityDef[], inventory: InventoryPackage): GamePackage & { verbs: Record<string, VerbHandler> } {
  const activities = new Map(defs.map((def) => [def.id, def]));

  /** Goes from 0 to 1 and back, at a rate that depends only on the tick. */
  const markerAt = (def: ActivityDef, session: NonNullable<Session>, tick: number) => {
    const phase = ((tick - session.started) % def.sweepTicks) / def.sweepTicks;
    return phase < 0.5 ? phase * 2 : 2 - phase * 2;
  };
  const inWindow = (def: ActivityDef, session: NonNullable<Session>, tick: number) => Math.abs(markerAt(def, session, tick) - session.windowAt) <= def.window / 2;

  const finish = (ctx: SimContext, actor: string, session: NonNullable<Session>, result: 'success' | 'missed' | 'timeout') => {
    ctx.world.set<Session>(actor, 'activitySession', null);
    ctx.emit('activity.finished', { actor, activity: session.id, result });
  };

  const expire = (ctx: SimContext) => {
    for (const actor of ctx.world.query('activitySession')) {
      const session = ctx.world.get<Session>(actor, 'activitySession');
      const def = session ? activities.get(session.id) : undefined;
      if (session && def && ctx.tick - session.started >= def.durationTicks) finish(ctx, actor, session, 'timeout');
    }
  };

  return {
    id: 'gameplay.activities',
    version: '1.0.0',
    dependencies: { 'gameplay.interaction': '1.0.0', 'gameplay.inventory': '1.0.0' },
    components: { activity: ActivityRef, activitySession: Session, activityLog: ActivityLog },
    state: () => ({ [COMPLETED_ENTITY]: { activityLog: { completed: 0 } satisfies ActivityLog } }),
    systems: [{ id: 'activities.expire', phase: 'interaction', run: expire }],
    verbs: {
      play(ctx, actor, target) {
        const ref = ctx.world.get<{ id: string }>(target, 'activity');
        const def = ref ? activities.get(ref.id) : undefined;
        if (!def) return { code: 'NOT_AN_ACTIVITY', message: `${target} has no activity` };
        if (ctx.world.get<Session>(actor, 'activitySession')) return { code: 'ALREADY_PLAYING', message: 'Finish what you are doing first' };
        // Far enough in from each end that the window is always wholly on the track.
        const margin = def.window / 2;
        ctx.world.set<Session>(actor, 'activitySession', { id: def.id, target, started: ctx.tick, windowAt: ctx.rng.range(margin, 1 - margin), triesLeft: def.tries });
        playGesture(ctx, actor);
        ctx.emit('activity.started', { actor, activity: def.id });
      },
    },
    commands: [{
      type: 'ActivityAct',
      schema: ActivityAct,
      handle(command: Static<typeof ActivityAct>, ctx) {
        const session = ctx.world.get<Session>(command.actor, 'activitySession');
        const def = session ? activities.get(session.id) : undefined;
        if (!session || !def) return reject('NOT_PLAYING', 'Nothing is under way');
        if (!inWindow(def, session, ctx.tick)) {
          session.triesLeft -= 1;
          ctx.emit('activity.miss', { actor: command.actor, activity: def.id, triesLeft: session.triesLeft });
          if (session.triesLeft === 0) finish(ctx, command.actor, session, 'missed');
          return { status: 'accepted' };
        }
        const pockets = inventoryOf(ctx.world, command.actor);
        const { money, item, count } = def.reward;
        if (item && pockets && !inventory.add(pockets, item, count ?? 1)) return reject('INVENTORY_FULL', 'No room for the reward');
        if (pockets && money) pockets.money += money;
        ctx.world.get<ActivityLog>(COMPLETED_ENTITY, 'activityLog')!.completed += 1;
        finish(ctx, command.actor, session, 'success');
        return { status: 'accepted' };
      },
    }],
    observe({ world, tick: now }, actor): ActivityView {
      const session = actor ? world.get<Session>(actor, 'activitySession') ?? null : null;
      const def = session ? activities.get(session.id) : undefined;
      return {
        completed: world.get<ActivityLog>(COMPLETED_ENTITY, 'activityLog')?.completed ?? 0,
        current: session && def ? {
          id: def.id,
          name: def.name,
          marker: markerAt(def, session, now),
          windowFrom: session.windowAt - def.window / 2,
          windowTo: session.windowAt + def.window / 2,
          inWindow: inWindow(def, session, now),
          ticksLeft: Math.max(0, def.durationTicks - (now - session.started)),
          triesLeft: session.triesLeft,
        } : null,
      };
    },
    checkState(world) {
      return world.query('activity').flatMap((id) => {
        const ref = world.get<{ id: string }>(id, 'activity')!;
        return activities.has(ref.id) ? [] : [`${id} offers ${ref.id}, which this game no longer has`];
      });
    },
    describe(event) {
      const name = activities.get(String(event.data['activity']))?.name;
      if (event.type === 'activity.started') return `${name}: stop the marker in the window`;
      if (event.type === 'activity.miss') return `Missed. ${event.data['triesLeft']} left`;
      if (event.type === 'activity.finished') return event.data['result'] === 'success' ? `${name}: well done` : `${name}: not this time`;
      return null;
    },
  };
}
