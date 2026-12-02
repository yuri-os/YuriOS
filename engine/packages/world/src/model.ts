import type { SceneWorld, WorldBuilding, WorldChunk, WorldFile } from '@yuri3d/schema';
import { layoutBuilding, insideBuilding, type BuildingLayout } from './buildings.ts';
import { bboxOf, insidePolygon } from './geometry.ts';
import { Heightfield, LandCover } from './terrain.ts';
import { treesInChunk, type TreeInstance } from './vegetation.ts';

/** A loaded world: its terrain, land cover and chunks, with what is derived from them kept once. */
export class WorldModel {
  readonly file: WorldFile;
  readonly terrain: Heightfield;
  readonly land: LandCover;
  readonly columns: number;
  readonly rows: number;
  readonly settings: SceneWorld;
  private readonly chunkData = new Map<string, WorldChunk>();
  private readonly layouts = new Map<string, BuildingLayout>();
  private readonly treeCache = new Map<string, TreeInstance[]>();
  private readonly buildingBoxes = new Map<string, { building: WorldBuilding; minX: number; minZ: number; maxX: number; maxZ: number }[]>();

  constructor(file: WorldFile, terrain: Heightfield, land: LandCover, chunks: Iterable<WorldChunk>, settings: SceneWorld = { id: file.id }) {
    this.file = file;
    this.terrain = terrain;
    this.land = land;
    this.settings = settings;
    this.columns = Math.ceil((file.bounds.max[0] - file.bounds.min[0]) / file.chunkSize);
    this.rows = Math.ceil((file.bounds.max[1] - file.bounds.min[1]) / file.chunkSize);
    this.cleared = (settings.clear ?? []).map((plan) => plan.flat());
    for (const chunk of chunks) {
      // Pools and ponds on the site go with its buildings. The sea and rivers stay.
      const kept = this.cleared.length ? {
        ...chunk,
        buildings: chunk.buildings.filter((building) => !this.isCleared(building)),
        water: chunk.water.filter((water) => water.kind === 'ocean' || water.kind === 'river' || !this.isClearedFootprint(water.points, water.holes)),
      } : chunk;
      this.chunkData.set(`${chunk.chunk[0]}_${chunk.chunk[1]}`, kept);
    }
    this.groundFloatingParts();
  }

  /**
   * OSM `building:part` records often carry a `minHeight` whose lower podium was omitted, tagged
   * inconsistently, or removed by `scene.world.clear`. Grounding unsupported or gapped upper parts
   * prevents distant towers from floating in mid-air.
   */
  private groundFloatingParts(): void {
    const searchRadius = Math.max(32, this.file.chunkSize * 0.5);
    for (const [key, chunk] of this.chunkData) {
      let changed = false;
      const nextBuildings = chunk.buildings.map((building) => {
        const minHeight = building.minHeight ?? 0;
        if (minHeight <= 0) return building;
        if (minHeight >= building.height - 0.5) {
          changed = true;
          return { ...building, minHeight: 0 };
        }
        const box = bboxOf(building.points);
        const cx = (box.minX + box.maxX) / 2;
        const cz = (box.minZ + box.maxZ) / 2;
        const partBottom = building.base + minHeight;
        let maxSupportTop = -Infinity;
        for (const [nx, nz] of this.chunksNear(cx, cz, searchRadius)) {
          for (const entry of this.boxesOf(nx, nz)) {
            const other = entry.building;
            if (other.id === building.id) continue;
            if (cx < entry.minX - 2.5 || cx > entry.maxX + 2.5 || cz < entry.minZ - 2.5 || cz > entry.maxZ + 2.5) continue;
            const otherBottom = other.base + (other.minHeight ?? 0);
            if (otherBottom >= partBottom - 0.5) continue;
            const otherTop = other.base + other.height;
            if (otherTop > maxSupportTop) maxSupportTop = otherTop;
          }
        }
        if (maxSupportTop === -Infinity) {
          changed = true;
          return { ...building, minHeight: 0 };
        }
        if (partBottom - maxSupportTop > 1.5) {
          const snapped = Math.max(0, maxSupportTop - building.base);
          if (snapped < minHeight - 0.5) {
            changed = true;
            return { ...building, minHeight: snapped };
          }
        }
        return building;
      });
      if (changed) {
        this.chunkData.set(key, { ...chunk, buildings: nextBuildings });
        this.buildingBoxes.delete(key);
      }
    }
  }

  /** Streaming views install the host's already cleared and grounded building records verbatim. */
  installCookedChunk(chunk: WorldChunk): void {
    const key = chunk.chunk.join('_');
    this.chunkData.set(key, chunk);
    this.buildingBoxes.delete(key);
    this.treeCache.delete(key);
  }

  /** The scene's cleared ground plans, as flat `x, z` lists. */
  private readonly cleared: number[][];

  /** True for a point in ground the scene has cleared. */
  isClearedAt(x: number, z: number): boolean {
    return this.cleared.some((plan) => insidePolygon(x, z, plan));
  }

  private isCleared(building: WorldBuilding): boolean {
    return this.isClearedFootprint(building.points, building.holes);
  }

  /** Whether the middle of a footprint's outer ring is in cleared ground. */
  private isClearedFootprint(points: readonly number[], holes: readonly number[] | undefined): boolean {
    const box = bboxOf(points.slice(0, (holes?.[0] ?? points.length / 2) * 2));
    return this.isClearedAt((box.minX + box.maxX) / 2, (box.minZ + box.maxZ) / 2);
  }

  static fromFiles(file: WorldFile, terrainBytes: Uint8Array, landBytes: Uint8Array, chunks: Iterable<WorldChunk>, settings?: SceneWorld): WorldModel {
    return new WorldModel(file, Heightfield.fromWorld(file, terrainBytes), LandCover.fromWorld(file, landBytes), chunks, settings);
  }

  get chunkSize(): number {
    return this.file.chunkSize;
  }

  chunkBounds(cx: number, cz: number): { x0: number; z0: number; x1: number; z1: number } {
    const x0 = this.file.bounds.min[0] + cx * this.file.chunkSize;
    const z0 = this.file.bounds.min[1] + cz * this.file.chunkSize;
    return { x0, z0, x1: Math.min(this.file.bounds.max[0], x0 + this.file.chunkSize), z1: Math.min(this.file.bounds.max[1], z0 + this.file.chunkSize) };
  }

  /** The chunk a point is in, which may be outside the world. */
  chunkAt(x: number, z: number): [number, number] {
    return [Math.floor((x - this.file.bounds.min[0]) / this.file.chunkSize), Math.floor((z - this.file.bounds.min[1]) / this.file.chunkSize)];
  }

  hasChunk(cx: number, cz: number): boolean {
    return cx >= 0 && cz >= 0 && cx < this.columns && cz < this.rows;
  }

  chunk(cx: number, cz: number): WorldChunk | undefined {
    return this.chunkData.get(`${cx}_${cz}`);
  }

  /** Chunks with any part within `radius` of a point. */
  chunksNear(x: number, z: number, radius: number): [number, number][] {
    const [c0, r0] = this.chunkAt(x - radius, z - radius);
    const [c1, r1] = this.chunkAt(x + radius, z + radius);
    const out: [number, number][] = [];
    for (let cz = Math.max(0, r0); cz <= Math.min(this.rows - 1, r1); cz++) for (let cx = Math.max(0, c0); cx <= Math.min(this.columns - 1, c1); cx++) out.push([cx, cz]);
    return out;
  }

  layout(building: WorldBuilding): BuildingLayout {
    let layout = this.layouts.get(building.id);
    if (!layout) {
      layout = layoutBuilding(building, { interiors: this.settings.interiors !== false });
      this.layouts.set(building.id, layout);
    }
    return layout;
  }

  trees(cx: number, cz: number): TreeInstance[] {
    if (this.settings.trees === false) return [];
    const key = `${cx}_${cz}`;
    let trees = this.treeCache.get(key);
    if (!trees) {
      trees = treesInChunk(this, cx, cz);
      if (this.cleared.length) trees = trees.filter((tree) => !this.isClearedAt(tree.x, tree.z));
      this.treeCache.set(key, trees);
    }
    return trees;
  }

  /** Buildings whose footprint comes within `radius` of a point. */
  buildingsNear(x: number, z: number, radius: number): WorldBuilding[] {
    const out: WorldBuilding[] = [];
    // A building belongs to the chunk of its middle, so look one chunk further for big ones.
    for (const [cx, cz] of this.chunksNear(x, z, radius + this.file.chunkSize / 2)) {
      for (const entry of this.boxesOf(cx, cz)) {
        if (x + radius < entry.minX || x - radius > entry.maxX || z + radius < entry.minZ || z - radius > entry.maxZ) continue;
        out.push(entry.building);
      }
    }
    return out;
  }

  private boxesOf(cx: number, cz: number) {
    const key = `${cx}_${cz}`;
    let boxes = this.buildingBoxes.get(key);
    if (!boxes) {
      boxes = (this.chunk(cx, cz)?.buildings ?? []).map((building) => ({ building, ...bboxOf(building.points) }));
      this.buildingBoxes.set(key, boxes);
    }
    return boxes;
  }

  /** The building a point is inside, if any. */
  buildingAt(x: number, z: number): BuildingLayout | null {
    for (const building of this.buildingsNear(x, z, 0.5)) {
      const layout = this.layout(building);
      if (insideBuilding(layout, x, z)) return layout;
    }
    return null;
  }

  /** Where a person standing at a point would stand: on a building's ground floor or on the ground. */
  standingHeight(x: number, z: number): number {
    const building = this.buildingAt(x, z);
    if (building?.interior) return building.floorY;
    return this.terrain.sample(x, z);
  }

  /** Forgets derived buildings and trees, such as after the settings change. */
  clearCaches(): void {
    this.layouts.clear();
    this.treeCache.clear();
  }
}
