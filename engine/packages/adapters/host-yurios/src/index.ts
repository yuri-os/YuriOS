import type { MultiLevelLeg, WorldHost } from '@yuri3d/runtime';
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
 * YuriOS host boundary adapter (`host-v1`, SPEC §40.2 / §40.4 / §40.7 / §40.8).
 *
 * This is the ONLY engine package that speaks YuriOS's host protocol. It translates
 * validated `host-v1` messages into normal `WorldHost` commands, executes multi-level
 * resident intents (walking, stairs, and lifts), runs deterministic schedule fallbacks
 * when a resident's driver is `'schedule'`, and emits structured engine observations
 * (`welcome`, `user`, `lifecycle`, `outcome`, `perception`, `diagnostic`).
 */

const EARSHOT_RADIUS_M = 8.0;
const EARSHOT_VERTICAL_M = 2.6;
const PERCEPTION_ACTOR_RADIUS_M = 12.0;
const PERCEPTION_OBJECT_RADIUS_M = 10.0;
const PERCEPTION_CADENCE_TICKS = 300;
const PLAN_TIMEOUT_TICKS = 5400; // ~90s of sim time (enough for tall multi-floor lift trips)
const SCHEDULE_ROTATE_TICKS = 900; // ~15s between gentle schedule steps
// A conversation hold (SPEC §40.7): talking to a resident stops her where she stands, turned to
// face the user, until the user walks off or the conversation goes quiet.
const ENGAGE_RELEASE_M = 5.0;
const ENGAGE_IDLE_TICKS = 7200; // ~2 min of sim time with nothing said either way
const ENGAGE_CHECK_TICKS = 15;

export interface YuriOSHostOptions {
  host: WorldHost;
  /** Flush an atomic autosave to disk when the host requests `save.now`. */
  saveNow?: () => Promise<void>;
  /** Reload the project's asset manifest after YuriOS registers a generated asset (SPEC §40.10). */
  reloadManifest?: () => Promise<void>;
  /**
   * Re-read the project's scene from disk and apply it as a live edit — YuriOS rewrote it,
   * e.g. to add tower units for new residents (SPEC §40.7). Success is the `scene_changed`
   * lifecycle notice every live edit sends; failure is a `SCENE_RELOAD_FAILED` diagnostic.
   */
  reloadScene?: () => Promise<void>;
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

interface ResidentRecord {
  characterId: string;
  name: string;
  unitId?: string;
  driver: 'external' | 'schedule';
  lastPerceptionKey: string;
  lastPerceptionTick: number;
  nextScheduleTick: number;
  scheduleStep: number;
  pendingHeard: Array<{ speaker: string; text: string; distance?: number }>;
}

type LiftSubphase = 'walk_to_call' | 'call' | 'wait_open' | 'enter_car' | 'press_panel' | 'riding' | 'exit_car';

interface ActivePlan {
  /** Non-null for host intents; null for engine schedule fallback plans. */
  intentId: string | null;
  actorId: string;
  kind: 'moveTo' | 'approach' | 'interact' | 'sayTo' | 'goHome';
  legs: MultiLevelLeg[];
  legIndex: number;
  subphase: 'start' | 'walking' | 'stair_approach' | 'stair_align' | 'stair_climb' | LiftSubphase | 'final_interact';
  pendingReqId: string | null;
  moveActionId: string | null;
  waitUntilTick: number;
  startedTick: number;
  maxTicks: number;
  interactTarget?: string;
  interactVerb?: string;
  approachActorId?: string;
  approachRange?: number;
}

/** How near a flight's foot or top she must be to step onto it directly when the path finder cannot take her the last bit. */
const STAIR_STEP_IN_M = 1.0;

function insideUnit(pos: Vec3, unit: SceneUnit): boolean {
  return (
    pos[0] >= unit.bounds.min[0] && pos[0] <= unit.bounds.max[0]
    && pos[1] >= unit.bounds.min[1] - 0.15 && pos[1] <= unit.bounds.max[1] - 0.05
    && pos[2] >= unit.bounds.min[2] && pos[2] <= unit.bounds.max[2]
  );
}

function horizDist(a: Vec3, b: readonly [number, number] | Vec3): number {
  const bx = b[0];
  const bz = b.length === 3 ? b[2] : b[1];
  return Math.hypot(a[0] - bx, a[2] - bz);
}

export function createYuriOSHostBridge(options: YuriOSHostOptions): YuriOSHostBridge {
  const { host, saveNow, reloadManifest, reloadScene, statusIntervalMs = 1000 } = options;
  const connections = new Map<number, { send: (message: EngineToHost) => void; timer: ReturnType<typeof setInterval> | null; lastKey: string }>();
  const residents = new Map<string, ResidentRecord>();
  const activePlans = new Map<string, ActivePlan>();
  /** Residents held in a conversation with the user → the tick of the last thing said. */
  const engaged = new Map<string, { lastActivityTick: number }>();
  let eventSeq = host.eventsSince(0).at(-1)?.seq ?? 0;
  let focusedActorId: string | null = null;
  let nextId = 0;
  let reqSeq = 0;

  const nextReqId = (prefix: string): string => `hy-${prefix}-${++reqSeq}`;

  const broadcast = (message: EngineToHost): void => {
    for (const conn of connections.values()) {
      try {
        conn.send(message);
      } catch {
        // ignore closed sockets
      }
    }
  };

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

  const nearestLiftFloor = (y: number): string | number | undefined => {
    let bestLabel: string | undefined;
    let bestDiff = 1.6;
    for (const lift of host.data.scene.lifts ?? []) {
      for (const stop of lift.stops) {
        const diff = Math.abs(stop.car[1] - y);
        if (diff < bestDiff) {
          bestDiff = diff;
          bestLabel = stop.label;
        }
      }
    }
    if (bestLabel === undefined) return undefined;
    const asNum = Number(bestLabel);
    return Number.isInteger(asNum) ? asNum : bestLabel;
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

  const buildPerception = (actorId: string): { msg: EngineToHost; key: string } | null => {
    const snap = host.snapshot();
    const actor = snap.actors.find((a) => a.id === actorId);
    if (!actor) return null;

    const unit = unitAt(actor.position);
    const floorVal = unit ? unit.floor : nearestLiftFloor(actor.position[1]);
    const location: { building?: string; floor?: string | number; unit?: string; room?: string } = {
      building: host.data.scene.id,
      ...(floorVal !== undefined ? { floor: floorVal } : {}),
      // Between homes: a tower's lobby or corridor, which only a scene with lifts has; anywhere else (a cottage's lawn, its jetty) is outside.
      ...(unit ? { unit: unit.id, room: unit.label } : { room: floorVal === undefined ? 'outside' : floorVal === 'G' ? 'lobby' : 'corridor' }),
    };

    const nearby_actors: { id: string; name?: string; distance: number }[] = [];
    for (const other of snap.actors) {
      if (other.id === actorId) continue;
      const dy = Math.abs(other.position[1] - actor.position[1]);
      if (dy > EARSHOT_VERTICAL_M) continue;
      const dist = horizDist(actor.position, other.position);
      if (dist > PERCEPTION_ACTOR_RADIUS_M) continue;
      const otherRes = residents.get(other.id);
      const otherName = otherRes?.name ?? other.name ?? (other.id === host.controlled ? 'User' : other.id);
      nearby_actors.push({
        id: other.id,
        name: otherName,
        distance: Math.round(dist * 100) / 100,
      });
    }
    nearby_actors.sort((a, b) => a.distance - b.distance);

    const nearby_objects: { id: string; label?: string; distance: number; verbs?: string[] }[] = [];
    const seenObj = new Set<string>();
    if (unit) {
      for (const [anchorName, anchorPos] of Object.entries(unit.anchors)) {
        const dist = horizDist(actor.position, anchorPos);
        const objId = `${unit.id}.${anchorName}`;
        seenObj.add(objId);
        nearby_objects.push({
          id: objId,
          label: anchorName,
          distance: Math.round(dist * 100) / 100,
          verbs: ['go_to', 'look_at'],
        });
      }
    }
    for (const item of host.interactables()) {
      if (item.id === actorId || seenObj.has(item.id)) continue;
      if (Math.abs(item.position[1] - actor.position[1]) > EARSHOT_VERTICAL_M) continue;
      const dist = horizDist(actor.position, item.position);
      if (dist > PERCEPTION_OBJECT_RADIUS_M) continue;
      seenObj.add(item.id);
      nearby_objects.push({
        id: item.id,
        label: item.label,
        distance: Math.round(dist * 100) / 100,
        verbs: item.verbs,
      });
    }
    nearby_objects.sort((a, b) => a.distance - b.distance);

    const actions = new Set<string>(['moveTo', 'approach', 'interact', 'goHome', 'stop']);
    for (const avail of host.availableInteractionsFor(actorId)) {
      for (const verb of avail.verbs) actions.add(`${verb}:${avail.target}`);
    }

    const rec = residents.get(actorId);
    const heard = rec && rec.pendingHeard.length > 0 ? rec.pendingHeard.splice(0) : [];

    const msg: EngineToHost = {
      type: 'perception',
      actorId,
      tick: snap.tick,
      location,
      nearby_actors,
      nearby_objects: nearby_objects.slice(0, 16),
      actions: [...actions].slice(0, 24),
      heard,
    };
    const key = JSON.stringify({
      location,
      actors: nearby_actors.map((a) => `${a.id}:${Math.round(a.distance)}`),
      objs: nearby_objects.slice(0, 10).map((o) => o.id),
    });
    return { msg, key };
  };

  const emitPerception = (actorId: string, force = false): void => {
    const rec = residents.get(actorId);
    if (!rec || connections.size === 0) return;
    const built = buildPerception(actorId);
    if (!built) return;
    if (!force && built.key === rec.lastPerceptionKey && host.tick - rec.lastPerceptionTick < PERCEPTION_CADENCE_TICKS) {
      return;
    }
    rec.lastPerceptionKey = built.key;
    rec.lastPerceptionTick = host.tick;
    broadcast(built.msg);
  };

  const pushUserStateToAll = (): void => {
    if (connections.size === 0) return;
    broadcast(buildUserState());
  };

  const resolvePlaceTarget = (actorId: string, target: string | Vec3 | undefined): { pos: Vec3; label: string } | null => {
    if (Array.isArray(target)) return { pos: [...target] as Vec3, label: 'coordinates' };
    const rec = residents.get(actorId);
    const snap = host.snapshot();
    const selfActor = snap.actors.find((a) => a.id === actorId);
    const currentUnit = selfActor ? unitAt(selfActor.position) : null;
    const homeUnit = rec?.unitId ? host.units.find((u) => u.id === rec.unitId) : undefined;

    if (!target || target.trim().toLowerCase() === 'home') {
      if (homeUnit) return { pos: [...homeUnit.spawn] as Vec3, label: homeUnit.label };
      return null;
    }

    const raw = target.trim();
    const low = raw.toLowerCase();

    // 1. Qualified `<unitId>:<anchor>` or `<unitId>.<anchor>`
    const sepMatch = /^([A-Za-z0-9_-]+)[.:]([A-Za-z0-9_-]+)$/.exec(raw);
    if (sepMatch) {
      const u = host.units.find((item) => item.id.toLowerCase() === sepMatch[1]!.toLowerCase());
      const anchor = u?.anchors[sepMatch[2]!.toLowerCase()];
      if (u && anchor) return { pos: [...anchor] as Vec3, label: `${u.label} ${sepMatch[2]}` };
    }

    // 2. Unit by ID or label (e.g. "unit-21a", "Apt 21A")
    const unitMatch = host.units.find((u) => u.id.toLowerCase() === low || u.label.toLowerCase() === low);
    if (unitMatch) {
      return { pos: [...unitMatch.arrival] as Vec3, label: unitMatch.label };
    }

    // 3. Semantic anchor in current unit, then home unit (e.g. "window", "bed", "desk", "seat", "door")
    for (const candidateUnit of [currentUnit, homeUnit]) {
      if (!candidateUnit) continue;
      const anchor = candidateUnit.anchors[low];
      if (anchor) return { pos: [...anchor] as Vec3, label: `${candidateUnit.label} ${low}` };
    }

    // 4. Lift stop label / floor name (e.g. "lobby", "G", "roof", "R", "floor 21", "21", "penthouse")
    const floorQuery = low === 'lobby' || low === 'ground' ? 'g'
      : low === 'roof' || low === 'rooftop' ? 'r'
      : low.replace(/^floor\s+/, '');
    for (const lift of host.data.scene.lifts ?? []) {
      for (const stop of lift.stops) {
        if (stop.id.toLowerCase() === floorQuery || stop.label.toLowerCase() === floorQuery) {
          const doorEnt = host.data.scene.entities.find((e) => e.id === stop.door);
          const doorPos = (doorEnt?.components['transform'] as { position?: Vec3 } | undefined)?.position;
          let exitPos: Vec3 = [stop.car[0], stop.car[1], stop.car[2] + lift.halfExtents[2] + 1.1];
          if (doorPos) {
            const dx = doorPos[0] - stop.car[0];
            const dz = doorPos[2] - stop.car[2];
            const len = Math.hypot(dx, dz) || 1;
            exitPos = [doorPos[0] + (dx / len) * 1.1, stop.car[1], doorPos[2] + (dz / len) * 1.1];
          }
          return { pos: exitPos, label: `Floor ${stop.label}` };
        }
      }
    }

    // 5. Scene interactable by ID or label
    const inter = host.interactables().find((i) => i.id.toLowerCase() === low || i.label.toLowerCase() === low);
    if (inter) return { pos: inter.position, label: inter.label };

    // 6. Another actor by ID or name
    const targetActor = resolveActorTarget(raw);
    if (targetActor) return { pos: [...targetActor.position] as Vec3, label: targetActor.name };

    return null;
  };

  const resolveActorTarget = (query: string): { id: string; name: string; position: Vec3 } | null => {
    const snap = host.snapshot();
    const low = query.trim().toLowerCase();
    if (low === 'user' || low === 'player' || low === 'human' || low === 'you') {
      const ctrl = host.controlled ? snap.actors.find((a) => a.id === host.controlled) : snap.actors[0];
      if (ctrl) return { id: ctrl.id, name: 'User', position: ctrl.position };
    }
    for (const actor of snap.actors) {
      const rec = residents.get(actor.id);
      const name = rec?.name ?? actor.name ?? actor.id;
      if (actor.id.toLowerCase() === low || name.toLowerCase() === low) {
        return { id: actor.id, name, position: actor.position };
      }
    }
    return null;
  };

  const finishPlan = (plan: ActivePlan, status: 'done' | 'blocked' | 'unreachable' | 'cancelled' | 'timeout', reason?: string): void => {
    if (activePlans.get(plan.actorId) === plan) {
      activePlans.delete(plan.actorId);
    }
    if (plan.intentId !== null) {
      broadcast({
        type: 'outcome',
        intent_id: plan.intentId,
        actorId: plan.actorId,
        status,
        ...(reason ? { reason } : {}),
      });
      emitPerception(plan.actorId, true);
    }
  };

  const cancelPlan = (actorId: string, reason = 'cancelled'): void => {
    const existing = activePlans.get(actorId);
    if (!existing) return;
    host.submit({ type: 'Stop', actor: actorId } as never);
    finishPlan(existing, 'cancelled', reason);
  };

  const userActor = () => {
    const snap = host.snapshot();
    return host.controlled ? snap.actors.find((a) => a.id === host.controlled) : undefined;
  };

  /**
   * Hold `actorId` in a conversation with the user: she stops what she was walking to, turns to
   * face them, and the schedule fallback leaves her alone until the hold ends. `talk` is the user
   * pressing the talk verb on her; `speech` is the user saying something to her while nearby.
   */
  const engage = (actorId: string, reason: 'talk' | 'speech'): void => {
    if (!residents.has(actorId)) return;
    const user = userActor();
    const self = host.actorLocomotionState(actorId);
    if (!user || !self) return;
    const near = Math.abs(user.position[1] - self.position[1]) <= EARSHOT_VERTICAL_M
      && horizDist(self.position, user.position) <= (reason === 'talk' ? ENGAGE_RELEASE_M : EARSHOT_RADIUS_M);
    if (!near) return;
    const held = engaged.get(actorId);
    if (held) {
      held.lastActivityTick = host.tick;
      return;
    }
    engaged.set(actorId, { lastActivityTick: host.tick });
    if (activePlans.has(actorId)) cancelPlan(actorId, 'the user came up to talk to you');
    host.submit({ type: 'Stop', actor: actorId } as never);
    host.faceToward(actorId, user.position);
    host.applyPresentation(actorId, 'look_at', { entity: user.id });
    broadcast({ type: 'lifecycle', kind: 'engaged', actorId, detail: reason });
  };

  const disengage = (actorId: string, detail: string): void => {
    if (!engaged.delete(actorId)) return;
    if (residents.has(actorId)) host.applyPresentation(actorId, 'look_at', {});
    broadcast({ type: 'lifecycle', kind: 'disengaged', actorId, detail });
  };

  const stepEngagements = (): void => {
    if (engaged.size === 0) return;
    const user = userActor();
    for (const [actorId, held] of [...engaged]) {
      const self = host.actorLocomotionState(actorId);
      if (!user || !self) {
        disengage(actorId, 'the user is gone');
        continue;
      }
      const apart = Math.abs(user.position[1] - self.position[1]) > EARSHOT_VERTICAL_M
        || horizDist(self.position, user.position) > ENGAGE_RELEASE_M;
      if (apart) disengage(actorId, 'the user walked away');
      else if (host.tick - held.lastActivityTick > ENGAGE_IDLE_TICKS) disengage(actorId, 'the conversation went quiet');
      else if (!activePlans.has(actorId) && self.goal === null) host.faceToward(actorId, user.position);
    }
  };

  /** The user used the `talk` verb on a resident (the view's E / click). */
  const scanTalkEvents = (): void => {
    const events = host.eventsSince(eventSeq);
    if (events.length === 0) return;
    eventSeq = events.at(-1)!.seq;
    for (const event of events) {
      if (event.type !== 'interaction.completed' || event.data['verb'] !== 'talk') continue;
      const target = String(event.data['target'] ?? '');
      if (event.data['actor'] === host.controlled && residents.has(target)) engage(target, 'talk');
    }
  };

  const startIntentPlan = (
    actorId: string,
    intentId: string | null,
    kind: ActivePlan['kind'],
    target: string | Vec3 | undefined,
    verb?: string,
  ): void => {
    const snap = host.snapshot();
    const selfActor = snap.actors.find((a) => a.id === actorId);
    if (!selfActor) {
      if (intentId) broadcast({ type: 'outcome', intent_id: intentId, actorId, status: 'unreachable', reason: `unknown actor: ${actorId}` });
      return;
    }

    if (activePlans.has(actorId)) {
      cancelPlan(actorId, 'superseded by a new intent');
    }
    if (intentId !== null && engaged.has(actorId)) {
      const towardUser = (kind === 'approach' || kind === 'sayTo') && typeof target === 'string'
        && resolveActorTarget(target)?.id === host.controlled;
      if (!towardUser) disengage(actorId, 'she moved on');
    }

    let destination: Vec3 | null = null;
    let interactTarget: string | undefined;
    let interactVerb: string | undefined;
    let approachActorId: string | undefined;

    if (kind === 'goHome') {
      const resolved = resolvePlaceTarget(actorId, 'home');
      destination = resolved?.pos ?? null;
    } else if (kind === 'moveTo') {
      const resolved = resolvePlaceTarget(actorId, target);
      destination = resolved?.pos ?? null;
    } else if (kind === 'approach' || kind === 'sayTo') {
      if (typeof target !== 'string') {
        if (intentId) broadcast({ type: 'outcome', intent_id: intentId, actorId, status: 'unreachable', reason: 'missing target actor' });
        return;
      }
      const other = resolveActorTarget(target);
      if (!other) {
        if (intentId) broadcast({ type: 'outcome', intent_id: intentId, actorId, status: 'unreachable', reason: `cannot find ${target}` });
        return;
      }
      approachActorId = other.id;
      if (Math.abs(other.position[1] - selfActor.position[1]) <= 1.2 && horizDist(selfActor.position, other.position) <= 2.2) {
        if (intentId) broadcast({ type: 'outcome', intent_id: intentId, actorId, status: 'done' });
        emitPerception(actorId, true);
        return;
      }
      // Aim for a standoff point 1.3m toward the caller (or the target's unit arrival).
      const dx = selfActor.position[0] - other.position[0];
      const dz = selfActor.position[2] - other.position[2];
      const len = Math.hypot(dx, dz) || 1;
      destination = [other.position[0] + (dx / len) * 1.2, other.position[1], other.position[2] + (dz / len) * 1.2];
    } else if (kind === 'interact') {
      if (typeof target !== 'string') {
        if (intentId) broadcast({ type: 'outcome', intent_id: intentId, actorId, status: 'unreachable', reason: 'missing interact target' });
        return;
      }
      const low = target.trim().toLowerCase();
      const inter = host.interactables().find((i) => i.id.toLowerCase() === low || i.label.toLowerCase() === low);
      if (!inter) {
        // Fallback: allow semantic unit anchors to be "used" by walking to them.
        const resolved = resolvePlaceTarget(actorId, target);
        if (!resolved) {
          if (intentId) broadcast({ type: 'outcome', intent_id: intentId, actorId, status: 'unreachable', reason: `cannot find object ${target}` });
          return;
        }
        destination = resolved.pos;
      } else {
        interactTarget = inter.id;
        interactVerb = verb && inter.verbs.includes(verb) ? verb : inter.verbs[0];
        if (!interactVerb) {
          if (intentId) broadcast({ type: 'outcome', intent_id: intentId, actorId, status: 'blocked', reason: `${inter.label} has no available verb` });
          return;
        }
        destination = inter.position;
      }
    }

    if (!destination) {
      if (intentId) broadcast({ type: 'outcome', intent_id: intentId, actorId, status: 'unreachable', reason: `unknown place: ${String(target ?? '')}` });
      return;
    }

    const legs = host.planMultiLevel(selfActor.position, destination, { snapTarget: true });
    if (!legs || legs.length === 0) {
      // For interactable targets already in reach on the same floor, perform directly!
      if (interactTarget && interactVerb && Math.abs(destination[1] - selfActor.position[1]) <= 1.5 && horizDist(selfActor.position, destination) <= 2.5) {
        const plan: ActivePlan = {
          intentId,
          actorId,
          kind,
          legs: [],
          legIndex: 0,
          subphase: 'final_interact',
          pendingReqId: null,
          moveActionId: null,
          waitUntilTick: 0,
          startedTick: host.tick,
          maxTicks: PLAN_TIMEOUT_TICKS,
          interactTarget,
          interactVerb,
        };
        activePlans.set(actorId, plan);
        return;
      }
      if (intentId) broadcast({ type: 'outcome', intent_id: intentId, actorId, status: 'unreachable', reason: `no route to ${String(target ?? 'destination')}` });
      return;
    }

    const plan: ActivePlan = {
      intentId,
      actorId,
      kind,
      legs,
      legIndex: 0,
      subphase: 'start',
      pendingReqId: null,
      moveActionId: null,
      waitUntilTick: 0,
      startedTick: host.tick,
      maxTicks: PLAN_TIMEOUT_TICKS,
      ...(interactTarget ? { interactTarget } : {}),
      ...(interactVerb ? { interactVerb } : {}),
      ...(approachActorId ? { approachActorId, approachRange: 2.2 } : {}),
    };
    activePlans.set(actorId, plan);
  };

  const stepPlan = (plan: ActivePlan): void => {
    const loco = host.actorLocomotionState(plan.actorId);
    if (!loco) {
      finishPlan(plan, 'cancelled', 'actor removed');
      return;
    }
    if (host.tick - plan.startedTick > plan.maxTicks) {
      host.submit({ type: 'Stop', actor: plan.actorId } as never);
      finishPlan(plan, 'timeout', 'action timed out');
      return;
    }

    // Early arrival check for `approach` when already close on the same floor.
    if (plan.approachActorId) {
      const other = host.actorLocomotionState(plan.approachActorId);
      if (other && Math.abs(other.position[1] - loco.position[1]) <= 1.2 && horizDist(loco.position, other.position) <= (plan.approachRange ?? 2.2)) {
        host.submit({ type: 'Stop', actor: plan.actorId } as never);
        finishPlan(plan, 'done');
        return;
      }
    }

    // Handle trailing interaction once navigation legs have finished.
    if (plan.legIndex >= plan.legs.length) {
      if (plan.interactTarget && plan.interactVerb) {
        if (!plan.pendingReqId) {
          const reqId = nextReqId('act');
          plan.pendingReqId = reqId;
          host.submit({ type: 'Interact', requestId: reqId, actor: plan.actorId, target: plan.interactTarget, verb: plan.interactVerb } as never);
          return;
        }
        const outcome = host.outcome(plan.pendingReqId);
        if (!outcome) return;
        if (outcome.status === 'accepted') finishPlan(plan, 'done');
        else finishPlan(plan, 'blocked', outcome.message ?? outcome.code ?? 'interaction refused');
        return;
      }
      finishPlan(plan, 'done');
      return;
    }

    const leg = plan.legs[plan.legIndex]!;

    const advanceLeg = () => {
      plan.legIndex += 1;
      plan.subphase = 'start';
      plan.pendingReqId = null;
      plan.moveActionId = null;
      plan.waitUntilTick = 0;
    };

    const submitWalk = (toX: number, toZ: number) => {
      const reqId = nextReqId('mv');
      plan.pendingReqId = reqId;
      plan.moveActionId = null;
      host.submit({ type: 'MoveTo', requestId: reqId, actor: plan.actorId, x: toX, z: toZ } as never);
    };

    const pollWalk = (toX: number, toZ: number, arriveRadius = 0.55): 'walking' | 'done' | 'blocked' => {
      if (horizDist(loco.position, [toX, toZ]) <= arriveRadius) {
        host.submit({ type: 'Stop', actor: plan.actorId } as never);
        return 'done';
      }
      if (plan.pendingReqId) {
        const out = host.outcome(plan.pendingReqId);
        if (!out) return 'walking';
        plan.pendingReqId = null;
        if (out.status === 'rejected') return 'blocked';
        plan.moveActionId = out.actionId ?? null;
        return 'walking';
      }
      if (loco.goal !== null) return 'walking';
      if (loco.finished && (plan.moveActionId === null || loco.finished.actionId === plan.moveActionId)) {
        if (loco.finished.result === 'completed') return 'done';
        return horizDist(loco.position, [toX, toZ]) <= arriveRadius + 0.25 ? 'done' : 'blocked';
      }
      return horizDist(loco.position, [toX, toZ]) <= arriveRadius + 0.25 ? 'done' : 'blocked';
    };

    if (leg.kind === 'walk') {
      if (plan.subphase === 'start') {
        if (horizDist(loco.position, leg.to) <= 0.45) {
          advanceLeg();
          return;
        }
        submitWalk(leg.to[0], leg.to[1]);
        plan.subphase = 'walking';
        return;
      }
      const state = pollWalk(leg.to[0], leg.to[1], 0.55);
      if (state === 'done') advanceLeg();
      else if (state === 'blocked') finishPlan(plan, 'blocked', 'path was blocked');
      return;
    }

    if (leg.kind === 'stair') {
      if (plan.subphase === 'start') {
        submitWalk(leg.from[0], leg.from[2]);
        plan.subphase = 'stair_approach';
        return;
      }
      if (plan.subphase === 'stair_approach') {
        const state = pollWalk(leg.from[0], leg.from[2], 0.65);
        if (state === 'done') plan.subphase = 'stair_climb';
        else if (state === 'blocked') {
          // A flight's top can sit on a deck's very edge, nearer a rail than a body fits, where the
          // path finder will not go; from close by she steps the rest of the way, as she climbs.
          if (horizDist(loco.position, [leg.from[0], leg.from[2]]) <= STAIR_STEP_IN_M) plan.subphase = 'stair_align';
          else finishPlan(plan, 'blocked', 'could not reach stairs');
        }
        return;
      }
      if (plan.subphase === 'stair_align') {
        const dx = leg.from[0] - loco.position[0];
        const dz = leg.from[2] - loco.position[2];
        const dist = Math.hypot(dx, dz);
        if (dist <= 0.3) {
          plan.subphase = 'stair_climb';
          return;
        }
        host.submit({ type: 'Move', actor: plan.actorId, x: dx / dist, z: dz / dist } as never);
        return;
      }
      if (plan.subphase === 'stair_climb') {
        const dx = leg.to[0] - loco.position[0];
        const dz = leg.to[2] - loco.position[2];
        const dist = Math.hypot(dx, dz);
        if (dist <= 0.45 && Math.abs(loco.position[1] - leg.to[1]) <= 0.6) {
          host.submit({ type: 'Move', actor: plan.actorId, x: 0, z: 0 } as never);
          advanceLeg();
          return;
        }
        host.submit({ type: 'Move', actor: plan.actorId, x: dx / (dist || 1), z: dz / (dist || 1) } as never);
        return;
      }
    }

    if (leg.kind === 'lift') {
      const car = host.liftState(leg.liftId);
      if (!car) {
        finishPlan(plan, 'unreachable', `lift ${leg.liftId} not found`);
        return;
      }
      if (plan.subphase === 'start') {
        if (horizDist(loco.position, leg.callPos) <= 0.65) {
          plan.subphase = 'call';
        } else {
          submitWalk(leg.callPos[0], leg.callPos[2]);
          plan.subphase = 'walk_to_call';
        }
        return;
      }
      if (plan.subphase === 'walk_to_call') {
        const state = pollWalk(leg.callPos[0], leg.callPos[2], 0.7);
        if (state === 'done') plan.subphase = 'call';
        else if (state === 'blocked') finishPlan(plan, 'blocked', 'could not reach lift call button');
        return;
      }
      if (plan.subphase === 'call') {
        if (car.at === leg.fromStop && car.phase === 'open') {
          plan.subphase = 'enter_car';
          plan.pendingReqId = null;
          return;
        }
        if (host.tick < plan.waitUntilTick) return;
        if (car.phase === 'idle' || (car.phase === 'open' && car.at !== leg.fromStop)) {
          const reqId = nextReqId('call');
          plan.pendingReqId = reqId;
          host.submit({ type: 'Interact', requestId: reqId, actor: plan.actorId, target: leg.callEntity, verb: 'call' } as never);
          plan.subphase = 'wait_open';
          plan.waitUntilTick = host.tick + 15;
        } else {
          plan.waitUntilTick = host.tick + 15;
        }
        return;
      }
      if (plan.subphase === 'wait_open') {
        if (car.at === leg.fromStop && car.phase === 'open') {
          plan.subphase = 'enter_car';
          plan.pendingReqId = null;
          plan.moveActionId = null;
          return;
        }
        if (host.tick >= plan.waitUntilTick && (car.phase === 'idle' || (car.phase === 'open' && car.at !== leg.fromStop))) {
          plan.subphase = 'call';
        }
        return;
      }
      if (plan.subphase === 'enter_car') {
        if (horizDist(loco.position, leg.carPos) <= 0.25) {
          host.submit({ type: 'Stop', actor: plan.actorId } as never);
          plan.subphase = 'press_panel';
          plan.pendingReqId = null;
          plan.moveActionId = null;
          return;
        }
        if (car.at !== leg.fromStop || car.phase !== 'open') {
          // Door closed before we got inside — step back and re-call.
          plan.subphase = 'call';
          plan.pendingReqId = null;
          plan.moveActionId = null;
          return;
        }
        if (!plan.pendingReqId && !plan.moveActionId && loco.goal === null) {
          submitWalk(leg.carPos[0], leg.carPos[2]);
          return;
        }
        const state = pollWalk(leg.carPos[0], leg.carPos[2], 0.25);
        if (state === 'done') {
          plan.subphase = 'press_panel';
          plan.pendingReqId = null;
          plan.moveActionId = null;
        } else if (state === 'blocked') {
          // Door may have closed or navigation grid was stale; retry calling once.
          plan.subphase = 'call';
          plan.pendingReqId = null;
          plan.moveActionId = null;
          plan.waitUntilTick = host.tick + 10;
        }
        return;
      }
      if (plan.subphase === 'press_panel') {
        if (!plan.pendingReqId) {
          const reqId = nextReqId('panel');
          plan.pendingReqId = reqId;
          host.submit({ type: 'Interact', requestId: reqId, actor: plan.actorId, target: leg.panelEntity, verb: leg.goVerb } as never);
          return;
        }
        const out = host.outcome(plan.pendingReqId);
        if (!out) return;
        plan.pendingReqId = null;
        if (out.status === 'accepted') {
          plan.subphase = 'riding';
        } else {
          finishPlan(plan, 'blocked', out.message ?? out.code ?? 'could not select lift floor');
        }
        return;
      }
      if (plan.subphase === 'riding') {
        if (car.at === leg.toStop && car.phase === 'open' && Math.abs(loco.position[1] - leg.exitPos[1]) <= 0.8) {
          submitWalk(leg.exitPos[0], leg.exitPos[2]);
          plan.subphase = 'exit_car';
          return;
        }
        // If car went idle back at fromStop (someone blocked doors), press again.
        if (car.at === leg.fromStop && car.phase === 'idle') {
          plan.subphase = 'press_panel';
        }
        return;
      }
      if (plan.subphase === 'exit_car') {
        const state = pollWalk(leg.exitPos[0], leg.exitPos[2], 0.55);
        if (state === 'done') advanceLeg();
        else if (state === 'blocked') {
          // If still on target floor just outside doorway, carry on to next leg.
          if (horizDist(loco.position, leg.exitPos) <= 1.2) advanceLeg();
          else finishPlan(plan, 'blocked', 'could not exit lift car');
        }
      }
    }
  };

  const stepSchedules = (): void => {
    const env = host.snapshot().environment;
    const hour = env?.time ?? 12;
    for (const [actorId, rec] of residents) {
      if (rec.driver !== 'schedule') continue;
      if (activePlans.has(actorId)) continue;
      if (engaged.has(actorId)) continue;
      if (host.tick < rec.nextScheduleTick) continue;
      const unit = rec.unitId ? host.units.find((u) => u.id === rec.unitId) : undefined;
      if (!unit) continue;
      const preferred = hour >= 23 || hour < 6 ? ['bed', 'window', 'seat']
        : hour < 9 ? ['window', 'desk', 'seat']
        : hour < 17 ? ['desk', 'seat', 'window']
        : ['seat', 'window', 'desk'];
      const available = preferred.filter((key) => unit.anchors[key] !== undefined);
      if (available.length === 0) continue;
      const anchorName = available[rec.scheduleStep % available.length]!;
      rec.scheduleStep += 1;
      rec.nextScheduleTick = host.tick + SCHEDULE_ROTATE_TICKS;
      const targetPos = unit.anchors[anchorName]!;
      const loco = host.actorLocomotionState(actorId);
      if (!loco) continue;
      // Guard against runaway cross-city A* when far from the tower; multi-storey trips inside the tower use the lift/stair graph.
      if (horizDist(loco.position, targetPos) > 45) continue;
      if (horizDist(loco.position, targetPos) <= 0.8) continue;
      startIntentPlan(actorId, null, 'moveTo', targetPos);
    }
  };

  const stopViewWatch = host.onViewChange(() => {
    pushUserStateToAll();
  });

  const stopReloadWatch = host.onReload(({ displaced }) => {
    for (const actorId of [...activePlans.keys()]) {
      cancelPlan(actorId, 'scene changed');
    }
    broadcast({ type: 'lifecycle', kind: 'scene_changed', detail: 'live edit applied' });
    for (const item of displaced) {
      if (residents.has(item.actorId)) {
        broadcast({
          type: 'lifecycle',
          kind: 'displaced',
          actorId: item.actorId,
          detail: item.reason,
        });
      }
    }
    pushUserStateToAll();
    for (const actorId of residents.keys()) {
      emitPerception(actorId, true);
    }
  });

  const stopTickWatch = host.onTick((tick) => {
    scanTalkEvents();
    for (const plan of [...activePlans.values()]) {
      stepPlan(plan);
    }
    if (tick % ENGAGE_CHECK_TICKS === 0) stepEngagements();
    stepSchedules();
    if (tick % 30 === 0) {
      for (const actorId of residents.keys()) {
        emitPerception(actorId, false);
      }
    }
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
        for (const actorId of residents.keys()) emitPerception(actorId, true);
        break;
      }
      case 'clock.sync': {
        const snap = host.snapshot();
        if (snap.environment) {
          // `sim` runs the world's own clock at the scene's pace: a sync sets that pace and
          // leaves its hour alone, or every periodic sync snapped it back to the house's.
          const sim = message.mode === 'sim';
          const timeScale = sim ? (host.data.scene.environment?.timeScale ?? 1) : 0;
          const time = sim ? snap.environment.time : message.hourOfDay % 24;
          host.submit({ type: 'SetTime', time, timeScale } as never);
        }
        break;
      }
      case 'resident.add': {
        const prev = residents.get(message.actorId);
        const driver = message.driver ?? prev?.driver ?? 'external';
        residents.set(message.actorId, {
          characterId: message.characterId,
          name: message.name,
          ...(message.unitId ? { unitId: message.unitId } : {}),
          driver,
          lastPerceptionKey: '',
          lastPerceptionTick: -PERCEPTION_CADENCE_TICKS,
          nextScheduleTick: host.tick + 10,
          scheduleStep: prev?.scheduleStep ?? 0,
          pendingHeard: prev?.pendingHeard ?? [],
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
          driver,
        });
        send({ type: 'lifecycle', kind: 'body_ready', actorId: message.actorId });
        pushUserStateToAll();
        emitPerception(message.actorId, true);
        break;
      }
      case 'resident.remove': {
        cancelPlan(message.actorId, 'resident removed');
        engaged.delete(message.actorId);
        residents.delete(message.actorId);
        if (focusedActorId === message.actorId) focusedActorId = null;
        host.removeResident(message.actorId);
        pushUserStateToAll();
        break;
      }
      case 'resident.driver': {
        const rec = residents.get(message.actorId);
        if (!rec) {
          send({ type: 'diagnostic', code: 'UNKNOWN_ACTOR', message: `Unknown resident ${message.actorId}`, rawType: 'resident.driver' });
          break;
        }
        if (rec.driver !== message.driver) {
          rec.driver = message.driver;
          host.setResidentDriver(message.actorId, message.driver);
          if (message.driver === 'schedule') {
            cancelPlan(message.actorId, 'handed off to schedule driver');
            rec.nextScheduleTick = host.tick + 5;
          } else {
            // Leaving schedule mode cancels any internal schedule walk quietly.
            const plan = activePlans.get(message.actorId);
            if (plan && plan.intentId === null) cancelPlan(message.actorId);
          }
        }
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
          const fx = Math.sin(targetActor.yaw);
          const fz = Math.cos(targetActor.yaw);
          targetPos = [targetActor.position[0] + fx * 1.8, targetActor.position[1], targetActor.position[2] + fz * 1.8];
          targetYaw = Math.atan2(targetActor.position[0] - targetPos[0], targetActor.position[2] - targetPos[2]);
        }

        if (targetPos) {
          host.teleportActor(controlledId, targetPos, targetYaw);
          if (message.actorId) focusedActorId = message.actorId;
          pushUserStateToAll();
          for (const actorId of residents.keys()) emitPerception(actorId, true);
        }
        break;
      }
      case 'speech': {
        // SPEC §40.9: route active spoken text to every other resident within
        // engine-determined earshot (same unit or within EARSHOT_RADIUS_M on the same storey).
        const spoken = typeof message.text === 'string' ? message.text.trim() : '';
        if (!message.active || !spoken) break;
        // Talking to a resident who is near holds her in the conversation; her own replies keep it alive.
        if (message.actorId === 'user' && message.target) engage(message.target, 'speech');
        else if (engaged.has(message.actorId)) engaged.get(message.actorId)!.lastActivityTick = host.tick;
        const snap = host.snapshot();
        const speakerActor = message.actorId === 'user'
          ? (host.controlled ? snap.actors.find((a) => a.id === host.controlled) : snap.actors[0])
          : snap.actors.find((a) => a.id === message.actorId);
        if (!speakerActor) break;
        const speakerUnit = unitAt(speakerActor.position);
        for (const [hearerId, hearerRec] of residents.entries()) {
          if (hearerId === message.actorId) continue;
          const hearerActor = snap.actors.find((a) => a.id === hearerId);
          if (!hearerActor) continue;
          const hearerUnit = unitAt(hearerActor.position);
          const sameUnit = Boolean(speakerUnit && hearerUnit && speakerUnit.id === hearerUnit.id);
          const dy = Math.abs(hearerActor.position[1] - speakerActor.position[1]);
          const dist = horizDist(hearerActor.position, speakerActor.position);
          const withinEarshot = dy <= EARSHOT_VERTICAL_M && dist <= EARSHOT_RADIUS_M;
          if (!sameUnit && !withinEarshot) continue;
          hearerRec.pendingHeard.push({
            speaker: message.actorId,
            text: spoken,
            distance: Math.round(dist * 100) / 100,
          });
          emitPerception(hearerId, true);
        }
        break;
      }
      case 'intent': {
        if (message.kind === 'stop') {
          cancelPlan(message.actorId, 'stopped');
          host.submit({ type: 'Stop', actor: message.actorId } as never);
          send({ type: 'outcome', intent_id: message.id, actorId: message.actorId, status: 'done' });
          break;
        }
        startIntentPlan(message.actorId, message.id, message.kind, message.target, message.verb);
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
      case 'manifest.reload': {
        if (reloadManifest) {
          reloadManifest().catch((error: unknown) => {
            send({ type: 'diagnostic', code: 'MANIFEST_RELOAD_FAILED', message: String(error), rawType: 'manifest.reload' });
          });
        }
        break;
      }
      case 'scene.reload': {
        if (!reloadScene) {
          send({ type: 'diagnostic', code: 'SCENE_RELOAD_FAILED', message: 'this world-host cannot reload its scene', rawType: 'scene.reload' });
          break;
        }
        reloadScene().catch((error: unknown) => {
          send({ type: 'diagnostic', code: 'SCENE_RELOAD_FAILED', message: String(error), rawType: 'scene.reload' });
        });
        break;
      }
    }
  };

  const notifyClosing = (detail = 'shutdown'): void => {
    const notice: EngineToHost = { type: 'lifecycle', kind: 'world_closing', detail };
    broadcast(notice);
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
      stopReloadWatch();
      stopTickWatch();
      activePlans.clear();
      engaged.clear();
      for (const conn of connections.values()) {
        if (conn.timer) clearInterval(conn.timer);
      }
      connections.clear();
    },
  };
}
