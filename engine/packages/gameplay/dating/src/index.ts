import type { CommandOutcome, GamePackage, SimContext, World } from '@yuri3d/core';
import { Type, type Static } from '@yuri3d/schema';

/** Holds when a character's relationship is at least this high. */
const Requirement = Type.Object({ character: Type.String(), atLeast: Type.Integer() }, { additionalProperties: false });
type Requirement = Static<typeof Requirement>;

const StoryNode = Type.Object({
  /** A character's ID. Nothing here is narration. */
  speaker: Type.Optional(Type.String()),
  mood: Type.Optional(Type.String()),
  /** Stays in place until a later node names another. */
  background: Type.Optional(Type.String()),
  text: Type.String(),
  /** The first branch that holds is where this goes on to, and otherwise `next`. */
  branch: Type.Optional(Type.Array(Type.Object({ when: Requirement, next: Type.String() }, { additionalProperties: false }))),
  next: Type.Optional(Type.String()),
  choices: Type.Optional(Type.Array(Type.Object({
    label: Type.String(),
    next: Type.String(),
    /** Offered only while this holds. */
    requires: Type.Optional(Requirement),
    effects: Type.Optional(Type.Array(Type.Object({ character: Type.String(), points: Type.Integer() }, { additionalProperties: false }))),
  }, { additionalProperties: false }), { minItems: 1 })),
  /** Reaching this node ends the story here. */
  ending: Type.Optional(Type.String()),
}, { additionalProperties: false });
export type StoryNode = Static<typeof StoryNode>;

export const StoryDef = Type.Object({
  start: Type.String(),
  characters: Type.Array(Type.Object({
    id: Type.String({ minLength: 1 }),
    name: Type.String(),
    /** Image assets by mood. `neutral` is required, and stands in for any mood not listed. */
    portraits: Type.Record(Type.String(), Type.String()),
  }, { additionalProperties: false })),
  /** Image assets by ID. */
  backgrounds: Type.Record(Type.String(), Type.String()),
  endings: Type.Array(Type.Object({ id: Type.String({ minLength: 1 }), name: Type.String() }, { additionalProperties: false }), { minItems: 1 }),
  nodes: Type.Record(Type.String(), StoryNode),
}, { additionalProperties: false });
export type StoryDef = Static<typeof StoryDef>;

const ROUTE_ENTITY = '_route';
const Route = Type.Object({
  node: Type.String(),
  background: Type.Union([Type.String(), Type.Null()]),
  points: Type.Record(Type.String(), Type.Integer()),
  /** Every node seen, on any playthrough of this save, so skipping stops at what is new. */
  read: Type.Array(Type.String()),
  history: Type.Array(Type.Object({ node: Type.String(), choice: Type.Union([Type.String(), Type.Null()]) }, { additionalProperties: false })),
  ending: Type.Union([Type.String(), Type.Null()]),
}, { additionalProperties: false });
type Route = Static<typeof Route>;

const Advance = Type.Object({ type: Type.Literal('StoryAdvance'), actor: Type.String() }, { additionalProperties: false });
const Choose = Type.Object({ type: Type.Literal('StoryChoose'), actor: Type.String(), choice: Type.Integer({ minimum: 0 }) }, { additionalProperties: false });
const Skip = Type.Object({ type: Type.Literal('StorySkip'), actor: Type.String(), unread: Type.Optional(Type.Boolean()) }, { additionalProperties: false });

const HISTORY_SHOWN = 50;
const MAX_SKIP = 1000;

export interface StoryView {
  speaker: string | null;
  text: string;
  /** Image assets to show. */
  portrait: string | null;
  background: string | null;
  choices: { label: string }[];
  canAdvance: boolean;
  read: boolean;
  ending: { id: string; name: string } | null;
  relationships: { id: string; name: string; points: number }[];
  history: { speaker: string | null; text: string; choice: string | null }[];
  node: string;
}

const reject = (code: string, message: string): CommandOutcome => ({ status: 'rejected', code, message });

/** Every node a story can go to, for checking before play. */
export function storyReferences(story: StoryDef): string[] {
  return [story.start, ...Object.values(story.nodes).flatMap((node) => [...(node.next ? [node.next] : []), ...(node.branch ?? []).map((entry) => entry.next), ...(node.choices ?? []).map((choice) => choice.next)])];
}

/** A visual novel: one branching story, with relationships, endings, history and skipping. */
export function createDatingPackage(story: StoryDef): GamePackage {
  const characters = new Map(story.characters.map((character) => [character.id, character]));
  const endings = new Map(story.endings.map((ending) => [ending.id, ending]));
  const routeOf = (world: World) => world.get<Route>(ROUTE_ENTITY, 'route');
  const holds = (route: Route, requirement: Requirement | undefined) => !requirement || (route.points[requirement.character] ?? 0) >= requirement.atLeast;
  const offered = (route: Route, node: StoryNode) => (node.choices ?? []).filter((choice) => holds(route, choice.requires));
  const nextOf = (route: Route, node: StoryNode) => node.branch?.find((entry) => holds(route, entry.when))?.next ?? node.next ?? null;

  const enter = (ctx: SimContext, route: Route, id: string, choice: string | null) => {
    const node = story.nodes[id]!;
    route.node = id;
    if (node.background) route.background = node.background;
    if (!route.read.includes(id)) route.read.push(id);
    route.history.push({ node: id, choice });
    ctx.emit('story.node', { node: id });
    if (node.ending) {
      route.ending = node.ending;
      ctx.emit('story.ended', { ending: node.ending });
    }
  };

  const advance = (ctx: SimContext, route: Route): CommandOutcome => {
    if (route.ending) return reject('STORY_ENDED', 'The story is over');
    const node = story.nodes[route.node]!;
    if (offered(route, node).length > 0) return reject('CHOICE_NEEDED', 'Make a choice first');
    const next = nextOf(route, node);
    if (!next) return reject('STORY_STUCK', `Node ${route.node} leads nowhere`);
    enter(ctx, route, next, null);
    return { status: 'accepted' };
  };

  return {
    id: 'gameplay.dating',
    version: '1.0.0',
    components: { route: Route },
    state: () => ({
      [ROUTE_ENTITY]: {
        route: {
          node: story.start,
          background: story.nodes[story.start]?.background ?? null,
          points: Object.fromEntries(story.characters.map((character) => [character.id, 0])),
          read: [story.start],
          history: [{ node: story.start, choice: null }],
          ending: null,
        } satisfies Route,
      },
    }),
    commands: [
      {
        type: 'StoryAdvance',
        schema: Advance,
        handle(_command: Static<typeof Advance>, ctx) {
          const route = routeOf(ctx.world);
          return route ? advance(ctx, route) : reject('NO_STORY', 'No story is running');
        },
      },
      {
        type: 'StoryChoose',
        schema: Choose,
        handle(command: Static<typeof Choose>, ctx) {
          const route = routeOf(ctx.world);
          if (!route) return reject('NO_STORY', 'No story is running');
          if (route.ending) return reject('STORY_ENDED', 'The story is over');
          const choice = offered(route, story.nodes[route.node]!)[command.choice];
          if (!choice) return reject('INVALID_CHOICE', `No choice ${command.choice} here`);
          for (const { character, points } of choice.effects ?? []) {
            route.points[character] = (route.points[character] ?? 0) + points;
            ctx.emit('story.relationship', { character, points: route.points[character], change: points });
          }
          ctx.emit('story.chose', { node: route.node, label: choice.label });
          enter(ctx, route, choice.next, choice.label);
          return { status: 'accepted' };
        },
      },
      {
        // Stops at a choice, an ending, and unless `unread` is set, at anything not yet seen.
        type: 'StorySkip',
        schema: Skip,
        handle(command: Static<typeof Skip>, ctx) {
          const route = routeOf(ctx.world);
          if (!route) return reject('NO_STORY', 'No story is running');
          for (let step = 0; step < MAX_SKIP && !route.ending; step++) {
            const node = story.nodes[route.node]!;
            if (offered(route, node).length > 0) break;
            const next = nextOf(route, node);
            if (!next || (!command.unread && !route.read.includes(next))) break;
            enter(ctx, route, next, null);
          }
          return { status: 'accepted' };
        },
      },
    ],
    observe({ world }): StoryView | null {
      const route = routeOf(world);
      const node = route ? story.nodes[route.node] : undefined;
      if (!route || !node) return null;
      const character = node.speaker ? characters.get(node.speaker) : undefined;
      const ending = route.ending ? endings.get(route.ending) : undefined;
      const options = offered(route, node);
      return {
        node: route.node,
        speaker: character?.name ?? null,
        text: node.text,
        portrait: character ? character.portraits[node.mood ?? 'neutral'] ?? character.portraits['neutral'] ?? null : null,
        background: route.background ? story.backgrounds[route.background] ?? null : null,
        choices: options.map((choice) => ({ label: choice.label })),
        canAdvance: !route.ending && options.length === 0 && nextOf(route, node) !== null,
        read: route.history.filter((entry) => entry.node === route.node).length > 1,
        ending: ending ? { id: ending.id, name: ending.name } : null,
        relationships: story.characters.map(({ id, name }) => ({ id, name, points: route.points[id] ?? 0 })),
        history: route.history.slice(-HISTORY_SHOWN).map((entry) => {
          const seen = story.nodes[entry.node];
          return { speaker: seen?.speaker ? characters.get(seen.speaker)?.name ?? null : null, text: seen?.text ?? '', choice: entry.choice };
        }),
      };
    },
    checkState(world) {
      const route = routeOf(world);
      if (route && !story.nodes[route.node]) return [`The save is at story node ${route.node}, which this game no longer has`];
      return route?.ending && !endings.has(route.ending) ? [`The save reached ending ${route.ending}, which this game no longer has`] : [];
    },
  };
}
