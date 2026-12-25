import { Type, type Static, type TSchema } from '@sinclair/typebox';
import { Value } from '@sinclair/typebox/value';
import type { Character } from './character.ts';
import type { Outfit } from './outfit.ts';

export { Outfit, modelMaterials, outfitEdit, partGroups, type PartGroup, type PartKind } from './outfit.ts';
export {
  CHARACTER_SCHEMA_VERSION, COMPANION_PROTOCOL_VERSION, Character, CharacterAnimation, CharacterCompanion, CharacterLook, CharacterOutfit as CharacterWardrobe, CharacterPiece,
  CharacterVersion, CompanionCommand, PoseKey, SpringSetting, characterPaths, type CharacterService, type CharacterSummary, type CompanionEvent, type DeletedCharacter,
} from './character.ts';
export {
  BuildingKind, LAND, LAND_NAMES, RoadKind, SceneEnvironment, SceneWorld, WORLD_SCHEMA_VERSION, WaterKind, WeatherKind, WorldBuilding, WorldChunk, WorldFile,
  WorldPoint, WorldRoad, WorldSource, WorldWater, WorldWaterway, type EnvironmentState, type LandClass,
} from './world.ts';
import { SceneEnvironment, SceneWorld, type EnvironmentState, type WorldFile } from './world.ts';
export { DEFAULT_CATEGORIES, categoryOf, cleanCategory, cleanTags, defaultCategory, defaultLabel, labelOf, slugForId } from './library.ts';
export {
  ClockMode, EngineDiagnostic, EngineLifecycle, EngineOutcome, EnginePerception, EngineToHost,
  EngineUserState, EngineWelcome, HOST_PROTOCOL_VERSION, HostClockSync, HostHello, HostIntent,
  HostPresentation, HostResidentAdd, HostResidentRemove, HostSaveNow, HostSpeech, HostToEngine,
  HostUserArrive, HostUserFocus, IntentKind, LifecycleKind, OutcomeStatus, PerceptionLocation,
  ResidentMetrics,
} from './host.ts';

export { Type };
export type { Static, TSchema };

export const SCHEMA_VERSION = 1;
export const PROTOCOL_VERSION = 1;

const Id = Type.String({ minLength: 1, maxLength: 128, pattern: '^[A-Za-z0-9._-]+$' });
/** Relative project file path: no leading `/`, no backslashes, no NUL, no `..` segments (HIGH-10). */
const SafeRelPath = Type.String({
  minLength: 1,
  maxLength: 512,
  pattern: '^(?!/)(?![A-Za-z]:)(?!.*\\\\)(?!.*\\u0000)(?!.*(?:^|/)\\.\\.(?:/|$)).+$',
});
const Finite = Type.Number({ minimum: -1e6, maximum: 1e6 });
export const Vec3 = Type.Tuple([Finite, Finite, Finite]);
export type Vec3 = Static<typeof Vec3>;

const Color = Type.String({ pattern: '^#[0-9a-fA-F]{6}$' });

/** How a surface looks. A texture tiles by world size, so it never stretches with a wall's length. */
export const SurfaceMaterial = Type.Object({
  name: Type.String({ minLength: 1, maxLength: 80 }),
  color: Color,
  /** An image asset, multiplied by `color`. */
  texture: Type.Optional(Id),
  /** The width and height one copy of the texture covers, in metres. */
  tileSize: Type.Optional(Type.Number({ exclusiveMinimum: 0, maximum: 100 })),
  /** The height one copy covers, where it differs from its width, such as for a picture of a view. */
  tileHeight: Type.Optional(Type.Number({ exclusiveMinimum: 0, maximum: 100 })),
  roughness: Type.Optional(Type.Number({ minimum: 0, maximum: 1 })),
  metalness: Type.Optional(Type.Number({ minimum: 0, maximum: 1 })),
  /**
   * Light the surface gives off on its own, for neon, screens and lamps. A textured material glows in
   * its texture's colours, multiplied by this. It lights nothing else: a scene light does that.
   */
  emissive: Type.Optional(Color),
  /** How strongly it glows. Above 1 it blooms under a profile with `bloom`. Defaults to 1. */
  emissiveIntensity: Type.Optional(Type.Number({ minimum: 0, maximum: 50 })),
}, { additionalProperties: false });
export type SurfaceMaterial = Static<typeof SurfaceMaterial>;

export const ProjectFile = Type.Object({
  schemaVersion: Type.Literal(SCHEMA_VERSION),
  id: Id,
  name: Type.String(),
  entryScene: Id,
  scenes: Type.Record(Id, SafeRelPath),
  assetManifest: SafeRelPath,
  seed: Type.Integer({ default: 1 }),
  /** The art profile a view uses unless told otherwise. */
  artProfile: Type.Optional(Id),
  artProfiles: Type.Optional(Type.Record(Id, SafeRelPath)),
  /** Game content files by ID. A scene names the one it plays. */
  content: Type.Optional(Type.Record(Id, SafeRelPath)),
  /** The material library that walls, floors and ceilings are painted from. */
  materials: Type.Optional(Type.Record(Id, SurfaceMaterial)),
  /** Imported worlds by ID, each the path of its `world.json`. */
  worlds: Type.Optional(Type.Record(Id, SafeRelPath)),
}, { additionalProperties: false });
export type ProjectFile = Static<typeof ProjectFile>;


const Length = Type.Number({ exclusiveMinimum: 0, maximum: 1000 });
/** A point on the ground, as `[x, z]`. */
const GroundPoint = Type.Tuple([Finite, Finite]);

/** A door or window cut into a wall. `offset` runs along the wall from its `from` end to the opening's near edge. */
export const WallOpening = Type.Object({
  id: Id,
  kind: Type.Union([Type.Literal('door'), Type.Literal('window')]),
  offset: Type.Number({ minimum: 0, maximum: 1000 }),
  width: Length,
  height: Length,
  /** How far above the floor the opening starts. Doors start at the floor. */
  sill: Type.Optional(Type.Number({ minimum: 0, maximum: 1000 })),
}, { additionalProperties: false });
export type WallOpening = Static<typeof WallOpening>;

/**
 * A straight wall along the x or z axis. Its centre line runs from `from` to `to`, and each end
 * reaches half its thickness further, so walls meeting at a corner close it. `left` is the side on
 * the left walking from `from` to `to`.
 */
export const Wall = Type.Object({
  id: Id,
  from: GroundPoint,
  to: GroundPoint,
  /** Where the wall stands, such as an upper floor. The ground when left out. Openings are measured from here. */
  y: Type.Optional(Type.Number({ minimum: -100, maximum: 2000 })),
  height: Type.Optional(Length),
  thickness: Type.Optional(Length),
  materials: Type.Optional(Type.Object({ left: Type.Optional(Id), right: Type.Optional(Id) }, { additionalProperties: false })),
  openings: Type.Optional(Type.Array(WallOpening)),
}, { additionalProperties: false });
export type Wall = Static<typeof Wall>;

/** A flat floor or ceiling over a simple polygon on the ground plan. Drawn, but not collided with. */
export const Surface = Type.Object({
  id: Id,
  points: Type.Array(GroundPoint, { minItems: 3, maxItems: 256 }),
  /** Height above the ground. A floor defaults to just above it, and a ceiling must say. */
  y: Type.Optional(Type.Number({ minimum: 0, maximum: 1000 })),
  material: Type.Optional(Id),
  /**
   * A ceiling lights the room under it unless this is false. `intensity` scales the default, and
   * `color` tints it. A floor ignores it.
   */
  light: Type.Optional(Type.Union([Type.Boolean(), Type.Object({ color: Type.Optional(Color), intensity: Type.Optional(Type.Number({ minimum: 0, maximum: 10 })) }, { additionalProperties: false })])),
}, { additionalProperties: false });
export type Surface = Static<typeof Surface>;

/**
 * A straight flight of stairs along the x or z axis, from the floor at its foot, `from`, to the floor
 * at its head, `to`, both the middle of its width. Steps are about 17 cm high, and a flight may be no
 * steeper than 45 degrees. People climb it; paths are not planned over it.
 */
export const Stair = Type.Object({
  id: Id,
  from: Vec3,
  to: Vec3,
  width: Length,
  material: Type.Optional(Id),
}, { additionalProperties: false });
export type Stair = Static<typeof Stair>;

/** One floor a lift stops at. Its door, call button and panel are scene entities, by ID. */
export const LiftStop = Type.Object({
  id: Id,
  /** What the car's buttons and the display call it, such as `G`, `30` or `R`. */
  label: Type.String({ minLength: 1, maxLength: 12 }),
  /** The middle of the car's floor when it is at this stop. */
  car: Vec3,
  /** A prop that closes the car at this stop. It must start closed, and opens when the car is here. */
  door: Id,
  /** An interactable outside, with the verb `call`. */
  call: Id,
  /** An interactable inside the car, with a verb `go to <label>` for each other stop. */
  panel: Id,
}, { additionalProperties: false });
export type LiftStop = Static<typeof LiftStop>;

/**
 * A lift between floors. Whoever is in the car when it leaves arrives at the same place in the car at
 * the other stop, after the time the trip would take. Between stops the car is not drawn.
 */
export const Lift = Type.Object({
  id: Id,
  /** Half the inside of the car: across x, up, and across z. */
  halfExtents: Vec3,
  stops: Type.Array(LiftStop, { minItems: 2, maxItems: 200 }),
  /** Metres a second between stops. 6 when left out. */
  speed: Type.Optional(Type.Number({ exclusiveMinimum: 0, maximum: 20 })),
}, { additionalProperties: false });
export type Lift = Static<typeof Lift>;

/** Buildings as data. The engine derives their meshes, colliders and navigation. */
export const Structures = Type.Object({
  walls: Type.Array(Wall),
  floors: Type.Optional(Type.Array(Surface)),
  ceilings: Type.Optional(Type.Array(Surface)),
  stairs: Type.Optional(Type.Array(Stair)),
}, { additionalProperties: false });
export type Structures = Static<typeof Structures>;
const Intensity = Type.Number({ minimum: 0, maximum: 100 });

/** How a world looks. Presentation only: a profile never affects the simulation. */
export const ArtProfile = Type.Object({
  schemaVersion: Type.Literal(SCHEMA_VERSION),
  id: Id,
  name: Type.String(),
  sky: Color,
  fog: Type.Union([Type.Object({ color: Color, near: Type.Number({ minimum: 0 }), far: Type.Number({ minimum: 0 }) }, { additionalProperties: false }), Type.Null()]),
  toneMapping: Type.Union([Type.Literal('none'), Type.Literal('neutral'), Type.Literal('aces'), Type.Literal('agx')]),
  exposure: Type.Number({ minimum: 0, maximum: 8 }),
  ambient: Type.Object({ sky: Color, ground: Color, intensity: Intensity }, { additionalProperties: false }),
  /** `direction` points from the ground toward the sun. */
  sun: Type.Object({ color: Color, intensity: Intensity, direction: Vec3 }, { additionalProperties: false }),
  shadows: Type.Object({ enabled: Type.Boolean(), mapSize: Type.Union([Type.Literal(1024), Type.Literal(2048), Type.Literal(4096)]) }, { additionalProperties: false }),
  /** MToon policy for characters. Applied to each actor's own materials, never to source files. */
  characters: Type.Object({
    outlines: Type.Boolean(),
    toneMapped: Type.Boolean(),
    /** How far MToon flattens ambient light, from 0 to 1. Null keeps what the model authored. */
    giEqualization: Type.Union([Type.Number({ minimum: 0, maximum: 1 }), Type.Null()]),
    /** Light catching a character's edges, coloured by the scene's own light. Left out, it is as the model authored. */
    rim: Type.Optional(Type.Object({ color: Color, strength: Type.Number({ minimum: 0, maximum: 4 }), width: Type.Number({ minimum: 0, maximum: 1 }) }, { additionalProperties: false })),
    /**
     * How much of a bright scene's light characters take, with their brightest parts eased off below white.
     * A drawn skin has no headroom for a sun meant for rock and grass. Dim light is always taken whole. Left out, they take all of it.
     */
    light: Type.Optional(Type.Number({ minimum: 0.1, maximum: 1 })),
    /** Keeps `cinematic.shade` off characters, whose shading is drawn. */
    clean: Type.Optional(Type.Boolean()),
  }, { additionalProperties: false }),
  /**
   * A glow around what is brighter than `threshold`, such as neon and screens. It costs a few
   * full-screen passes a frame, and tone maps characters too, whatever `characters.toneMapped` says.
   */
  bloom: Type.Optional(Type.Object({
    strength: Type.Number({ minimum: 0, maximum: 3 }),
    /** How far the glow spreads, from 0 to 1. */
    radius: Type.Number({ minimum: 0, maximum: 1 }),
    /** How bright, in linear light, a pixel must be to glow. */
    threshold: Type.Number({ minimum: 0, maximum: 10 }),
  }, { additionalProperties: false })),
  /**
   * How strongly a soft studio room is reflected in shiny and metal surfaces, from 0. Without it they
   * reflect nothing. A world's sky takes its place on a world.
   */
  environment: Type.Optional(Type.Number({ minimum: 0, maximum: 4 })),
  /**
   * A film-like finish made from the drawn frame and its depth. Its cost grows with the frame's size and
   * not with the scene. The low quality preset leaves it out.
   */
  cinematic: Type.Optional(Type.Object({
    /** Soft shade where surfaces meet, reaching `radius` metres. */
    shade: Type.Optional(Type.Object({ strength: Type.Number({ minimum: 0, maximum: 3 }), radius: Type.Number({ minimum: 0.05, maximum: 5 }) }, { additionalProperties: false })),
    /** Haze lying in low ground: its density at the height `base`, how fast it thins above, and its glow toward the sun. */
    haze: Type.Optional(Type.Object({ density: Type.Number({ minimum: 0, maximum: 0.2 }), falloff: Type.Number({ minimum: 0.001, maximum: 1 }), base: Type.Number(), glow: Type.Number({ minimum: 0, maximum: 4 }) }, { additionalProperties: false })),
    /** Shafts of light from the sun, past what stands before it. */
    shafts: Type.Optional(Type.Number({ minimum: 0, maximum: 3 })),
    /** Contrast, vignette and sharpening from 0 for none; saturation from 1. `#808080` leaves the shadows or highlights as they are. */
    grade: Type.Optional(Type.Object({
      contrast: Type.Number({ minimum: 0, maximum: 1 }),
      saturation: Type.Number({ minimum: 0, maximum: 2 }),
      shadows: Color,
      highlights: Color,
      vignette: Type.Number({ minimum: 0, maximum: 1 }),
      sharpen: Type.Number({ minimum: 0, maximum: 1 }),
    }, { additionalProperties: false })),
    /** On a world: a deep, painted sky with banks of cloud, and cooler shade under a stronger sun, from 0 to 1. */
    vivid: Type.Optional(Type.Number({ minimum: 0, maximum: 1 })),
  }, { additionalProperties: false })),
}, { additionalProperties: false });
export type ArtProfile = Static<typeof ArtProfile>;

/** Used by a project that names no profiles. */
export const DEFAULT_ART_PROFILE: ArtProfile = {
  schemaVersion: SCHEMA_VERSION,
  id: 'engine-default',
  name: 'Engine default',
  sky: '#bcd3e6',
  fog: { color: '#bcd3e6', near: 30, far: 90 },
  toneMapping: 'none',
  exposure: 1,
  ambient: { sky: '#ffffff', ground: '#7f8a78', intensity: 1.5 },
  sun: { color: '#fff3df', intensity: 2.2, direction: [6, 16, 8] },
  shadows: { enabled: true, mapSize: 2048 },
  characters: { outlines: true, toneMapped: true, giEqualization: null },
};

export const StaticBox = Type.Object({
  id: Id,
  center: Vec3,
  halfExtents: Vec3,
  color: Type.Optional(Type.String()),
  /** A material from the project's library, in place of `color`. Its texture tiles by metres on each face. */
  material: Type.Optional(Id),
  /** Collides but is not drawn. Colliders for models are boxes of this kind. */
  invisible: Type.Optional(Type.Boolean()),
}, { additionalProperties: false });
export type StaticBox = Static<typeof StaticBox>;

/**
 * A light placed in a scene: a bulb that shines all round, or a spot that shines toward `target`.
 * Presentation only. Each one costs every pixel it reaches, and each shadow another pass of the scene.
 */
export const SceneLight = Type.Object({
  id: Id,
  kind: Type.Union([Type.Literal('point'), Type.Literal('spot')]),
  position: Vec3,
  color: Color,
  /** In candela, as three.js measures it: about 1 to 5 for a lamp, 20 to 50 for a strong spot. */
  intensity: Type.Number({ minimum: 0, maximum: 1000 }),
  /** Where the light stops, in metres. Nothing means it fades with distance but never stops. */
  range: Type.Optional(Type.Number({ exclusiveMinimum: 0, maximum: 1000 })),
  /** A spot's aim. Defaults to straight down. */
  target: Type.Optional(Vec3),
  /** A spot's half-angle in degrees, and how soft its edge is from 0 to 1. */
  angle: Type.Optional(Type.Number({ exclusiveMinimum: 0, maximum: 90 })),
  penumbra: Type.Optional(Type.Number({ minimum: 0, maximum: 1 })),
  /** A spot casts shadows. A bulb cannot, because it would cost six passes. */
  shadows: Type.Optional(Type.Boolean()),
  /** How much it flickers, as a share of its intensity, from 0 to 1. */
  flicker: Type.Optional(Type.Number({ minimum: 0, maximum: 1 })),
}, { additionalProperties: false });
export type SceneLight = Static<typeof SceneLight>;

/** A static GLB placed in a scene. Drawn separately from what it collides with. */
export const SceneModel = Type.Object({
  id: Id,
  asset: Id,
  position: Vec3,
  yaw: Type.Optional(Finite),
  scale: Type.Optional(Type.Number({ exclusiveMinimum: 0, maximum: 1000 })),
  /** An axis-aligned box around `position`, whatever the yaw. No collider means actors walk through. */
  collider: Type.Optional(Type.Object({ offset: Type.Optional(Vec3), halfExtents: Vec3 }, { additionalProperties: false })),
}, { additionalProperties: false });
export type SceneModel = Static<typeof SceneModel>;

export const SceneEntity = Type.Object({
  id: Id,
  components: Type.Record(Type.String(), Type.Unknown()),
}, { additionalProperties: false });
export type SceneEntity = Static<typeof SceneEntity>;

export const CameraMode = Type.Union([Type.Literal('follow'), Type.Literal('firstPerson'), Type.Literal('lifeSim'), Type.Literal('thirdPerson'), Type.Literal('fixedZone')]);
export type CameraMode = Static<typeof CameraMode>;

/** An authored camera and the volume of the world it covers, for the `fixedZone` rig. */
export const CameraZone = Type.Object({
  id: Id,
  /** The actor's feet must be inside this box to enter the zone. */
  min: Vec3,
  max: Vec3,
  /** Where zones overlap, the highest wins. Ties go to the earlier zone. */
  priority: Type.Optional(Type.Integer()),
  /** How far outside its box the actor must go to leave, so standing on a border cannot flicker. */
  hysteresis: Type.Optional(Type.Number({ minimum: 0, maximum: 10 })),
  position: Vec3,
  target: Vec3,
  /** Follows the actor with the view from `position`, instead of holding `target`. */
  track: Type.Optional(Type.Boolean()),
  fov: Type.Optional(Type.Number({ exclusiveMinimum: 0, exclusiveMaximum: 180 })),
  /** Seconds to ease in from the previous camera. Zero or nothing is a cut. */
  blendSeconds: Type.Optional(Type.Number({ minimum: 0, maximum: 10 })),
}, { additionalProperties: false });
export type CameraZone = Static<typeof CameraZone>;

/** `cameraRelative` moves along the view. `tank` turns with left and right, and moves along the body. */
export const ControlScheme = Type.Union([Type.Literal('cameraRelative'), Type.Literal('tank')]);
export type ControlScheme = Static<typeof ControlScheme>;

/** An addressable residential home inside a World (SPEC §40.1, §40.7). */
export const SceneUnit = Type.Object({
  id: Id,
  label: Type.String({ minLength: 1, maxLength: 80 }),
  floor: Type.Integer(),
  bounds: Type.Object({ min: Vec3, max: Vec3 }, { additionalProperties: false }),
  /** Safe arrival position for the user's walking avatar when entering this unit. */
  arrival: Vec3,
  /** Default resident spawn / home-anchor position inside the unit. */
  spawn: Vec3,
  /** Semantic anchors (`bed`, `window`, `desk`, `seat`, `door`, etc.) in world coordinates. */
  anchors: Type.Record(Type.String({ minLength: 1, maxLength: 32 }), Vec3),
}, { additionalProperties: false });
export type SceneUnit = Static<typeof SceneUnit>;

export const SceneFile = Type.Object({
  schemaVersion: Type.Literal(SCHEMA_VERSION),
  id: Id,
  controlled: Type.Optional(Id),
  camera: Type.Optional(CameraMode),
  /** The cameras a player can switch between, in order. Defaults to life-sim and first person. */
  cameras: Type.Optional(Type.Array(CameraMode, { minItems: 1 })),
  /** The art profile this scene uses, in place of the project's. */
  artProfile: Type.Optional(Id),
  /** Required by the `fixedZone` camera. */
  cameraZones: Type.Optional(Type.Array(CameraZone)),
  /** How keys move the actor under the `fixedZone` camera. Defaults to camera-relative. */
  controlScheme: Type.Optional(ControlScheme),
  /** `story` has no physics, navigation or 3D: its packs draw everything, in the page. Defaults to `world`. */
  presentation: Type.Optional(Type.Union([Type.Literal('world'), Type.Literal('story')])),
  /** The game content this scene plays. A scene without it runs none of the game packs. */
  content: Type.Optional(Id),
  staticBoxes: Type.Array(StaticBox),
  models: Type.Optional(Type.Array(SceneModel)),
  /** Walls, floors and ceilings, painted from the project's material library. */
  structures: Type.Optional(Structures),
  /** Lifts between floors. */
  lifts: Type.Optional(Type.Array(Lift, { maxItems: 16 })),
  /** Lights placed by hand, besides the sun, the ambient light and any ceiling lights. */
  lights: Type.Optional(Type.Array(SceneLight, { maxItems: 16 })),
  /** An imported world to stand on, in place of a flat ground. */
  world: Type.Optional(SceneWorld),
  /** Time of day and weather. A scene without it has fixed light from its art profile. */
  environment: Type.Optional(SceneEnvironment),
  /** Addressable residential units and semantic home anchors (SPEC §40.7). */
  units: Type.Optional(Type.Array(SceneUnit)),
  entities: Type.Array(SceneEntity),
}, { additionalProperties: false });
export type SceneFile = Static<typeof SceneFile>;

export const AssetLicense = Type.Object({
  name: Type.String(),
  url: Type.Optional(Type.String()),
  credit: Type.Optional(Type.String()),
  /** Informational. `open`: no conditions. `terms`: conditions apply. `unknown`: nothing stated. */
  status: Type.Union([Type.Literal('open'), Type.Literal('terms'), Type.Literal('unknown')]),
  allowRedistribution: Type.Union([Type.Boolean(), Type.Null()]),
  allowCommercial: Type.Union([Type.Boolean(), Type.Null()]),
  allowViolent: Type.Union([Type.Boolean(), Type.Null()]),
}, { additionalProperties: false });
export type AssetLicense = Static<typeof AssetLicense>;

export const CharacterMetrics = Type.Object({
  vrmVersion: Type.Union([Type.Literal('0'), Type.Literal('1')]),
  height: Type.Number(),
  eyeHeight: Type.Number(),
  footOffset: Type.Number(),
  triangles: Type.Integer(),
  materials: Type.Integer(),
  springGroups: Type.Integer(),
  expressions: Type.Array(Type.String()),
  firstPersonAnnotations: Type.Integer(),
}, { additionalProperties: false });
export type CharacterMetrics = Static<typeof CharacterMetrics>;

export const ClipMetrics = Type.Object({
  loop: Type.Boolean(),
  durationSeconds: Type.Number(),
  /** Ground a looping clip covers per cycle, in hip heights, so speed can drive it without skating. */
  strideHipHeights: Type.Union([Type.Number(), Type.Null()]),
  mask: Type.Literal('fullBody'),
  requiredBones: Type.Array(Type.String()),
}, { additionalProperties: false });
export type ClipMetrics = Static<typeof ClipMetrics>;

export const ModelMetrics = Type.Object({
  triangles: Type.Integer(),
  primitives: Type.Integer(),
  materials: Type.Integer(),
  textures: Type.Integer(),
  bounds: Type.Object({ min: Vec3, max: Vec3 }, { additionalProperties: false }),
}, { additionalProperties: false });
export type ModelMetrics = Static<typeof ModelMetrics>;

/** How a generated asset was made. Exact regeneration may not be possible, so the file itself is what is kept. */
export const AssetProvenance = Type.Object({
  provider: Type.String(),
  providerVersion: Type.String(),
  /** Identifies the whole request, including any prompt and references. */
  requestHash: Type.String(),
  promptHash: Type.Optional(Type.String()),
  referenceHashes: Type.Optional(Type.Array(Type.String())),
  seed: Type.Optional(Type.Integer()),
  artProfile: Type.Optional(Type.String()),
  model: Type.Optional(Type.String()),
  workflow: Type.Optional(Type.String()),
}, { additionalProperties: false });
export type AssetProvenance = Static<typeof AssetProvenance>;

/** A name people read in the editor. Scenes and content still name the asset by its ID. */
export const AssetLabel = Type.String({ minLength: 1, maxLength: 80, pattern: '^[^\\x00-\\x1f]+$' });
/** Where the asset sits in the editor's library, as up to four levels such as `Furniture/Bedroom`. */
export const AssetCategory = Type.String({ minLength: 1, maxLength: 120, pattern: '^[^/\\x00-\\x1f]+(/[^/\\x00-\\x1f]+){0,3}$' });
export const AssetTags = Type.Array(Type.String({ minLength: 1, maxLength: 32, pattern: '^[^,\\x00-\\x1f]+$' }), { maxItems: 16 });

export const AssetEntry = Type.Object({
  id: Id,
  kind: Type.Union([Type.Literal('vrm'), Type.Literal('vrma'), Type.Literal('glb'), Type.Literal('image')]),
  uri: Type.String(),
  sha256: Type.String({ pattern: '^[0-9a-f]{64}$' }),
  bytes: Type.Integer(),
  source: Type.String(),
  label: Type.Optional(AssetLabel),
  category: Type.Optional(AssetCategory),
  tags: Type.Optional(AssetTags),
  license: Type.Optional(AssetLicense),
  character: Type.Optional(CharacterMetrics),
  clip: Type.Optional(ClipMetrics),
  model: Type.Optional(ModelMetrics),
  provenance: Type.Optional(AssetProvenance),
}, { additionalProperties: false });
export type AssetEntry = Static<typeof AssetEntry>;

export const AssetManifest = Type.Object({
  schemaVersion: Type.Literal(SCHEMA_VERSION),
  assets: Type.Array(AssetEntry),
}, { additionalProperties: false });
export type AssetManifest = Static<typeof AssetManifest>;

export const LocomotionMode = Type.Union([Type.Literal('idle'), Type.Literal('walk'), Type.Literal('run')]);
export type LocomotionMode = Static<typeof LocomotionMode>;

/** Live presentation state driven by host `presentation` commands (SPEC §4, §40.7). */
export interface ActorPresentation {
  /** Monotonic sequence incremented on every presentation change. */
  seq: number;
  expression?: { name: string; intensity: number; resetMs: number; seq: number };
  expressionRaw?: Record<string, number>;
  lookAt?: {
    mode?: 'camera' | 'none';
    target?: Vec3;
    entity?: string;
    anchor?: string;
  };
  bones?: Record<string, Vec3>;
  materialColors?: Record<string, string>;
  mouth?: number;
  animation?: { url: string; loop: boolean; fadeIn: number; seq: number };
}

export interface ActorSnapshot {
  id: string;
  /** A new sequence starts a fresh movement history after an explicit teleport. */
  teleportSeq?: number;
  position: Vec3;
  yaw: number;
  speed: number;
  mode: LocomotionMode;
  grounded: boolean;
  avatar: string | null;
  /** Optional display name for host-spawned residents (SPEC §40.7). */
  name?: string;
  /** Optional host-supplied VRM URL bypassing manifest pre-registration (SPEC §40.7). */
  vrmUrl?: string;
  /** Optional resident unit ID (SPEC §40.7). */
  unitId?: string;
  /** Optional capsule/eye metrics provided by host VRM inspection (SPEC §40.5). */
  height?: number;
  eyeHeight?: number;
  /** Live §4 presentation channels for this actor (SPEC §40.7). */
  presentation?: ActorPresentation;
  /** The latest one-shot motion, restarted whenever its tick changes. Presentation only. */
  gesture?: { name: string; tick: number };
}

/** What the player can see of a world's state beyond actor positions. */
export interface SessionSnapshot {
  controlled: string | null;
  camera: CameraMode;
  lookYaw: number;
  lookPitch: number;
  /** Things the controlled actor can use right now, under the same rules as using them. */
  available: { target: string; label: string; verbs: string[] }[];
  /** All interactable things in the world, for picking and labels. */
  interactables: { id: string; label: string; verbs: string[]; uses: number; position: Vec3 }[];
  queue: { id: string; kind: string; target: string | null; x: number; z: number; walking: boolean }[];
  conversation: { partner: string; text: string; choices: string[] } | null;
  /** What each enabled game pack shows the player, by package ID. */
  packs?: Record<string, unknown>;
  /** The latest lines for the player, oldest first. */
  messages?: { seq: number; text: string }[];
  /** The active zone of the `fixedZone` camera. */
  cameraZone?: string | null;
  /** What differs from the boxes in the welcome: props opened or placed during play. */
  props?: { opened: string[]; placed: StaticBox[] };
  /** What the packs want drawn, merged. */
  visuals?: PlayVisuals;
}

/** Models and patches a pack wants drawn right now. They do not collide. */
export interface PlayVisuals {
  models: { asset: string; position: Vec3 }[];
  patches: { center: Vec3; halfExtents: Vec3 }[];
}

export interface WorldSnapshot {
  tick: number;
  actors: ActorSnapshot[];
  session?: SessionSnapshot;
  /** Time of day and weather, for a scene that has an environment. */
  environment?: EnvironmentState;
}

export interface Welcome {
  type: 'welcome';
  protocol: number;
  session: string;
  stepMs: number;
  scene: {
    id: string; controlled: string | null; staticBoxes: StaticBox[]; models: SceneModel[]; structures: Structures; presentation: 'world' | 'story'; cameras: CameraMode[]; cameraZones: CameraZone[]; outfits?: Record<string, Outfit>; /** Actor ID to the character it is. */ characters?: Record<string, Character>;
    /** The world the scene stands on. A view fetches its files from `base`, under the asset base. */
    world?: { settings: SceneWorld; data: WorldFile; base: string; revision?: number };
    environment?: SceneEnvironment;
    lights?: SceneLight[];
    units?: SceneUnit[];
  };
  /** The project's material library, for drawing structures and painted boxes. */
  materials: Record<string, SurfaceMaterial>;
  assets: AssetEntry[];
  snapshot: WorldSnapshot;
  /** URL prefix a view resolves asset URIs against. */
  assetBase: string;
  artProfiles: ArtProfile[];
  /** The ID within `artProfiles` that a view uses unless told otherwise. */
  artProfile: string;
  /** Persona-bound worlds disable interactive time/weather jumps and save rewinds (SPEC §40.5). */
  personaBound?: boolean;
}

/** The walkable grid, for drawing. `open` has one '1' or '0' per cell, row by row. */
export interface NavGridInfo {
  cellSize: number;
  originX: number;
  originZ: number;
  width: number;
  depth: number;
  open: string;
}

/** The whole world as data, for authoring tools. */
export interface Inspection {
  tick: number;
  paused: boolean;
  entities: Record<string, Record<string, unknown>>;
  events: { seq: number; tick: number; type: string; data?: unknown }[];
  /** Only when asked for, because it is large. Null if the world has no grid. */
  nav?: NavGridInfo | null;
}

/** The one layout project files are written in. Vectors stay on one line, so a moved prop is a one-line diff. */
export function formatJson(value: unknown): string {
  const write = (item: unknown, indent: string): string => {
    if (Array.isArray(item)) {
      if (item.length === 0) return '[]';
      if (item.every((entry) => typeof entry === 'number')) return `[${item.join(', ')}]`;
      const inner = `${indent}  `;
      return `[\n${item.map((entry) => inner + write(entry, inner)).join(',\n')}\n${indent}]`;
    }
    if (item !== null && typeof item === 'object') {
      const entries = Object.entries(item).filter(([, entry]) => entry !== undefined);
      if (entries.length === 0) return '{}';
      const inner = `${indent}  `;
      return `{\n${entries.map(([key, entry]) => `${inner}${JSON.stringify(key)}: ${write(entry, inner)}`).join(',\n')}\n${indent}}`;
    }
    return JSON.stringify(item);
  };
  return `${write(value, '')}\n`;
}

/** What a job makes: a static model, a picture that tiles across a surface, or a plain picture such as a reference. */
export const GenerationCategory = Type.Union([Type.Literal('prop'), Type.Literal('texture'), Type.Literal('image')]);
export type GenerationCategory = Static<typeof GenerationCategory>;

export const GenerationRequest = Type.Object({
  assetId: Id,
  /** A prop is a GLB, and rigged output is rejected on import. A texture or image is a PNG. */
  category: GenerationCategory,
  provider: Type.String({ maxLength: 64 }),
  artProfile: Type.Optional(Type.String({ maxLength: 128 })),
  prompt: Type.Optional(Type.String({ maxLength: 8000 })),
  /** Reference images or files, named by hash. */
  references: Type.Optional(Type.Array(Type.String({ maxLength: 128 }), { maxItems: 16 })),
  seed: Type.Optional(Type.Integer()),
  /** The largest the result may be, in metres. */
  maxSize: Type.Optional(Vec3),
  budget: Type.Optional(Type.Object({
    triangles: Type.Optional(Type.Integer({ minimum: 1 })),
    materials: Type.Optional(Type.Integer({ minimum: 0 })),
    textures: Type.Optional(Type.Integer({ minimum: 0 })),
  }, { additionalProperties: false })),
  /** Specific to the provider. */
  params: Type.Optional(Type.Unknown()),
  timeoutMs: Type.Optional(Type.Integer({ minimum: 1, maximum: 6 * 60 * 60 * 1000 })),
  maxAttempts: Type.Optional(Type.Integer({ minimum: 1, maximum: 5 })),
}, { additionalProperties: false });
export type GenerationRequest = Static<typeof GenerationRequest>;

export type JobState = 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled';

export interface GenerationJob {
  id: string;
  state: JobState;
  /** 0 to 1, as far as the provider reports it. */
  progress: number;
  /** What the provider says it is doing, such as `picture` or `shape`. */
  stage?: string;
  attempts: number;
  request: GenerationRequest;
  /** Identifies the request and the provider version, so a duplicate can reuse the result. */
  key: string;
  error?: { code: string; message: string };
  warnings?: string[];
  /** `metrics` only for a prop. `uri` is where a view can load the result, relative to the asset base. */
  result?: { assetId: string; file: string; uri: string; sha256: string; bytes: number; metrics?: ModelMetrics; reusedOutput: boolean };
}

const AssetIds = Type.Array(Id, { minItems: 1, maxItems: 500 });

export const AssetChanges = Type.Object({
  label: Type.Optional(Type.Union([AssetLabel, Type.Null()])),
  category: Type.Optional(Type.Union([AssetCategory, Type.Null()])),
  tags: Type.Optional(Type.Union([AssetTags, Type.Null()])),
}, { additionalProperties: false });
export type AssetChanges = Static<typeof AssetChanges>;

/** One place a project file names an asset, as an edit path such as `models/#couch-1/asset`. */
export interface AssetUse {
  /** A project file, relative to the project, or `engine` for assets the engine itself needs. */
  file: string;
  path: string;
}

export interface AssetUsage {
  uses: Record<string, AssetUse[]>;
  materials: Record<string, AssetUse[]>;
}

/** A deleted asset, kept so that it can be restored. */
export interface DeletedAsset {
  entry: string;
  id: string;
  kind: AssetEntry['kind'];
  label?: string;
  category?: string;
  deletedAt: string;
  bytes: number;
}

/** What importing a file asks for. The kind comes from the file's extension. */
export interface AssetImportRequest {
  fileName: string;
  bytes: Uint8Array;
  /** Chosen from the file's name when left out, and made unique. */
  id?: string;
  label?: string;
  category?: string;
  tags?: string[];
  /** A picture to tile across walls and floors gets a `texture.` ID. */
  texture?: boolean;
  /** Takes a model over the usual triangle, material and texture budget for a prop, such as a building. */
  allowLarge?: boolean;
}

/** What a view may ask of the job service. Refused unless the host was given one. */
export const AssetCall = Type.Union([
  Type.Object({ action: Type.Literal('generate'), request: GenerationRequest }, { additionalProperties: false }),
  Type.Object({ action: Type.Literal('status'), job: Type.Optional(Type.String({ maxLength: 64 })) }, { additionalProperties: false }),
  Type.Object({ action: Type.Literal('cancel'), job: Type.String({ maxLength: 64 }) }, { additionalProperties: false }),
  /** Names, files and tags assets. `null` clears a field, so the asset falls back to its default. */
  Type.Object({ action: Type.Literal('describe'), assets: AssetIds, changes: AssetChanges }, { additionalProperties: false }),
  /** Where each asset is used, for the library to show and to say what cannot be deleted. */
  Type.Object({ action: Type.Literal('usage') }, { additionalProperties: false }),
  Type.Object({ action: Type.Literal('delete'), assets: AssetIds }, { additionalProperties: false }),
  /** Assets deleted earlier, which can be restored. */
  Type.Object({ action: Type.Literal('deleted') }, { additionalProperties: false }),
  Type.Object({ action: Type.Literal('restore'), entry: Type.String({ maxLength: 200 }) }, { additionalProperties: false }),
]);
export type AssetCall = Static<typeof AssetCall>;

export type AssetResult = { type: 'asset.result'; id: string } & ({ ok: true; result: unknown } | { ok: false; code: string; message: string });

/** Runs generation outside the simulation. Failures reject with an error that has a `code`. */
export interface AssetJobService {
  submit(request: GenerationRequest): Promise<GenerationJob & { duplicate: boolean }>;
  status(id: string): GenerationJob;
  list(): GenerationJob[];
  cancel(id: string): Promise<GenerationJob>;
  /** Makes an asset's previous revision current again. */
  rollback(assetId: string): Promise<{ assetId: string; file: string; sha256: string }>;
  /** Validates all sources again and rewrites the manifest, or keeps it if any fail. */
  reimport(): Promise<{ ok: boolean; assets: { id: string; status: string; warnings: string[]; error?: { code: string; message: string } }[] }>;
  /** Copies a file into the project and registers it, or refuses it and writes nothing. */
  importFile(request: AssetImportRequest): Promise<{ asset: AssetEntry; warnings: string[] }>;
  describe(assets: readonly string[], changes: AssetChanges): Promise<{ assets: AssetEntry[] }>;
  /** Every asset ID that something uses, with where, and where each material is painted. Unused ones are left out. */
  usage(): Promise<AssetUsage>;
  /** Refuses with `ASSET_IN_USE`, and deletes none, if anything uses any of them. */
  remove(assets: readonly string[]): Promise<{ deleted: DeletedAsset[] }>;
  deleted(): Promise<DeletedAsset[]>;
  restore(entry: string): Promise<{ asset: AssetEntry }>;
}

const EDIT_PATH = Type.String({ maxLength: 512 });

/** A path such as `models/#house/position`, where `#house` is the list item with that ID. */
export const EditOp = Type.Union([
  Type.Object({ op: Type.Literal('set'), path: EDIT_PATH, value: Type.Unknown() }, { additionalProperties: false }),
  Type.Object({ op: Type.Literal('add'), path: EDIT_PATH, value: Type.Unknown() }, { additionalProperties: false }),
  Type.Object({ op: Type.Literal('remove'), path: EDIT_PATH }, { additionalProperties: false }),
]);
export type EditOp = Static<typeof EditOp>;

/** `target` is `scene` (the running one, and the default), `project`, `profile:<id>` or `content:<id>`. */
export const EditFile = Type.Object({
  target: Type.Optional(Type.String({ maxLength: 128 })),
  ops: Type.Array(EditOp, { minItems: 1, maxItems: 64 }),
}, { additionalProperties: false });
export type EditFile = Static<typeof EditFile>;

const Strict = { additionalProperties: false } as const;
const SideName = Type.Union([Type.Literal('left'), Type.Literal('right'), Type.Literal('both')]);

/**
 * One world-building step, as the editor and agents both ask for it. The engine turns it into edits of
 * the scene or project files, so it is checked, applied, diffed and undone like any other edit.
 */
export const BuildOp = Type.Union([
  /** A wall along the x or z axis. */
  Type.Object({ op: Type.Literal('wall'), id: Type.Optional(Id), from: GroundPoint, to: GroundPoint, height: Type.Optional(Length), thickness: Type.Optional(Length), materials: Type.Optional(Type.Object({ left: Type.Optional(Id), right: Type.Optional(Id) }, Strict)) }, Strict),
  /** Four walls around a rectangle, with a floor and, unless `ceiling` is false, a ceiling at the walls' height. */
  Type.Object({
    op: Type.Literal('room'),
    id: Type.Optional(Id),
    min: GroundPoint,
    max: GroundPoint,
    height: Type.Optional(Length),
    thickness: Type.Optional(Length),
    outside: Type.Optional(Id),
    inside: Type.Optional(Id),
    floor: Type.Optional(Id),
    ceiling: Type.Optional(Type.Union([Id, Type.Boolean()])),
  }, Strict),
  /** A door or window centred `at` metres along a wall from its `from` end. */
  Type.Object({ op: Type.Literal('opening'), id: Type.Optional(Id), wall: Id, kind: Type.Union([Type.Literal('door'), Type.Literal('window')]), at: Type.Number({ minimum: 0, maximum: 1000 }), width: Type.Optional(Length), height: Type.Optional(Length), sill: Type.Optional(Type.Number({ minimum: 0, maximum: 1000 })) }, Strict),
  Type.Object({ op: Type.Literal('floor'), id: Type.Optional(Id), points: Type.Array(GroundPoint, { minItems: 3, maxItems: 256 }), material: Type.Optional(Id) }, Strict),
  Type.Object({ op: Type.Literal('ceiling'), id: Type.Optional(Id), points: Type.Array(GroundPoint, { minItems: 3, maxItems: 256 }), y: Type.Number({ minimum: 0, maximum: 1000 }), material: Type.Optional(Id) }, Strict),
  /** Gives a wall side, floor or ceiling a material from the library. */
  Type.Object({ op: Type.Literal('paint'), target: Id, side: Type.Optional(SideName), material: Id }, Strict),
  /**
   * Places a model so that its footprint is centred on `at` and its lowest point stands at `at`'s height.
   * `size` scales it so its longest side is that many metres, or `height` so it is that tall.
   */
  Type.Object({ op: Type.Literal('place'), id: Type.Optional(Id), asset: Id, at: Vec3, yaw: Type.Optional(Finite), size: Type.Optional(Length), height: Type.Optional(Length), collider: Type.Optional(Type.Boolean()) }, Strict),
  /** Moves or turns a placed model, keeping its size. */
  Type.Object({ op: Type.Literal('move'), id: Id, at: Type.Optional(Vec3), yaw: Type.Optional(Finite) }, Strict),
  /** Adds a material to the library, or replaces the one with this ID. */
  Type.Object({ op: Type.Literal('material'), id: Id, material: SurfaceMaterial }, Strict),
  /** Removes a wall, opening, floor, ceiling, model or box by its ID. */
  Type.Object({ op: Type.Literal('remove'), id: Id }, Strict),
]);
export type BuildOp = Static<typeof BuildOp>;

export const EditCall = Type.Object({
  action: Type.Union([Type.Literal('history'), Type.Literal('read'), Type.Literal('preview'), Type.Literal('apply'), Type.Literal('undo'), Type.Literal('redo')]),
  /** What `read` reads. */
  target: Type.Optional(Type.String({ maxLength: 128 })),
  path: Type.Optional(EDIT_PATH),
  /** What `preview` and `apply` change, all together or not at all. */
  edits: Type.Optional(Type.Array(EditFile, { minItems: 1, maxItems: 16 })),
  /** Instead of `edits`: building steps for `preview` and `apply`, all together or not at all. */
  build: Type.Optional(Type.Array(BuildOp, { minItems: 1, maxItems: 64 })),
  label: Type.Optional(Type.String({ maxLength: 128 })),
}, { additionalProperties: false });
export type EditCall = Static<typeof EditCall>;

export interface FileChange {
  path: string;
  diff: string;
}

export interface EditOutcome {
  value?: unknown;
  changes?: FileChange[];
  /** The IDs that building steps gave what they made, in order. */
  built?: string[];
  /** What the change may have got wrong without being invalid, such as a room left with no way in. */
  warnings?: string[];
  /** Labels, newest first. */
  history: { undo: string[]; redo: string[] };
}

/** Changes project files. Failures reject with an error that has a `code`. */
export interface EditService {
  run(call: EditCall): Promise<EditOutcome>;
}

export type EditResult = { type: 'edit.result'; id: string } & ({ ok: true; outcome: EditOutcome } | { ok: false; code: string; message: string });

export type HostToView =
  | Welcome
  | { type: 'inspect.result'; id: string; inspection: Inspection }
  | EditResult
  | AssetResult
  | { type: 'snapshot'; snapshot: WorldSnapshot }
  | { type: 'capture.request'; id: string }
  | { type: 'save.result'; id: string; save?: unknown; error?: string }
  | { type: 'load.result'; id: string; error?: string }
  | { type: 'error'; code: string; message: string };

export const InputKey = Type.Union([
  Type.Literal('forward'),
  Type.Literal('back'),
  Type.Literal('left'),
  Type.Literal('right'),
  Type.Literal('run'),
]);
export type InputKey = Static<typeof InputKey>;

export const ViewStats = Type.Object({
  fps: Type.Number(),
  frameMsP50: Type.Number(),
  frameMsP95: Type.Number(),
  /** The longest time between two frames, and how many were 50 ms or more apart. */
  frameMsMax: Type.Number(),
  longFrames: Type.Integer(),
  /**
   * CPU time a frame's work took on the page, median and 95th percentile. The frame times above come
   * in whole display refreshes, so a frame a millisecond over budget counts as a refresh late there.
   */
  cpuMsP50: Type.Number(),
  cpuMsP95: Type.Number(),
  /** Median CPU time per frame spent updating bodies, and issuing render commands. */
  updateMsP50: Type.Number(),
  renderMsP50: Type.Number(),
  /** The slowest each step of an imported world's work took in the second, in ms, by step. */
  worldMsMax: Type.Record(Type.String(), Type.Number()),
  drawCalls: Type.Integer(),
  triangles: Type.Integer(),
  textures: Type.Integer(),
  geometries: Type.Integer(),
  bodiesReady: Type.Integer(),
  bodiesExpected: Type.Integer(),
  tiers: Type.Object({ full: Type.Integer(), reduced: Type.Integer(), distant: Type.Integer() }),
  bodyLoadMs: Type.Record(Type.String(), Type.Number()),
  heapMb: Type.Union([Type.Number(), Type.Null()]),
  gpu: Type.String(),
  viewport: Type.Tuple([Type.Integer(), Type.Integer()]),
  diagnostics: Type.Array(Type.String()),
}, { additionalProperties: false });
export type ViewStats = Static<typeof ViewStats>;

export const CaptureResult = Type.Object({
  type: Type.Literal('capture.result'),
  id: Type.String(),
  pngBase64: Type.Optional(Type.String()),
  error: Type.Optional(Type.String()),
  tick: Type.Integer(),
  viewport: Type.Tuple([Type.Integer(), Type.Integer()]),
  camera: Type.Object({ position: Vec3, target: Vec3, fov: Type.Number() }),
}, { additionalProperties: false });
export type CaptureResult = Static<typeof CaptureResult>;

export const ViewToHost = Type.Union([
  Type.Object({ type: Type.Literal('input'), keys: Type.Array(InputKey, { maxItems: 5 }) }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('view.state'), freecam: Type.Boolean() }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('stats'), stats: ViewStats }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('save.request'), id: Type.String({ maxLength: 64 }) }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('load.request'), id: Type.String({ maxLength: 64 }), save: Type.Unknown() }, { additionalProperties: false }),
  // Validated again by the simulation. The host limits which command types a view may send.
  Type.Object({ type: Type.Literal('command'), command: Type.Object({ type: Type.String({ maxLength: 64 }) }, { additionalProperties: true }) }, { additionalProperties: false }),
  // Refused unless the host enabled inspection, so a shipped world does not offer them.
  Type.Object({ type: Type.Literal('inspect.request'), id: Type.String({ maxLength: 64 }), nav: Type.Boolean() }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('inspect.control'), action: Type.Union([Type.Literal('pause'), Type.Literal('resume'), Type.Literal('step')]), ticks: Type.Optional(Type.Integer({ minimum: 1, maximum: 600 })) }, { additionalProperties: false }),
  // Refused unless the host was given an editor.
  Type.Object({ type: Type.Literal('edit.request'), id: Type.String({ maxLength: 64 }), call: EditCall }, { additionalProperties: false }),
  // Refused unless the host was given a job service.
  Type.Object({ type: Type.Literal('asset.request'), id: Type.String({ maxLength: 64 }), call: AssetCall }, { additionalProperties: false }),
  CaptureResult,
]);
export type ViewToHost = Static<typeof ViewToHost>;

export const SAVE_FORMAT_VERSION = 1;

/** A saved world. Render handles and navigation data are rebuilt on load, never stored. */
export const SaveFile = Type.Object({
  formatVersion: Type.Integer({ minimum: 1 }),
  projectId: Id,
  sceneId: Id,
  packages: Type.Record(Type.String(), Type.String()),
  savedAt: Type.String(),
  tick: Type.Integer({ minimum: 0 }),
  rng: Type.Integer({ minimum: 0 }),
  actionCounter: Type.Integer({ minimum: 0 }),
  eventSeq: Type.Integer({ minimum: 0 }),
  pendingCommands: Type.Array(Type.Object({ type: Type.String() }, { additionalProperties: true })),
  entities: Type.Record(Type.String(), Type.Record(Type.String(), Type.Unknown())),
}, { additionalProperties: false });
export type SaveFile = Static<typeof SaveFile>;

export type ValidationResult<T> = { ok: true; value: T } | { ok: false; errors: string[] };

/** A file written by a newer engine is refused whole, never read in part or written over. */
export class NewerFormatError extends Error {
  readonly code = 'NEWER_FORMAT';
}

/** The format a file says it is in, when that is newer than this engine reads. */
export function newerFormat(value: unknown, current = SCHEMA_VERSION, key = 'schemaVersion'): number | null {
  const version = value !== null && typeof value === 'object' ? (value as Record<string, unknown>)[key] : undefined;
  return typeof version === 'number' && version > current ? version : null;
}

const newerMessage = (label: string, version: number, current: number) =>
  `This ${label} is in format ${version}, from a newer version of the engine, which reads format ${current}. It was not opened or changed. Update the engine to use it`;

/** The same refusal for a save, whose version is `formatVersion`. */
export function newerSaveMessage(version: number): string {
  return newerMessage('save', version, SAVE_FORMAT_VERSION);
}

export function validate<S extends TSchema>(schema: S, value: unknown): ValidationResult<Static<S>> {
  const newer = newerFormat(value);
  if (newer !== null) return { ok: false, errors: [`/schemaVersion: format ${newer} is from a newer version of the engine, which reads format ${SCHEMA_VERSION}`] };
  if (Value.Check(schema, value)) return { ok: true, value: value as Static<S> };
  const errors = [...Value.Errors(schema, value)].slice(0, 8).map((e) => `${e.path || '/'}: ${e.message}`);
  return { ok: false, errors };
}

export function parse<S extends TSchema>(schema: S, value: unknown, label: string): Static<S> {
  const newer = newerFormat(value);
  if (newer !== null) throw new NewerFormatError(newerMessage(label, newer, SCHEMA_VERSION));
  const result = validate(schema, value);
  if (!result.ok) throw new Error(`Invalid ${label}: ${result.errors.join('; ')}`);
  return result.value;
}
