/// <reference lib="webworker" />
import type { WorldChunk } from '@yuri3d/schema';
import type { WorldModel } from '@yuri3d/world';
import { decodeRegion } from './region.ts';
import { build, modelOf, type BuildRequest, type WorldFiles } from './builder.ts';

/** Builds a world's meshes away from the page, which only uploads them. */
let world: WorldModel | null = null;

self.onmessage = (event: MessageEvent<{ type: 'init'; files: WorldFiles } | { type: 'install'; chunk: WorldChunk } | { id: number; type: 'decode'; buffer: ArrayBuffer } | { id: number; request: BuildRequest }>) => {
  const message = event.data;
  if (!('id' in message)) {
    if (message.type === 'install') world?.installCookedChunk(message.chunk);
    else world = modelOf(message.files);
    return;
  }
  try {
    if ('buffer' in message) {
      (self as unknown as Worker).postMessage({ id: message.id, result: decodeRegion(message.buffer) }, [message.buffer]);
      return;
    }
    if (!world) throw new Error('The world worker has no world yet');
    const { result, transfer } = build(world, message.request);
    (self as unknown as Worker).postMessage({ id: message.id, result }, transfer);
  } catch (error) {
    (self as unknown as Worker).postMessage({ id: message.id, error: String(error) });
  }
};
