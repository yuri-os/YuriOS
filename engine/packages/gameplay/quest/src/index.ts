import type { GamePackage, SimContext, SimEvent, World } from '@yuri3d/core';
import { setVar } from '@yuri3d/gameplay-dialogue';
import { inventoryOf } from '@yuri3d/gameplay-inventory';
import type { Friendship } from '@yuri3d/gameplay-social';
import { Type, type Static } from '@yuri3d/schema';

/** Matches a simulation event: its type, and these values in its data. */
const EventMatch = Type.Object({
  event: Type.String(),
  where: Type.Optional(Type.Record(Type.String(), Type.Union([Type.String(), Type.Number(), Type.Boolean()]))),
}, { additionalProperties: false });

export const QuestDef = Type.Object({
  id: Type.String({ minLength: 1 }),
  name: Type.String(),
  /** The event that begins this quest. Usually a dialogue choice. */
  start: EventMatch,
  objectives: Type.Array(Type.Object({
    text: Type.String(),
    match: EventMatch,
    /** How many are needed. An event with a `count` counts for that many. */
    count: Type.Integer({ minimum: 1 }),
  }, { additionalProperties: false }), { minItems: 1 }),
  reward: Type.Object({
    money: Type.Optional(Type.Integer({ minimum: 0 })),
    friendship: Type.Optional(Type.Object({ with: Type.String(), points: Type.Integer() }, { additionalProperties: false })),
  }, { additionalProperties: false }),
}, { additionalProperties: false });
export type QuestDef = Static<typeof QuestDef>;

const QuestState = Type.Object({
  state: Type.Union([Type.Literal('active'), Type.Literal('done')]),
  actor: Type.String(),
  progress: Type.Array(Type.Integer({ minimum: 0 })),
}, { additionalProperties: false });
type QuestState = Static<typeof QuestState>;

const QuestLog = Type.Object({
  /** The last event read, so nothing counts twice, even across a save. */
  cursor: Type.Integer({ minimum: 0 }),
  quests: Type.Record(Type.String(), QuestState),
}, { additionalProperties: false });
type QuestLog = Static<typeof QuestLog>;

const QUEST_ENTITY = '_quests';

export interface QuestView {
  quests: { id: string; name: string; state: 'active' | 'done'; objectives: { text: string; have: number; need: number }[] }[];
}

const matches = (event: SimEvent, match: Static<typeof EventMatch>) =>
  event.type === match.event && Object.entries(match.where ?? {}).every(([key, value]) => event.data[key] === value);

export function createQuestPackage(questDefs: readonly QuestDef[]): GamePackage {
  const defs = new Map(questDefs.map((quest) => [quest.id, quest]));

  const finish = (ctx: SimContext, quest: QuestDef, state: QuestState) => {
    state.state = 'done';
    const pockets = inventoryOf(ctx.world, state.actor);
    if (pockets && quest.reward.money) pockets.money += quest.reward.money;
    const friend = quest.reward.friendship;
    const friendship = friend ? ctx.world.get<Friendship>(friend.with, 'friendship') : undefined;
    if (friend && friendship) friendship.points += friend.points;
    setVar(ctx, `quest.${quest.id}`, 'done');
    ctx.emit('quest.completed', { actor: state.actor, quest: quest.id });
  };

  const read = (ctx: SimContext) => {
    const log = ctx.world.get<QuestLog>(QUEST_ENTITY, 'questLog');
    if (!log) return;
    for (const event of ctx.eventsSince(log.cursor)) {
      log.cursor = event.seq;
      const actor = typeof event.data['actor'] === 'string' ? event.data['actor'] : null;
      for (const quest of defs.values()) {
        const state = log.quests[quest.id];
        if (!state) {
          if (actor && matches(event, quest.start)) {
            log.quests[quest.id] = { state: 'active', actor, progress: quest.objectives.map(() => 0) };
            setVar(ctx, `quest.${quest.id}`, 'active');
            ctx.emit('quest.started', { actor, quest: quest.id });
          }
          continue;
        }
        if (state.state !== 'active' || actor !== state.actor) continue;
        quest.objectives.forEach((objective, index) => {
          if (!matches(event, objective.match)) return;
          const amount = typeof event.data['count'] === 'number' ? event.data['count'] : 1;
          state.progress[index] = Math.min(objective.count, state.progress[index]! + amount);
        });
        if (quest.objectives.every((objective, index) => state.progress[index]! >= objective.count)) finish(ctx, quest, state);
      }
    }
  };

  return {
    id: 'gameplay.quest',
    version: '1.0.0',
    dependencies: { 'gameplay.dialogue': '1.0.0', 'gameplay.inventory': '1.0.0', 'gameplay.social': '1.0.0' },
    components: { questLog: QuestLog },
    state: () => ({ [QUEST_ENTITY]: { questLog: { cursor: 0, quests: {} } satisfies QuestLog } }),
    // Last in the tick, so it sees everything that happened in it.
    systems: [{ id: 'quest.read-events', phase: 'commit', run: read }],
    observe({ world }): QuestView {
      const log = world.get<QuestLog>(QUEST_ENTITY, 'questLog');
      return {
        quests: Object.entries(log?.quests ?? {}).flatMap(([id, state]) => {
          const quest = defs.get(id);
          if (!quest) return [];
          return [{ id, name: quest.name, state: state.state, objectives: quest.objectives.map((objective, index) => ({ text: objective.text, have: state.progress[index] ?? 0, need: objective.count })) }];
        }),
      };
    },
    checkState(world: World) {
      return Object.keys(world.get<QuestLog>(QUEST_ENTITY, 'questLog')?.quests ?? {}).filter((id) => !defs.has(id)).map((id) => `The save has quest ${id}, which this game no longer has`);
    },
    describe(event) {
      const name = defs.get(String(event.data['quest']))?.name;
      if (event.type === 'quest.started') return `New quest: ${name}`;
      if (event.type === 'quest.completed') return `Quest complete: ${name}`;
      return null;
    },
  };
}
