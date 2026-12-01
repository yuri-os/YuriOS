import { randomUUID, timingSafeEqual } from 'node:crypto';
import { mkdir, readFile, readdir, rename, writeFile } from 'node:fs/promises';
import type { IncomingMessage, ServerResponse } from 'node:http';
import { basename, isAbsolute, join } from 'node:path';
import { AssetCategory, AssetChanges, AssetLabel, AssetTags, BuildOp, EditCall, GenerationRequest, Outfit, PROTOCOL_VERSION, Type, modelMaterials, outfitEdit, partGroups, validate, type AssetJobService, type CharacterService, type EditService, type InputKey, type PartGroup, type Static } from '@yuri3d/schema';
import { SaveError, playReplay, runScenario, type WorldData, type WorldHost } from '@yuri3d/runtime';
import { characterOperations, checkedCommand, isLoopbackOrigin, type CompanionRelay, type RequestHandler } from '@yuri3d/world-host';

const MAX_BODY_BYTES = 64 * 1024;
const MAX_STEP_TICKS = 3600;
const MAX_INPUT_TICKS = 600;

const Input = Type.Object({
  keys: Type.Array(Type.Union([Type.Literal('forward'), Type.Literal('back'), Type.Literal('left'), Type.Literal('right'), Type.Literal('run')]), { maxItems: 5 }),
  ticks: Type.Optional(Type.Integer({ minimum: 1, maximum: MAX_INPUT_TICKS })),
  /** Look direction, below the browser's pointer capture. Real pointer input is tested separately. */
  look: Type.Optional(Type.Object({ yaw: Type.Number({ minimum: -1e4, maximum: 1e4 }), pitch: Type.Number({ minimum: -3.2, maximum: 3.2 }) }, { additionalProperties: false })),
}, { additionalProperties: false });

const Act = Type.Object({ type: Type.String(), actor: Type.Optional(Type.String()) }, { additionalProperties: true });
const Step = Type.Object({ ticks: Type.Integer({ minimum: 1, maximum: MAX_STEP_TICKS }) }, { additionalProperties: false });
const Reset = Type.Object({ seed: Type.Optional(Type.Integer()) }, { additionalProperties: false });
const Empty = Type.Object({}, { additionalProperties: false });
/** Checked by the operation itself, which names what is wrong. */
const Loose = Type.Object({}, { additionalProperties: true });
const JobId = Type.Object({ job: Type.String({ maxLength: 64 }) }, { additionalProperties: false });
const JobQuery = Type.Object({ job: Type.Optional(Type.String({ maxLength: 64 })) }, { additionalProperties: false });
const AssetId = Type.Object({ asset: Type.String({ maxLength: 128 }) }, { additionalProperties: false });
const AssetList = Type.Object({ assets: Type.Array(Type.String({ maxLength: 128 }), { minItems: 1, maxItems: 500 }) }, { additionalProperties: false });
const AssetDescribe = Type.Object({ assets: Type.Array(Type.String({ maxLength: 128 }), { minItems: 1, maxItems: 500 }), ...AssetChanges.properties }, { additionalProperties: false });
const DeletedEntry = Type.Object({ entry: Type.String({ maxLength: 200 }) }, { additionalProperties: false });
/** A file on this machine, copied into the project. */
const AssetAdd = Type.Object({
  file: Type.String({ minLength: 1, maxLength: 4096 }),
  id: Type.Optional(Type.String({ pattern: '^[A-Za-z0-9._-]{1,128}$' })),
  label: Type.Optional(AssetLabel),
  category: Type.Optional(AssetCategory),
  tags: Type.Optional(AssetTags),
  texture: Type.Optional(Type.Boolean()),
  allowLarge: Type.Optional(Type.Boolean()),
}, { additionalProperties: false });
const Slot = Type.Object({ slot: Type.String({ pattern: '^[A-Za-z0-9_-]{1,64}$' }) }, { additionalProperties: false });
const ScenarioRun = Type.Object({ scenario: Type.String({ pattern: '^[A-Za-z0-9._-]{1,128}$' }) }, { additionalProperties: false });
/** Gives an attached view time to draw what the scenario just stepped to. */
const CAPTURE_SETTLE_MS = 400;
/** Building steps, as the editor's build, paint and furnish tools make them. */
const WorldBuild = Type.Object({
  build: Type.Array(BuildOp, { minItems: 1, maxItems: 64 }),
  /** Checks and diffs the steps without changing anything. */
  preview: Type.Optional(Type.Boolean()),
  label: Type.Optional(Type.String({ maxLength: 128 })),
}, { additionalProperties: false });
const ActorId = Type.Object({ actor: Type.String({ maxLength: 128 }) }, { additionalProperties: false });
const CharacterOutfit = Type.Object({
  actor: Type.String({ maxLength: 128 }),
  ...Outfit.properties,
  /** Checks and diffs the outfit without changing anything. */
  preview: Type.Optional(Type.Boolean()),
}, { additionalProperties: false });
const ArtifactRead = Type.Object({ name: Type.String({ pattern: '^[A-Za-z0-9._-]+$' }) }, { additionalProperties: false });

class BridgeError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.code = code;
  }
}

type Op = { schema: Parameters<typeof validate>[0]; mutates: boolean; run(params: never): Promise<unknown> | unknown };

/** What each game pack adds, for an agent asking what it can do here. */
const PACK_ACTIONS: Record<string, string[]> = {
  'gameplay.inventory': ['SelectItem', 'Buy', 'Sell', 'CloseShop'],
  'gameplay.horror': ['UseItem', 'RestoreCheckpoint'],
  'gameplay.building': ['PlaceObject', 'RotateObject', 'UndoPlacement', 'RedoPlacement'],
  'gameplay.activities': ['ActivityAct'],
  'gameplay.dating': ['StoryAdvance', 'StoryChoose', 'StorySkip'],
};

export interface BridgeOptions {
  host: WorldHost;
  token: string;
  artifactDir: string;
  /** Reads and validates the project from disk. Without it, `project.reload` reports that it is unavailable. */
  loadWorld?: () => Promise<WorldData>;
  /** Changes project files. Without it, `project.edit` reports that it is unavailable. */
  editor?: EditService;
  /** Runs generation jobs. Without it, the `asset.*` operations report that they are unavailable. */
  assets?: AssetJobService;
  /** Reads a scenario by ID. Without it, `scenario.run` reports that it is unavailable. */
  loadScenario?: (id: string) => Promise<unknown>;
  /** Reads an asset's file by its manifest URI. Without it, the `character.*` operations report that they are unavailable. */
  readAsset?: (uri: string) => Promise<Uint8Array>;
  /** The project's characters. Without it, the operations that list and change them report that they are unavailable. */
  characters?: CharacterService;
  /** Carries companion commands to an open character stage. Without it, the `companion.*` operations report that they are unavailable. */
  companion?: CompanionRelay;
}

function sameToken(a: string, b: string): boolean {
  const left = Buffer.from(a);
  const right = Buffer.from(b);
  return left.length === right.length && timingSafeEqual(left, right);
}

async function readBody(req: IncomingMessage): Promise<unknown> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of req) {
    size += (chunk as Buffer).length;
    if (size > MAX_BODY_BYTES) throw new BridgeError('BODY_TOO_LARGE', `Requests are limited to ${MAX_BODY_BYTES} bytes`);
    chunks.push(chunk as Buffer);
  }
  if (size === 0) return {};
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf8'));
  } catch {
    throw new BridgeError('INVALID_JSON', 'Request body is not valid JSON');
  }
}

/** Development-only control API. Never part of a shipped game. */
export function createBridgeHandler(options: BridgeOptions): RequestHandler {
  const { host, token, artifactDir } = options;
  const completed = new Map<string, unknown>();
  let artifactCounter = 0;

  const withAssets = async <T>(run: (assets: AssetJobService) => T | Promise<T>): Promise<T> => {
    if (!options.assets) throw new BridgeError('GENERATION_DISABLED', 'This host was not given a job service');
    try {
      return await run(options.assets);
    } catch (error) {
      throw new BridgeError((error as { code?: string }).code ?? 'JOB_FAILED', (error as Error).message);
    }
  };

  /** The parts of a character model, read from its file. */
  const partsOf = async (asset: string): Promise<PartGroup[]> => {
    if (!options.readAsset) throw new BridgeError('CHARACTERS_UNAVAILABLE', 'This host was not given a way to read model files');
    const entry = host.data.manifest.assets.find((candidate) => candidate.id === asset);
    if (!entry || entry.kind !== 'vrm') throw new BridgeError('NOT_A_CHARACTER', `${asset} is not a character model in this project`);
    try {
      return partGroups(modelMaterials(await options.readAsset(entry.uri)));
    } catch (error) {
      throw new BridgeError('UNREADABLE_MODEL', `Could not read ${asset}: ${(error as Error).message}`);
    }
  };
  const avatarOf = (actor: string) => {
    const entity = host.data.scene.entities.find((candidate) => candidate.id === actor);
    const avatar = entity?.components['avatar'] as { asset: string; outfit?: Outfit } | undefined;
    if (!avatar) throw new BridgeError('NOT_A_CHARACTER', `The scene has no character ${actor}`);
    return avatar;
  };

  const ops: Record<string, Op> = {
    'project.capabilities': {
      schema: Empty,
      mutates: false,
      run: () => ({ protocol: PROTOCOL_VERSION, operations: Object.keys(ops), limits: { stepTicks: MAX_STEP_TICKS, inputTicks: MAX_INPUT_TICKS } }),
    },
    'project.reload': {
      schema: Empty,
      mutates: true,
      async run() {
        if (!options.loadWorld) throw new BridgeError('RELOAD_UNAVAILABLE', 'This host was not given a way to read the project');
        try {
          await host.reload(await options.loadWorld());
        } catch (error) {
          throw new BridgeError('RELOAD_FAILED', `${(error as Error).message}. The previous world is still running`);
        }
        return { reloaded: true, scene: host.data.scene.id };
      },
    },
    'project.edit': {
      schema: EditCall,
      mutates: true,
      async run(params: EditCall) {
        if (!options.editor) throw new BridgeError('EDITING_DISABLED', 'This host was not given an editor');
        try {
          return await options.editor.run(params);
        } catch (error) {
          throw new BridgeError((error as { code?: string }).code ?? 'EDIT_FAILED', (error as Error).message);
        }
      },
    },
    'world.build': {
      schema: WorldBuild,
      mutates: true,
      async run(params: Static<typeof WorldBuild>) {
        if (!options.editor) throw new BridgeError('EDITING_DISABLED', 'This host was not given an editor');
        try {
          return await options.editor.run({ action: params.preview ? 'preview' : 'apply', build: params.build, ...(params.label ? { label: params.label } : {}) });
        } catch (error) {
          throw new BridgeError((error as { code?: string }).code ?? 'EDIT_FAILED', (error as Error).message);
        }
      },
    },
    'character.parts': {
      schema: ActorId,
      mutates: false,
      async run(params: Static<typeof ActorId>) {
        const avatar = avatarOf(params.actor);
        const hidden = new Set(avatar.outfit?.hide ?? []);
        const own = (await partsOf(avatar.asset)).map((group) => ({ ...group, worn: group.parts.some((part) => !hidden.has(part)) }));
        const others = [];
        for (const entry of host.data.manifest.assets) {
          if (entry.kind !== 'vrm' || entry.id === avatar.asset) continue;
          others.push({ asset: entry.id, parts: (await partsOf(entry.id)).filter((group) => group.kind !== 'body') });
        }
        return { actor: params.actor, asset: avatar.asset, outfit: avatar.outfit ?? {}, parts: own, others };
      },
    },
    'character.outfit': {
      schema: CharacterOutfit,
      mutates: true,
      async run(params: Static<typeof CharacterOutfit>) {
        if (!options.editor) throw new BridgeError('EDITING_DISABLED', 'This host was not given an editor');
        const avatar = avatarOf(params.actor);
        const check = async (asset: string, parts: readonly string[], verb: string) => {
          const groups = await partsOf(asset);
          for (const part of parts) {
            const group = groups.find((candidate) => candidate.parts.includes(part));
            if (!group) throw new BridgeError('UNKNOWN_PART', `${asset} has no part ${part}`);
            if (group.kind === 'body') throw new BridgeError('BODY_PART', `${part} is part of ${asset}'s body, which cannot be ${verb}`);
          }
        };
        await check(avatar.asset, params.hide ?? [], 'taken off');
        for (const asset of new Set((params.wear ?? []).map((worn) => worn.asset))) {
          await check(asset, (params.wear ?? []).filter((worn) => worn.asset === asset).map((worn) => worn.part), 'borrowed');
        }
        const outfit = { ...(params.hide ? { hide: params.hide } : {}), ...(params.wear ? { wear: params.wear } : {}) };
        try {
          return await options.editor.run({ action: params.preview ? 'preview' : 'apply', edits: [outfitEdit(params.actor, avatar.asset, outfit)], label: `outfit ${params.actor}` });
        } catch (error) {
          throw new BridgeError((error as { code?: string }).code ?? 'EDIT_FAILED', (error as Error).message);
        }
      },
    },
    // The character library, as the studio page uses it. Each takes the same JSON as `POST /characters/<operation>`.
    ...Object.fromEntries(([['list', false], ['get', false], ['version', false], ['create', true], ['save', true], ['saveVersion', true], ['restoreVersion', true], ['deleteVersion', true], ['clone', true], ['delete', true], ['restore', true]] as const).map(([name, mutates]) => [`character.${name}`, {
      schema: Loose,
      mutates,
      async run(params: Record<string, unknown>) {
        if (!options.characters) throw new BridgeError('CHARACTERS_UNAVAILABLE', 'This host was not given a character store');
        try {
          return await characterOperations(options.characters)[name === 'delete' ? 'remove' : name]!(params);
        } catch (error) {
          throw new BridgeError((error as { code?: string }).code ?? 'CHARACTER_FAILED', (error as Error).message);
        }
      },
    } satisfies Op])),
    'companion.command': {
      schema: Loose,
      mutates: true,
      run(params: { command?: unknown; character?: unknown }) {
        if (!options.companion) throw new BridgeError('COMPANION_UNAVAILABLE', 'This host has no character stage to send to');
        let command;
        try {
          command = checkedCommand(params.command);
        } catch (error) {
          throw new BridgeError('INVALID_COMMAND', (error as Error).message);
        }
        const sent = options.companion.send(command, typeof params.character === 'string' ? params.character : null);
        if (!sent.stages) throw new BridgeError('NO_STAGE', 'No character studio page is open, so nothing received the command. Open the studio first');
        return sent;
      },
    },
    'companion.events': {
      schema: Loose,
      mutates: false,
      run(params: { since?: unknown }) {
        if (!options.companion) throw new BridgeError('COMPANION_UNAVAILABLE', 'This host has no character stage to listen to');
        return { protocol: options.companion.protocol, stages: options.companion.stageCount, ...options.companion.eventsSince(typeof params.since === 'number' ? params.since : 0) };
      },
    },
    'asset.generate': { schema: GenerationRequest, mutates: true, run: (params: GenerationRequest) => withAssets((assets) => assets.submit(params)) },
    'asset.status': {
      schema: JobQuery,
      mutates: false,
      run: (params: Static<typeof JobQuery>) => withAssets((assets) => (params.job ? assets.status(params.job) : { jobs: assets.list() })),
    },
    'asset.cancel': { schema: JobId, mutates: true, run: (params: Static<typeof JobId>) => withAssets((assets) => assets.cancel(params.job)) },
    'asset.rollback': { schema: AssetId, mutates: true, run: (params: Static<typeof AssetId>) => withAssets((assets) => assets.rollback(params.asset)) },
    'asset.import': { schema: Empty, mutates: true, run: () => withAssets((assets) => assets.reimport()) },
    'asset.add': {
      schema: AssetAdd,
      mutates: true,
      run: ({ file, ...rest }: Static<typeof AssetAdd>) => withAssets(async (assets) => {
        if (!isAbsolute(file)) throw new BridgeError('BAD_PATH', 'Give the file as an absolute path');
        let bytes: Uint8Array;
        try {
          bytes = new Uint8Array(await readFile(file));
        } catch (error) {
          throw new BridgeError('UNREADABLE_FILE', `Could not read ${file}: ${(error as Error).message}`);
        }
        return assets.importFile({ fileName: basename(file), bytes, ...rest });
      }),
    },
    'asset.describe': {
      schema: AssetDescribe,
      mutates: true,
      run: ({ assets: ids, ...changes }: Static<typeof AssetDescribe>) => withAssets((assets) => assets.describe(ids, changes)),
    },
    'asset.usage': { schema: Empty, mutates: false, run: () => withAssets((assets) => assets.usage()) },
    'asset.delete': { schema: AssetList, mutates: true, run: (params: Static<typeof AssetList>) => withAssets((assets) => assets.remove(params.assets)) },
    'asset.deleted': { schema: Empty, mutates: false, run: () => withAssets(async (assets) => ({ deleted: await assets.deleted() })) },
    'asset.restore': { schema: DeletedEntry, mutates: true, run: (params: Static<typeof DeletedEntry>) => withAssets((assets) => assets.restore(params.entry)) },
    'scenario.run': {
      schema: ScenarioRun,
      mutates: true,
      async run(params: Static<typeof ScenarioRun>) {
        if (!options.loadScenario) throw new BridgeError('SCENARIOS_UNAVAILABLE', 'This host was not given a way to read scenarios');
        let scenario: unknown;
        try {
          scenario = await options.loadScenario(params.scenario);
        } catch {
          throw new BridgeError('NOT_FOUND', `No scenario named ${params.scenario}`);
        }
        await mkdir(artifactDir, { recursive: true });
        let report;
        try {
          report = await runScenario(host, scenario, async (name) => {
            host.publish();
            await new Promise((done) => setTimeout(done, CAPTURE_SETTLE_MS));
            const capture = await host.capture();
            const artifact = `scenario-${params.scenario}-${name}.png`;
            await writeFile(join(artifactDir, artifact), Buffer.from(capture.pngBase64 ?? '', 'base64'));
            return artifact;
          });
        } catch (error) {
          throw new BridgeError('INVALID_SCENARIO', (error as Error).message);
        }
        host.publish();
        const replayHash = await playReplay(host.data, report.replay);
        const artifact = `scenario-${params.scenario}.json`;
        const result = { ...report, replayMatches: replayHash === report.replay.stateHash, artifact };
        await writeFile(join(artifactDir, artifact), JSON.stringify(result, null, 2));
        // The replay can be long, and it is in the artifact.
        return { ...result, replay: { ticks: report.replay.ticks, commands: report.replay.commands.length, stateHash: report.replay.stateHash } };
      },
    },
    'game.observe': {
      schema: Empty,
      mutates: false,
      run: () => ({
        paused: host.isPaused,
        tick: host.tick,
        controlled: host.controlled,
        actors: host.snapshot().actors,
        session: host.snapshot().session ?? null,
        availableActions: [
          'Move', 'MoveTo', 'Stop', 'QueueAction', 'Interact', 'CancelAction', 'ChooseDialogue', 'EndDialogue',
          ...Object.entries(PACK_ACTIONS).flatMap(([pack, actions]) => (host.snapshot().session?.packs?.[pack] ? actions : [])),
        ],
        recentEvents: host.eventsSince(0).filter((e) => e.type !== 'command.outcome').slice(-32),
        performance: { tick: host.tickTiming(), droppedSteps: host.droppedSteps, view: host.viewStats(), views: host.viewCount },
      }),
    },
    'game.inspect': {
      schema: Type.Object({ nav: Type.Optional(Type.Boolean()) }, { additionalProperties: false }),
      mutates: false,
      run: (params: { nav?: boolean }) => host.inspect(params.nav ?? false),
    },
    'game.capture': {
      schema: Empty,
      mutates: false,
      async run() {
        let capture;
        try {
          capture = await host.capture();
        } catch (error) {
          const [code = 'CAPTURE_FAILED', ...rest] = String((error as Error).message).split(': ');
          throw new BridgeError(code, rest.join(': ') || code);
        }
        await mkdir(artifactDir, { recursive: true });
        const name = `capture-${host.session}-${++artifactCounter}-t${capture.tick}.png`;
        await writeFile(join(artifactDir, name), Buffer.from(capture.pngBase64 ?? '', 'base64'));
        return { artifact: name, path: join(artifactDir, name), captureTick: capture.tick, viewport: capture.viewport, camera: capture.camera };
      },
    },
    'game.input': {
      schema: Input,
      mutates: true,
      async run(params: Static<typeof Input>) {
        if (params.look) host.submit({ type: 'Look', yaw: params.look.yaw, pitch: params.look.pitch });
        host.applyKeys(params.keys as InputKey[]);
        if (params.ticks) {
          if (!host.isPaused) throw new BridgeError('NOT_PAUSED', 'Timed input needs a paused world; call game.pause first');
          host.stepTicks(params.ticks);
          host.applyKeys([]);
          host.stepTicks(1);
        }
        return { keys: params.keys };
      },
    },
    'game.act': {
      schema: Act,
      mutates: true,
      run(params: Static<typeof Act>) {
        const requestId = randomUUID();
        host.submit({ ...params, requestId } as never);
        // A paused world handles the command on its next step; report that rather than guess.
        if (host.isPaused) host.stepTicks(1);
        return { requestId, outcome: host.outcome(requestId) ?? { status: 'queued' } };
      },
    },
    'game.pause': { schema: Empty, mutates: true, run: () => { host.pause(); return { paused: true }; } },
    'game.resume': { schema: Empty, mutates: true, run: () => { host.resume(); return { paused: false }; } },
    'game.step': {
      schema: Step,
      mutates: true,
      run(params: Static<typeof Step>) {
        if (!host.isPaused) throw new BridgeError('NOT_PAUSED', 'Call game.pause before game.step');
        host.stepTicks(params.ticks);
        return { stepped: params.ticks };
      },
    },
    'game.reset': {
      schema: Reset,
      mutates: true,
      async run(params: Static<typeof Reset>) {
        await host.reset(params.seed);
        return { reset: true };
      },
    },
    'game.checkpoint': {
      schema: Slot,
      mutates: true,
      async run(params: Static<typeof Slot>) {
        await mkdir(artifactDir, { recursive: true });
        const save = host.checkpoint();
        const name = `save-${params.slot}.json`;
        // Written beside the target and renamed, so an interrupted write cannot damage an older save.
        const partial = join(artifactDir, `${name}.partial`);
        await writeFile(partial, JSON.stringify(save));
        await rename(partial, join(artifactDir, name));
        return { slot: params.slot, artifact: name, tick: save.tick };
      },
    },
    'game.restore': {
      schema: Slot,
      mutates: true,
      async run(params: Static<typeof Slot>) {
        let text: string;
        try {
          text = await readFile(join(artifactDir, `save-${params.slot}.json`), 'utf8');
        } catch {
          throw new BridgeError('NOT_FOUND', `No save in slot ${params.slot}`);
        }
        try {
          await host.restore(JSON.parse(text));
        } catch (error) {
          if (error instanceof SaveError) throw new BridgeError(error.code, error.message);
          throw new BridgeError('INVALID_SAVE', `Save in slot ${params.slot} could not be read`);
        }
        return { slot: params.slot, tick: host.tick };
      },
    },
    'artifact.list': {
      schema: Empty,
      mutates: false,
      async run() {
        try {
          return { artifacts: await readdir(artifactDir) };
        } catch {
          return { artifacts: [] };
        }
      },
    },
    'artifact.read': {
      schema: ArtifactRead,
      mutates: false,
      async run(params: Static<typeof ArtifactRead>) {
        try {
          return { name: params.name, base64: (await readFile(join(artifactDir, params.name))).toString('base64') };
        } catch {
          throw new BridgeError('NOT_FOUND', `No artifact named ${params.name}`);
        }
      },
    },
  };

  return async (req: IncomingMessage, res: ServerResponse) => {
    const url = new URL(req.url ?? '/', 'http://local');
    if (!url.pathname.startsWith('/v1/')) return false;

    const respond = (status: number, requestId: string | null, body: Record<string, unknown>) => {
      res.writeHead(status, { 'content-type': 'application/json' });
      res.end(JSON.stringify({ protocol: PROTOCOL_VERSION, session: host.session, requestId, tick: host.tick, ...body }));
    };
    const fail = (status: number, code: string, message: string, requestId: string | null = null) =>
      respond(status, requestId, { status: 'error', error: { code, message } });

    if (!isLoopbackOrigin(req.headers.origin)) {
      fail(403, 'BAD_ORIGIN', 'Requests must come from a loopback origin');
      return true;
    }
    const auth = req.headers.authorization ?? '';
    if (!sameToken(auth, `Bearer ${token}`)) {
      fail(401, 'UNAUTHORIZED', 'Missing or wrong bridge token');
      return true;
    }
    if (req.method !== 'POST') {
      fail(405, 'METHOD_NOT_ALLOWED', 'Use POST');
      return true;
    }

    const name = url.pathname.slice('/v1/'.length);
    const op = Object.hasOwn(ops, name) ? ops[name] : undefined;
    if (!op) {
      fail(404, 'UNSUPPORTED_OPERATION', `Unsupported operation: ${name}`);
      return true;
    }

    const requestId = req.headers['x-request-id'];
    const id = typeof requestId === 'string' ? requestId : null;
    if (op.mutates && id && completed.has(id)) {
      respond(200, id, { status: 'ok', duplicate: true, result: completed.get(id) });
      return true;
    }

    try {
      const body = await readBody(req);
      const checked = validate(op.schema, body);
      if (!checked.ok) throw new BridgeError('INVALID_PARAMS', checked.errors.join('; '));
      const result = await op.run(body as never);
      if (op.mutates && id) {
        completed.set(id, result);
        if (completed.size > 512) completed.delete(completed.keys().next().value!);
      }
      respond(200, id, { status: 'ok', result });
    } catch (error) {
      if (error instanceof BridgeError) fail(error.code === 'NO_VIEW' ? 409 : 400, error.code, error.message, id);
      else {
        console.error(`Bridge operation ${name} failed`, error);
        fail(500, 'INTERNAL', 'Operation failed; see the server log', id);
      }
    }
    return true;
  };
}
