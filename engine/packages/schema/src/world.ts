import { Type, type Static } from '@sinclair/typebox';

/**
 * A world is a large piece of land imported once from map data: a heightfield, a land-cover raster
 * and, per chunk, the buildings, roads and water on it. It lives in `worlds/<id>/` of a project and
 * a scene names it. Everything drawn and collided with is derived from these files by
 * `@yuri3d/world`, so the simulation and every view see the same world.
 *
 * Coordinates are metres. x runs east and z runs south, so north is -z. y is up, above sea level.
 * Flat lists of numbers hold points as `x, z, x, z, ...`.
 */
export const WORLD_SCHEMA_VERSION = 1;

const Id = Type.String({ minLength: 1, maxLength: 128, pattern: '^[A-Za-z0-9._-]+$' });
const Coord = Type.Number({ minimum: -1e6, maximum: 1e6 });
const Flat = Type.Array(Coord, { minItems: 4 });
const Color = Type.String({ pattern: '^#[0-9a-fA-F]{6}$' });

/** What covers the ground in each cell of the land-cover raster. */
export const LAND = {
  grass: 0,
  forest: 1,
  scrub: 2,
  farmland: 3,
  meadow: 4,
  park: 5,
  sand: 6,
  rock: 7,
  wetland: 8,
  ice: 9,
  paved: 10,
  residential: 11,
  water: 12,
  road: 13,
  path: 14,
  rail: 15,
  building: 16,
} as const;
export type LandClass = (typeof LAND)[keyof typeof LAND];
export const LAND_NAMES = Object.keys(LAND) as (keyof typeof LAND)[];

export const WorldSource = Type.Object({
  name: Type.String({ maxLength: 200 }),
  url: Type.String({ maxLength: 500 }),
  /** Text a game must show when it shows this data. */
  attribution: Type.String({ maxLength: 1000 }),
  license: Type.String({ maxLength: 200 }),
  /** The data set's own version, such as an OpenFreeMap planet build. */
  version: Type.Optional(Type.String({ maxLength: 200 })),
}, { additionalProperties: false });
export type WorldSource = Static<typeof WorldSource>;

export const WorldFile = Type.Object({
  schemaVersion: Type.Literal(WORLD_SCHEMA_VERSION),
  id: Id,
  name: Type.String({ minLength: 1, maxLength: 120 }),
  /** The place at x = 0, z = 0. */
  origin: Type.Object({ lat: Type.Number({ minimum: -85, maximum: 85 }), lon: Type.Number({ minimum: -180, maximum: 180 }) }, { additionalProperties: false }),
  /** The land covered, as `[x, z]` corners. */
  bounds: Type.Object({ min: Type.Tuple([Coord, Coord]), max: Type.Tuple([Coord, Coord]) }, { additionalProperties: false }),
  /** Side of a square chunk, in metres. Chunk `[0, 0]` starts at `bounds.min`. */
  chunkSize: Type.Number({ minimum: 32, maximum: 2048 }),
  /**
   * Heights on a grid from `bounds.min`, row by row along +z, as little-endian unsigned 16-bit
   * steps from `min` to `max`.
   */
  terrain: Type.Object({
    file: Type.String({ maxLength: 200 }),
    spacing: Type.Number({ minimum: 0.5, maximum: 100 }),
    columns: Type.Integer({ minimum: 2, maximum: 16384 }),
    rows: Type.Integer({ minimum: 2, maximum: 16384 }),
    min: Type.Number(),
    max: Type.Number(),
  }, { additionalProperties: false }),
  /** One `LAND` class per cell, one byte each, row by row along +z from `bounds.min`. */
  landcover: Type.Object({
    file: Type.String({ maxLength: 200 }),
    cellSize: Type.Number({ minimum: 0.25, maximum: 100 }),
    columns: Type.Integer({ minimum: 1, maximum: 16384 }),
    rows: Type.Integer({ minimum: 1, maximum: 16384 }),
  }, { additionalProperties: false }),
  /** The chunks that have features, as `cx_cz`, each in `chunks/<cx>_<cz>.json`. */
  chunks: Type.Array(Type.String({ pattern: '^[0-9]+_[0-9]+$' })),
  /** Sea level, where open sea is drawn. Absent for land with no sea. */
  seaLevel: Type.Optional(Type.Number()),
  /** Varies what the data does not say, such as which trees grow where and which windows are lit. */
  seed: Type.Integer({ minimum: 0 }),
  sources: Type.Array(WorldSource),
  counts: Type.Optional(Type.Record(Type.String({ maxLength: 40 }), Type.Integer({ minimum: 0 }))),
}, { additionalProperties: false });
export type WorldFile = Static<typeof WorldFile>;

/** How a building is used, which decides its windows, rooms and furniture. */
export const BuildingKind = Type.Union([
  Type.Literal('house'), Type.Literal('apartments'), Type.Literal('commercial'), Type.Literal('retail'),
  Type.Literal('industrial'), Type.Literal('civic'), Type.Literal('religious'), Type.Literal('shed'),
]);
export type BuildingKind = Static<typeof BuildingKind>;

export const WorldBuilding = Type.Object({
  id: Id,
  /**
   * The footprint: the outer ring, counter-clockwise seen from above, then any courtyards. `holes`
   * gives where each inner ring starts, in points.
   */
  points: Flat,
  holes: Type.Optional(Type.Array(Type.Integer({ minimum: 3 }))),
  /** Top of the walls, or of the roof where there is one, above the ground. */
  height: Type.Number({ minimum: 1, maximum: 1000 }),
  /** Where a part of a building starts above the ground, such as a tower on a roof. Parts are not entered. */
  minHeight: Type.Optional(Type.Number({ minimum: 0, maximum: 1000 })),
  levels: Type.Optional(Type.Integer({ minimum: 1, maximum: 200 })),
  kind: BuildingKind,
  colour: Type.Optional(Color),
  roof: Type.Optional(Type.Union([Type.Literal('flat'), Type.Literal('gabled'), Type.Literal('hipped')])),
  /** Edges, by the index of their first point, that touch a neighbour and so have no windows or doors. */
  shared: Type.Optional(Type.Array(Type.Integer({ minimum: 0 }))),
  /** The edge with the front door, by the index of its first point: the one facing the nearest road. */
  entrance: Type.Optional(Type.Integer({ minimum: 0 })),
  /** Height of the ground floor above sea level, chosen at import. */
  base: Type.Number(),
  name: Type.Optional(Type.String({ maxLength: 120 })),
}, { additionalProperties: false });
export type WorldBuilding = Static<typeof WorldBuilding>;

export const RoadKind = Type.Union([
  Type.Literal('motorway'), Type.Literal('trunk'), Type.Literal('primary'), Type.Literal('secondary'), Type.Literal('tertiary'),
  Type.Literal('minor'), Type.Literal('service'), Type.Literal('track'), Type.Literal('path'), Type.Literal('footway'),
  Type.Literal('cycleway'), Type.Literal('steps'), Type.Literal('pedestrian'), Type.Literal('rail'), Type.Literal('tram'),
]);
export type RoadKind = Static<typeof RoadKind>;

export const WorldRoad = Type.Object({
  id: Id,
  kind: RoadKind,
  points: Flat,
  width: Type.Number({ exclusiveMinimum: 0, maximum: 100 }),
  /** A bridge is drawn and walked on at `heights`, not on the ground. */
  bridge: Type.Optional(Type.Boolean()),
  /** Height above sea level at each point, for bridges. */
  heights: Type.Optional(Type.Array(Coord)),
  unpaved: Type.Optional(Type.Boolean()),
  oneway: Type.Optional(Type.Boolean()),
  name: Type.Optional(Type.String({ maxLength: 120 })),
}, { additionalProperties: false });
export type WorldRoad = Static<typeof WorldRoad>;

export const WaterKind = Type.Union([Type.Literal('ocean'), Type.Literal('lake'), Type.Literal('river'), Type.Literal('pond'), Type.Literal('pool')]);
export type WaterKind = Static<typeof WaterKind>;

/** A body of water within one chunk, with a flat surface at `level`. */
export const WorldWater = Type.Object({
  id: Id,
  kind: WaterKind,
  points: Flat,
  holes: Type.Optional(Type.Array(Type.Integer({ minimum: 3 }))),
  level: Type.Number(),
}, { additionalProperties: false });
export type WorldWater = Static<typeof WorldWater>;

/** A stream, river or canal too narrow to be mapped as an area. Its surface follows the ground. */
export const WorldWaterway = Type.Object({
  id: Id,
  kind: Type.Union([Type.Literal('river'), Type.Literal('stream'), Type.Literal('canal'), Type.Literal('ditch')]),
  points: Flat,
  /** The water's surface above sea level at each point. */
  heights: Type.Array(Coord),
  width: Type.Number({ exclusiveMinimum: 0, maximum: 200 }),
}, { additionalProperties: false });
export type WorldWaterway = Static<typeof WorldWaterway>;

/** A named place or single tree from the map. */
export const WorldPoint = Type.Object({
  kind: Type.String({ maxLength: 40 }),
  at: Type.Tuple([Coord, Coord]),
  name: Type.Optional(Type.String({ maxLength: 120 })),
}, { additionalProperties: false });
export type WorldPoint = Static<typeof WorldPoint>;

export const WorldChunk = Type.Object({
  schemaVersion: Type.Literal(WORLD_SCHEMA_VERSION),
  chunk: Type.Tuple([Type.Integer({ minimum: 0 }), Type.Integer({ minimum: 0 })]),
  /** Buildings whose middle is in this chunk, whole. */
  buildings: Type.Array(WorldBuilding),
  /** Roads, water and waterways cut at the chunk's edges. */
  roads: Type.Array(WorldRoad),
  water: Type.Array(WorldWater),
  waterways: Type.Array(WorldWaterway),
  points: Type.Optional(Type.Array(WorldPoint)),
}, { additionalProperties: false });
export type WorldChunk = Static<typeof WorldChunk>;

/** How a scene uses a world. */
export const SceneWorld = Type.Object({
  /** The project's world, by its ID in `project.json`. */
  id: Id,
  /** Buildings and trees are drawn out to this distance, in metres. */
  viewDistance: Type.Optional(Type.Number({ minimum: 100, maximum: 20000 })),
  /** Leaves out generated trees, such as for a scene that places its own. */
  trees: Type.Optional(Type.Boolean()),
  /** Leaves out building interiors, so buildings are closed shells. */
  interiors: Type.Optional(Type.Boolean()),
  /**
   * Ground plans, as `[x, z]` points, cleared of the world's buildings, trees, pools and ponds, such as
   * a site for a building the scene puts there. A building or pool goes when the middle of its
   * footprint is inside one. The sea and rivers stay.
   */
  clear: Type.Optional(Type.Array(Type.Array(Type.Tuple([Type.Number(), Type.Number()]), { minItems: 3, maxItems: 256 }), { maxItems: 64 })),
}, { additionalProperties: false });
export type SceneWorld = Static<typeof SceneWorld>;

export const WeatherKind = Type.Union([
  Type.Literal('clear'), Type.Literal('cloudy'), Type.Literal('overcast'), Type.Literal('fog'),
  Type.Literal('rain'), Type.Literal('storm'), Type.Literal('snow'),
]);
export type WeatherKind = Static<typeof WeatherKind>;

/**
 * Time of day and weather. With `cycle`, the clock runs and the weather changes by itself, seeded
 * so a replay sees the same skies. Without it, they hold until a command changes them.
 */
export const SceneEnvironment = Type.Object({
  /** Hours after midnight when the scene starts. */
  time: Type.Optional(Type.Number({ minimum: 0, maximum: 24 })),
  /** Day of the year, which sets where the sun rises and how long the day is. */
  dayOfYear: Type.Optional(Type.Integer({ minimum: 1, maximum: 366 })),
  /** Degrees north, for the sun's path. A world's own latitude is used when the scene has one. */
  latitude: Type.Optional(Type.Number({ minimum: -90, maximum: 90 })),
  weather: Type.Optional(WeatherKind),
  /** How many game minutes pass per real second. Zero or nothing holds the time. */
  timeScale: Type.Optional(Type.Number({ minimum: 0, maximum: 3600 })),
  /** Lets the weather change by itself. */
  cycle: Type.Optional(Type.Boolean()),
}, { additionalProperties: false });
export type SceneEnvironment = Static<typeof SceneEnvironment>;

/** What the environment is at one tick, as the simulation keeps it. */
export interface EnvironmentState {
  /** Hours after midnight, 0 to 24. */
  time: number;
  day: number;
  dayOfYear: number;
  latitude: number;
  weather: WeatherKind;
  /** 0 to 1: how far the current weather has taken hold, for smooth changes. */
  intensity: number;
  /** The weather being left, while `intensity` rises. */
  previous: WeatherKind;
  /** Metres per second toward +x and +z. */
  wind: [number, number];
  /** 0 to 1: how wet surfaces are, which lags rain. */
  wetness: number;
  /** 0 to 1: how much snow lies. */
  snow: number;
}
