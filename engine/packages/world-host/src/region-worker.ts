import { createHash, randomUUID } from 'node:crypto';
import { mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { parentPort, workerData } from 'node:worker_threads';
import { gzipSync } from 'node:zlib';
import { createCooker, type CookGrids, type CookInput } from '@yuri3d/adapter-three/world/cook';

const { grids, directory, requireDisk } = workerData as { grids: CookGrids; directory: string; requireDisk: boolean };
const cook = createCooker(grids);
// Bump the recipe when mesh generation, vegetation or the binary representation changes.
const recipe = createHash('sha256').update('render-v1:1')
  .update(JSON.stringify([grids.file, grids.settings])).update(new Uint8Array(grids.heights.buffer, grids.heights.byteOffset, grids.heights.byteLength))
  .update(grids.land);

function packedRegion(key: string, inputs: CookInput[]): Uint8Array<ArrayBuffer> {
  const path = join(directory, key + '.bin');
  const signature = recipe.copy().update(JSON.stringify(inputs)).digest();
  try {
    const saved = readFileSync(path);
    if (saved.subarray(0, signature.length).equals(signature)) return Uint8Array.from(saved.subarray(signature.length));
  } catch {
    // A cache miss or a read-only installation can always cook from the source map.
  }
  const compressed = gzipSync(cook(inputs), { level: 3 });
  const temp = path + '.' + randomUUID() + '.tmp';
  try {
    mkdirSync(directory, { recursive: true });
    writeFileSync(temp, Buffer.concat([signature, compressed]));
    renameSync(temp, path);
  } catch (error) {
    try { rmSync(temp, { force: true }); } catch { /* A read-only cache is optional at runtime. */ }
    if (requireDisk) throw error;
  }
  return Uint8Array.from(compressed);
}

parentPort!.on('message', ({ key, inputs }: { key: string; inputs: CookInput[] }) => {
  try {
    const compressed = packedRegion(key, inputs);
    parentPort!.postMessage({ key, compressed }, [compressed.buffer]);
  } catch (error) {
    parentPort!.postMessage({ key, error: String(error) });
  }
});
