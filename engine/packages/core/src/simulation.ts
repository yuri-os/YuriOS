import { validate, type PlayVisuals, type TSchema } from '@yuri3d/schema';
import type { NavigationService, PhysicsWorld } from './ports.ts';
import { SeededRng } from './rng.ts';
import { orderSystems, type OrderedSystem } from './scheduler.ts';
import { World } from './world.ts';

export interface Command {
  type: string;
  /** Repeating a request ID returns the original outcome instead of acting twice. */
  requestId?: string;
  [key: string]: unknown;
}

export type CommandOutcome =
  | { status: 'accepted'; actionId?: string }
  | { status: 'rejected'; code: string; message: string };

export interface SimEvent {
  seq: number;
  tick: number;
  type: string;
  data: Record<string, unknown>;
}

export interface SimContext {
  readonly world: World;
  readonly tick: number;
  readonly dt: number;
  readonly rng: SeededRng;
  readonly physics: PhysicsWorld | null;
  readonly navigation: NavigationService | null;
  emit(type: string, data?: Record<string, unknown>): void;
  /** Events after a sequence number, for systems that react to what other systems did. */
  eventsSince(seq: number): SimEvent[];
  /** Queues a command for the next tick, through the same validation as any other caller. */
  submit(command: Command): void;
  newActionId(): string;
}

export interface SystemDef extends OrderedSystem {
  run(ctx: SimContext): void;
}

export interface CommandDef {
  type: string;
  schema: TSchema;
  handle(command: never, ctx: SimContext): CommandOutcome;
}

export interface GamePackage {
  id: string;
  version: string;
  dependencies?: Record<string, string>;
  components?: Record<string, TSchema>;
  systems?: SystemDef[];
  commands?: CommandDef[];
  requiresPhysics?: boolean;
  /** Entities this package needs in a new world. A loaded save brings its own. */
  state?(): Record<string, Record<string, unknown>>;
  /** What an actor's player can see of this package, as plain data. */
  observe?(ctx: Pick<SimContext, 'world' | 'physics' | 'tick'>, actor: string | null): unknown;
  /** What this package wants drawn. Presentation only, and it never collides. */
  visuals?(world: World): Partial<PlayVisuals>;
  /** Problems with loaded state, such as a reference to content that no longer exists. */
  checkState?(world: World): string[];
  /** A line for the player about an event, or null if it is not worth telling them. */
  describe?(event: SimEvent, world: World): string | null;
}

/** A line for the player about something that happened. */
export interface PlayMessage {
  seq: number;
  text: string;
}

/** One command from outside the simulation, and the tick it arrived after. */
export interface JournalEntry {
  tick: number;
  command: Command;
}

export interface SimulationOptions {
  seed: number;
  stepMs?: number;
  physics?: PhysicsWorld | null;
  navigation?: NavigationService | null;
  packages: GamePackage[];
  eventHistory?: number;
}

export interface SimulationState {
  tick: number;
  rng: number;
  actionCounter: number;
  eventSeq: number;
  pendingCommands: Command[];
  entities: Record<string, Record<string, unknown>>;
}

const MAX_MESSAGES = 8;
const major = (version: string) => version.split('.')[0];

export class Simulation {
  readonly world = new World();
  readonly rng: SeededRng;
  readonly stepMs: number;
  readonly physics: PhysicsWorld | null;
  readonly navigation: NavigationService | null;
  readonly packageVersions: Record<string, string>;
  tick = 0;
  private readonly systems: SystemDef[];
  private readonly commandDefs = new Map<string, CommandDef>();
  private readonly componentSchemas = new Map<string, TSchema>();
  private queue: Command[] = [];
  private readonly outcomes = new Map<string, CommandOutcome>();
  private readonly events: SimEvent[] = [];
  private readonly eventHistory: number;
  private readonly listeners = new Set<(event: SimEvent) => void>();
  private seq = 0;
  private actionCounter = 0;
  private readonly ctx: SimContext;
  private readonly packages: GamePackage[];
  private journalEntries: JournalEntry[] | null = null;
  private readonly recentMessages: PlayMessage[] = [];

  constructor(options: SimulationOptions) {
    this.rng = new SeededRng(options.seed);
    this.stepMs = options.stepMs ?? 1000 / 60;
    this.physics = options.physics ?? null;
    this.navigation = options.navigation ?? null;
    this.packageVersions = Object.fromEntries(options.packages.map((pkg) => [pkg.id, pkg.version]));
    this.eventHistory = options.eventHistory ?? 512;
    this.packages = options.packages;

    const installed = new Map<string, GamePackage>();
    for (const pkg of options.packages) {
      if (installed.has(pkg.id)) throw new Error(`Duplicate package: ${pkg.id}`);
      installed.set(pkg.id, pkg);
    }
    const systems: SystemDef[] = [];
    for (const pkg of options.packages) {
      for (const [dep, version] of Object.entries(pkg.dependencies ?? {})) {
        const found = installed.get(dep);
        if (!found) throw new Error(`Package ${pkg.id} requires missing package ${dep}`);
        if (major(found.version) !== major(version)) {
          throw new Error(`Package ${pkg.id} requires ${dep}@${version}, found ${found.version}`);
        }
      }
      if (pkg.requiresPhysics && !this.physics) throw new Error(`Package ${pkg.id} requires a physics world`);
      for (const [name, schema] of Object.entries(pkg.components ?? {})) {
        if (this.componentSchemas.has(name)) throw new Error(`Duplicate component: ${name}`);
        this.componentSchemas.set(name, schema);
      }
      for (const command of pkg.commands ?? []) {
        if (this.commandDefs.has(command.type)) throw new Error(`Duplicate command: ${command.type}`);
        this.commandDefs.set(command.type, command);
      }
      systems.push(...(pkg.systems ?? []));
    }
    if (this.physics) {
      const physics = this.physics;
      systems.push({ id: 'core.physics-step', phase: 'physics', run: (ctx) => physics.step(ctx.dt) });
    }
    this.systems = orderSystems(systems);

    const sim = this;
    this.ctx = {
      world: this.world,
      get tick() { return sim.tick; },
      dt: this.stepMs / 1000,
      rng: this.rng,
      physics: this.physics,
      navigation: this.navigation,
      emit: (type, data = {}) => this.emit(type, data),
      // Not journaled: a replay produces these again by itself.
      submit: (command) => { this.queue.push(command); },
      eventsSince: (seq) => this.eventsSince(seq),
      newActionId: () => `action-${++this.actionCounter}`,
    };
  }

  /** Validates scene data against registered component schemas before play. */
  spawnFromData(id: string, components: Record<string, unknown>): void {
    for (const [name, data] of Object.entries(components)) {
      const schema = this.componentSchemas.get(name);
      if (!schema) throw new Error(`Entity ${id} uses unknown component ${name}`);
      const result = validate(schema, data);
      if (!result.ok) throw new Error(`Entity ${id} component ${name}: ${result.errors.join('; ')}`);
    }
    this.world.spawn(id);
    for (const [name, data] of Object.entries(components)) this.world.set(id, name, structuredClone(data));
  }

  submit(command: Command): void {
    this.journalEntries?.push({ tick: this.tick, command: structuredClone(command) });
    this.queue.push(command);
  }

  /** Starts recording commands from outside the simulation, which is all a replay needs besides the seed. */
  startJournal(): void {
    this.journalEntries = [];
  }

  get journal(): readonly JournalEntry[] {
    return this.journalEntries ?? [];
  }

  /** Spawns what each package needs in a new world. */
  spawnPackageState(): void {
    for (const pkg of this.packages) {
      for (const [id, components] of Object.entries(pkg.state?.() ?? {})) this.spawnFromData(id, components);
    }
  }

  /** What each package shows the player, by package ID. */
  observePackages(actor: string | null): Record<string, unknown> {
    const out: Record<string, unknown> = {};
    for (const pkg of this.packages) {
      if (pkg.observe) out[pkg.id] = pkg.observe(this.ctx, actor);
    }
    return out;
  }

  /** What the packages want drawn, merged. */
  packageVisuals(): PlayVisuals {
    const out: PlayVisuals = { models: [], patches: [] };
    for (const pkg of this.packages) {
      const visuals = pkg.visuals?.(this.world);
      out.models.push(...(visuals?.models ?? []));
      out.patches.push(...(visuals?.patches ?? []));
    }
    return out;
  }

  checkPackageState(): string[] {
    return this.packages.flatMap((pkg) => pkg.checkState?.(this.world) ?? []);
  }

  get messages(): readonly PlayMessage[] {
    return this.recentMessages;
  }

  outcome(requestId: string): CommandOutcome | undefined {
    return this.outcomes.get(requestId);
  }

  step(count = 1): void {
    for (let i = 0; i < count; i++) {
      this.tick += 1;
      this.drainCommands();
      for (const system of this.systems) system.run(this.ctx);
    }
  }

  eventsSince(seq: number): SimEvent[] {
    return this.events.filter((e) => e.seq > seq);
  }

  subscribe(listener: (event: SimEvent) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  /** Everything needed to compare two runs. Render and physics handles are not part of it. */
  serialize(): SimulationState {
    return {
      tick: this.tick,
      rng: this.rng.state,
      actionCounter: this.actionCounter,
      eventSeq: this.seq,
      pendingCommands: structuredClone(this.queue),
      entities: this.world.serialize(),
    };
  }

  /** Continues from saved counters. Entities are spawned by the caller, through schema validation. */
  restoreCounters(state: Omit<SimulationState, 'entities'>): void {
    this.tick = state.tick;
    this.rng.state = state.rng;
    this.actionCounter = state.actionCounter;
    this.seq = state.eventSeq;
    this.queue = structuredClone(state.pendingCommands);
  }

  private drainCommands(): void {
    const commands = this.queue;
    this.queue = [];
    for (const command of commands) {
      if (command.requestId && this.outcomes.has(command.requestId)) continue;
      const outcome = this.execute(command);
      if (command.requestId) {
        this.outcomes.set(command.requestId, outcome);
        if (this.outcomes.size > 1024) this.outcomes.delete(this.outcomes.keys().next().value!);
      }
      this.emit('command.outcome', { command: command.type, requestId: command.requestId ?? null, ...outcome });
    }
  }

  private execute(command: Command): CommandOutcome {
    const def = this.commandDefs.get(command.type);
    if (!def) return { status: 'rejected', code: 'UNKNOWN_COMMAND', message: `Unknown command: ${command.type}` };
    const { requestId: _requestId, ...payload } = command;
    const result = validate(def.schema, payload);
    if (!result.ok) return { status: 'rejected', code: 'INVALID_COMMAND', message: result.errors.join('; ') };
    return def.handle(payload as never, this.ctx);
  }

  private emit(type: string, data: Record<string, unknown>): void {
    const event: SimEvent = { seq: ++this.seq, tick: this.tick, type, data };
    this.events.push(event);
    if (this.events.length > this.eventHistory) this.events.shift();
    for (const pkg of this.packages) {
      const text = pkg.describe?.(event, this.world);
      if (!text) continue;
      this.recentMessages.push({ seq: event.seq, text });
      if (this.recentMessages.length > MAX_MESSAGES) this.recentMessages.shift();
    }
    for (const listener of this.listeners) listener(event);
  }
}
