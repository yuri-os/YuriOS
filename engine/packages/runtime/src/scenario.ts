import type { Command, JournalEntry, SimEvent, Simulation } from '@yuri3d/core';
import { SCHEMA_VERSION, Type, parse, type SaveFile, type Static } from '@yuri3d/schema';
import { createSimulation, snapshotOf, type WorldData, type WorldHost } from './index.ts';

const Scalar = Type.Union([Type.String(), Type.Number(), Type.Boolean(), Type.Null()]);
const MaxTicks = Type.Optional(Type.Integer({ minimum: 1, maximum: 200_000 }));

/**
 * One step of a playthrough. Everything goes through normal commands, and `assert` reads only what
 * the player can see, so a scenario cannot pass on hidden state.
 */
export const ScenarioStep = Type.Union([
  /** Walks to a target and uses it, as a click does. `fails` expects it to be refused with that code. */
  Type.Object({ do: Type.Literal('use'), target: Type.String(), verb: Type.String(), fails: Type.Optional(Type.String()), maxTicks: MaxTicks }, { additionalProperties: false }),
  /** Sends a command as the controlled actor. */
  Type.Object({ do: Type.Literal('act'), command: Type.Object({ type: Type.String() }, { additionalProperties: true }), fails: Type.Optional(Type.String()) }, { additionalProperties: false }),
  Type.Object({ do: Type.Literal('wait'), event: Type.String(), where: Type.Optional(Type.Record(Type.String(), Scalar)), maxTicks: MaxTicks }, { additionalProperties: false }),
  Type.Object({ do: Type.Literal('ticks'), count: Type.Integer({ minimum: 1, maximum: 200_000 }) }, { additionalProperties: false }),
  /** `path` reads the player's session, as in `packs/gameplay.inventory/items/#radish/count`. */
  Type.Object({ do: Type.Literal('assert'), path: Type.String(), equals: Type.Optional(Scalar), atLeast: Type.Optional(Type.Number()) }, { additionalProperties: false }),
  /** Steps until a value in the player's session is what it should be, as a player waits and watches. */
  Type.Object({ do: Type.Literal('until'), path: Type.String(), equals: Scalar, maxTicks: MaxTicks }, { additionalProperties: false }),
  Type.Object({ do: Type.Literal('capture'), name: Type.String({ pattern: '^[A-Za-z0-9._-]+$' }) }, { additionalProperties: false }),
  Type.Object({ do: Type.Literal('save'), slot: Type.String() }, { additionalProperties: false }),
  Type.Object({ do: Type.Literal('load'), slot: Type.String() }, { additionalProperties: false }),
]);
export type ScenarioStep = Static<typeof ScenarioStep>;

export const Scenario = Type.Object({
  schemaVersion: Type.Literal(SCHEMA_VERSION),
  id: Type.String({ minLength: 1 }),
  scene: Type.String(),
  seed: Type.Integer(),
  steps: Type.Array(ScenarioStep, { minItems: 1 }),
}, { additionalProperties: false });
export type Scenario = Static<typeof Scenario>;

/** Reproduces a run: the seed, plus every command from outside and when it arrived. */
export interface Replay {
  scene: string;
  seed: number;
  ticks: number;
  commands: JournalEntry[];
  stateHash: string;
}

export interface ScenarioReport {
  id: string;
  ok: boolean;
  scene: string;
  seed: number;
  tick: number;
  steps: { index: number; do: string; ok: boolean; tick: number; detail?: string }[];
  /** Captures taken, and the ones skipped because no view was attached to render them. */
  captures: { name: string; artifact?: string; skipped?: string }[];
  /** Stops at the first `load`, because a load replaces the world and is checked by its own steps. */
  replay: Replay;
}

const DEFAULT_MAX_TICKS = 3600;

/** A cheap hash of a world's whole state, for comparing two runs. */
export function stateHash(sim: Simulation): string {
  const text = JSON.stringify(sim.serialize());
  let high = 0x811c9dc5;
  let low = 0x1b873593;
  for (let i = 0; i < text.length; i++) {
    const code = text.charCodeAt(i);
    high = Math.imul(high ^ code, 0x01000193);
    low = Math.imul(low ^ code, 0x5bd1e995);
  }
  return (high >>> 0).toString(16).padStart(8, '0') + (low >>> 0).toString(16).padStart(8, '0');
}

/** Follows a path through plain data. `#x` picks the list entry whose `id` or `item` is x. */
export function readSessionPath(root: unknown, path: string): unknown {
  let current = root;
  for (const part of path.split('/')) {
    if (Array.isArray(current) && part.startsWith('#')) {
      const key = part.slice(1);
      current = current.find((entry: { id?: string; item?: string }) => entry.id === key || entry.item === key);
    } else if (current !== null && typeof current === 'object') {
      current = (current as Record<string, unknown>)[part];
    } else {
      return undefined;
    }
  }
  return current;
}

class StepFailed extends Error {}

/** Plays a scenario on a host from a fresh start. Leaves the host paused, and stops at the first failure. */
export async function runScenario(host: WorldHost, raw: unknown, capture?: (name: string) => Promise<string>): Promise<ScenarioReport> {
  const scenario = parse(Scenario, raw, 'scenario');
  if (scenario.scene !== host.data.scene.id) throw new Error(`Scenario ${scenario.id} is for scene ${scenario.scene}, and this world runs ${host.data.scene.id}`);
  host.pause();
  await host.reset(scenario.seed);
  const journaled = host.simulation;
  journaled.startJournal();

  const steps: ScenarioReport['steps'] = [];
  const captures: ScenarioReport['captures'] = [];
  const saves = new Map<string, SaveFile>();
  let requests = 0;
  let replayEnd: { ticks: number; hash: string } | null = null;

  const session = () => snapshotOf(host.simulation).session;
  const actor = () => {
    const id = session()?.controlled;
    if (!id) throw new StepFailed('Nothing is controlled');
    return id;
  };

  const act = (command: Command, fails?: string): string | undefined => {
    const requestId = `scenario-${++requests}`;
    host.submit({ ...command, requestId });
    host.stepTicks(1);
    const outcome = host.outcome(requestId);
    if (outcome?.status === 'rejected') {
      if (outcome.code === fails) return undefined;
      throw new StepFailed(`${command.type} was refused with ${outcome.code}: ${outcome.message}`);
    }
    if (fails) throw new StepFailed(`${command.type} succeeded, and it should have failed with ${fails}`);
    return outcome?.status === 'accepted' ? outcome.actionId : undefined;
  };

  const waitFor = (match: (event: SimEvent) => boolean, what: string, maxTicks = DEFAULT_MAX_TICKS): SimEvent => {
    let seen = host.simulation.serialize().eventSeq;
    for (let i = 0; i < maxTicks; i++) {
      host.stepTicks(1);
      const events = host.eventsSince(seen);
      const found = events.find(match);
      if (found) return found;
      seen = events.at(-1)?.seq ?? seen;
    }
    throw new StepFailed(`${what} did not happen within ${maxTicks} ticks`);
  };

  const run = async (step: ScenarioStep): Promise<string | undefined> => {
    switch (step.do) {
      case 'use': {
        const id = act({ type: 'QueueAction', actor: actor(), action: { kind: 'interact', target: step.target, verb: step.verb } });
        if (!id) throw new StepFailed(`${step.verb} ${step.target} could not be queued`);
        // The action may already have finished in the tick that accepted it.
        const history = host.eventsSince(0).filter((event) => event.data['actionId'] === id && (event.type === 'queue.completed' || event.type === 'queue.failed'));
        const ended = history[0] ?? waitFor((event) => event.data['actionId'] === id && (event.type === 'queue.completed' || event.type === 'queue.failed'), `${step.verb} ${step.target}`, step.maxTicks);
        const code = ended.type === 'queue.failed' ? String(ended.data['code']) : null;
        if (code === (step.fails ?? null)) return code ? `refused with ${code}` : undefined;
        throw new StepFailed(code ? `${step.verb} ${step.target} failed with ${code}: ${String(ended.data['message'])}` : `${step.verb} ${step.target} succeeded, and it should have failed with ${step.fails}`);
      }
      case 'act':
        act({ actor: actor(), ...step.command } as Command, step.fails);
        return step.fails ? `refused with ${step.fails}` : undefined;
      case 'wait':
        waitFor((event) => event.type === step.event && Object.entries(step.where ?? {}).every(([key, value]) => event.data[key] === value), step.event, step.maxTicks);
        return undefined;
      case 'ticks':
        host.stepTicks(step.count);
        return undefined;
      case 'assert': {
        const value = readSessionPath(session(), step.path);
        if (step.equals !== undefined && value !== step.equals) throw new StepFailed(`${step.path} is ${JSON.stringify(value)}, not ${JSON.stringify(step.equals)}`);
        if (step.atLeast !== undefined && !(typeof value === 'number' && value >= step.atLeast)) throw new StepFailed(`${step.path} is ${JSON.stringify(value)}, under ${step.atLeast}`);
        if (step.equals === undefined && step.atLeast === undefined && (value === undefined || value === null)) throw new StepFailed(`${step.path} is missing`);
        return `${step.path} = ${JSON.stringify(value)}`;
      }
      case 'until': {
        for (let i = 0; i < (step.maxTicks ?? DEFAULT_MAX_TICKS); i++) {
          if (readSessionPath(session(), step.path) === step.equals) return undefined;
          host.stepTicks(1);
        }
        throw new StepFailed(`${step.path} did not become ${JSON.stringify(step.equals)}`);
      }
      case 'capture': {
        if (!capture) {
          captures.push({ name: step.name, skipped: 'no capture function' });
          return 'skipped';
        }
        try {
          captures.push({ name: step.name, artifact: await capture(step.name) });
          return undefined;
        } catch (error) {
          const message = String((error as Error).message);
          if (!message.startsWith('NO_VIEW')) throw error;
          captures.push({ name: step.name, skipped: message });
          return 'skipped: no view attached';
        }
      }
      case 'save':
        saves.set(step.slot, host.checkpoint());
        return undefined;
      case 'load': {
        const save = saves.get(step.slot);
        if (!save) throw new StepFailed(`Nothing was saved in ${step.slot}`);
        replayEnd ??= { ticks: journaled.tick, hash: stateHash(journaled) };
        await host.restore(save);
        return undefined;
      }
    }
  };

  let ok = true;
  for (const [index, step] of scenario.steps.entries()) {
    try {
      const detail = await run(step);
      steps.push({ index, do: step.do, ok: true, tick: host.tick, ...(detail ? { detail } : {}) });
    } catch (error) {
      if (!(error instanceof StepFailed) && !(error instanceof Error)) throw error;
      steps.push({ index, do: step.do, ok: false, tick: host.tick, detail: error.message });
      ok = false;
      break;
    }
  }
  const end = (replayEnd as { ticks: number; hash: string } | null) ?? { ticks: journaled.tick, hash: stateHash(journaled) };
  return {
    id: scenario.id,
    ok,
    scene: scenario.scene,
    seed: scenario.seed,
    tick: host.tick,
    steps,
    captures,
    replay: { scene: scenario.scene, seed: scenario.seed, ticks: end.ticks, commands: journaled.journal.filter((entry) => entry.tick < end.ticks).map((entry) => structuredClone(entry)), stateHash: end.hash },
  };
}

/** Plays a replay in a new world. Returns the state hash it reached, which must equal the recorded one. */
export async function playReplay(data: WorldData, replay: Replay): Promise<string> {
  const sim = await createSimulation(data, replay.seed);
  let next = 0;
  while (sim.tick < replay.ticks) {
    while (next < replay.commands.length && replay.commands[next]!.tick === sim.tick) sim.submit(structuredClone(replay.commands[next++]!.command));
    sim.step();
  }
  const hash = stateHash(sim);
  sim.physics?.dispose();
  return hash;
}
