import { spawn } from 'node:child_process';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { readFileSync } from 'node:fs';
import { freemem, tmpdir } from 'node:os';
import { isAbsolute, join, resolve } from 'node:path';
import { createInterface } from 'node:readline';
import { GeneratorError, type GeneratorContext, type GeneratorOutput, type GeneratorProvider } from '@yuri3d/asset-pipeline';
import { Type, validate, type AssetLicense, type GenerationRequest } from '@yuri3d/schema';

/**
 * Makes a textured model from one picture with Microsoft TRELLIS (MIT), by running a Python worker
 * as a child process. Given a prompt and no picture, it asks `picture` to draw one first.
 */

export interface TrellisConfig {
  /** The worker script, `tools/generators/trellis-worker.py` in this repository. */
  worker: string;
  /** The Python with TRELLIS installed, or a command that runs it. */
  python?: string;
  /** A shell script to source first, such as one that activates a conda environment. */
  setup?: string;
  /** System memory the run needs free, in GB. */
  minFreeMemoryGb?: number;
  /** Most faces in the result (kept below the 20k prop budget). */
  faces?: number;
  /** Baked PBR texture resolution (pixels). */
  textureSize?: number;
  /** Hugging Face model ID. */
  model?: string;
}

/** Microsoft TRELLIS is MIT-licensed with no territorial restrictions. */
export const TRELLIS_LICENSE: AssetLicense = {
  name: 'MIT License',
  url: 'https://github.com/microsoft/TRELLIS/blob/main/LICENSE',
  credit: 'Generated with Microsoft TRELLIS (MIT License).',
  status: 'terms',
  allowRedistribution: true,
  allowCommercial: true,
  allowViolent: true,
};

const DEFAULTS = {
  python: 'python',
  minFreeMemoryGb: 10,
  faces: 16_000,
  textureSize: 1024,
  model: 'microsoft/TRELLIS-image-large',
};
const KILL_GRACE_MS = 5000;
const ERROR_TAIL = 2000;

const Params = Type.Object({
  faces: Type.Optional(Type.Integer({ minimum: 500, maximum: 19_500 })),
  textureSize: Type.Optional(Type.Integer({ minimum: 256, maximum: 2048 })),
}, { additionalProperties: false });

/**
 * Says outright that a GLB's materials are not metal. Exporters that omit `metallicFactor` default
 * to 1.0 in glTF 2.0, which draws painted furniture nearly black under PBR lighting.
 */
export function nonMetallic(glb: Uint8Array): Uint8Array {
  const view = new DataView(glb.buffer, glb.byteOffset, glb.byteLength);
  if (view.getUint32(0, true) !== 0x46546c67 || view.getUint32(16, true) !== 0x4e4f534a) throw new GeneratorError('GENERATION_FAILED', 'The worker did not write a GLB');
  const length = view.getUint32(12, true);
  const json = JSON.parse(new TextDecoder().decode(glb.subarray(20, 20 + length))) as { materials?: { pbrMetallicRoughness?: { metallicFactor?: number } }[] };
  let changed = false;
  for (const material of json.materials ?? []) {
    const pbr = (material.pbrMetallicRoughness ??= {});
    if (pbr.metallicFactor === undefined) {
      pbr.metallicFactor = 0;
      changed = true;
    }
  }
  if (!changed) return glb;
  const text = new TextEncoder().encode(JSON.stringify(json));
  const padded = new Uint8Array((text.byteLength + 3) & ~3).fill(0x20);
  padded.set(text);
  const rest = glb.subarray(20 + length);
  const out = new Uint8Array(20 + padded.byteLength + rest.byteLength);
  out.set(glb.subarray(0, 12));
  const outView = new DataView(out.buffer);
  outView.setUint32(8, out.byteLength, true);
  outView.setUint32(12, padded.byteLength, true);
  outView.setUint32(16, 0x4e4f534a, true);
  out.set(padded, 20);
  out.set(rest, 20 + padded.byteLength);
  return out;
}

/** Memory the system could give a new program now, in GB. */
export function availableMemoryGb(): number {
  try {
    const line = /^MemAvailable:\s+(\d+) kB/m.exec(readFileSync('/proc/meminfo', 'utf8'));
    if (line) return Number(line[1]) / 1024 / 1024;
  } catch {
    // Not Linux.
  }
  return freemem() / 1024 ** 3;
}

export interface TrellisOptions {
  /** Draws a reference picture for a prompt, such as with ComfyUI. */
  picture?: (prompt: string, seed: number, context: Pick<GeneratorContext, 'signal' | 'progress'>) => Promise<Uint8Array>;
  /** Runs before the worker, such as to make ComfyUI or the LLM give back the GPU. */
  beforeRun?: () => Promise<void>;
  /** Replaceable so that tests can pretend memory is short. */
  memoryGb?: () => number;
}

/** The `trellis` provider. Without a config it is listed, and says how to set it up when asked to work. */
export function trellisProvider(config: TrellisConfig | null, options: TrellisOptions = {}): GeneratorProvider {
  const settings = { ...DEFAULTS, ...config };
  return {
    id: 'trellis',
    version: `1-${settings.faces}f-${settings.textureSize}px`,
    categories: ['prop'],
    timeoutMs: 30 * 60 * 1000,
    async generate(request: GenerationRequest, context: GeneratorContext): Promise<GeneratorOutput> {
      if (!config) throw new GeneratorError('GENERATOR_UNAVAILABLE', 'TRELLIS is not set up: add "trellis" to .yuri3d/services.json');
      const checked = validate(Params, request.params ?? {});
      if (!checked.ok) throw new GeneratorError('BAD_PARAMS', `The trellis provider takes { faces?, textureSize? }: ${checked.errors.join('; ')}`);
      const seed = request.seed ?? 1;
      const reference = request.references?.[0];
      const drawShare = reference ? 0 : 0.2;
      let image: Uint8Array;
      if (reference) {
        image = await context.reference(reference);
      } else if (request.prompt?.trim() && options.picture) {
        image = await options.picture(request.prompt, seed, { signal: context.signal, progress: (fraction, stage) => context.progress(fraction * drawShare, stage && `picture: ${stage}`) });
      } else {
        throw new GeneratorError('BAD_PARAMS', 'The trellis provider needs a reference picture, or a prompt and a picture service to draw one');
      }
      if (context.signal.aborted) throw new GeneratorError('CANCELLED', 'Cancelled');

      context.progress(drawShare, 'freeing the GPU');
      await options.beforeRun?.();
      const free = (options.memoryGb ?? availableMemoryGb)();
      if (free < settings.minFreeMemoryGb) {
        throw new GeneratorError('GENERATOR_UNAVAILABLE', `TRELLIS needs about ${settings.minFreeMemoryGb} GB of free memory, and ${free.toFixed(1)} GB is free. Close large programs, such as a web browser, and try again`);
      }

      const dir = await mkdtemp(join(tmpdir(), 'yuri3d-trellis-'));
      try {
        const input = join(dir, 'reference.png');
        const output = join(dir, 'model.glb');
        await writeFile(input, image);
        const faces = checked.value.faces ?? settings.faces;
        const textureSize = checked.value.textureSize ?? settings.textureSize;
        const args = [
          resolve(config.worker),
          '--image', input,
          '--output', output,
          '--model', settings.model,
          '--faces', String(faces),
          '--texture-size', String(textureSize),
          '--seed', String(seed),
        ];
        await runWorker(settings.python, args, config.setup, context.signal, (fraction, stage) => context.progress(drawShare + (1 - drawShare) * fraction, stage));
        return {
          bytes: nonMetallic(new Uint8Array(await readFile(output))),
          seed,
          model: settings.model,
          workflow: `trellis image-to-3d, ${faces} target faces, ${textureSize}px texture`,
          license: TRELLIS_LICENSE,
        };
      } finally {
        await rm(dir, { recursive: true, force: true });
      }
    },
  };
}

/** Runs the worker and follows its JSON lines. Aborting stops its whole process group. */
function runWorker(python: string, args: string[], setup: string | undefined, signal: AbortSignal, progress: (fraction: number, stage: string) => void): Promise<void> {
  return new Promise((done, fail) => {
    if (setup && !isAbsolute(setup)) {
      fail(new GeneratorError('GENERATOR_UNAVAILABLE', `TRELLIS setup script must be an absolute path: ${setup}`));
      return;
    }
    const [command, argv] = setup
      ? ['bash', ['-c', 'source "$0" >/dev/null 2>&1 && exec "$@"', setup, python, ...args]]
      : [python, args];
    const child = spawn(command, argv as string[], { detached: true, stdio: ['ignore', 'pipe', 'pipe'] });
    let finished = false;
    let reported: GeneratorError | null = null;
    let stderr = '';
    const stop = () => {
      if (finished || child.pid === undefined) return;
      try {
        process.kill(-child.pid, 'SIGTERM');
      } catch {
        // Already gone.
      }
      setTimeout(() => {
        if (!finished && child.pid !== undefined) {
          try {
            process.kill(-child.pid, 'SIGKILL');
          } catch {
            // Already gone.
          }
        }
      }, KILL_GRACE_MS).unref();
    };
    signal.addEventListener('abort', stop, { once: true });
    child.stderr.on('data', (chunk: Buffer) => {
      stderr = (stderr + chunk.toString('utf8')).slice(-ERROR_TAIL);
    });
    createInterface({ input: child.stdout }).on('line', (line) => {
      let message: { stage?: string; progress?: number; error?: { code?: string; message?: string } };
      try {
        message = JSON.parse(line);
      } catch {
        return; // a library writing to stdout
      }
      if (message.error) reported = new GeneratorError(message.error.code ?? 'GENERATION_FAILED', message.error.message ?? 'The worker failed');
      else if (typeof message.progress === 'number') progress(message.progress, message.stage ?? 'working');
    });
    child.on('error', (error) => {
      finished = true;
      signal.removeEventListener('abort', stop);
      fail(new GeneratorError('GENERATOR_UNAVAILABLE', `Could not start the TRELLIS worker with ${command}: ${error.message}`));
    });
    child.on('close', (code) => {
      finished = true;
      signal.removeEventListener('abort', stop);
      if (signal.aborted) fail(new GeneratorError('CANCELLED', 'Cancelled'));
      else if (code === 0) done();
      else fail(reported ?? new GeneratorError('GENERATION_FAILED', `The worker stopped with status ${code}: ${stderr.trim().split('\n').slice(-3).join(' ')}`));
    });
  });
}
