import type { WorldHost } from '@yuri3d/runtime';
import {
  HOST_PROTOCOL_VERSION,
  HostToEngine,
  validate,
  type EngineToHost,
  type HostToEngine as HostToEngineMessage,
  type SceneUnit,
  type Vec3,
} from '@yuri3d/schema';

/**
 * YuriOS host boundary adapter (`host-v1`, SPEC §40.2 / §40.4 / §40.7).
 *
 * This is the ONLY engine package that speaks YuriOS's host protocol. It translates
 * validated `host-v1` messages into normal `WorldHost` commands and emits structured
 * engine observations (`welcome`, `user`, `lifecycle`, `outcome`, `perception`, `diagnostic`).
 */

const EARSHOT_RADIUS_M = 8.0;
const EARSHOT_VERTICAL_M = 2.6;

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

function insideUnit(pos: Vec3, unit: SceneUnit): boolean {
  return (
    pos[0] >= unit.bounds.min[0] && pos[0] <= unit.bounds.max[0]
    && pos[1] >= unit.bounds.min[1] - 0.15 && pos[1] <= unit.bounds.max[1] - 0.05
    && pos[2] >= unit.bounds.min[2] && pos[2] <= unit.bounds.max[2]
  );
}

export function createYuriOSHostBridge(options: YuriOSHostOptions): YuriOSHostBridge {
  const { host, saveNow, statusIntervalMs = 1000 } = options;
  const connections = new Map<number, { send: (message: EngineToHost) => void; timer: ReturnType<typeof setInterval> | null; lastKey: string }>();
  const residents = new Map<string, { characterId: string; name: string; unitId?: string }>();
  let focusedActorId: string | null = null;
  let nextId = 0;

  const sceneUnits = (): string[] => {
    const units = new Set<string>(host.units.map((u) => u.id));
    for (const entity of host.data.scene.entities) {
      if (entity.id.startsWith('unit_') || entity.id.startsWith('unit-')) units.add(entity.id);
    }
    return [...units];
  };

  const unitAt = (pos: Vec3): SceneUnit | null => {
    for (const unit of host.units) {
      if (insideUnit(pos, unit)) return unit;
    }
    return null;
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
      residents: [...residents.keys()],
      ...(env ? { timeOfDay: env.time, weather: env.weather } : {}),
    };
  };

  const buildUserState = (): EngineToHost => {
    const snap = host.snapshot();
    const controlled = host.controlled ? snap.actors.find((actor) => actor.id === host.controlled) : snap.actors[0];
    const position: Vec3 = controlled ? controlled.position : [0, 0, 0];
    const userUnit = unitAt(position);
    const activeViews = host.viewCount;
    const nonFreecam = host.nonFreecamViewCount;
    const freecam = host.allViewsFreecam;

    // SPEC §40.7: spatial presence requires >=1 non-freecam view connected, and either
    // sharing the resident's unit or standing within earshot on the same storey.
    const near: string[] = [];
    if (nonFreecam > 0) {
      for (const actorId of residents.keys()) {
        const actor = snap.actors.find((a) => a.id === actorId);
        if (!actor) continue;
        const actorUnit = unitAt(actor.position);
        const sameUnit = Boolean(userUnit && actorUnit && userUnit.id === actorUnit.id);
        const dx = actor.position[0] - position[0];
        const dy = Math.abs(actor.position[1] - position[1]);
        const dz = actor.position[2] - position[2];
        const withinEarshot = dy <= EARSHOT_VERTICAL_M && Math.hypot(dx, dz) <= EARSHOT_RADIUS_M;
        if (sameUnit || withinEarshot) near.push(actorId);
      }
      near.sort();
    }

    const env = snap.environment;
    return {
      type: 'user',
      position,
      unit: userUnit?.id ?? null,
      near,
      freecam,
      active_views: activeViews,
      tick: snap.tick,
      ...(env ? { timeOfDay: env.time, weather: env.weather } : {}),
    };
  };

  const pushUserStateToAll = (): void => {
    if (connections.size === 0) return;
    const state = buildUserState();
    for (const conn of connections.values()) {
      try {
        conn.send(state);
      } catch {
        // ignore closed sockets
      }
    }
  };

  const stopViewWatch = host.onViewChange(() => {
    pushUserStateToAll();
  });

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
        residents.set(message.actorId, {
          characterId: message.characterId,
          name: message.name,
          ...(message.unitId ? { unitId: message.unitId } : {}),
        });
        host.addResident({
          actorId: message.actorId,
          characterId: message.characterId,
          name: message.name,
          ...(message.unitId ? { unitId: message.unitId } : {}),
          ...(message.vrmUrl ? { vrmUrl: message.vrmUrl } : {}),
          ...(message.metrics?.height !== undefined ? { height: message.metrics.height } : {}),
          ...(message.metrics?.eyeHeight !== undefined ? { eyeHeight: message.metrics.eyeHeight } : {}),
          ...(message.metrics?.radius !== undefined ? { radius: message.metrics.radius } : {}),
          ...(message.driver ? { driver: message.driver } : {}),
        });
        send({ type: 'lifecycle', kind: 'body_ready', actorId: message.actorId });
        pushUserStateToAll();
        break;
      }
      case 'resident.remove': {
        residents.delete(message.actorId);
        if (focusedActorId === message.actorId) focusedActorId = null;
        host.removeResident(message.actorId);
        pushUserStateToAll();
        break;
      }
      case 'presentation': {
        host.applyPresentation(message.actorId, message.op, message.params ?? {});
        break;
      }
      case 'user.focus': {
        focusedActorId = message.actorId;
        break;
      }
      case 'user.arrive': {
        const controlledId = host.controlled;
        if (!controlledId) break;
        const snap = host.snapshot();
        let targetPos: Vec3 | null = null;
        let targetYaw = 0;

        const targetActor = message.actorId ? snap.actors.find((a) => a.id === message.actorId) : undefined;
        const resolvedUnitId = message.unitId ?? targetActor?.unitId ?? (message.actorId ? residents.get(message.actorId)?.unitId : undefined);
        const unit = resolvedUnitId ? host.units.find((u) => u.id === resolvedUnitId) : undefined;

        if (unit) {
          targetPos = [...unit.arrival] as Vec3;
          const lookAtTarget = targetActor ? targetActor.position : unit.spawn;
          targetYaw = Math.atan2(lookAtTarget[0] - targetPos[0], lookAtTarget[2] - targetPos[2]);
        } else if (targetActor) {
          // Safe arrival 1.8m in front of the target resident.
          const fx = Math.sin(targetActor.yaw);
          const fz = Math.cos(targetActor.yaw);
          targetPos = [targetActor.position[0] + fx * 1.8, targetActor.position[1], targetActor.position[2] + fz * 1.8];
          targetYaw = Math.atan2(targetActor.position[0] - targetPos[0], targetActor.position[2] - targetPos[2]);
        }

        if (targetPos) {
          host.teleportActor(controlledId, targetPos, targetYaw);
          if (message.actorId) focusedActorId = message.actorId;
          pushUserStateToAll();
        }
        break;
      }
      case 'speech': {
        // Accepted cleanly in P2; earshot heard_speech routing lands in P4.
        break;
      }
      case 'intent': {
        // P1/P2 acknowledges stop immediately; P3 wires full hierarchical multi-level intents.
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
      connections.set(id, { send, timer, lastKey: '' });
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
      stopViewWatch();
      for (const conn of connections.values()) {
        if (conn.timer) clearInterval(conn.timer);
      }
      connections.clear();
    },
  };
}
