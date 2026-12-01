import type { GamePackage, SimContext } from '@yuri3d/core';
import { controlOf } from '@yuri3d/gameplay-control';
import type { Conversation } from '@yuri3d/gameplay-dialogue';
import { clearActionQueue, playGesture, type ActionQueue, type Interactable, type VerbHandler } from '@yuri3d/gameplay-interaction';
import { inventoryOf, type InventoryPackage } from '@yuri3d/gameplay-inventory';
import type { Locomotion, Transform } from '@yuri3d/gameplay-locomotion';
import { clockOf } from '@yuri3d/gameplay-time';
import { Type, type Static } from '@yuri3d/schema';

/** Where an actor should be, by time of day. Entries are in order of `from`, in minutes after midnight. */
export const Schedule = Type.Object({
  entries: Type.Array(Type.Object({ from: Type.Integer({ minimum: 0 }), x: Type.Number(), z: Type.Number(), label: Type.Optional(Type.String()) }, { additionalProperties: false }), { minItems: 1 }),
  /** The next tick a walk may be started, so a blocked actor does not retry every tick. */
  nextTry: Type.Optional(Type.Integer({ minimum: 0 })),
}, { additionalProperties: false });
export type Schedule = Static<typeof Schedule>;

export const Friendship = Type.Object({
  points: Type.Integer(),
  /** The day this actor last received a gift. */
  giftedDay: Type.Integer({ minimum: 0 }),
  loves: Type.Array(Type.String()),
  likes: Type.Array(Type.String()),
  dislikes: Type.Array(Type.String()),
}, { additionalProperties: false });
export type Friendship = Static<typeof Friendship>;

const POINTS = { loved: 80, liked: 45, neutral: 20, disliked: -20 } as const;
const ARRIVED_DISTANCE = 0.6;
const RETRY_TICKS = 180;

export interface SocialView {
  relationships: { id: string; name: string; points: number; giftedToday: boolean }[];
}

/** The entry in force at a minute. Before the first one, the last one of the previous day still holds. */
export function scheduleEntry(schedule: Schedule, minute: number): Schedule['entries'][number] {
  let current = schedule.entries.at(-1)!;
  for (const entry of schedule.entries) {
    if (entry.from <= minute) current = entry;
  }
  return current;
}

function followSchedules(ctx: SimContext): void {
  const clock = clockOf(ctx.world);
  if (!clock) return;
  const controlled = controlOf(ctx.world)?.controlled;
  const talking = new Set(ctx.world.query('conversation').map((id) => ctx.world.get<Conversation | null>(id, 'conversation')?.partner));
  for (const actor of ctx.world.query('schedule', 'locomotion', 'actionQueue', 'transform')) {
    if (actor === controlled) continue;
    const queue = ctx.world.get<ActionQueue>(actor, 'actionQueue')!;
    // A conversation pauses the schedule: stand still now, and walk on once it ends.
    if (talking.has(actor)) {
      if (queue.items.length > 0) clearActionQueue(ctx, actor);
      continue;
    }
    const schedule = ctx.world.get<Schedule>(actor, 'schedule')!;
    if (queue.items.length > 0 || ctx.world.get<Locomotion>(actor, 'locomotion')!.goal || ctx.tick < (schedule.nextTry ?? 0)) continue;
    const { x, z } = scheduleEntry(schedule, clock.minute);
    const position = ctx.world.get<Transform>(actor, 'transform')!.position;
    if (Math.hypot(position[0] - x, position[2] - z) <= ARRIVED_DISTANCE) continue;
    schedule.nextTry = ctx.tick + RETRY_TICKS;
    // The same command any other driver would use, so it gets the same validation.
    ctx.submit({ type: 'QueueAction', actor, action: { kind: 'moveTo', x, z } });
  }
}

export function createSocialPackage(inventory: InventoryPackage): GamePackage & { verbs: Record<string, VerbHandler> } {
  return {
    id: 'gameplay.social',
    version: '1.0.0',
    dependencies: { 'gameplay.interaction': '1.0.0', 'gameplay.inventory': '1.0.0', 'gameplay.time': '1.0.0', 'gameplay.dialogue': '1.0.0', 'gameplay.control': '1.0.0' },
    components: { schedule: Schedule, friendship: Friendship },
    systems: [{ id: 'social.schedules', phase: 'decision', run: followSchedules }],
    verbs: {
      gift(ctx, actor, target) {
        const friendship = ctx.world.get<Friendship>(target, 'friendship');
        if (!friendship) return { code: 'NOT_GIFTABLE', message: `${target} cannot receive gifts` };
        const pockets = inventoryOf(ctx.world, actor);
        if (!pockets) return { code: 'NO_INVENTORY', message: `${actor} cannot carry anything` };
        const item = pockets.selected;
        const def = item ? inventory.item(item) : undefined;
        if (!item || !def) return { code: 'NO_ITEM_SELECTED', message: 'Select something to give first' };
        if (def.giftable === false || (def.tool !== undefined && def.giftable !== true)) return { code: 'NOT_GIFTABLE', message: `You cannot give away ${def.name}` };
        const day = clockOf(ctx.world)?.day ?? 0;
        if (friendship.giftedDay === day) return { code: 'ALREADY_GIFTED', message: 'One gift a day is enough' };
        if (!inventory.remove(pockets, item, 1)) return { code: 'NO_ITEM_SELECTED', message: 'Select something to give first' };
        const reaction = friendship.loves.includes(item) ? 'loved' : friendship.likes.includes(item) ? 'liked' : friendship.dislikes.includes(item) ? 'disliked' : 'neutral';
        friendship.points += POINTS[reaction];
        friendship.giftedDay = day;
        playGesture(ctx, actor);
        ctx.emit('social.gifted', { actor, to: target, item, reaction, points: friendship.points });
      },
    },
    observe({ world }): SocialView {
      const day = clockOf(world)?.day ?? 0;
      return {
        relationships: world.query('friendship').map((id) => {
          const friendship = world.get<Friendship>(id, 'friendship')!;
          return { id, name: world.get<Interactable>(id, 'interactable')?.label ?? id, points: friendship.points, giftedToday: friendship.giftedDay === day };
        }),
      };
    },
    describe(event, world) {
      if (event.type !== 'social.gifted') return null;
      const name = world.get<Interactable>(String(event.data['to']), 'interactable')?.label ?? String(event.data['to']);
      const item = inventory.item(String(event.data['item']))?.name ?? String(event.data['item']);
      return { loved: `${name} loved the ${item}!`, liked: `${name} liked the ${item}.`, neutral: `${name} accepted the ${item}.`, disliked: `${name} did not care for the ${item}.` }[String(event.data['reaction'])] ?? null;
    },
  };
}
