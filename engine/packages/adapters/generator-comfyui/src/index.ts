import { randomInt, randomUUID } from 'node:crypto';
import { GeneratorError, type GeneratorContext, type GeneratorOutput, type GeneratorProvider } from '@yuri3d/asset-pipeline';
import { decodePng, encodePng, quiltTileable, shrinkTo } from '@yuri3d/asset-pipeline/png';
import { Type, validate, type AssetLicense, type GenerationRequest } from '@yuri3d/schema';

/**
 * Makes pictures with a ComfyUI server: tileable textures for the material library, and reference
 * pictures for image-to-3D. ComfyUI is slow to start, so it runs as a service of its own and this
 * only talks to it over HTTP.
 */

export interface ComfyConfig {
  /** Where ComfyUI listens, such as `http://127.0.0.1:8188`. */
  url: string;
  /** The Qwen-Image diffusion model, as ComfyUI's GGUF loader names it. */
  unet?: string;
  /** A speed-up LoRA, or null for none. */
  lora?: string | null;
  clip?: string;
  vae?: string;
  steps?: number;
  shift?: number;
  /** How often to ask whether a prompt has finished. */
  pollMs?: number;
}

export const QWEN_IMAGE_DEFAULTS = {
  unet: 'qwen-image-Q4_K_M.gguf',
  lora: 'Qwen-Image-Lightning-8steps-V1.0.safetensors',
  clip: 'qwen_2.5_vl_7b_fp8_scaled.safetensors',
  vae: 'qwen_image_vae.safetensors',
  steps: 8,
  shift: 3.1,
} as const;

/** Qwen-Image's weights are under Apache-2.0, which puts no conditions on what it makes. */
export const QWEN_IMAGE_LICENSE: AssetLicense = {
  name: 'Made with Qwen-Image (Apache-2.0)',
  url: 'https://huggingface.co/Qwen/Qwen-Image',
  status: 'open',
  allowRedistribution: true,
  allowCommercial: true,
  allowViolent: null,
};

const unavailable = (message: string) => new GeneratorError('GENERATOR_UNAVAILABLE', message);

/** A prompt and its ComfyUI graph, in ComfyUI's API format. */
export function qwenImageWorkflow(prompt: string, seed: number, size: number, config: Omit<ComfyConfig, 'url'> = {}): Record<string, { class_type: string; inputs: Record<string, unknown> }> {
  const settings = { ...QWEN_IMAGE_DEFAULTS, ...config };
  const model: [string, number] = settings.lora ? ['2', 0] : ['1', 0];
  return {
    '1': { class_type: 'UnetLoaderGGUF', inputs: { unet_name: settings.unet } },
    ...(settings.lora ? { '2': { class_type: 'LoraLoaderModelOnly', inputs: { model: ['1', 0], lora_name: settings.lora, strength_model: 1 } } } : {}),
    '3': { class_type: 'ModelSamplingAuraFlow', inputs: { model, shift: settings.shift } },
    '4': { class_type: 'CLIPLoader', inputs: { clip_name: settings.clip, type: 'qwen_image' } },
    '5': { class_type: 'VAELoader', inputs: { vae_name: settings.vae } },
    '6': { class_type: 'CLIPTextEncode', inputs: { clip: ['4', 0], text: prompt } },
    '7': { class_type: 'CLIPTextEncode', inputs: { clip: ['4', 0], text: '' } },
    '8': { class_type: 'EmptySD3LatentImage', inputs: { width: size, height: size, batch_size: 1 } },
    '9': { class_type: 'KSampler', inputs: { model: ['3', 0], positive: ['6', 0], negative: ['7', 0], latent_image: ['8', 0], seed, steps: settings.steps, cfg: 1, sampler_name: 'euler', scheduler: 'simple', denoise: 1 } },
    '10': { class_type: 'VAEDecode', inputs: { samples: ['9', 0], vae: ['5', 0] } },
    '11': { class_type: 'SaveImage', inputs: { images: ['10', 0], filename_prefix: 'yuri3d/generated' } },
  };
}

/** What each node of the graph above is doing, for people watching. */
const STAGES: Record<string, string> = { '1': 'loading the model', '2': 'loading the model', '4': 'loading the text model', '6': 'reading the prompt', '9': 'drawing', '10': 'decoding' };

type History = Record<string, { status?: { status_str?: string; completed?: boolean; messages?: [string, Record<string, unknown>][] }; outputs?: Record<string, { images?: { filename: string; subfolder: string; type: string }[] }> }>;

export class ComfyClient {
  readonly url: string;
  private readonly pollMs: number;

  constructor(config: Pick<ComfyConfig, 'url' | 'pollMs'>) {
    this.url = config.url.replace(/\/+$/, '');
    this.pollMs = config.pollMs ?? 1000;
  }

  private async call(path: string, init: RequestInit = {}): Promise<Response> {
    try {
      return await fetch(`${this.url}${path}`, init);
    } catch (error) {
      if ((error as Error).name === 'AbortError') throw error;
      throw unavailable(`ComfyUI is not running at ${this.url}. Start it, or set comfyui.url in .yuri3d/services.json`);
    }
  }

  private post(path: string, body: unknown, signal?: AbortSignal): Promise<Response> {
    return this.call(path, { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body), ...(signal ? { signal } : {}) });
  }

  /** Throws GENERATOR_UNAVAILABLE unless ComfyUI answers. */
  async check(signal?: AbortSignal): Promise<void> {
    const response = await this.call('/system_stats', signal ? { signal } : {});
    if (!response.ok) throw unavailable(`ComfyUI at ${this.url} answered ${response.status}`);
  }

  /** Unloads models and frees memory, so another GPU program can use it. */
  async free(): Promise<void> {
    await this.post('/free', { unload_models: true, free_memory: true }).catch(() => undefined);
  }

  /** Runs a graph and returns the first picture it saves. Stops ComfyUI's work if `signal` aborts. */
  async run(workflow: Record<string, unknown>, signal: AbortSignal, progress: (fraction: number, stage: string) => void): Promise<Uint8Array> {
    const clientId = randomUUID();
    const socket = this.watch(clientId, progress);
    try {
      // The ID is chosen here, and the request is not aborted halfway, so a cancel can always name it.
      const asked = randomUUID();
      const submitted = await this.post('/prompt', { prompt: workflow, client_id: clientId, prompt_id: asked });
      const body = await submitted.json().catch(() => ({})) as { prompt_id?: string; error?: { type?: string; message?: string }; node_errors?: Record<string, { errors?: { message?: string; details?: string }[] }> };
      if (!submitted.ok || !body.prompt_id) throw refusal(body);
      const promptId = body.prompt_id;
      const stop = () => {
        void this.post('/queue', { delete: [promptId] }).catch(() => undefined);
        void this.post('/interrupt', { prompt_id: promptId }).catch(() => undefined);
      };
      // A cancel while the prompt was being sent still has to reach ComfyUI.
      if (signal.aborted) stop();
      else signal.addEventListener('abort', stop, { once: true });
      try {
        for (;;) {
          if (signal.aborted) throw new GeneratorError('CANCELLED', 'The picture was cancelled');
          const history = await (await this.call(`/history/${promptId}`, { signal })).json() as History;
          const entry = history[promptId];
          const state = entry?.status?.status_str;
          if (state === 'error') {
            const failure = entry!.status!.messages?.find(([kind]) => kind === 'execution_error')?.[1];
            throw new GeneratorError('GENERATION_FAILED', `ComfyUI failed: ${String(failure?.['exception_message'] ?? 'no reason given').trim()}`);
          }
          if (entry && (state === 'success' || entry.status?.completed)) {
            const image = Object.values(entry.outputs ?? {}).flatMap((output) => output.images ?? [])[0];
            if (!image) throw new GeneratorError('GENERATION_FAILED', 'ComfyUI finished without saving a picture');
            const query = new URLSearchParams({ filename: image.filename, subfolder: image.subfolder, type: image.type });
            const file = await this.call(`/view?${query}`, { signal });
            if (!file.ok) throw new GeneratorError('GENERATION_FAILED', `Could not fetch the picture from ComfyUI: ${file.status}`);
            return new Uint8Array(await file.arrayBuffer());
          }
          await new Promise((done) => setTimeout(done, this.pollMs));
        }
      } finally {
        signal.removeEventListener('abort', stop);
      }
    } finally {
      socket?.close();
    }
  }

  /** Step-by-step progress comes only over ComfyUI's socket. Without it, progress is coarser. */
  private watch(clientId: string, progress: (fraction: number, stage: string) => void): WebSocket | null {
    if (typeof WebSocket === 'undefined') return null;
    let socket: WebSocket;
    try {
      socket = new WebSocket(`${this.url.replace(/^http/, 'ws')}/ws?clientId=${clientId}`);
    } catch {
      return null;
    }
    socket.addEventListener('error', () => undefined);
    socket.addEventListener('message', (event) => {
      if (typeof event.data !== 'string') return; // previews
      try {
        const message = JSON.parse(event.data) as { type: string; data: { node?: string | null; value?: number; max?: number } };
        if (message.type === 'executing' && message.data.node) {
          const stage = STAGES[message.data.node];
          if (stage) progress(message.data.node === '9' ? 0.3 : message.data.node === '10' ? 0.95 : 0.1, stage);
        } else if (message.type === 'progress' && message.data.max) {
          progress(0.3 + 0.65 * ((message.data.value ?? 0) / message.data.max), 'drawing');
        }
      } catch {
        // Not ours to understand.
      }
    });
    return socket;
  }
}

/** Says why ComfyUI refused a graph. A missing model or node is something to install, not a failed job. */
function refusal(body: { error?: { type?: string; message?: string }; node_errors?: Record<string, { errors?: { message?: string; details?: string }[] }> }): GeneratorError {
  const details = Object.values(body.node_errors ?? {}).flatMap((node) => node.errors ?? []).map((error) => `${error.message ?? ''} ${error.details ?? ''}`.trim());
  const message = [body.error?.message, ...details].filter(Boolean).join('; ') || 'no reason given';
  const missing = /not in list|does not exist|missing_node_type/i.test(`${message} ${body.error?.type ?? ''}`);
  return missing
    ? unavailable(`ComfyUI is missing a model or node this needs: ${message}`)
    : new GeneratorError('BAD_WORKFLOW', `ComfyUI refused the request: ${message}`);
}

/** Asks for something that covers a surface and repeats. The picture is made to tile afterwards. */
export const texturePrompt = (prompt: string) =>
  `${prompt}. A seamless tileable surface texture seen straight on, filling the whole frame edge to edge, evenly and softly lit, no shadows, no perspective, no objects, no text.`;

/** Asks for a picture image-to-3D reads well: one whole object, on white, from a little above. */
export const referencePrompt = (prompt: string) =>
  `${prompt}. A single object, product photo, three-quarter front view from slightly above, the whole object visible and centred, isolated on a plain pure white background, soft even studio lighting, no other objects, no shadows on the background.`;

const Params = Type.Object({
  /** The width and height of the result. A texture is drawn at 1024 and shrunk to this. */
  size: Type.Optional(Type.Union([Type.Literal(256), Type.Literal(512), Type.Literal(1024)])),
  /** Sends the prompt exactly as written, without the engine's words about framing. */
  raw: Type.Optional(Type.Boolean()),
}, { additionalProperties: false });

const DRAW_SIZE = 1024;

/** Draws a reference picture for a prompt. Used by image-to-3D, which has no prompt of its own. */
export async function drawReference(client: ComfyClient, config: ComfyConfig, prompt: string, seed: number, context: Pick<GeneratorContext, 'signal' | 'progress'>): Promise<Uint8Array> {
  await client.check(context.signal);
  const png = await client.run(qwenImageWorkflow(referencePrompt(prompt), seed, DRAW_SIZE, config), context.signal, context.progress);
  return encodePng(decodePng(png));
}

/** The `comfyui` provider: textures that tile, and plain pictures, from a prompt. */
export function comfyProvider(config: ComfyConfig): GeneratorProvider {
  const client = new ComfyClient(config);
  const settings = { ...QWEN_IMAGE_DEFAULTS, ...config };
  return {
    id: 'comfyui',
    version: `1-${settings.unet}${settings.lora ? `+${settings.lora}` : ''}`,
    categories: ['texture', 'image'],
    // The first picture after ComfyUI starts also loads the model, which takes minutes from a slow disk.
    timeoutMs: 20 * 60 * 1000,
    async generate(request: GenerationRequest, context: GeneratorContext): Promise<GeneratorOutput> {
      const checked = validate(Params, request.params ?? {});
      if (!checked.ok) throw new GeneratorError('BAD_PARAMS', `The comfyui provider takes { size?: 256 | 512 | 1024, raw?: boolean }: ${checked.errors.join('; ')}`);
      if (!request.prompt?.trim()) throw new GeneratorError('BAD_PARAMS', 'The comfyui provider needs a prompt');
      const seed = request.seed ?? randomInt(0, 2 ** 31);
      const texture = request.category === 'texture';
      const prompt = checked.value.raw ? request.prompt : texture ? texturePrompt(request.prompt) : referencePrompt(request.prompt);
      await client.check(context.signal);
      context.progress(0.02, 'waiting for ComfyUI');
      const png = await client.run(qwenImageWorkflow(prompt, seed, DRAW_SIZE, config), context.signal, context.progress);
      // Decoded and written again, which also drops the graph ComfyUI stores inside its PNGs.
      let image = decodePng(png);
      // A texture's edges are cut together along the seams where they match, so nothing near them is doubled.
      image = texture ? quiltTileable(image, checked.value.size ?? 512) : shrinkTo(image, checked.value.size ?? DRAW_SIZE);
      return { bytes: encodePng(image), seed, model: settings.unet, workflow: `qwen-image ${settings.steps} steps${texture ? ', quilted to tile' : ''}`, license: QWEN_IMAGE_LICENSE };
    },
  };
}
