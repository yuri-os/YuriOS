import { randomUUID } from 'node:crypto';
import { join } from 'node:path';
import { Worker } from 'node:worker_threads';
import { gunzip } from 'node:zlib';
import { promisify } from 'node:util';
import type { IncomingMessage, ServerResponse } from 'node:http';
import { regionKey, type CookInput, type RegionIndex } from '@yuri3d/adapter-three/world/cook';
import type { WorldData } from '@yuri3d/runtime';

const decompress = promisify(gunzip);
type World = NonNullable<WorldData['world']>;
type Pending = { promise: Promise<Uint8Array>; resolve: (v: Uint8Array) => void; reject: (e: Error) => void };

/** One cook per region per active map, shared by concurrent viewers. Only compressed results are retained. */
export class RegionServer {
  private world?: World;
  private index = '';
  private generation = '';
  private worker?: Worker;
  private inputs = new Map<string, CookInput[]>();
  private cache = new Map<string, Uint8Array>();
  private bytes = 0;
  private pending = new Map<string, Pending>();

  private readonly cacheRoot: string;
  private readonly requireDisk: boolean;

  constructor(projectDir: string, requireDisk = false) {
    this.cacheRoot = join(projectDir, '.yuri3d', 'render-v1');
    this.requireDisk = requireDisk;
  }

  async cookAll(world: World): Promise<number> {
    this.configure(world);
    for (const key of this.inputs.keys()) await this.get(key);
    return this.inputs.size;
  }

  private configure(world: World): void {
    this.close();
    this.world = world;
    this.generation = randomUUID();
    const index: RegionIndex = { version: 1, generation: this.generation, counts: [], skyline: [] };
    let first = 0;
    for (const [ordinal, key] of world.file.chunks.entries()) {
      const [cx, cz] = key.split('_').map(Number) as [number, number];
      const chunk = world.chunk(cx, cz);
      index.counts.push(chunk?.buildings.length ?? 0);
      if (!chunk) continue;
      const region = regionKey(cx, cz);
      let items = this.inputs.get(region);
      if (!items) this.inputs.set(region, items = []);
      items.push({ chunk, first });
      first += chunk.buildings.length;
      for (const building of chunk.buildings) {
        if (building.height < 25) continue;
        let x = Infinity, z = Infinity, X = -Infinity, Z = -Infinity;
        for (let i = 0; i < building.points.length; i += 2) {
          x = Math.min(x, building.points[i]!); X = Math.max(X, building.points[i]!);
          z = Math.min(z, building.points[i+1]!); Z = Math.max(Z, building.points[i+1]!);
        }
        index.skyline.push([ordinal, x, building.base + (building.minHeight ?? 0), z, X, building.base + building.height, Z]);
      }
    }
    this.index = JSON.stringify(index);
  }

  private get(key: string): Promise<Uint8Array> {
    const cached = this.cache.get(key);
    if (cached) return Promise.resolve(cached);
    const queued = this.pending.get(key);
    if (queued) return queued.promise;
    if (!this.worker) {
      const world = this.world!;
      const worker = new Worker(new URL('./region-worker.ts', import.meta.url), { workerData: {
        grids: { file: world.file, settings: world.settings, heights: world.terrain.heights, land: world.land.data },
        directory: join(this.cacheRoot, world.file.id), requireDisk: this.requireDisk,
      } });
      this.worker = worker;
      worker.on('message', ({ key, compressed, error }: { key: string; compressed: Uint8Array; error?: string }) => {
        if (worker !== this.worker) return;
        const pending = this.pending.get(key);
        this.pending.delete(key);
        if (!pending) return;
        if (error) { pending.reject(new Error(error)); return; }
        this.cache.set(key, compressed);
        this.bytes += compressed.byteLength;
        while (this.bytes > 48 * 1024 * 1024 && this.cache.size > 1) {
          const oldest = this.cache.keys().next().value!;
          this.bytes -= this.cache.get(oldest)!.byteLength;
          this.cache.delete(oldest);
        }
        pending.resolve(compressed);
      });
      const failed = (e: Error) => {
        if (worker !== this.worker) return;
        this.worker = undefined;
        for (const job of this.pending.values()) job.reject(e);
        this.pending.clear();
      };
      worker.on('error', failed);
      worker.on('exit', () => failed(new Error('Map cook worker closed')));
    }
    let resolve!: Pending['resolve'], reject!: Pending['reject'];
    const promise = new Promise<Uint8Array>((ok, fail) => { resolve = ok; reject = fail; });
    this.pending.set(key, { promise, resolve, reject });
    this.worker.postMessage({ key, inputs: this.inputs.get(key) });
    return promise;
  }

  async serve(path: string, data: WorldData, req: IncomingMessage, res: ServerResponse): Promise<boolean> {
    if (this.world && this.world !== data.world) this.close();
    const prefix = '/world/' + (data.worldPath ?? '') + 'render-v1/';
    if (!data.world || !path.startsWith(prefix)) return false;
    if (this.world !== data.world) this.configure(data.world);
    const suffix = path.slice(prefix.length);
    if (suffix === 'index.json') {
      res.writeHead(200, { 'content-type': 'application/json', 'cache-control': 'no-store' }).end(req.method === 'HEAD' ? undefined : this.index);
      return true;
    }
    const [generation, name] = suffix.split('/');
    const key = name?.match(/^(\d+_\d+)\.bin$/)?.[1];
    if (generation !== this.generation || !key || !this.inputs.has(key)) { res.writeHead(404).end(); return true; }
    const gzip = /\bgzip\b/i.test(req.headers['accept-encoding'] ?? '');
    const packed = await this.get(key);
    const body = gzip ? packed : await decompress(packed);
    res.writeHead(200, { 'content-type': 'application/octet-stream', 'content-length': body.length,
      'cache-control': 'private, max-age=31536000, immutable', vary: 'accept-encoding', ...(gzip ? { 'content-encoding': 'gzip' } : {}) });
    res.end(req.method === 'HEAD' ? undefined : body);
    return true;
  }

  close(): void {
    if (this.worker) void this.worker.terminate();
    this.worker = undefined;
    for (const job of this.pending.values()) job.reject(new Error('Map changed'));
    this.pending.clear(); this.cache.clear(); this.inputs.clear(); this.bytes = 0;
    this.world = undefined;
  }
}
