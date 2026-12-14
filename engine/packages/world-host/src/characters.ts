/**
 * The character studio's server side: the project's characters over HTTP for the page, and a relay
 * that carries companion commands from a host process to the open stage and its events back.
 */
import type { IncomingMessage, ServerResponse } from 'node:http';
import { COMPANION_PROTOCOL_VERSION, Character, CompanionCommand, validate, type CharacterService, type CompanionEvent } from '@yuri3d/schema';
import { isLoopbackHost, isLoopbackOrigin, tokensEqual, type RequestHandler } from './index.ts';

const MAX_BODY_BYTES = 4 * 1024 * 1024;
const KEEP_EVENTS = 500;

export interface RelayedCommand {
  seq: number;
  /** The character it is for, or null for whichever is on stage. */
  character: string | null;
  command: CompanionCommand;
}
export interface RelayedEvent {
  seq: number;
  character: string;
  at: string;
  event: CompanionEvent;
}

/**
 * Carries commands to stages and keeps what they report. A host connector (YuriOS, later) and the
 * agent bridge both use this, so a character behaves the same whoever drives it.
 */
export class CompanionRelay {
  readonly protocol = COMPANION_PROTOCOL_VERSION;
  private readonly stages = new Set<(command: RelayedCommand) => void>();
  private readonly events: RelayedEvent[] = [];
  private commandSeq = 0;
  private eventSeq = 0;

  /** The number of stages listening. A command sent to none is lost, so the caller is told. */
  get stageCount(): number {
    return this.stages.size;
  }

  send(command: CompanionCommand, character: string | null = null): { seq: number; stages: number } {
    const relayed = { seq: ++this.commandSeq, character, command };
    for (const stage of this.stages) stage(relayed);
    return { seq: relayed.seq, stages: this.stages.size };
  }

  listen(stage: (command: RelayedCommand) => void): () => void {
    this.stages.add(stage);
    return () => this.stages.delete(stage);
  }

  report(character: string, event: CompanionEvent): RelayedEvent {
    const relayed = { seq: ++this.eventSeq, character, at: new Date().toISOString(), event };
    this.events.push(relayed);
    if (this.events.length > KEEP_EVENTS) this.events.splice(0, this.events.length - KEEP_EVENTS);
    return relayed;
  }

  /** Events after `seq`. `next` is the value to pass next time. */
  eventsSince(seq = 0): { events: RelayedEvent[]; next: number } {
    return { events: this.events.filter((event) => event.seq > seq), next: this.eventSeq };
  }
}

async function readJsonBody(req: IncomingMessage): Promise<unknown> {
  const chunks: Buffer[] = [];
  let size = 0;
  for await (const chunk of req) {
    size += (chunk as Buffer).length;
    if (size > MAX_BODY_BYTES) throw Object.assign(new Error('The request is too large'), { code: 'TOO_LARGE' });
    chunks.push(chunk as Buffer);
  }
  if (!size) return {};
  try {
    return JSON.parse(Buffer.concat(chunks).toString('utf8'));
  } catch {
    throw Object.assign(new Error('The request is not valid JSON'), { code: 'INVALID_JSON' });
  }
}

const text = (value: unknown, name: string): string => {
  if (typeof value !== 'string' || !value) throw Object.assign(new Error(`${name} is missing`), { code: 'BAD_REQUEST' });
  return value;
};
const whole = (value: unknown, name: string): number => {
  if (!Number.isInteger(value)) throw Object.assign(new Error(`${name} must be a whole number`), { code: 'BAD_REQUEST' });
  return value as number;
};
const optional = (value: unknown): string | undefined => (typeof value === 'string' && value ? value : undefined);

/** What each `POST /characters/<operation>` does with its JSON body. The bridge's `character.*` operations call the same table. */
export function characterOperations(characters: CharacterService): Record<string, (body: Record<string, unknown>) => Promise<unknown>> {
  return {
    list: async () => ({ characters: await characters.list(), deleted: await characters.deleted() }),
    get: async (body) => ({ character: await characters.get(text(body['id'], 'id')) }),
    version: async (body) => characters.getVersion(text(body['id'], 'id'), whole(body['version'], 'version')),
    create: async (body) => ({ character: await characters.create({ name: text(body['name'], 'name'), asset: text(body['asset'], 'asset'), ...(optional(body['id']) ? { id: optional(body['id'])! } : {}) }) }),
    save: async (body) => {
      const checked = validate(Character, body['character']);
      if (!checked.ok) throw Object.assign(new Error(`Not a valid character: ${checked.errors.join('; ')}`), { code: 'INVALID_CHARACTER' });
      return { character: await characters.save(checked.value) };
    },
    saveVersion: async (body) => characters.saveVersion(text(body['id'], 'id'), optional(body['note'])),
    restoreVersion: async (body) => ({ character: await characters.restoreVersion(text(body['id'], 'id'), whole(body['version'], 'version')) }),
    deleteVersion: async (body) => { await characters.deleteVersion(text(body['id'], 'id'), whole(body['version'], 'version')); return {}; },
    clone: async (body) => ({ character: await characters.clone(text(body['id'], 'id'), { name: text(body['name'], 'name'), ...(optional(body['newId']) ? { id: optional(body['newId'])! } : {}), ...(Number.isInteger(body['version']) ? { version: body['version'] as number } : {}) }) }),
    remove: async (body) => ({ deleted: await characters.remove(text(body['id'], 'id')) }),
    restore: async (body) => ({ character: await characters.restore(text(body['entry'], 'entry')) }),
  };
}

/**
 * `/characters/*` for the studio page, with the view token and a loopback page as the view socket
 * requires. `GET /characters/commands` is a server-sent stream of companion commands, and
 * `POST /characters/event` takes what the stage reports.
 */
export function createCharacterHandler(options: { token: string; characters: CharacterService; relay: CompanionRelay }): RequestHandler {
  const operations = characterOperations(options.characters);
  return async (req: IncomingMessage, res: ServerResponse) => {
    const url = new URL(req.url ?? '/', 'http://local');
    if (!url.pathname.startsWith('/characters/')) return false;
    const operation = url.pathname.slice('/characters/'.length);
    const reply = (status: number, body: unknown) => {
      res.writeHead(status, { 'content-type': 'application/json', 'cache-control': 'no-store' });
      res.end(JSON.stringify(body));
    };
    const headerToken = typeof req.headers['x-view-token'] === 'string' ? req.headers['x-view-token'] : null;
    const providedToken = headerToken ?? url.searchParams.get('token');
    if (!tokensEqual(providedToken, options.token) || !isLoopbackOrigin(req.headers.origin) || !isLoopbackHost(req.headers.host)) {
      reply(403, { ok: false, code: 'FORBIDDEN', message: 'Open the page with the URL the preview printed' });
      return true;
    }
    if (operation === 'commands' && req.method === 'GET') {
      res.writeHead(200, { 'content-type': 'text/event-stream', 'cache-control': 'no-store', connection: 'keep-alive' });
      res.write(`event: hello\ndata: ${JSON.stringify({ protocol: options.relay.protocol })}\n\n`);
      const stop = options.relay.listen((command) => res.write(`data: ${JSON.stringify(command)}\n\n`));
      const beat = setInterval(() => res.write(': keep-alive\n\n'), 20000);
      req.on('close', () => { stop(); clearInterval(beat); });
      return true;
    }
    if (req.method !== 'POST') {
      reply(405, { ok: false, code: 'METHOD', message: 'Use POST' });
      return true;
    }
    try {
      const body = await readJsonBody(req) as Record<string, unknown>;
      if (operation === 'event') {
        options.relay.report(text(body['character'], 'character'), body['event'] as CompanionEvent);
        reply(200, { ok: true, result: {} });
        return true;
      }
      const run = operations[operation];
      if (!run) {
        reply(404, { ok: false, code: 'UNKNOWN_OPERATION', message: `There is no character operation ${operation}` });
        return true;
      }
      reply(200, { ok: true, result: await run(body) });
    } catch (error) {
      const { code = 'CHARACTER_FAILED', message } = error as Error & { code?: string };
      reply(code === 'TOO_LARGE' ? 413 : 422, { ok: false, code, message });
    }
    return true;
  };
}

/** For a caller that sends a command as JSON: checks it against the protocol first. */
export function checkedCommand(value: unknown): CompanionCommand {
  const types = ['state', 'emotion', 'affection', 'personality', 'say', 'stop', 'react', 'gesture', 'animation', 'context', 'outfit', 'look'];
  const type = (value as { type?: unknown } | null)?.type;
  if (typeof type !== 'string' || !types.includes(type)) throw Object.assign(new Error(`Not a companion command: its type must be one of ${types.join(', ')}`), { code: 'INVALID_COMMAND' });
  const checked = validate(CompanionCommand, value);
  if (!checked.ok) throw Object.assign(new Error(`Not a companion command: ${checked.errors.join('; ')}`), { code: 'INVALID_COMMAND' });
  return checked.value;
}
