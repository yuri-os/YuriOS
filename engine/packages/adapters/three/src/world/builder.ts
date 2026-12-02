import type { CookedRegion } from './region.ts';
import type { SceneWorld, WorldChunk, WorldFile } from '@yuri3d/schema';
import { WorldModel } from '@yuri3d/world';
import { buildingDetail, chunkBridges, chunkRoads, chunkShells, chunkTrees, chunkWater, terrainTile, transferablesOf, type BuildingDetail, type MeshData } from './meshes.ts';

/**
 * The work of turning a world into triangles, and the messages that ask for it. The same code runs in
 * a worker, so the page never stalls on a city, or in the page where there are no workers.
 */

export interface WorldFiles {
  regions?: import('./load.ts').Regions;
  file: WorldFile;
  terrain: Uint8Array;
  landcover: Uint8Array;
  chunks: WorldChunk[];
  settings: SceneWorld;
}

export interface ChunkMeshes {
  shells: MeshData | null;
  roads: MeshData | null;
  bridges: MeshData | null;
  water: MeshData | null;
  /** 6 numbers a tree: x, y, z, scale, yaw, species. */
  trees: Float32Array;
}

export type BuildRequest =
  | { type: 'terrain'; x0: number; z0: number; size: number; cells: number }
  | { type: 'chunk'; cx: number; cz: number; firstIndex: number }
  /** `number` is the building's number among the shells, so its lit windows are the ones its shell lights. */
  | { type: 'detail'; cx: number; cz: number; index: number; number: number };

export type BuildResult = MeshData | ChunkMeshes | BuildingDetail;

/** Does the work for one request. */
export function build(world: WorldModel, request: BuildRequest): { result: BuildResult; transfer: ArrayBuffer[] } {
  switch (request.type) {
    case 'terrain': {
      const mesh = terrainTile(world, request.x0, request.z0, request.size, request.cells);
      return { result: mesh, transfer: transferablesOf(mesh) };
    }
    case 'chunk': {
      const chunk = world.chunk(request.cx, request.cz);
      const empty: WorldChunk = { schemaVersion: 1, chunk: [request.cx, request.cz], buildings: [], roads: [], water: [], waterways: [] };
      const data = chunk ?? empty;
      const result: ChunkMeshes = {
        shells: chunkShells(world, data, request.firstIndex),
        roads: chunkRoads(world, data),
        bridges: chunkBridges(world, data),
        water: chunkWater(world, data, request.cx, request.cz),
        trees: chunkTrees(world, request.cx, request.cz),
      };
      return { result, transfer: [...transferablesOf(result.shells, result.roads, result.bridges, result.water), result.trees.buffer as ArrayBuffer] };
    }
    case 'detail': {
      const building = world.chunk(request.cx, request.cz)?.buildings[request.index];
      if (!building) throw new Error(`No building ${request.index} in chunk ${request.cx}_${request.cz}`);
      const result = buildingDetail(world, building, request.number);
      return { result, transfer: [...transferablesOf(result.exterior, result.interior, result.glass), result.doors.buffer as ArrayBuffer] };
    }
  }
}

export function modelOf(files: WorldFiles): WorldModel {
  return WorldModel.fromFiles(files.file, files.terrain, files.landcover, files.chunks, files.settings);
}

/** What a builder can be asked: by a worker, or here when there is none. */
export interface Builder {
  install(chunk: WorldChunk): void;
  request<T extends BuildResult>(request: BuildRequest): Promise<T>;
  dispose(): void;
}

/** Builds in this thread, one request per idle moment, for a page with no workers. */
export function localBuilder(world: WorldModel): Builder {
  return {
    install() {}, // The local builder shares the page model.
    request<T extends BuildResult>(request: BuildRequest): Promise<T> {
      return new Promise((resolve, reject) => {
        setTimeout(() => {
          try {
            resolve(build(world, request).result as T);
          } catch (error) {
            reject(error as Error);
          }
        }, 0);
      });
    },
    dispose() {},
  };
}

/** Builds in a worker: it gets its own copy of the world once and answers requests in order. */
export function workerBuilder(worker: Worker, files: WorldFiles): Builder {
  let counter = 0;
  type Reply = BuildResult | CookedRegion;
  const pending = new Map<number, { resolve(value: Reply): void; reject(error: Error): void }>();
  worker.onmessage = (event: MessageEvent<{ id: number; result?: Reply; error?: string }>) => {
    const entry = pending.get(event.data.id);
    if (!entry) return;
    pending.delete(event.data.id);
    if (event.data.error !== undefined) entry.reject(new Error(event.data.error));
    else entry.resolve(event.data.result!);
  };
  worker.onerror = (event) => {
    for (const entry of pending.values()) entry.reject(new Error(`World worker failed: ${event.message}`));
    pending.clear();
  };
  const terrainCopy = files.terrain.slice();
  const landcoverCopy = files.landcover.slice();
  worker.postMessage(
    { type: 'init', files: { file: files.file, settings: files.settings, chunks: files.chunks, terrain: terrainCopy, landcover: landcoverCopy } },
    [terrainCopy.buffer, landcoverCopy.buffer],
  );
  const send = <T extends Reply>(message: { request: BuildRequest } | { type: 'decode'; buffer: ArrayBuffer }, transfer: Transferable[] = []) => {
    const id = ++counter;
    return new Promise<T>((resolve, reject) => {
      pending.set(id, { resolve: value => resolve(value as T), reject });
      worker.postMessage({ id, ...message }, transfer);
    });
  };
  if (files.regions) files.regions.decode = buffer => send<CookedRegion>({ type: 'decode', buffer }, [buffer]);
  return {
    install(chunk) { worker.postMessage({ type: 'install', chunk }); },
    request<T extends BuildResult>(request: BuildRequest) { return send<T>({ request }); },
    dispose() {
      worker.terminate();
      for (const entry of pending.values()) entry.reject(new Error('World closed'));
      pending.clear();
    },
  };
}
