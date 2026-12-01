import type { WorldHost } from '@yuri3d/runtime';
import {
  HOST_PROTOCOL_VERSION,
  HostToEngine,
  validate,
  type EngineToHost,
  type HostToEngine as HostToEngineMessage,
  type Vec3,
} from '@yuri3d/schema';

/**
 * YuriOS host boundary adapter (`host-v1`, SPEC §40.2 / §40.4).
 *
 * This is the ONLY engine package that speaks YuriOS's host protocol. It translates
 * validated `host-v1` messages into normal `WorldHost` commands and emits structured
 * engine observations (`welcome`, `user`, `lifecycle`, `outcome`, `perception`, `diagnostic`).
 */

export interface YuriOSHostOptions {
  host: WorldHost;
  /** Flush an atomic autosave to disk when the host requests `save.now`. */
  saveNow?: () => Promise<void>;
  /** How often to push `user` / world-clock heartbeats while connected (ms). */
  statusIntervalMs?: number;
}

export interface HostConnection {
  receive(raw: unknown): void;
  detach(): void;
  notifyClosing(detail?: string): void;
}

export interface YuriOSHostBridge {
  attach(send: (message: EngineToHost) => void): HostConnection;
  notifyClosing(detail?: string): void;
  dispose(): void;
}

export function createYuriOSHostBridge(options: YuriOSHostOptions): YuriOSHostBridge {
  const { host, saveNow, statusIntervalMs = 1000 } = options;
  const connections = new Map<number, { send: (message: EngineToHost) => void; timer: ReturnType<typeof setInterval> | null }>();
  const residents = new Set<string>();
  let nextId = 0;

  const sceneUnits = (): string[] => {
    const units = new Set<string>();
    for (const entity of host.data.scene.entities) {
      if (entity.id.startsWith('unit_') || entity.id.startsWith('unit-')) units.add(entity.id);
    }
    return [...units];
  };

  const buildWelcome = (): EngineToHost => {
    const snap = host.snapshot();
    const env = snap.environment;
    return {
      type: 'welcome',
      protocol: HOST_PROTOCOL_VERSION,
      session: host.session,
      tick: snap.tick,
      sceneId: host.data.scene.id,
      units: sceneUnits(),
      residents: [...residents],
      ...(env ? { timeOfDay: env.time, weather: env.weather } : {}),
    };
  };

  const buildUserState = (): EngineToHost => {
    const snap = host.snapshot();
    const controlled = host.controlled ? snap.actors.find((actor) => actor.id === host.controlled) : snap.actors[0];
    const position: Vec3 = controlled ? controlled.position : [0, 0, 0];
    const env = snap.environment;
    return {
      type: 'user',
      position,
      unit: null,
      near: [],
      freecam: false,
      active_views: host.viewCount,
      tick: snap.tick,
      ...(env ? { timeOfDay: env.time, weather: env.weather } : {}),
    };
  };

  const handleMessage = (send: (message: EngineToHost) => void, raw: unknown): void => {
    if (raw === null || typeof raw !== 'object') {
      send({ type: 'diagnostic', code: 'INVALID_JSON', message: 'Host message must be a JSON object' });
      return;
    }
    const rawObj = raw as Record<string, unknown>;
    const rawType = typeof rawObj['type'] === 'string' ? rawObj['type'] : undefined;

    if (rawType === 'hello' && rawObj['protocol'] !== HOST_PROTOCOL_VERSION) {
      send({
        type: 'diagnostic',
        code: 'UNSUPPORTED_PROTOCOL',
        message: `Expected protocol ${HOST_PROTOCOL_VERSION}, got ${String(rawObj['protocol'])}`,
        rawType,
      });
      return;
    }

    const parsed = validate(HostToEngine, raw);
    if (!parsed.ok) {
      send({
        type: 'diagnostic',
        code: rawType ? 'INVALID_MESSAGE' : 'UNKNOWN_OP',
        message: parsed.errors.join('; '),
        ...(rawType ? { rawType } : {}),
      });
      return;
    }

    const message: HostToEngineMessage = parsed.value;
    switch (message.type) {
      case 'hello': {
        send(buildWelcome());
        send(buildUserState());
        break;
      }
      case 'clock.sync': {
        const snap = host.snapshot();
        if (snap.environment) {
          const timeScale = message.mode === 'sim' ? (host.data.scene.environment?.timeScale ?? 1) : 0;
          host.submit({ type: 'SetTime', time: message.hourOfDay % 24, timeScale } as never);
        }
        break;
      }
      case 'resident.add': {
        residents.add(message.actorId);
        // P1 records resident membership; P2 spawns dynamic Rapier capsule + VRM body.
        send({ type: 'lifecycle', kind: 'body_ready', actorId: message.actorId });
        break;
      }
      case 'resident.remove': {
        residents.delete(message.actorId);
        break;
      }
      case 'presentation':
      case 'speech':
      case 'user.focus':
      case 'user.arrive': {
        // Accepted cleanly in P1; full P2/P3/P4 body/earshot routing builds on this hook.
        break;
      }
      case 'intent': {
        // P1 acknowledges stop immediately; P3 wires full hierarchical multi-level intents.
        if (message.kind === 'stop') {
          send({ type: 'outcome', intent_id: message.id, actorId: message.actorId, status: 'done' });
        } else {
          send({ type: 'outcome', intent_id: message.id, actorId: message.actorId, status: 'cancelled', reason: 'intent execution activates in P3' });
        }
        break;
      }
      case 'save.now': {
        const finish = () => send({ type: 'lifecycle', kind: 'saved', requestId: message.requestId });
        if (saveNow) {
          saveNow().then(finish, (error: unknown) => {
            send({ type: 'diagnostic', code: 'SAVE_FAILED', message: String(error), rawType: 'save.now' });
          });
        } else {
          finish();
        }
        break;
      }
    }
  };

  const notifyClosing = (detail = 'shutdown'): void => {
    const notice: EngineToHost = { type: 'lifecycle', kind: 'world_closing', detail };
    for (const conn of connections.values()) {
      try {
        conn.send(notice);
      } catch {
        // ignore closed sockets during teardown
      }
    }
  };

  return {
    attach(send) {
      const id = ++nextId;
      const timer = statusIntervalMs > 0 ? setInterval(() => {
        try {
          send(buildUserState());
        } catch {
          // ignore send errors on closing sockets
        }
      }, statusIntervalMs) : null;
      connections.set(id, { send, timer });
      send(buildWelcome());
      return {
        receive: (raw) => handleMessage(send, raw),
        detach() {
          const conn = connections.get(id);
          if (conn?.timer) clearInterval(conn.timer);
          connections.delete(id);
        },
        notifyClosing,
      };
    },
    notifyClosing,
    dispose() {
      for (const conn of connections.values()) {
        if (conn.timer) clearInterval(conn.timer);
      }
      connections.clear();
    },
  };
}
