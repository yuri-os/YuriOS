import { Type, type Static } from '@sinclair/typebox';

/**
 * A character is a VRM model plus everything decided about it afterwards: how its skin is drawn,
 * how its springs move, what it wears, its custom animations and its companion settings. It lives in
 * `characters/<id>/character.json`. Numbered copies in `characters/<id>/versions/` are its history.
 * The VRM itself is an ordinary asset, so a version that changes the model names another asset.
 */
export const CHARACTER_SCHEMA_VERSION = 1;
/** Version of the messages a host sends to a companion and gets back. */
export const COMPANION_PROTOCOL_VERSION = 1;

const Id = Type.String({ minLength: 1, maxLength: 64, pattern: '^[a-z0-9][a-z0-9-]*$' });
const Name = Type.String({ minLength: 1, maxLength: 80 });
const Text = Type.String({ maxLength: 4000 });
const Unit = Type.Number({ minimum: 0, maximum: 1 });
const Weights = Type.Record(Type.String({ maxLength: 64 }), Type.Number({ minimum: -4, maximum: 4 }));

/** Settings of the look panel that differ from the model as built, and the preset they started from. */
export const CharacterLook = Type.Object({
  preset: Type.Optional(Type.String({ maxLength: 64 })),
  set: Type.Record(Type.String({ maxLength: 64 }), Type.Union([Type.String({ maxLength: 64 }), Type.Number(), Type.Boolean()])),
}, { additionalProperties: false });
export type CharacterLook = Static<typeof CharacterLook>;

/** One group of spring bones. Stiffness and drag multiply the model's own values, and gravity is added to them. */
export const SpringSetting = Type.Object({
  stiffness: Type.Optional(Type.Number({ minimum: 0, maximum: 10 })),
  drag: Type.Optional(Type.Number({ minimum: 0, maximum: 10 })),
  gravity: Type.Optional(Type.Number({ minimum: 0, maximum: 2 })),
}, { additionalProperties: false });
export type SpringSetting = Static<typeof SpringSetting>;

/**
 * One piece of clothing that can be taken off: the meshes it is made of, by mesh-name pattern or by
 * exact material name. `covers` names the skin region it hides for "hide skin under clothing", and
 * `floor` marks footwear, which changes where the soles are.
 */
export const CharacterPiece = Type.Object({
  label: Name,
  meshes: Type.Optional(Type.Array(Type.String({ minLength: 1, maxLength: 128 }), { maxItems: 16 })),
  materials: Type.Optional(Type.Array(Type.String({ minLength: 1, maxLength: 128 }), { maxItems: 32 })),
  wipe: Type.Optional(Type.Union([Type.Literal('up'), Type.Literal('down')])),
  covers: Type.Optional(Type.String({ maxLength: 32 })),
  floor: Type.Optional(Type.Boolean()),
}, { additionalProperties: false });
export type CharacterPiece = Static<typeof CharacterPiece>;

export const CharacterOutfit = Type.Object({
  /** The pieces this model has. Left out, they are worked out from the model's meshes and materials. */
  pieces: Type.Optional(Type.Record(Id, CharacterPiece)),
  /** Pieces that are off. */
  off: Type.Optional(Type.Array(Id, { maxItems: 64 })),
  hideSkin: Type.Optional(Type.Boolean()),
  /** The material names the pieces in `off` use, for a world scene, which hides parts by material. Written on save. */
  hide: Type.Optional(Type.Array(Type.String({ minLength: 1, maxLength: 128 }), { maxItems: 64 })),
}, { additionalProperties: false });
export type CharacterOutfit = Static<typeof CharacterOutfit>;

/**
 * One moment of a custom animation. `bones` holds rotations in degrees about X, Y and Z of a VRM
 * humanoid bone in the normalized skeleton, where every bone is unrotated at rest, so one animation
 * fits every model. `face` holds weights of face shapes, named as the face rig names them.
 */
export const PoseKey = Type.Object({
  t: Type.Number({ minimum: 0, maximum: 600 }),
  bones: Type.Optional(Type.Record(Type.String({ maxLength: 40 }), Type.Tuple([Type.Number(), Type.Number(), Type.Number()]))),
  face: Type.Optional(Weights),
  ease: Type.Optional(Type.Union([Type.Literal('smooth'), Type.Literal('linear'), Type.Literal('hold')])),
}, { additionalProperties: false });
export type PoseKey = Static<typeof PoseKey>;

export const CharacterAnimation = Type.Object({
  id: Id,
  name: Name,
  /** Seconds. */
  duration: Type.Number({ exclusiveMinimum: 0, maximum: 600 }),
  loop: Type.Optional(Type.Boolean()),
  /** True adds each rotation to the pose underneath (idle, walking, gestures). False replaces it. */
  additive: Type.Optional(Type.Boolean()),
  /** Seconds to blend in and out. */
  fade: Type.Optional(Type.Number({ minimum: 0, maximum: 5 })),
  keys: Type.Array(PoseKey, { minItems: 1, maxItems: 400 }),
}, { additionalProperties: false });
export type CharacterAnimation = Static<typeof CharacterAnimation>;

export const CharacterCompanion = Type.Object({
  personality: Type.Optional(Type.String({ maxLength: 32 })),
  affection: Type.Optional(Type.Number({ minimum: 0, maximum: 100 })),
  /**
   * Face shape of the rig -> the model's own morph targets and how strongly each follows, for a
   * model whose morphs are not named as VRoid names them.
   */
  faceMap: Type.Optional(Type.Record(Type.String({ maxLength: 40 }), Type.Array(Type.Tuple([Type.String({ maxLength: 128 }), Type.Number({ minimum: -2, maximum: 2 })]), { maxItems: 8 }))),
  /** Spring group -> pattern of the bone names in it, for a model whose bones are not named as VRoid names them. */
  springGroups: Type.Optional(Type.Record(Id, Type.String({ minLength: 1, maxLength: 128 }))),
}, { additionalProperties: false });
export type CharacterCompanion = Static<typeof CharacterCompanion>;

/** Where a model came from and how to make it again. Free text, for people and agents. */
export const CharacterProvenance = Type.Object({
  source: Type.Optional(Text),
  recipe: Type.Optional(Text),
  sha256: Type.Optional(Type.String({ pattern: '^[0-9a-f]{64}$' })),
}, { additionalProperties: false });

export const Character = Type.Object({
  schemaVersion: Type.Literal(CHARACTER_SCHEMA_VERSION),
  id: Id,
  name: Name,
  notes: Type.Optional(Text),
  /** The VRM, as an asset of the project. */
  model: Type.Object({ asset: Type.String({ minLength: 1, maxLength: 128 }) }, { additionalProperties: false }),
  /** The newest saved version this working copy follows. 0 before the first is saved. */
  version: Type.Integer({ minimum: 0, maximum: 100000 }),
  /** The character and version this one was cloned from. */
  parent: Type.Optional(Type.Object({ id: Id, version: Type.Integer({ minimum: 0 }) }, { additionalProperties: false })),
  look: Type.Optional(CharacterLook),
  physics: Type.Optional(Type.Record(Id, SpringSetting)),
  outfit: Type.Optional(CharacterOutfit),
  companion: Type.Optional(CharacterCompanion),
  animations: Type.Optional(Type.Array(CharacterAnimation, { maxItems: 200 })),
  provenance: Type.Optional(CharacterProvenance),
}, { additionalProperties: false });
export type Character = Static<typeof Character>;

/** A saved version: the character as it was, with when and why it was saved. */
export const CharacterVersion = Type.Object({
  version: Type.Integer({ minimum: 1 }),
  saved: Type.String({ maxLength: 40 }),
  note: Type.Optional(Text),
  character: Character,
}, { additionalProperties: false });
export type CharacterVersion = Static<typeof CharacterVersion>;

export interface CharacterSummary {
  id: string;
  name: string;
  asset: string;
  version: number;
  parent?: { id: string; version: number };
  versions: { version: number; saved: string; note?: string; asset: string }[];
  /** Scenes of the project whose actors use it. */
  usedBy: string[];
}

export interface DeletedCharacter {
  entry: string;
  id: string;
  name: string;
  deleted: string;
}

const State = Type.Union([Type.Literal('idle'), Type.Literal('listening'), Type.Literal('thinking'), Type.Literal('speaking')]);
const Side = Type.Union([Type.Literal('left'), Type.Literal('right'), Type.Literal('both')]);

/**
 * What a host (a mock, a test, or later YuriOS) tells a companion to do. These are presentation
 * only: none of them moves an actor in a world. `say` carries text and, when the speech engine
 * gives them, viseme timings in seconds; sound itself reaches the page as an audio stream.
 */
export const CompanionCommand = Type.Union([
  Type.Object({ type: Type.Literal('state'), state: State }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('emotion'), emotion: Type.Record(Type.String({ maxLength: 32 }), Unit) }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('affection'), value: Type.Number({ minimum: 0, maximum: 100 }), celebrate: Type.Optional(Type.Boolean()) }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('personality'), id: Type.String({ maxLength: 32 }) }, { additionalProperties: false }),
  Type.Object({
    type: Type.Literal('say'),
    text: Type.String({ minLength: 1, maxLength: 2000 }),
    emotion: Type.Optional(Type.Record(Type.String({ maxLength: 32 }), Unit)),
    after: Type.Optional(State),
    visemes: Type.Optional(Type.Array(Type.Object({ t: Type.Number({ minimum: 0 }), v: Type.String({ maxLength: 8 }), d: Type.Optional(Type.Number({ minimum: 0 })), w: Type.Optional(Unit) }, { additionalProperties: false }), { maxItems: 4000 })),
  }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('stop'), next: Type.Optional(State) }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('react'), name: Type.String({ maxLength: 32 }), intensity: Type.Optional(Type.Number({ minimum: 0, maximum: 2 })) }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('gesture'), name: Type.String({ maxLength: 32 }), side: Type.Optional(Side), hold: Type.Optional(Type.Number({ minimum: 0, maximum: 60 })) }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('animation'), name: Type.String({ maxLength: 64 }), stop: Type.Optional(Type.Boolean()) }, { additionalProperties: false }),
  Type.Object({
    type: Type.Literal('context'),
    music: Type.Optional(Type.Union([Type.Null(), Type.Object({ bpm: Type.Number({ minimum: 30, maximum: 300 }), energy: Unit }, { additionalProperties: false })])),
    screen: Type.Optional(Type.Boolean()),
    camera: Type.Optional(Type.Boolean()),
    userExpression: Type.Optional(Type.String({ maxLength: 32 })),
  }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('outfit'), piece: Type.String({ maxLength: 64 }), on: Type.Boolean() }, { additionalProperties: false }),
  Type.Object({ type: Type.Literal('look'), set: Type.Record(Type.String({ maxLength: 64 }), Type.Union([Type.String({ maxLength: 64 }), Type.Number(), Type.Boolean()])) }, { additionalProperties: false }),
]);
export type CompanionCommand = Static<typeof CompanionCommand>;

/** What a companion reports back, so a host knows when something it asked for has finished. */
export type CompanionEvent =
  | { type: 'ready'; character: string; version: number }
  | { type: 'state'; state: string }
  | { type: 'speechend'; interrupted: boolean }
  | { type: 'reactionend'; name: string; finished: boolean }
  | { type: 'animationend'; name: string; finished: boolean }
  | { type: 'milestone'; affection: number; reaction: string }
  | { type: 'rejected'; command: string; reason: string };

/** A character's files inside a project. */
export const characterPaths = (id: string) => ({
  folder: `characters/${id}`,
  file: `characters/${id}/character.json`,
  version: (version: number) => `characters/${id}/versions/v${String(version).padStart(3, '0')}.json`,
});

/** Keeps a project's characters. Failures reject with an error that has a `code`. */
export interface CharacterService {
  list(): Promise<CharacterSummary[]>;
  get(id: string): Promise<Character>;
  getVersion(id: string, version: number): Promise<CharacterVersion>;
  /** A new character on a VRM asset of the project. */
  create(request: { id?: string; name: string; asset: string }): Promise<Character>;
  /** Replaces the working copy. Its `version` and `parent` are kept as the store has them. */
  save(character: Character): Promise<Character>;
  /** Keeps the working copy as the next numbered version. */
  saveVersion(id: string, note?: string): Promise<CharacterVersion>;
  /** Makes a saved version the working copy again. The versions themselves do not change. */
  restoreVersion(id: string, version: number): Promise<Character>;
  deleteVersion(id: string, version: number): Promise<void>;
  /** A new character that starts as a copy of this one, or of one of its versions. */
  clone(id: string, request: { id?: string; name: string; version?: number }): Promise<Character>;
  /** Refuses with `CHARACTER_IN_USE` if a scene uses it. The files are kept and can be restored. */
  remove(id: string): Promise<DeletedCharacter>;
  deleted(): Promise<DeletedCharacter[]>;
  restore(entry: string): Promise<Character>;
}
