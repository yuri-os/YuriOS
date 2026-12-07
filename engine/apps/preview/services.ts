/**
 * Where this machine's generation services are. They differ per machine, so the settings live in
 * `.yuri3d/services.json`, which is not committed, or in the file `YURI3D_SERVICES` names.
 */
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { ComfyClient, comfyProvider, drawReference, type ComfyConfig } from '@yuri3d/adapter-generator-comfyui';
import { trellisProvider, type TrellisConfig } from '@yuri3d/adapter-generator-trellis';
import { proceduralProvider } from '@yuri3d/adapter-generator-procedural';
import type { GeneratorProvider } from '@yuri3d/asset-pipeline';

export interface ServicesFile {
  comfyui?: ComfyConfig;
  trellis?: TrellisConfig;
}

const DEFAULT_COMFY: ComfyConfig = { url: 'http://127.0.0.1:8188' };

export async function readServices(file = process.env['YURI3D_SERVICES'] ?? resolve('.yuri3d/services.json')): Promise<ServicesFile> {
  let text: string;
  try {
    text = await readFile(file, 'utf8');
  } catch {
    return {};
  }
  try {
    return JSON.parse(text) as ServicesFile;
  } catch (error) {
    throw new Error(`${file} is not valid JSON: ${(error as Error).message}`);
  }
}

/**
 * Every provider, whether or not its service is running. One that is not set up or not running
 * fails its jobs with GENERATOR_UNAVAILABLE, which says what to do, rather than being missing.
 */
export function providersFor(services: ServicesFile): GeneratorProvider[] {
  const comfy = services.comfyui ?? DEFAULT_COMFY;
  const client = new ComfyClient(comfy);
  return [
    proceduralProvider,
    comfyProvider(comfy),
    trellisProvider(services.trellis ?? null, {
      picture: (prompt, seed, context) => drawReference(client, comfy, prompt, seed, context),
      // Both want most of the GPU, and jobs run one at a time, so ComfyUI gives it back first.
      beforeRun: () => client.free(),
    }),
  ];
}
