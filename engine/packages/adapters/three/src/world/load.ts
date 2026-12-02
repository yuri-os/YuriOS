import type { Welcome, WorldChunk } from '@yuri3d/schema';
import type { WorldFiles } from './builder.ts';
import { decodeRegion, regionKey, type RegionIndex, type CookedChunk, type CookedRegion } from './region.ts';

type MapDescription = NonNullable<Welcome['scene']['world']>;

export class Regions {
  readonly index: RegionIndex;
  private readonly folder: string;
  private pending = new Map<string, Promise<CookedRegion>>();
  private decoded = new Map<string, { region: CookedRegion; bytes: number }>();
  private bytes = 0;
  decode: (buffer: ArrayBuffer) => CookedRegion | Promise<CookedRegion> = decodeRegion;

  constructor(folder: string, index: RegionIndex) {
    this.folder = folder;
    this.index = index;
  }

  async chunk(cx: number, cz: number): Promise<{ chunk: CookedChunk; region: CookedRegion; key: string }> {
    const key = regionKey(cx, cz);
    let region = this.decoded.get(key)?.region;
    if (!region) {
      let job = this.pending.get(key);
      if (!job) {
        job = this.load(key).finally(() => this.pending.delete(key));
        this.pending.set(key, job);
      }
      region = await job;
    }
    const chunk = region.chunks.find(c => c.data.chunk[0] === cx && c.data.chunk[1] === cz);
    if (!chunk) throw new Error(`Region ${key} is missing chunk ${cx}_${cz}`);
    return { chunk, region, key };
  }

  private async load(key: string): Promise<CookedRegion> {
    const res = await fetch(`${this.folder}render-v1/${this.index.generation}/${key}.bin`);
    if (!res.ok) throw new Error(`Region ${key}: HTTP ${res.status}`);
    const buffer = await res.arrayBuffer();
    // The worker takes ownership of the buffer while parsing the footprint and attribute directory.
    const bytes = buffer.byteLength;
    const region = await this.decode(buffer);
    this.decoded.set(key, { region, bytes });
    this.bytes += bytes;
    while (this.bytes > 32 * 1024 * 1024 && this.decoded.size > 1) {
      const oldest = this.decoded.keys().next().value!;
      this.bytes -= this.decoded.get(oldest)!.bytes;
      this.decoded.delete(oldest);
    }
    return region;
  }
}

export async function fetchWorldFiles(assetBase: string, world: MapDescription): Promise<WorldFiles> {
  const folder = assetBase + world.base;
  const get = async (name: string) => {
    const res = await fetch(folder + name);
    if (!res.ok) throw new Error(`Could not load ${name}: HTTP ${res.status}`);
    return res;
  };
  const geography = async (): Promise<{ regions?: Regions; chunks: WorldChunk[] }> => {
    const res = await fetch(folder + 'render-v1/index.json').catch(() => null);
    // Static packages and older hosts may answer unknown paths with their index.html.
    const index: RegionIndex | null = res?.ok ? await res.json().catch(() => null) : null;
    if (index?.version === 1 && typeof index.generation === 'string' && Array.isArray(index.skyline)
      && Array.isArray(index.counts) && index.counts.length === world.data.chunks.length)
      return { regions: new Regions(folder, index), chunks: [] };
    const bundle = await fetch(folder + 'chunks.bundle.json').catch(() => null);
    const bundled = bundle?.ok ? await bundle.json().catch(() => null) : null;
    if (Array.isArray(bundled)) return { chunks: bundled };
    const chunks: WorldChunk[] = [];
    let next = 0;
    const load = async () => {
      while (next < world.data.chunks.length) {
        const i = next++;
        chunks[i] = await (await get(`chunks/${world.data.chunks[i]}.json`)).json();
      }
    };
    await Promise.all(Array.from({ length: Math.min(16, world.data.chunks.length) }, load));
    return { chunks };
  };
  const [terrain, landcover, map] = await Promise.all([
    get(world.data.terrain.file).then(r => r.arrayBuffer()), get(world.data.landcover.file).then(r => r.arrayBuffer()), geography(),
  ]);
  return { file: world.data, terrain: new Uint8Array(terrain), landcover: new Uint8Array(landcover), settings: world.settings, ...map };
}
