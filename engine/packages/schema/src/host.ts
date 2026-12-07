import { Type, type Static } from '@sinclair/typebox';
import { WeatherKind } from './world.ts';

/**
 * YuriOS host <-> engine control protocol (`host-v1`, SPEC §40.4).
 *
 * Shared contract validated by both `@yuri3d/adapter-host-yurios` (TypeScript)
 * and `yurios/sim/protocol.py` (Python) against `fixtures/host-v1.json`.
 */

export const HOST_PROTOCOL_VERSION = 'host-v1';

const HostId = Type.String({ minLength: 1, maxLength: 128, pattern: '^[A-Za-z0-9._-]+$' });
const Finite = Type.Number({ minimum: -1e6, maximum: 1e6 });
const Vec3 = Type.Tuple([Finite, Finite, Finite]);

export const ClockMode = Type.Union([
  Type.Literal('realtime'),
  Type.Literal('fixed'),
  Type.Literal('sim'),
]);
export type ClockMode = Static<typeof ClockMode>;

export const ResidentMetrics = Type.Object({
  height: Type.Optional(Type.Number({ exclusiveMinimum: 0, maximum: 5 })),
  eyeHeight: Type.Optional(Type.Number({ exclusiveMinimum: 0, maximum: 5 })),
  radius: Type.Optional(Type.Number({ exclusiveMinimum: 0, maximum: 2 })),
}, { additionalProperties: false });
export type ResidentMetrics = Static<typeof ResidentMetrics>;

export const HostHello = Type.Object({
  type: Type.Literal('hello'),
  protocol: Type.Literal(HOST_PROTOCOL_VERSION),
  worldId: HostId,
  personaBound: Type.Boolean(),
}, { additionalProperties: false });

export const HostClockSync = Type.Object({
  type: Type.Literal('clock.sync'),
  mode: ClockMode,
  epochMs: Type.Number({ minimum: 0 }),
  hourOfDay: Type.Number({ minimum: 0, maximum: 24 }),
}, { additionalProperties: false });

export const HostResidentAdd = Type.Object({
  type: Type.Literal('resident.add'),
  actorId: HostId,
  characterId: HostId,
  name: Type.String({ minLength: 1, maxLength: 120 }),
  unitId: Type.Optional(HostId),
  vrmUrl: Type.Optional(Type.String({ minLength: 1, maxLength: 512 })),
  metrics: Type.Optional(ResidentMetrics),
  driver: Type.Optional(Type.Union([Type.Literal('external'), Type.Literal('schedule')])),
}, { additionalProperties: false });

export const HostResidentRemove = Type.Object({
  type: Type.Literal('resident.remove'),
  actorId: HostId,
}, { additionalProperties: false });

export const HostResidentDriver = Type.Object({
  type: Type.Literal('resident.driver'),
  actorId: HostId,
  driver: Type.Union([Type.Literal('external'), Type.Literal('schedule')]),
}, { additionalProperties: false });

export const HostPresentation = Type.Object({
  type: Type.Literal('presentation'),
  actorId: HostId,
  op: Type.String({ minLength: 1, maxLength: 64 }),
  params: Type.Optional(Type.Record(Type.String(), Type.Unknown())),
}, { additionalProperties: false });

export const IntentKind = Type.Union([
  Type.Literal('moveTo'),
  Type.Literal('approach'),
  Type.Literal('interact'),
  Type.Literal('sayTo'),
  Type.Literal('goHome'),
  Type.Literal('stop'),
]);
export type IntentKind = Static<typeof IntentKind>;

export const HostIntent = Type.Object({
  type: Type.Literal('intent'),
  id: HostId,
  actorId: HostId,
  kind: IntentKind,
  target: Type.Optional(Type.Union([Type.String({ minLength: 1, maxLength: 128 }), Vec3])),
  verb: Type.Optional(Type.String({ minLength: 1, maxLength: 64 })),
  text: Type.Optional(Type.String({ maxLength: 2000 })),
}, { additionalProperties: false });

/** Simulation perception/earshot only — never carries audio RMS levels (SPEC §40.4). */
export const HostSpeech = Type.Object({
  type: Type.Literal('speech'),
  actorId: HostId,
  active: Type.Boolean(),
  text: Type.Optional(Type.String({ maxLength: 4000 })),
  target: Type.Optional(HostId),
}, { additionalProperties: false });

export const HostUserFocus = Type.Object({
  type: Type.Literal('user.focus'),
  actorId: Type.Union([HostId, Type.Null()]),
}, { additionalProperties: false });

export const HostUserArrive = Type.Object({
  type: Type.Literal('user.arrive'),
  unitId: Type.Optional(HostId),
  actorId: Type.Optional(HostId),
}, { additionalProperties: false });

export const HostSaveNow = Type.Object({
  type: Type.Literal('save.now'),
  requestId: HostId,
}, { additionalProperties: false });

export const HostManifestReload = Type.Object({
  type: Type.Literal('manifest.reload'),
}, { additionalProperties: false });

/** Re-read the project's scene from disk and apply it as a live edit (SPEC §40.7, §40.10). */
export const HostSceneReload = Type.Object({
  type: Type.Literal('scene.reload'),
}, { additionalProperties: false });

export const HostToEngine = Type.Union([
  HostHello,
  HostClockSync,
  HostResidentAdd,
  HostResidentRemove,
  HostResidentDriver,
  HostPresentation,
  HostIntent,
  HostSpeech,
  HostUserFocus,
  HostUserArrive,
  HostSaveNow,
  HostManifestReload,
  HostSceneReload,
]);
export type HostToEngine = Static<typeof HostToEngine>;

export const EngineWelcome = Type.Object({
  type: Type.Literal('welcome'),
  protocol: Type.Literal(HOST_PROTOCOL_VERSION),
  session: Type.String({ minLength: 1 }),
  tick: Type.Integer({ minimum: 0 }),
  sceneId: HostId,
  units: Type.Array(HostId),
  residents: Type.Array(HostId),
  timeOfDay: Type.Optional(Type.Number({ minimum: 0, maximum: 24 })),
  weather: Type.Optional(WeatherKind),
}, { additionalProperties: false });

export const PerceptionLocation = Type.Object({
  building: Type.Optional(Type.String()),
  floor: Type.Optional(Type.Union([Type.String(), Type.Integer()])),
  unit: Type.Optional(Type.String()),
  room: Type.Optional(Type.String()),
}, { additionalProperties: false });

export const EnginePerception = Type.Object({
  type: Type.Literal('perception'),
  actorId: HostId,
  tick: Type.Integer({ minimum: 0 }),
  location: PerceptionLocation,
  nearby_actors: Type.Array(Type.Object({
    id: HostId,
    name: Type.Optional(Type.String()),
    distance: Type.Number({ minimum: 0 }),
  }, { additionalProperties: false })),
  nearby_objects: Type.Array(Type.Object({
    id: HostId,
    label: Type.Optional(Type.String()),
    distance: Type.Number({ minimum: 0 }),
    verbs: Type.Optional(Type.Array(Type.String())),
  }, { additionalProperties: false })),
  actions: Type.Array(Type.String()),
  heard: Type.Array(Type.Object({
    speaker: HostId,
    text: Type.String(),
    distance: Type.Optional(Type.Number({ minimum: 0 })),
  }, { additionalProperties: false })),
}, { additionalProperties: false });

export const OutcomeStatus = Type.Union([
  Type.Literal('done'),
  Type.Literal('blocked'),
  Type.Literal('unreachable'),
  Type.Literal('cancelled'),
  Type.Literal('timeout'),
]);
export type OutcomeStatus = Static<typeof OutcomeStatus>;

export const EngineOutcome = Type.Object({
  type: Type.Literal('outcome'),
  intent_id: HostId,
  actorId: HostId,
  status: OutcomeStatus,
  reason: Type.Optional(Type.String({ maxLength: 500 })),
}, { additionalProperties: false });

export const EngineUserState = Type.Object({
  type: Type.Literal('user'),
  position: Vec3,
  unit: Type.Optional(Type.Union([HostId, Type.Null()])),
  near: Type.Array(HostId),
  freecam: Type.Boolean(),
  active_views: Type.Integer({ minimum: 0 }),
  tick: Type.Optional(Type.Integer({ minimum: 0 })),
  timeOfDay: Type.Optional(Type.Number({ minimum: 0, maximum: 24 })),
  weather: Type.Optional(WeatherKind),
}, { additionalProperties: false });

export const LifecycleKind = Type.Union([
  Type.Literal('body_ready'),
  Type.Literal('world_closing'),
  Type.Literal('scene_changed'),
  Type.Literal('displaced'),
  Type.Literal('saved'),
  /** The user started a conversation with this resident (the `talk` verb, or speech addressed to her nearby). */
  Type.Literal('engaged'),
  /** The conversation hold ended: the user walked away, or it went quiet. */
  Type.Literal('disengaged'),
]);
export type LifecycleKind = Static<typeof LifecycleKind>;

export const EngineLifecycle = Type.Object({
  type: Type.Literal('lifecycle'),
  kind: LifecycleKind,
  actorId: Type.Optional(HostId),
  requestId: Type.Optional(HostId),
  detail: Type.Optional(Type.String({ maxLength: 500 })),
}, { additionalProperties: false });

export const EngineDiagnostic = Type.Object({
  type: Type.Literal('diagnostic'),
  code: Type.String({ minLength: 1, maxLength: 64 }),
  message: Type.String({ minLength: 1, maxLength: 500 }),
  rawType: Type.Optional(Type.String({ maxLength: 64 })),
}, { additionalProperties: false });

export const EngineToHost = Type.Union([
  EngineWelcome,
  EnginePerception,
  EngineOutcome,
  EngineUserState,
  EngineLifecycle,
  EngineDiagnostic,
]);
export type EngineToHost = Static<typeof EngineToHost>;
