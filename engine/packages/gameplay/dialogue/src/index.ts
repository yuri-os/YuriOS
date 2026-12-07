import type { CommandOutcome, GamePackage, SimContext } from '@yuri3d/core';
import type { Transform } from '@yuri3d/gameplay-locomotion';
import { Type, type Static } from '@yuri3d/schema';

/** Holds when a story variable has this value. A variable never set is null. */
const Condition = Type.Object({ var: Type.String(), equals: Type.Union([Type.String(), Type.Number(), Type.Boolean(), Type.Null()]) }, { additionalProperties: false });
type Condition = Static<typeof Condition>;

const DialogueChoice = Type.Object({
  /** Named in the event a choice emits, so other systems can react to it. */
  id: Type.Optional(Type.String()),
  /** Offered only while this holds. */
  when: Type.Optional(Condition),
  label: Type.String(),
  /** The node this leads to. Null ends the conversation. */
  next: Type.Union([Type.String(), Type.Null()]),
}, { additionalProperties: false });

export const Dialogue = Type.Object({
  start: Type.String(),
  /** The first of these that holds picks where a conversation begins. Otherwise it begins at `start`. */
  openings: Type.Optional(Type.Array(Type.Object({ when: Condition, node: Type.String() }, { additionalProperties: false }))),
  nodes: Type.Record(Type.String(), Type.Object({ text: Type.String(), choices: Type.Array(DialogueChoice) }, { additionalProperties: false })),
}, { additionalProperties: false });
export type Dialogue = Static<typeof Dialogue>;

export const Conversation = Type.Object({ partner: Type.String(), node: Type.String() }, { additionalProperties: false });
export type Conversation = Static<typeof Conversation>;

/** Story variables, shared by all dialogue and quests. Spawned when the first one is set. */
export const STORY_ENTITY = '_story';
const StoryVars = Type.Record(Type.String(), Type.Union([Type.String(), Type.Number(), Type.Boolean()]));
type StoryVars = Static<typeof StoryVars>;

export const getVar = (world: SimContext['world'], name: string) => world.get<StoryVars>(STORY_ENTITY, 'story')?.[name] ?? null;

export function setVar(ctx: SimContext, name: string, value: string | number | boolean): void {
  if (!ctx.world.has(STORY_ENTITY)) ctx.world.spawn(STORY_ENTITY);
  const vars = ctx.world.get<StoryVars>(STORY_ENTITY, 'story') ?? {};
  vars[name] = value;
  ctx.world.set(STORY_ENTITY, 'story', vars);
}

const holds = (world: SimContext['world'], condition: Condition | undefined) => !condition || getVar(world, condition.var) === condition.equals;

const offered = (world: SimContext['world'], node: Dialogue['nodes'][string]) => node.choices.filter((choice) => holds(world, choice.when));

const ChooseDialogue = Type.Object({ type: Type.Literal('ChooseDialogue'), actor: Type.String(), choice: Type.Integer({ minimum: 0 }) }, { additionalProperties: false });
const EndDialogue = Type.Object({ type: Type.Literal('EndDialogue'), actor: Type.String() }, { additionalProperties: false });

/** Walking further than this from a partner ends the conversation. */
const LEAVE_DISTANCE = 4;

/** The player-visible state of a conversation, or null if the actor is not in one. */
export function conversationView(ctx: { world: SimContext['world'] }, actor: string) {
  const conversation = ctx.world.get<Conversation | null>(actor, 'conversation');
  if (!conversation) return null;
  const node = ctx.world.get<Dialogue>(conversation.partner, 'dialogue')?.nodes[conversation.node];
  return node ? { partner: conversation.partner, text: node.text, choices: offered(ctx.world, node).map((choice) => choice.label) } : null;
}

export function startConversation(ctx: SimContext, actor: string, partner: string): void {
  const dialogue = ctx.world.get<Dialogue>(partner, 'dialogue');
  const start = dialogue?.openings?.find((opening) => holds(ctx.world, opening.when))?.node ?? dialogue?.start;
  if (!dialogue || !start || !dialogue.nodes[start]) {
    ctx.emit('dialogue.unavailable', { actor, partner });
    return;
  }
  ctx.world.set<Conversation>(actor, 'conversation', { partner, node: start });
  ctx.emit('dialogue.started', { actor, partner, node: start });
}

function end(ctx: SimContext, actor: string, reason: string): void {
  const conversation = ctx.world.get<Conversation | null>(actor, 'conversation');
  if (!conversation) return;
  ctx.world.set(actor, 'conversation', null);
  ctx.emit('dialogue.ended', { actor, partner: conversation.partner, reason });
}

const notTalking = (actor: string): CommandOutcome => ({ status: 'rejected', code: 'NOT_IN_CONVERSATION', message: `${actor} is not in a conversation` });

function endDistantConversations(ctx: SimContext): void {
  for (const actor of ctx.world.query('conversation', 'transform')) {
    const conversation = ctx.world.get<Conversation | null>(actor, 'conversation');
    if (!conversation) continue;
    const here = ctx.world.get<Transform>(actor, 'transform')!.position;
    const there = ctx.world.get<Transform>(conversation.partner, 'transform')?.position;
    if (!there || Math.hypot(here[0] - there[0], here[2] - there[2]) > LEAVE_DISTANCE) end(ctx, actor, 'left');
  }
}

export const dialoguePackage: GamePackage = {
  id: 'gameplay.dialogue',
  version: '1.0.0',
  dependencies: { 'gameplay.locomotion': '1.0.0' },
  components: {
    dialogue: Dialogue,
    conversation: Type.Union([Conversation, Type.Null()]),
    story: StoryVars,
  },
  systems: [{ id: 'dialogue.distance', phase: 'interaction', run: endDistantConversations }],
  commands: [
    {
      type: 'ChooseDialogue',
      schema: ChooseDialogue,
      handle(command: Static<typeof ChooseDialogue>, ctx) {
        const conversation = ctx.world.get<Conversation | null>(command.actor, 'conversation');
        if (!conversation) return notTalking(command.actor);
        const node = ctx.world.get<Dialogue>(conversation.partner, 'dialogue')?.nodes[conversation.node];
        const choice = node ? offered(ctx.world, node)[command.choice] : undefined;
        if (!choice) return { status: 'rejected', code: 'INVALID_CHOICE', message: `No choice ${command.choice} here` };
        ctx.emit('dialogue.chose', { actor: command.actor, partner: conversation.partner, node: conversation.node, choice: command.choice, choiceId: choice.id ?? null });
        if (choice.next === null) end(ctx, command.actor, 'finished');
        else conversation.node = choice.next;
        return { status: 'accepted' };
      },
    },
    {
      type: 'EndDialogue',
      schema: EndDialogue,
      handle(command: Static<typeof EndDialogue>, ctx) {
        if (!ctx.world.get(command.actor, 'conversation')) return notTalking(command.actor);
        end(ctx, command.actor, 'cancelled');
        return { status: 'accepted' };
      },
    },
  ],
};
