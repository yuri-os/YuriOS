/** CPU-only entry used by the host's cook worker. */
import type { SceneWorld, WorldChunk, WorldFile } from '@yuri3d/schema';
import { grassDensity, Heightfield, LandCover, WorldModel } from '@yuri3d/world';
import { build, type ChunkMeshes } from './builder.ts';
import { encodeRegion, joinMeshes, meshKinds, regionKey, type CookedChunk, type CookedRegion, type RegionIndex } from './region.ts';

export { regionKey, type RegionIndex };
export type CookGrids = { file: WorldFile; settings: SceneWorld; heights: Float32Array; land: Uint8Array };
export type CookInput = { chunk: WorldChunk; first: number };

export function createCooker({ file, settings, heights, land }: CookGrids) {
  const t = file.terrain;
  const terrain = new Heightfield(...file.bounds.min, t.spacing, t.columns, t.rows, heights);
  const cover = LandCover.fromWorld(file, land);
  return (inputs: CookInput[]): Uint8Array => {
    // Layouts, tree instances and source chunks only live for this region's cook.
    const world = new WorldModel(file, terrain, cover, [], settings);
    const pieces: ChunkMeshes[] = [];
    const chunks = inputs.map(({ chunk, first }): CookedChunk => {
      const [cx, cz] = chunk.chunk;
      world.installCookedChunk(chunk);
      const { result } = build(world, { type: 'chunk', cx, cz, firstIndex: first });
      const meshes = result as ChunkMeshes;
      const { x0, z0 } = world.chunkBounds(cx, cz);
      // A 64x64 density tile, independent of camera and graphics preset.
      const grass = new Uint8Array(64 * 64);
      const step = world.chunkSize / 64;
      for (let z = 0; z < 64; z++) for (let x = 0; x < 64; x++) {
        const px = x0 + (x+0.5)*step, pz = z0 + (z+0.5)*step;
        grass[z*64+x] = Math.round(255 * grassDensity(world.land.classAt(px, pz)) * (world.terrain.slope(px, pz) > 0.8 ? 0.2 : 1));
      }
      pieces.push(meshes);
      // Local queries only need buildings. Roads, water and trees now have GPU buffers.
      return { data: { schemaVersion: 1, chunk: [cx, cz], buildings: chunk.buildings, roads: [], waterways: [], water: [] }, trees: meshes.trees, grass };
    });
    const meshes: CookedRegion['meshes'] = { shells: null, roads: null, bridges: null, water: null };
    for (const kind of meshKinds) meshes[kind] = joinMeshes(pieces.flatMap(m => m[kind] ?? []));
    return encodeRegion({ chunks, meshes });
  };
}
