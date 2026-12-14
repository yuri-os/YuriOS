import { decodePng } from '@yuri3d/asset-pipeline/png';
import { LAND, WORLD_SCHEMA_VERSION, type BuildingKind, type RoadKind, type WaterKind, type WorldBuilding, type WorldChunk, type WorldFile, type WorldPoint, type WorldRoad, type WorldSource, type WorldWater, type WorldWaterway } from '@yuri3d/schema';
import {
  Heightfield, LocalProjection, bboxOf, centroid, clipRing, fillPolygon, insidePolygon, lineLength, lonLatOfTile, orientedBox, ringArea2, ringsOf, joinRings,
  reverseRing, segmentDistance, simplifyLine, simplifyRing, splitByChunks, strokeLine, tileOf, type Raster,
} from '@yuri3d/world';
import { decodeMvt, type MvtFeature } from './mvt.ts';
import { TileCache } from './tiles.ts';
import { fillVoids } from './voids.ts';
import { coverAround, flattenUnderBuildings } from './ground.ts';

export { decodeMvt, type MvtFeature, type MvtLayer } from './mvt.ts';
export { TileCache } from './tiles.ts';
export { fillVoids } from './voids.ts';

/**
 * Imports a square of the real world from OpenFreeMap's vector tiles and the Terrain Tiles
 * elevation data, once, into the files a world is made of. Nothing here runs when a game plays.
 */

export const OPENFREEMAP_TILEJSON = 'https://tiles.openfreemap.org/planet';
export const TERRARIUM_URL = 'https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png';
/** OpenMapTiles has every building and road at zoom 14 and none beyond. */
const VECTOR_ZOOM = 14;
const DEM_ZOOM = 14;

export interface ImportOptions {
  id: string;
  name: string;
  lat: number;
  lon: number;
  /** Half the side of the square imported, in metres. */
  radius: number;
  /** Metres between terrain heights. Defaults to 2, or 4 for land over 3 km across. */
  spacing?: number;
  /** Metres per land-cover cell. Defaults to 1, or 2 for land over 3 km across. */
  cellSize?: number;
  chunkSize?: number;
  seed?: number;
  /** Where downloaded tiles are kept between imports. Null keeps none. */
  cacheDir: string | null;
  fetch?: typeof fetch;
  log?: (message: string) => void;
  /** A vector tile URL with `{z}`, `{x}` and `{y}`, in place of asking OpenFreeMap for its current one. */
  tileUrl?: string;
  demUrl?: string;
}

export interface ImportResult {
  world: WorldFile;
  /** Paths inside the world's folder and their contents. */
  files: Map<string, Uint8Array>;
  warnings: string[];
}

export class ImportError extends Error {}

interface Polygon {
  rings: number[][];
}

interface SourceBuilding extends Polygon {
  height: number;
  minHeight: number;
  colour?: string;
}

interface SourceLine {
  points: number[];
  kind: RoadKind;
  width: number;
  bridge: boolean;
  unpaved: boolean;
  oneway: boolean;
  name?: string;
}

interface SourceWater extends Polygon {
  kind: WaterKind;
}

interface SourceWaterway {
  points: number[];
  kind: WorldWaterway['kind'];
  width: number;
}

interface SourceArea extends Polygon {
  land: number;
  /** Paints over areas of lower priority. */
  priority: number;
  landuse?: string;
}

const ROAD_WIDTHS: Record<RoadKind, number> = {
  motorway: 11, trunk: 9, primary: 8, secondary: 7, tertiary: 6.5, minor: 5.5, service: 4, track: 3,
  path: 1.5, footway: 2, cycleway: 2, steps: 2, pedestrian: 5, rail: 3, tram: 2.6,
};

function roadOf(properties: MvtFeature['properties']): { kind: RoadKind; width: number } | null {
  const cls = String(properties.class ?? '');
  const sub = String(properties.subclass ?? '');
  const brunnel = String(properties.brunnel ?? '');
  if (brunnel === 'tunnel') return null;
  let kind: RoadKind | null = null;
  if (cls === 'motorway' || cls === 'trunk' || cls === 'primary' || cls === 'secondary' || cls === 'tertiary' || cls === 'minor' || cls === 'service' || cls === 'track') kind = cls;
  else if (cls === 'busway' || cls === 'raceway') kind = 'minor';
  else if (cls === 'path') kind = sub === 'footway' || sub === 'cycleway' || sub === 'steps' || sub === 'pedestrian' ? sub : sub === 'corridor' || sub === 'platform' ? null : 'path';
  else if (cls === 'rail' || cls === 'transit') kind = sub === 'tram' || sub === 'light_rail' ? 'tram' : sub === 'subway' ? null : 'rail';
  if (!kind) return null;
  let width = ROAD_WIDTHS[kind];
  // One carriageway of a divided road is mapped as its own one-way line.
  if (properties.oneway === 1 && (kind === 'motorway' || kind === 'trunk' || kind === 'primary')) width *= 0.7;
  if (kind === 'service' && (properties.service === 'driveway' || properties.service === 'alley')) width = 3;
  if (kind === 'service' && properties.service === 'parking_aisle') width = 5;
  return { kind, width };
}

/** Land cover and land use, as a land class and how it ranks when areas overlap. */
function areaOf(layer: string, properties: MvtFeature['properties']): { land: number; priority: number } | null {
  const cls = String(properties.class ?? '');
  const sub = String(properties.subclass ?? '');
  if (layer === 'landuse') {
    if (cls === 'residential' || cls === 'suburb' || cls === 'quarter' || cls === 'neighbourhood') return { land: LAND.residential, priority: 1 };
    if (['commercial', 'retail', 'industrial', 'garages', 'railway', 'bus_station', 'dam', 'parking'].includes(cls)) return { land: LAND.paved, priority: 2 };
    if (['school', 'university', 'college', 'kindergarten', 'hospital', 'library'].includes(cls)) return { land: LAND.residential, priority: 2 };
    if (['cemetery', 'pitch', 'playground', 'stadium', 'track', 'theme_park', 'zoo', 'park'].includes(cls)) return { land: LAND.park, priority: 3 };
    if (cls === 'quarry') return { land: LAND.rock, priority: 3 };
    return null;
  }
  if (layer === 'landcover') {
    if (cls === 'wood') return { land: LAND.forest, priority: 4 };
    if (cls === 'grass') {
      if (sub === 'park' || sub === 'garden' || sub === 'golf_course' || sub === 'recreation_ground' || sub === 'village_green') return { land: LAND.park, priority: 4 };
      if (sub === 'meadow' || sub === 'grassland' || sub === 'fell') return { land: LAND.meadow, priority: 4 };
      if (sub === 'scrub' || sub === 'heath') return { land: LAND.scrub, priority: 4 };
      return { land: LAND.grass, priority: 4 };
    }
    if (cls === 'farmland') return { land: sub === 'orchard' || sub === 'vineyard' ? LAND.scrub : LAND.farmland, priority: 4 };
    if (cls === 'sand') return { land: LAND.sand, priority: 5 };
    if (cls === 'rock') return { land: LAND.rock, priority: 5 };
    if (cls === 'wetland') return { land: LAND.wetland, priority: 5 };
    if (cls === 'ice') return { land: LAND.ice, priority: 5 };
    return null;
  }
  if (layer === 'transportation') {
    if (sub === 'pedestrian' || sub === 'platform' || cls === 'pier') return { land: LAND.paved, priority: 7 };
  }
  return null;
}

function waterKindOf(properties: MvtFeature['properties']): WaterKind | null {
  if (properties.intermittent === 1 || properties.brunnel === 'tunnel') return null;
  const cls = String(properties.class ?? '');
  if (cls === 'ocean') return 'ocean';
  if (cls === 'lake' || cls === 'reservoir' || cls === 'dock') return 'lake';
  if (cls === 'river') return 'river';
  if (cls === 'pond') return 'pond';
  if (cls === 'swimming_pool') return 'pool';
  return null;
}

function waterwayOf(properties: MvtFeature['properties']): { kind: WorldWaterway['kind']; width: number } | null {
  if (properties.intermittent === 1 || properties.brunnel === 'tunnel') return null;
  const cls = String(properties.class ?? '');
  if (cls === 'river') return { kind: 'river', width: 8 };
  if (cls === 'canal') return { kind: 'canal', width: 6 };
  if (cls === 'stream') return { kind: 'stream', width: 2 };
  if (cls === 'ditch' || cls === 'drain') return { kind: 'ditch', width: 1 };
  return null;
}

const round2 = (n: number) => Math.round(n * 100) / 100;
const roundAll = (flat: readonly number[]) => flat.map(round2);

/** A seeded random number generator, so an import is the same every time. */
function mulberry(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** Keeps segments in buckets of a grid, for finding what is near a point. */
class SegmentIndex<T> {
  private readonly cells = new Map<string, { ax: number; az: number; bx: number; bz: number; item: T }[]>();
  private readonly size: number;

  constructor(size: number) {
    this.size = size;
  }

  add(ax: number, az: number, bx: number, bz: number, item: T): void {
    const s = this.size;
    for (let cx = Math.floor(Math.min(ax, bx) / s); cx <= Math.floor(Math.max(ax, bx) / s); cx++) {
      for (let cz = Math.floor(Math.min(az, bz) / s); cz <= Math.floor(Math.max(az, bz) / s); cz++) {
        const key = `${cx},${cz}`;
        let list = this.cells.get(key);
        if (!list) this.cells.set(key, (list = []));
        list.push({ ax, az, bx, bz, item });
      }
    }
  }

  near(x: number, z: number, reach: number): { ax: number; az: number; bx: number; bz: number; item: T }[] {
    const s = this.size;
    const out = new Set<{ ax: number; az: number; bx: number; bz: number; item: T }>();
    for (let cx = Math.floor((x - reach) / s); cx <= Math.floor((x + reach) / s); cx++) {
      for (let cz = Math.floor((z - reach) / s); cz <= Math.floor((z + reach) / s); cz++) for (const entry of this.cells.get(`${cx},${cz}`) ?? []) out.add(entry);
    }
    return [...out];
  }
}

/** Nearest-source distances over a raster, by two chamfer passes. Returns each cell's nearest source cell, or -1. */
export function nearestSource(isSource: Uint8Array, columns: number, rows: number): Int32Array {
  const nearest = new Int32Array(columns * rows).fill(-1);
  const dist = new Float32Array(columns * rows).fill(Infinity);
  for (let i = 0; i < isSource.length; i++) if (isSource[i]) {
    nearest[i] = i;
    dist[i] = 0;
  }
  const relax = (i: number, j: number) => {
    const source = nearest[j]!;
    if (source < 0) return;
    const dx = (i % columns) - (source % columns);
    const dz = Math.floor(i / columns) - Math.floor(source / columns);
    const d = dx * dx + dz * dz;
    if (d < dist[i]!) {
      dist[i] = d;
      nearest[i] = source;
    }
  };
  for (let r = 0; r < rows; r++) for (let c = 0; c < columns; c++) {
    const i = r * columns + c;
    if (c > 0) relax(i, i - 1);
    if (r > 0) {
      relax(i, i - columns);
      if (c > 0) relax(i, i - columns - 1);
      if (c + 1 < columns) relax(i, i - columns + 1);
    }
  }
  for (let r = rows - 1; r >= 0; r--) for (let c = columns - 1; c >= 0; c--) {
    const i = r * columns + c;
    if (c + 1 < columns) relax(i, i + 1);
    if (r + 1 < rows) {
      relax(i, i + columns);
      if (c + 1 < columns) relax(i, i + columns + 1);
      if (c > 0) relax(i, i + columns - 1);
    }
  }
  return nearest;
}

/** Catmull-Rom in one dimension. */
const cubic = (p0: number, p1: number, p2: number, p3: number, t: number) =>
  p1 + 0.5 * t * (p2 - p0 + t * (2 * p0 - 5 * p1 + 4 * p2 - p3 + t * (3 * (p1 - p2) + p3 - p0)));

function decodeTerrarium(bytes: Uint8Array): Float32Array {
  const image = decodePng(bytes);
  const out = new Float32Array(image.width * image.height);
  const channels = image.data.length / (image.width * image.height);
  for (let i = 0; i < out.length; i++) {
    const r = image.data[i * channels]!;
    const g = image.data[i * channels + 1]!;
    const b = image.data[i * channels + 2]!;
    out[i] = r * 256 + g + b / 256 - 32768;
  }
  return out;
}

/** Serialises a chunk with one feature per line, so a diff of a re-import is readable. */
export function chunkJson(chunk: WorldChunk): string {
  const lines: string[] = ['{', `  "schemaVersion": ${chunk.schemaVersion},`, `  "chunk": ${JSON.stringify(chunk.chunk)},`];
  const keys = ['buildings', 'roads', 'water', 'waterways', 'points'] as const;
  const present = keys.filter((key) => chunk[key] !== undefined);
  present.forEach((key, index) => {
    const list = chunk[key] as unknown[];
    const comma = index < present.length - 1 ? ',' : '';
    if (list.length === 0) lines.push(`  "${key}": []${comma}`);
    else lines.push(`  "${key}": [`, list.map((item) => `    ${JSON.stringify(item)}`).join(',\n'), `  ]${comma}`);
  });
  lines.push('}', '');
  return lines.join('\n');
}

export async function importWorld(options: ImportOptions): Promise<ImportResult> {
  const log = options.log ?? (() => {});
  const warnings: string[] = [];
  const r = options.radius;
  if (!(r >= 50 && r <= 10000)) throw new ImportError('The radius must be between 50 m and 10 km');
  const large = r > 1500;
  const spacing = options.spacing ?? (large ? 4 : 2);
  const cellSize = options.cellSize ?? (large ? 2 : 1);
  const chunkSize = options.chunkSize ?? 128;
  const seed = options.seed ?? 1;
  const projection = new LocalProjection(options.lat, options.lon);
  const min: [number, number] = [-r, -r];
  const max: [number, number] = [r, r];
  const cache = new TileCache({ dir: options.cacheDir, fetch: options.fetch, log });
  const fetcher = options.fetch ?? fetch;

  // ---- which tiles ----
  const corners = [projection.toLonLat(min[0] - 50, min[1] - 50), projection.toLonLat(max[0] + 50, max[1] + 50)];
  const lonMin = Math.min(corners[0]![0], corners[1]![0]);
  const lonMax = Math.max(corners[0]![0], corners[1]![0]);
  const latMin = Math.min(corners[0]![1], corners[1]![1]);
  const latMax = Math.max(corners[0]![1], corners[1]![1]);
  const tileRange = (zoom: number) => {
    const [x0, y0] = tileOf(lonMin, latMax, zoom);
    const [x1, y1] = tileOf(lonMax, latMin, zoom);
    return { x0: Math.floor(x0), y0: Math.floor(y0), x1: Math.floor(x1), y1: Math.floor(y1) };
  };

  let tileUrl = options.tileUrl;
  let tileVersion = 'custom';
  if (!tileUrl) {
    const response = await fetcher(OPENFREEMAP_TILEJSON, { headers: { 'user-agent': 'Yuri3DEngine-world-import/1' } });
    if (!response.ok) throw new ImportError(`OpenFreeMap did not answer (${response.status}). Check the network connection.`);
    const tilejson = (await response.json()) as { tiles?: string[] };
    tileUrl = tilejson.tiles?.[0];
    if (!tileUrl) throw new ImportError('OpenFreeMap sent no tile address');
    let parsedTile: URL;
    try {
      parsedTile = new URL(tileUrl.replace(/\{[zxy]\}/g, '0'));
    } catch {
      throw new ImportError('OpenFreeMap sent an invalid tile address');
    }
    if (parsedTile.protocol !== 'https:' || parsedTile.username || parsedTile.password) {
      throw new ImportError('OpenFreeMap sent a non-HTTPS or credentialed tile address');
    }
    const rawVersion = /planet\/([^/]+)\//.exec(tileUrl)?.[1] ?? 'unknown';
    tileVersion = /^[A-Za-z0-9._-]+$/.test(rawVersion) && rawVersion !== '.' && rawVersion !== '..' && !rawVersion.includes('..')
      ? rawVersion
      : 'unknown';
  }
  const demUrl = options.demUrl ?? TERRARIUM_URL;

  // ---- vector features ----
  const buildings: SourceBuilding[] = [];
  const lines: SourceLine[] = [];
  const waters: SourceWater[] = [];
  const waterways: SourceWaterway[] = [];
  const areas: SourceArea[] = [];
  const points: (WorldPoint & { cls: string })[] = [];
  const vt = tileRange(VECTOR_ZOOM);
  const vectorTiles = (vt.x1 - vt.x0 + 1) * (vt.y1 - vt.y0 + 1);
  log(`Downloading ${vectorTiles} map tile(s) from OpenFreeMap (${tileVersion})`);
  const inBounds = (x: number, z: number, margin = 0) => x >= min[0] - margin && x <= max[0] + margin && z >= min[1] - margin && z <= max[1] + margin;

  await Promise.all(Array.from({ length: vectorTiles }, async (_, index) => {
    const tx = vt.x0 + (index % (vt.x1 - vt.x0 + 1));
    const ty = vt.y0 + Math.floor(index / (vt.x1 - vt.x0 + 1));
    const url = tileUrl!.replace('{z}', String(VECTOR_ZOOM)).replace('{x}', String(tx)).replace('{y}', String(ty));
    const bytes = await cache.get(url, `openfreemap/${tileVersion}/${VECTOR_ZOOM}/${tx}/${ty}.pbf`);
    if (!bytes) return;
    const layers = decodeMvt(bytes);
    const project = (ring: readonly [number, number][], extent: number): number[] => {
      const out: number[] = [];
      for (const [px, py] of ring) {
        const [lon, lat] = lonLatOfTile(tx + px / extent, ty + py / extent, VECTOR_ZOOM);
        out.push(...projection.toLocal(lon, lat));
      }
      return out;
    };
    /** Polygons cut to the tile itself, so features in a neighbour's buffer are not counted twice. */
    const polygonsOf = (feature: MvtFeature, extent: number): Polygon[] => {
      const out: Polygon[] = [];
      let current: Polygon | null = null;
      feature.rings.forEach((ring, i) => {
        const flatTile = ring.flatMap(([x, y]) => [x, y]);
        const clipped = clipRing(flatTile, 0, 0, extent, extent);
        if (feature.exterior[i]) {
          current = null;
          if (clipped.length < 6) return;
          current = { rings: [] };
          out.push(current);
        } else if (!current || clipped.length < 6) return;
        const local = project(ringPairs(clipped), extent);
        // Seen from above in the world, an outer ring turns counter-clockwise and a hole clockwise.
        const wantCcw = feature.exterior[i]!;
        (current as Polygon).rings.push(ringArea2(local) > 0 === wantCcw ? local : reverseRing(local));
      });
      return out;
    };
    const linesOf = (feature: MvtFeature, extent: number): number[][] => {
      const out: number[][] = [];
      for (const ring of feature.rings) {
        const flatTile = ring.flatMap(([x, y]) => [x, y]);
        for (const piece of clipLineTile(flatTile, extent)) out.push(project(ringPairs(piece), extent));
      }
      return out;
    };

    const building = layers.get('building');
    if (building) for (const feature of building.features) {
      if (feature.properties.hide_3d === true) continue;
      const height = Number(feature.properties.render_height ?? 5);
      const minHeight = Number(feature.properties.render_min_height ?? 0);
      const colour = typeof feature.properties.colour === 'string' && /^#[0-9a-fA-F]{6}$/.test(feature.properties.colour) ? feature.properties.colour.toLowerCase() : undefined;
      for (const polygon of polygonsOf(feature, building.extent)) buildings.push({ ...polygon, height: Math.max(2, height), minHeight, ...(colour ? { colour } : {}) });
    }
    const transportation = layers.get('transportation');
    if (transportation) for (const feature of transportation.features) {
      if (feature.type === 'polygon') {
        const area = areaOf('transportation', feature.properties);
        if (area) for (const polygon of polygonsOf(feature, transportation.extent)) areas.push({ ...polygon, ...area });
        continue;
      }
      const road = roadOf(feature.properties);
      if (!road) continue;
      for (const pointsOfLine of linesOf(feature, transportation.extent)) {
        lines.push({
          points: pointsOfLine,
          ...road,
          bridge: feature.properties.brunnel === 'bridge',
          unpaved: feature.properties.surface === 'unpaved' || road.kind === 'track' || road.kind === 'path',
          oneway: feature.properties.oneway === 1,
        });
      }
    }
    const water = layers.get('water');
    if (water) for (const feature of water.features) {
      const kind = waterKindOf(feature.properties);
      if (!kind) continue;
      for (const polygon of polygonsOf(feature, water.extent)) waters.push({ ...polygon, kind });
    }
    const waterway = layers.get('waterway');
    if (waterway) for (const feature of waterway.features) {
      const kind = waterwayOf(feature.properties);
      if (!kind) continue;
      for (const pointsOfLine of linesOf(feature, waterway.extent)) waterways.push({ points: pointsOfLine, ...kind });
    }
    for (const name of ['landcover', 'landuse']) {
      const layer = layers.get(name);
      if (layer) for (const feature of layer.features) {
        const area = areaOf(name, feature.properties);
        if (!area) continue;
        for (const polygon of polygonsOf(feature, layer.extent)) areas.push({ ...polygon, ...area, landuse: name === 'landuse' ? String(feature.properties.class) : undefined });
      }
    }
    const poi = layers.get('poi');
    if (poi) for (const feature of poi.features) {
      const ring = feature.rings[0];
      if (!ring || !ring[0]) continue;
      const [px, py] = ring[0];
      if (px < 0 || py < 0 || px >= poi.extent || py >= poi.extent) continue;
      const [x, z] = project([[px, py]], poi.extent) as [number, number];
      const name = feature.properties['name:latin'] ?? feature.properties.name;
      points.push({ kind: String(feature.properties.subclass ?? feature.properties.class ?? 'poi'), cls: String(feature.properties.class ?? ''), at: [round2(x), round2(z)], ...(typeof name === 'string' ? { name: name.slice(0, 120) } : {}) });
    }
  }));
  log(`  ${buildings.length} buildings, ${lines.length} road pieces, ${waters.length} water areas, ${waterways.length} waterways`);

  // ---- elevation ----
  const dt = tileRange(DEM_ZOOM);
  const demTiles = new Map<string, Float32Array>();
  const demCount = (dt.x1 - dt.x0 + 3) * (dt.y1 - dt.y0 + 3);
  log(`Downloading ${demCount} elevation tile(s)`);
  await Promise.all(Array.from({ length: demCount }, async (_, index) => {
    const tx = dt.x0 - 1 + (index % (dt.x1 - dt.x0 + 3));
    const ty = dt.y0 - 1 + Math.floor(index / (dt.x1 - dt.x0 + 3));
    const url = demUrl.replace('{z}', String(DEM_ZOOM)).replace('{x}', String(tx)).replace('{y}', String(ty));
    const bytes = await cache.get(url, `terrarium/${DEM_ZOOM}/${tx}/${ty}.png`);
    if (bytes) demTiles.set(`${tx},${ty}`, decodeTerrarium(bytes));
  }));
  // The tiles stitched into one grid, so a void across a tile's edge is seen whole and filled.
  const mosaicX = (dt.x0 - 1) * 256;
  const mosaicY = (dt.y0 - 1) * 256;
  const mosaicWidth = (dt.x1 - dt.x0 + 3) * 256;
  const mosaicHeight = (dt.y1 - dt.y0 + 3) * 256;
  const mosaic = new Float32Array(mosaicWidth * mosaicHeight);
  for (const [key, tile] of demTiles) {
    const [tx, ty] = key.split(',').map(Number) as [number, number];
    for (let row = 0; row < 256; row++) mosaic.set(tile.subarray(row * 256, row * 256 + 256), (ty * 256 + row - mosaicY) * mosaicWidth + tx * 256 - mosaicX);
  }
  demTiles.clear();
  const voids = fillVoids(mosaic, mosaicWidth, mosaicHeight);
  if (voids) log(`  filled ${voids} void pixel(s) in the elevation`);
  const demPixel = (gx: number, gy: number): number => {
    const x = gx - mosaicX;
    const y = gy - mosaicY;
    if (x < 0 || y < 0 || x >= mosaicWidth || y >= mosaicHeight) return 0;
    return mosaic[y * mosaicWidth + x]!;
  };
  const demAt = (lon: number, lat: number): number => {
    const [fx, fy] = tileOf(lon, lat, DEM_ZOOM);
    const px = fx * 256 - 0.5;
    const py = fy * 256 - 0.5;
    const ix = Math.floor(px);
    const iy = Math.floor(py);
    const u = px - ix;
    const v = py - iy;
    const row = (dy: number) => cubic(demPixel(ix - 1, iy + dy), demPixel(ix, iy + dy), demPixel(ix + 1, iy + dy), demPixel(ix + 2, iy + dy), u);
    return cubic(row(-1), row(0), row(1), row(2), v);
  };

  const columns = Math.round((max[0] - min[0]) / spacing) + 1;
  const rows = Math.round((max[1] - min[1]) / spacing) + 1;
  const heights = new Float32Array(columns * rows);
  for (let row = 0; row < rows; row++) for (let column = 0; column < columns; column++) {
    const [lon, lat] = projection.toLonLat(min[0] + column * spacing, min[1] + row * spacing);
    heights[row * columns + column] = demAt(lon, lat);
  }
  // Where towers stand close together, the elevation measured their tops: take those bumps away.
  const cover: Raster = { originX: min[0] - spacing / 2, originZ: min[1] - spacing / 2, cellSize: spacing, columns, rows, data: new Uint8Array(columns * rows) };
  for (const building of buildings) if (!building.minHeight) fillPolygon(cover, building.rings, 1);
  const lowered = flattenUnderBuildings(heights, columns, rows, coverAround(cover.data, columns, rows, Math.round(50 / spacing)), Math.round(150 / spacing));
  if (lowered > 1) log(`  lowered the ground under close-set buildings by up to ${lowered.toFixed(0)} m`);
  const original = new Heightfield(min[0], min[1], spacing, columns, rows, heights.slice());
  /** Grid points as raster cells, so the polygon and line helpers can paint heights. */
  const grid: Raster<Float32Array> = { originX: min[0] - spacing / 2, originZ: min[1] - spacing / 2, cellSize: spacing, columns, rows, data: heights };

  // ---- land cover ----
  const lcColumns = Math.ceil((max[0] - min[0]) / cellSize);
  const lcRows = Math.ceil((max[1] - min[1]) / cellSize);
  const land: Raster = { originX: min[0], originZ: min[1], cellSize, columns: lcColumns, rows: lcRows, data: new Uint8Array(lcColumns * lcRows).fill(LAND.grass) };
  for (const area of [...areas].sort((a, b) => a.priority - b.priority)) fillPolygon(land, area.rings, area.land);

  // ---- water levels and carving ----
  const levels: Raster<Float32Array> = { ...land, data: new Float32Array(lcColumns * lcRows).fill(Number.NaN) };
  const WATER_KINDS: WaterKind[] = ['lake', 'ocean', 'river', 'pond', 'pool'];
  const kinds = new Uint8Array(lcColumns * lcRows);
  const levelOf = (polygon: Polygon, kind: WaterKind): number => {
    if (kind === 'ocean') return 0;
    const samples: number[] = [];
    const box = bboxOf(polygon.rings[0]!);
    const step = Math.max(spacing, Math.sqrt(((box.maxX - box.minX) * (box.maxZ - box.minZ)) / 400));
    for (let z = box.minZ + step / 2; z < box.maxZ; z += step) for (let x = box.minX + step / 2; x < box.maxX; x += step) {
      if (insidePolygon(x, z, ...flatAndHoles(polygon.rings))) samples.push(original.sample(x, z));
    }
    if (!samples.length) for (let i = 0; i < polygon.rings[0]!.length; i += 2) samples.push(original.sample(polygon.rings[0]![i]!, polygon.rings[0]![i + 1]!));
    samples.sort((a, b) => a - b);
    return samples[Math.floor(samples.length * 0.25)]!;
  };
  const waterPieces: (SourceWater & { level: number })[] = [];
  for (const water of waters) {
    const level = levelOf(water, water.kind);
    waterPieces.push({ ...water, level });
    fillPolygon(levels, water.rings, level);
    fillPolygon(land, water.rings, LAND.water);
    const code = WATER_KINDS.indexOf(water.kind);
    fillPolygon(land, water.rings, (i) => {
      kinds[i] = code;
    });
  }
  const seaLevel = waters.some((water) => water.kind === 'ocean') ? 0 : undefined;

  // Waterways too narrow to be areas: a surface that only ever runs downhill, and a channel under it.
  const subdivide = (flat: readonly number[], step: number): number[] => {
    const out: number[] = [flat[0]!, flat[1]!];
    for (let i = 2; i + 1 < flat.length; i += 2) {
      const ax = flat[i - 2]!;
      const az = flat[i - 1]!;
      const bx = flat[i]!;
      const bz = flat[i + 1]!;
      const pieces = Math.max(1, Math.ceil(Math.hypot(bx - ax, bz - az) / step));
      for (let k = 1; k <= pieces; k++) out.push(ax + ((bx - ax) * k) / pieces, az + ((bz - az) * k) / pieces);
    }
    return out;
  };
  const flowing: { points: number[]; heights: number[]; kind: WorldWaterway['kind']; width: number }[] = [];
  for (const waterway of waterways) {
    const pts = subdivide(simplifyLine(waterway.points, 0.3), 3);
    const surface: number[] = [];
    let lowest = Infinity;
    for (let i = 0; i < pts.length; i += 2) {
      lowest = Math.min(lowest, original.sample(pts[i]!, pts[i + 1]!) - 0.15);
      surface.push(lowest);
    }
    // Not where a mapped area of water already is.
    const midIndex = Math.floor(pts.length / 4) * 2;
    if (!Number.isNaN(sampleRaster(levels, pts[midIndex]!, pts[midIndex + 1]!))) continue;
    flowing.push({ points: pts, heights: surface, kind: waterway.kind, width: waterway.width });
    const depth = waterway.kind === 'river' || waterway.kind === 'canal' ? 1.2 : waterway.kind === 'stream' ? 0.5 : 0.3;
    for (let i = 0; i + 3 < pts.length; i += 2) {
      const h = (surface[i / 2]! + surface[i / 2 + 1]!) / 2;
      strokeLine(grid, pts.slice(i, i + 4), waterway.width + 1.5, (index, d) => {
        const t = Math.min(1, d / (waterway.width / 2 + 0.75));
        heights[index] = Math.min(heights[index]!, h - depth * (1 - t * t) + 0.25 * t);
      });
      strokeLine(land, pts.slice(i, i + 4), waterway.width, LAND.water);
    }
  }

  const isLand = new Uint8Array(lcColumns * lcRows);
  const isWater = new Uint8Array(lcColumns * lcRows);
  for (let i = 0; i < isLand.length; i++) {
    if (Number.isNaN(levels.data[i]!)) isLand[i] = 1;
    else isWater[i] = 1;
  }
  const nearestLand = nearestSource(isLand, lcColumns, lcRows);
  const nearestWater = nearestSource(isWater, lcColumns, lcRows);
  const cellDistance = (i: number, j: number) => j < 0 ? Infinity : Math.hypot((i % lcColumns) - (j % lcColumns), Math.floor(i / lcColumns) - Math.floor(j / lcColumns)) * cellSize;
  for (let row = 0; row < rows; row++) for (let column = 0; column < columns; column++) {
    const x = min[0] + column * spacing;
    const z = min[1] + row * spacing;
    const lc = Math.min(lcColumns - 1, Math.max(0, Math.floor((x - min[0]) / cellSize)));
    const lr = Math.min(lcRows - 1, Math.max(0, Math.floor((z - min[1]) / cellSize)));
    const i = lr * lcColumns + lc;
    const index = row * columns + column;
    const level = levels.data[i]!;
    if (!Number.isNaN(level)) {
      const kind = WATER_KINDS[kinds[i]!] ?? 'lake';
      const d = cellDistance(i, nearestLand[i]!);
      const deepest = kind === 'pool' ? 1.6 : kind === 'pond' ? 1.5 : 7;
      const depth = kind === 'pool' ? 1.6 : Math.min(deepest, 0.35 + d * 0.3);
      if (kind !== 'ocean' || heights[index]! > level - 1) heights[index] = Math.min(heights[index]!, level - depth);
    } else {
      const j = nearestWater[i]!;
      const d = cellDistance(i, j);
      if (d < 5 && j >= 0) {
        const near = levels.data[j]!;
        heights[index] = Math.max(heights[index]!, near + 0.1 + d * 0.12);
      }
    }
  }

  // ---- roads: level across, smooth along ----
  const roadIndex = new SegmentIndex<SourceLine>(64);
  const sums = new Float32Array(columns * rows);
  const weights = new Float32Array(columns * rows);
  for (const line of lines) {
    line.points = simplifyLine(line.points, 0.2);
    for (let i = 0; i + 3 < line.points.length; i += 2) roadIndex.add(line.points[i]!, line.points[i + 1]!, line.points[i + 2]!, line.points[i + 3]!, line);
    const paints = line.kind === 'rail' || line.kind === 'tram' ? LAND.rail
      : line.kind === 'pedestrian' ? LAND.paved
        : line.unpaved || line.kind === 'track' || line.kind === 'path' ? LAND.path
          : line.kind === 'footway' || line.kind === 'cycleway' || line.kind === 'steps' ? LAND.paved : LAND.road;
    if (!line.bridge) strokeLine(land, line.points, line.width, paints);
    if (line.bridge || line.width < 3 || line.kind === 'steps') continue;
    const pts = subdivide(line.points, 2);
    const centre: number[] = [];
    for (let i = 0; i < pts.length; i += 2) centre.push(heights[gridIndex(grid, pts[i]!, pts[i + 1]!)] ?? 0);
    const smooth = centre.map((_, i) => {
      let total = 0;
      let count = 0;
      for (let k = Math.max(0, i - 4); k <= Math.min(centre.length - 1, i + 4); k++) {
        total += centre[k]!;
        count++;
      }
      return total / count;
    });
    // Level a grid step past each edge, so the ground at the edge of the street is level too.
    const flat = line.width / 2 + Math.max(0.5, spacing * 0.75);
    const ease = Math.max(1.5, spacing * 1.5);
    for (let i = 0; i + 3 < pts.length; i += 2) {
      const h = (smooth[i / 2]! + smooth[i / 2 + 1]!) / 2;
      strokeLine(grid, pts.slice(i, i + 4), (flat + ease) * 2, (index, d) => {
        const w = d <= flat ? 1 : Math.max(0, 1 - (d - flat) / ease);
        if (w <= 0) return;
        sums[index] = sums[index]! + h * w;
        weights[index] = weights[index]! + w;
      });
    }
  }
  for (let i = 0; i < heights.length; i++) {
    const w = weights[i]!;
    if (w <= 0) continue;
    const average = sums[i]! / w;
    heights[i] = heights[i]! + (average - heights[i]!) * Math.min(1, w);
  }

  // ---- buildings: kind, pads, shared walls, doors ----
  const landuses = areas.filter((area) => area.landuse).map((area) => ({ area, box: bboxOf(area.rings[0]!) }));
  const poiIndex = new SegmentIndex<WorldPoint & { cls: string }>(64);
  for (const point of points) poiIndex.add(point.at[0], point.at[1], point.at[0], point.at[1], point);
  const random = mulberry(seed * 7919 + 13);
  const kept: (SourceBuilding & { centre: [number, number]; area: number })[] = [];
  for (const building of buildings) {
    const outer = simplifyRing(building.rings[0]!, 0.08);
    if (outer.length < 6) continue;
    const area = ringArea2(outer) / 2;
    if (area < 4) continue;
    const centre = centroid(outer);
    if (!inBounds(centre[0], centre[1], -1)) continue;
    const holes = building.rings.slice(1).map((ring) => simplifyRing(ring, 0.08)).filter((ring) => ring.length >= 6 && Math.abs(ringArea2(ring)) / 2 >= 4);
    kept.push({ ...building, rings: [outer, ...holes], centre, area });
  }
  // Duplicates arise where a map draws the same outline twice.
  kept.sort((a, b) => b.area - a.area);

  const edgeIndex = new SegmentIndex<{ building: number; edge: number }>(32);
  kept.forEach((building, b) => {
    const ring = building.rings[0]!;
    const n = ring.length / 2;
    for (let i = 0; i < n; i++) {
      const j = (i + 1) % n;
      edgeIndex.add(ring[i * 2]!, ring[i * 2 + 1]!, ring[j * 2]!, ring[j * 2 + 1]!, { building: b, edge: i });
    }
  });

  const worldBuildings: (WorldBuilding & { centre: [number, number] })[] = [];
  kept.forEach((building, b) => {
    const ring = building.rings[0]!;
    const n = ring.length / 2;
    // Walls against a neighbour have no windows or doors.
    const shared: number[] = [];
    for (let i = 0; i < n; i++) {
      const j = (i + 1) % n;
      const ax = ring[i * 2]!;
      const az = ring[i * 2 + 1]!;
      const bx = ring[j * 2]!;
      const bz = ring[j * 2 + 1]!;
      const length = Math.hypot(bx - ax, bz - az);
      if (length < 0.5) continue;
      const ux = (bx - ax) / length;
      const uz = (bz - az) / length;
      let covered = 0;
      for (const other of edgeIndex.near((ax + bx) / 2, (az + bz) / 2, length / 2 + 1)) {
        if (other.item.building === b) continue;
        const ox = other.bx - other.ax;
        const oz = other.bz - other.az;
        const ol = Math.hypot(ox, oz);
        if (ol < 0.3 || Math.abs((ux * ox + uz * oz) / ol) < 0.985) continue;
        if (segmentDistance((other.ax + other.bx) / 2, (other.az + other.bz) / 2, ax, az, bx, bz) > 0.6 && segmentDistance((ax + bx) / 2, (az + bz) / 2, other.ax, other.az, other.bx, other.bz) > 0.6) continue;
        const s0 = (other.ax - ax) * ux + (other.az - az) * uz;
        const s1 = (other.bx - ax) * ux + (other.bz - az) * uz;
        covered += Math.max(0, Math.min(length, Math.max(s0, s1)) - Math.max(0, Math.min(s0, s1)));
      }
      if (covered >= length * 0.6) shared.push(i);
    }

    // What it is used for, from the land use around it and the places in it.
    let landuse: string | undefined;
    for (const { area, box } of landuses) {
      if (building.centre[0] < box.minX || building.centre[0] > box.maxX || building.centre[1] < box.minZ || building.centre[1] > box.maxZ) continue;
      if (!insidePolygon(building.centre[0], building.centre[1], ...flatAndHoles(area.rings))) continue;
      if (!landuse || area.priority > 1) landuse = area.landuse;
    }
    const box = bboxOf(ring);
    const inside = poiIndex.near(building.centre[0], building.centre[1], Math.max(box.maxX - box.minX, box.maxZ - box.minZ)).map((entry) => entry.item)
      .filter((point) => insidePolygon(point.at[0], point.at[1], ...flatAndHoles(building.rings)));
    const named = inside.find((point) => point.name);
    const poiClass = inside.map((point) => point.cls);
    let kind: BuildingKind;
    if (building.minHeight > 0) kind = 'commercial';
    else if (poiClass.includes('place_of_worship') || named?.kind === 'place_of_worship') kind = 'religious';
    else if (building.area < 30 && building.height <= 5) kind = 'shed';
    else if (poiClass.some((cls) => ['shop', 'grocery', 'restaurant', 'cafe', 'fast_food', 'bar', 'pub', 'bakery', 'clothing_store', 'alcohol_shop', 'ice_cream', 'beer'].includes(cls))) kind = 'retail';
    else if (poiClass.some((cls) => ['school', 'college', 'library', 'town_hall', 'hospital', 'museum', 'police', 'post', 'theatre', 'cinema'].includes(cls))) kind = 'civic';
    else if (landuse === 'industrial' || landuse === 'garages' || landuse === 'railway') kind = 'industrial';
    else if (landuse === 'commercial') kind = 'commercial';
    else if (landuse === 'retail') kind = 'retail';
    else if (['school', 'university', 'college', 'kindergarten', 'hospital', 'library'].includes(landuse ?? '')) kind = 'civic';
    else if (building.area < 260 && building.height <= 12) kind = 'house';
    else kind = building.height >= 9 ? 'apartments' : 'house';

    const obb = orientedBox(ring);
    const rectangular = building.area / (4 * obb.half[0] * obb.half[1]) > 0.86 && building.rings.length === 1;
    const pitched = rectangular && building.minHeight === 0 && building.height <= 16 && obb.half[1] <= 9
      && (kind === 'house' || kind === 'shed' || kind === 'religious' || (kind === 'apartments' && random() < 0.4) || (kind === 'retail' && random() < 0.3));
    const roof = pitched ? (random() < 0.3 && obb.half[0] - obb.half[1] < 4 ? 'hipped' : 'gabled') : 'flat';
    const roofRise = roof === 'flat' ? 0 : Math.tan((35 * Math.PI) / 180) * obb.half[1];
    const levelsOf = Math.max(1, Math.round((building.height - building.minHeight - roofRise * 0.6) / 3));

    // The level the ground is brought to around it.
    const samples: number[] = [];
    for (let i = 0; i < n; i++) samples.push(heightAt(heights, grid, ring[i * 2]!, ring[i * 2 + 1]!));
    samples.push(heightAt(heights, grid, building.centre[0], building.centre[1]));
    samples.sort((p, q) => p - q);
    let base = samples[Math.floor(samples.length / 2)]!;
    const waterNear = sampleRaster(levels, building.centre[0], building.centre[1]);
    if (!Number.isNaN(waterNear)) base = Math.max(base, waterNear + 0.4);

    worldBuildings.push({
      id: '',
      points: roundAll(ring),
      ...(building.rings.length > 1 ? { holes: joinRings(building.rings).holes } : {}),
      height: round2(Math.min(1000, building.height)),
      ...(building.minHeight > 0 ? { minHeight: round2(building.minHeight) } : {}),
      levels: levelsOf,
      kind,
      ...(building.colour ? { colour: building.colour } : {}),
      roof,
      ...(shared.length ? { shared } : {}),
      base: round2(base),
      ...(named?.name ? { name: named.name } : {}),
      centre: building.centre,
    });
    if (building.rings.length > 1) worldBuildings[worldBuildings.length - 1]!.points = roundAll(joinRings(building.rings).points);
  });

  // Front doors face the nearest road or path.
  for (const building of worldBuildings) {
    if (building.minHeight || building.kind === 'shed' && ringArea2(building.points) / 2 < 8) continue;
    const ring = ringsOf(building.points, building.holes)[0]!;
    const n = ring.length / 2;
    const shared = new Set(building.shared ?? []);
    let best = -1;
    let bestScore = Infinity;
    for (let i = 0; i < n; i++) {
      if (shared.has(i)) continue;
      const j = (i + 1) % n;
      const ax = ring[i * 2]!;
      const az = ring[i * 2 + 1]!;
      const bx = ring[j * 2]!;
      const bz = ring[j * 2 + 1]!;
      const length = Math.hypot(bx - ax, bz - az);
      if (length < 2) continue;
      // Outward is to the right of a counter-clockwise edge.
      const ox = -(bz - az) / length;
      const oz = (bx - ax) / length;
      const mx = (ax + bx) / 2 + ox * 1.5;
      const mz = (az + bz) / 2 + oz * 1.5;
      let nearest = 60;
      for (const segment of roadIndex.near(mx, mz, 60)) {
        if (segment.item.kind === 'rail' || segment.item.kind === 'tram') continue;
        nearest = Math.min(nearest, segmentDistance(mx, mz, segment.ax, segment.az, segment.bx, segment.bz) - segment.item.width / 2);
      }
      const score = nearest - Math.min(length, 12) * 0.25;
      if (score < bestScore) {
        bestScore = score;
        best = i;
      }
    }
    if (best < 0) continue;
    building.entrance = best;
    // A house on a slope is built with its door at the street: the floor is the ground in front of it,
    // within reason of the ground under it, and the slope behind is cut away or built up.
    const j = (best + 1) % n;
    const ax = ring[best * 2]!;
    const az = ring[best * 2 + 1]!;
    const bx = ring[j * 2]!;
    const bz = ring[j * 2 + 1]!;
    const length = Math.hypot(bx - ax, bz - az);
    const front = heightAt(heights, grid, (ax + bx) / 2 - ((bz - az) / length) * 2, (az + bz) / 2 + ((bx - ax) / length) * 2);
    const under: number[] = [];
    for (let i = 0; i < n; i++) under.push(heightAt(heights, grid, ring[i * 2]!, ring[i * 2 + 1]!));
    const low = Math.min(...under);
    const high = Math.max(...under);
    let base = Math.max(low - 1.5, Math.min(high + 0.5, front + 0.12));
    const waterNear = sampleRaster(levels, (ax + bx) / 2, (az + bz) / 2);
    if (!Number.isNaN(waterNear)) base = Math.max(base, waterNear + 0.4);
    building.base = round2(base);
  }


  // Pads: the ground under a building at its floor, eased into the land around it.
  const PAD_BAND = 4;
  for (const building of worldBuildings) {
    if (building.minHeight) continue;
    const rings = ringsOf(building.points, building.holes);
    const outer = rings[0]!;
    const box = bboxOf(outer);
    const target = building.base - 0.05;
    const c0 = Math.max(0, Math.floor((box.minX - PAD_BAND - min[0]) / spacing));
    const c1 = Math.min(columns - 1, Math.ceil((box.maxX + PAD_BAND - min[0]) / spacing));
    const r0 = Math.max(0, Math.floor((box.minZ - PAD_BAND - min[1]) / spacing));
    const r1 = Math.min(rows - 1, Math.ceil((box.maxZ + PAD_BAND - min[1]) / spacing));
    const n = outer.length / 2;
    for (let row = r0; row <= r1; row++) for (let column = c0; column <= c1; column++) {
      const x = min[0] + column * spacing;
      const z = min[1] + row * spacing;
      if (!Number.isNaN(sampleRaster(levels, x, z))) continue;
      const index = row * columns + column;
      let d = Infinity;
      for (let i = 0; i < n; i++) {
        const j = (i + 1) % n;
        d = Math.min(d, segmentDistance(x, z, outer[i * 2]!, outer[i * 2 + 1]!, outer[j * 2]!, outer[j * 2 + 1]!));
      }
      const inside = insidePolygon(x, z, outer);
      // A street keeps its own level: the houses along a sloping street do not tilt it.
      const road = inside ? 0 : Math.min(1, weights[index]!);
      if (inside || d <= spacing * 0.75) heights[index] = target + (heights[index]! - target) * road;
      else if (d < PAD_BAND) {
        const t = (d - spacing * 0.75) / (PAD_BAND - spacing * 0.75);
        const ease = 1 - (1 - t * t * (3 - 2 * t)) * (1 - road);
        heights[index] = target + (heights[index]! - target) * ease;
      }
    }
    fillPolygon(land, rings, LAND.building);
  }

  // ---- chunks ----
  const chunkColumns = Math.ceil((max[0] - min[0]) / chunkSize);
  const chunkRows = Math.ceil((max[1] - min[1]) / chunkSize);
  const chunks = new Map<string, WorldChunk>();
  const chunkOf = (cx: number, cz: number): WorldChunk => {
    const key = `${cx}_${cz}`;
    let chunk = chunks.get(key);
    if (!chunk) chunks.set(key, (chunk = { schemaVersion: WORLD_SCHEMA_VERSION, chunk: [cx, cz], buildings: [], roads: [], water: [], waterways: [], points: [] }));
    return chunk;
  };
  const chunkAt = (x: number, z: number): [number, number] => [
    Math.max(0, Math.min(chunkColumns - 1, Math.floor((x - min[0]) / chunkSize))),
    Math.max(0, Math.min(chunkRows - 1, Math.floor((z - min[1]) / chunkSize))),
  ];
  const heightsNow = new Heightfield(min[0], min[1], spacing, columns, rows, heights);

  worldBuildings.sort((a, b) => a.centre[1] - b.centre[1] || a.centre[0] - b.centre[0]);
  for (const building of worldBuildings) {
    const [cx, cz] = chunkAt(building.centre[0], building.centre[1]);
    const chunk = chunkOf(cx, cz);
    const { centre: _centre, ...data } = building;
    chunk.buildings.push({ ...data, id: `b${cx}-${cz}-${chunk.buildings.length}` });
  }
  for (const line of lines) {
    if (!line.points.some((_, i) => i % 2 === 0 && inBounds(line.points[i]!, line.points[i + 1]!, 10))) continue;
    let heightsOfLine: number[] | undefined;
    let pts = line.points;
    if (line.bridge) {
      // A bridge runs straight between the ground at its ends, over whatever it crosses.
      pts = subdivide(line.points, 4);
      const total = lineLength(pts);
      const start = heightsNow.sample(pts[0]!, pts[1]!);
      const end = heightsNow.sample(pts[pts.length - 2]!, pts[pts.length - 1]!);
      let along = 0;
      heightsOfLine = [];
      for (let i = 0; i < pts.length; i += 2) {
        if (i > 0) along += Math.hypot(pts[i]! - pts[i - 2]!, pts[i + 1]! - pts[i - 1]!);
        const t = total > 0 ? along / total : 0;
        const arch = Math.sin(Math.PI * t) * Math.min(1.5, total * 0.02);
        heightsOfLine.push(start + (end - start) * t + arch + 0.05);
      }
    }
    for (const piece of splitByChunks(pts, heightsOfLine, min[0], min[1], chunkSize)) {
      if (piece.cx < 0 || piece.cz < 0 || piece.cx >= chunkColumns || piece.cz >= chunkRows) continue;
      const chunk = chunkOf(piece.cx, piece.cz);
      chunk.roads.push({
        id: `r${piece.cx}-${piece.cz}-${chunk.roads.length}`,
        kind: line.kind,
        points: roundAll(piece.points),
        width: line.width,
        ...(line.bridge ? { bridge: true, heights: roundAll(piece.heights ?? []) } : {}),
        ...(line.unpaved ? { unpaved: true } : {}),
        ...(line.oneway ? { oneway: true } : {}),
      });
    }
  }
  for (const flow of flowing) {
    for (const piece of splitByChunks(flow.points, flow.heights, min[0], min[1], chunkSize)) {
      if (piece.cx < 0 || piece.cz < 0 || piece.cx >= chunkColumns || piece.cz >= chunkRows) continue;
      const chunk = chunkOf(piece.cx, piece.cz);
      chunk.waterways.push({ id: `s${piece.cx}-${piece.cz}-${chunk.waterways.length}`, kind: flow.kind, points: roundAll(piece.points), heights: roundAll(piece.heights ?? []), width: flow.width });
    }
  }
  for (let cz = 0; cz < chunkRows; cz++) for (let cx = 0; cx < chunkColumns; cx++) {
    const x0 = min[0] + cx * chunkSize;
    const z0 = min[1] + cz * chunkSize;
    for (const water of waterPieces) {
      const box = bboxOf(water.rings[0]!);
      if (box.maxX < x0 || box.minX > x0 + chunkSize || box.maxZ < z0 || box.minZ > z0 + chunkSize) continue;
      const outer = clipRing(water.rings[0]!, x0, z0, x0 + chunkSize, z0 + chunkSize);
      if (outer.length < 6 || Math.abs(ringArea2(outer)) < 1) continue;
      const holes = water.rings.slice(1).map((ring) => clipRing(ring, x0, z0, x0 + chunkSize, z0 + chunkSize)).filter((ring) => ring.length >= 6);
      const joined = joinRings([outer, ...holes]);
      const chunk = chunkOf(cx, cz);
      chunk.water.push({
        id: `w${cx}-${cz}-${chunk.water.length}`,
        kind: water.kind,
        points: roundAll(joined.points),
        ...(joined.holes.length ? { holes: joined.holes } : {}),
        level: round2(water.level),
      });
    }
  }
  for (const point of points) {
    if (!point.name || !inBounds(point.at[0], point.at[1])) continue;
    const [cx, cz] = chunkAt(point.at[0], point.at[1]);
    chunkOf(cx, cz).points!.push({ kind: point.kind, at: point.at, name: point.name });
  }

  // ---- files ----
  const terrain = heightsNow.encode();
  const sources: WorldSource[] = [
    {
      name: 'OpenFreeMap',
      url: 'https://openfreemap.org',
      attribution: 'OpenFreeMap © OpenMapTiles Data from OpenStreetMap',
      license: 'Map data © OpenStreetMap contributors, Open Database License (ODbL) 1.0; OpenMapTiles schema BSD-3/CC-BY',
      version: tileVersion,
    },
    {
      name: 'Terrain Tiles',
      url: 'https://registry.opendata.aws/terrain-tiles/',
      attribution: 'Terrain Tiles: Mapzen / Tilezen joerd, from SRTM, GMTED2010, ETOPO1, EU-DEM, NED and others',
      license: 'See https://github.com/tilezen/joerd/blob/master/docs/attribution.md',
    },
  ];
  const counts: Record<string, number> = { buildings: 0, roads: 0, water: 0, waterways: 0, points: 0 };
  for (const chunk of chunks.values()) {
    counts.buildings! += chunk.buildings.length;
    counts.roads! += chunk.roads.length;
    counts.water! += chunk.water.length;
    counts.waterways! += chunk.waterways.length;
    counts.points! += chunk.points?.length ?? 0;
  }
  const world: WorldFile = {
    schemaVersion: WORLD_SCHEMA_VERSION,
    id: options.id,
    name: options.name,
    origin: { lat: options.lat, lon: options.lon },
    bounds: { min, max },
    chunkSize,
    terrain: { file: 'terrain.bin', spacing, columns, rows, min: terrain.min, max: terrain.max },
    landcover: { file: 'landcover.bin', cellSize, columns: lcColumns, rows: lcRows },
    chunks: [...chunks.keys()].sort((a, b) => {
      const [ax, az] = a.split('_').map(Number) as [number, number];
      const [bx, bz] = b.split('_').map(Number) as [number, number];
      return az - bz || ax - bx;
    }),
    ...(seaLevel !== undefined ? { seaLevel } : {}),
    seed,
    sources,
    counts,
  };
  const files = new Map<string, Uint8Array>();
  files.set('terrain.bin', terrain.bytes);
  files.set('landcover.bin', land.data);
  for (const [key, chunk] of chunks) files.set(`chunks/${key}.json`, new TextEncoder().encode(chunkJson(chunk)));
  if (cache.downloaded + cache.cached === 0) warnings.push('No map tiles were found for this place');
  log(`Made ${chunks.size} chunk(s): ${counts.buildings} buildings, ${counts.roads} roads, ${counts.water} water areas, ${counts.waterways} waterways`);
  return { world, files, warnings };
}

function ringPairs(flat: readonly number[]): [number, number][] {
  const out: [number, number][] = [];
  for (let i = 0; i + 1 < flat.length; i += 2) out.push([flat[i]!, flat[i + 1]!]);
  return out;
}

/** A line cut to its own tile, so a neighbour's copy in the buffer is not counted twice. */
function clipLineTile(flat: readonly number[], extent: number): number[][] {
  const pieces: number[][] = [];
  let current: number[] = [];
  for (let i = 0; i + 3 < flat.length; i += 2) {
    const ax = flat[i]!;
    const ay = flat[i + 1]!;
    const bx = flat[i + 2]!;
    const by = flat[i + 3]!;
    let t0 = 0;
    let t1 = 1;
    let visible = true;
    for (const [p, q] of [[-(bx - ax), ax], [bx - ax, extent - ax], [-(by - ay), ay], [by - ay, extent - ay]] as const) {
      if (p === 0) {
        if (q < 0) visible = false;
      } else if (p < 0) t0 = Math.max(t0, q / p);
      else t1 = Math.min(t1, q / p);
    }
    if (!visible || t0 > t1) {
      if (current.length >= 4) pieces.push(current);
      current = [];
      continue;
    }
    if (current.length === 0 || t0 > 0) {
      if (current.length >= 4) pieces.push(current);
      current = [ax + (bx - ax) * t0, ay + (by - ay) * t0];
    }
    current.push(ax + (bx - ax) * t1, ay + (by - ay) * t1);
    if (t1 < 1) {
      pieces.push(current);
      current = [];
    }
  }
  if (current.length >= 4) pieces.push(current);
  return pieces;
}

function flatAndHoles(rings: readonly number[][]): [number[], number[]] {
  const joined = joinRings(rings);
  return [joined.points, joined.holes];
}

function sampleRaster(raster: Raster<Float32Array>, x: number, z: number): number {
  const column = Math.floor((x - raster.originX) / raster.cellSize);
  const row = Math.floor((z - raster.originZ) / raster.cellSize);
  if (column < 0 || row < 0 || column >= raster.columns || row >= raster.rows) return Number.NaN;
  return raster.data[row * raster.columns + column]!;
}

function gridIndex(grid: Raster<Float32Array>, x: number, z: number): number {
  const column = Math.max(0, Math.min(grid.columns - 1, Math.round((x - grid.originX) / grid.cellSize - 0.5)));
  const row = Math.max(0, Math.min(grid.rows - 1, Math.round((z - grid.originZ) / grid.cellSize - 0.5)));
  return row * grid.columns + column;
}

function heightAt(heights: Float32Array, grid: Raster<Float32Array>, x: number, z: number): number {
  return heights[gridIndex(grid, x, z)]!;
}
