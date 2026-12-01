import { createServer, type Server } from 'node:http';
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterEach, describe, expect, it } from 'vitest';
import { comfyProvider, drawReference, ComfyClient } from '@yuri3d/adapter-generator-comfyui';
import { trellisProvider, nonMetallic, type TrellisOptions } from '@yuri3d/adapter-generator-trellis';
import { buildGlb, partsOf } from '@yuri3d/adapter-generator-procedural';
import type { AssetSource, GeneratorProvider } from '@yuri3d/asset-pipeline';
import { GenerationJobs } from '@yuri3d/asset-pipeline/jobs';
import { inspectGlb } from '@yuri3d/asset-pipeline';
import { decodePng, encodePng, type Rgba } from '@yuri3d/asset-pipeline/png';
import type { GenerationJob, GenerationRequest } from '@yuri3d/schema';

const cleanups: (() => Promise<void> | void)[] = [];
afterEach(async () => {
  for (const cleanup of cleanups.splice(0).reverse()) await cleanup();
});

const temp = async (prefix: string) => {
  const dir = await mkdtemp(join(tmpdir(), prefix));
  cleanups.push(() => rm(dir, { recursive: true, force: true }));
  return dir;
};

/** A picture whose left and right edges are as different as they can be. */
function ramp(size: number): Rgba {
  const data = new Uint8Array(size * size * 4);
  for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) data.set([Math.round((x / (size - 1)) * 255), 90, Math.round((y / (size - 1)) * 255), 255], (y * size + x) * 4);
  return { width: size, height: size, data };
}

interface FakeComfy {
  url: string;
  prompts: Record<string, { class_type: string; inputs: Record<string, unknown> }>[];
  calls: string[];
  mode: 'ok' | 'missing-model' | 'hang' | 'error';
}

/** Answers like ComfyUI's HTTP API, with a picture after two polls. */
async function fakeComfy(): Promise<FakeComfy> {
  const state: FakeComfy = { url: '', prompts: [], calls: [], mode: 'ok' };
  let polls = 0;
  const picture = encodePng(ramp(512));
  const server: Server = createServer((req, res) => {
    const chunks: Buffer[] = [];
    req.on('data', (chunk: Buffer) => chunks.push(chunk));
    req.on('end', () => {
      const path = (req.url ?? '').split('?')[0]!;
      state.calls.push(`${req.method} ${path}`);
      const json = (status: number, body: unknown) => {
        res.writeHead(status, { 'content-type': 'application/json' });
        res.end(JSON.stringify(body));
      };
      if (path === '/system_stats') return json(200, { system: {} });
      if (path === '/prompt') {
        if (state.mode === 'missing-model') return json(400, { error: { type: 'prompt_outputs_failed_validation', message: 'Prompt outputs failed validation' }, node_errors: { '1': { errors: [{ message: 'Value not in list', details: "unet_name: 'qwen-image-Q4_K_M.gguf' not in []" }] } } });
        state.prompts.push(JSON.parse(Buffer.concat(chunks).toString('utf8')).prompt);
        polls = 0;
        return json(200, { prompt_id: 'p1', number: 1 });
      }
      if (path === '/history/p1') {
        polls += 1;
        if (state.mode === 'hang' || polls < 2) return json(200, {});
        if (state.mode === 'error') return json(200, { p1: { status: { status_str: 'error', completed: false, messages: [['execution_error', { exception_message: 'CUDA out of memory' }]] } } });
        return json(200, { p1: { status: { status_str: 'success', completed: true }, outputs: { '11': { images: [{ filename: 'generated_00001_.png', subfolder: 'yuri3d', type: 'output' }] } } } });
      }
      if (path === '/view') {
        res.writeHead(200, { 'content-type': 'image/png' });
        return res.end(picture);
      }
      if (path === '/interrupt' || path === '/queue' || path === '/free') return json(200, {});
      json(404, {});
    });
  });
  await new Promise<void>((done) => server.listen(0, '127.0.0.1', done));
  cleanups.push(() => new Promise<void>((done) => server.close(() => done())));
  state.url = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
  return state;
}

async function jobsWith(providers: GeneratorProvider[]) {
  const dir = await temp('yuri3d-m5-jobs-');
  await mkdir(join(dir, 'assets'));
  await writeFile(join(dir, 'assets/sources.json'), '[]\n');
  await writeFile(join(dir, 'assets/manifest.json'), '{ "schemaVersion": 1, "assets": [] }\n');
  const jobs = new GenerationJobs({ projectDir: dir, providers });
  await jobs.start();
  cleanups.push(async () => {
    jobs.dispose();
    await jobs.whenIdle();
  });
  const finish = async (job: { id: string }): Promise<GenerationJob> => {
    await jobs.whenIdle();
    return jobs.status(job.id);
  };
  const sources = async () => JSON.parse(await readFile(join(dir, 'assets/sources.json'), 'utf8')) as AssetSource[];
  return { dir, jobs, finish, sources };
}

const until = async (what: string, test: () => boolean | Promise<boolean>, ms = 5000) => {
  const end = Date.now() + ms;
  while (!(await test())) {
    if (Date.now() > end) throw new Error(`Timed out waiting for ${what}`);
    await new Promise((done) => setTimeout(done, 10));
  }
};

const texture = (extra: Partial<GenerationRequest> = {}): GenerationRequest => ({ assetId: 'texture.red-brick', category: 'texture', provider: 'comfyui', prompt: 'red brick wall', seed: 4, ...extra });

describe('the ComfyUI provider', () => {
  it('makes a texture that tiles, and registers it as an image with its provenance and terms', async () => {
    const comfy = await fakeComfy();
    const { jobs, finish, sources } = await jobsWith([comfyProvider({ url: comfy.url, pollMs: 5 })]);
    const done = await finish(await jobs.submit(texture({ params: { size: 256 } })));
    expect(done).toMatchObject({ state: 'succeeded', result: { assetId: 'texture.red-brick', uri: expect.stringMatching(/^assets\/runtime\/generated\/texture\.red-brick\/[0-9a-f]{16}\.png$/) } });

    // The prompt went out wrapped in words about tiling, with the seed asked for.
    const graph = comfy.prompts[0]!;
    expect(String(graph['6']!.inputs['text'])).toMatch(/^red brick wall\. A seamless tileable/);
    expect(graph['9']!.inputs['seed']).toBe(4);

    const [source] = await sources();
    expect(source).toMatchObject({ kind: 'image', license: { status: 'open' }, provenance: { provider: 'comfyui', seed: 4, model: 'qwen-image-Q4_K_M.gguf' } });
    const image = decodePng(new Uint8Array(await readFile(join(jobs['projectDir' as never] as string, 'assets', source!.file))));
    expect([image.width, image.height]).toEqual([256, 256]);
    // The fake's picture runs from black on the left to red on the right. Now its edges meet.
    let gap = 0;
    for (let y = 0; y < image.height; y++) gap = Math.max(gap, Math.abs(image.data[y * image.width * 4]! - image.data[(y * image.width + image.width - 1) * 4]!));
    expect(gap).toBeLessThan(16);
  });

  it('says the service is unavailable when nothing is listening, without retrying', async () => {
    const { jobs, finish } = await jobsWith([comfyProvider({ url: 'http://127.0.0.1:9', pollMs: 5 })]);
    const done = await finish(await jobs.submit(texture()));
    expect(done).toMatchObject({ state: 'failed', attempts: 1, error: { code: 'GENERATOR_UNAVAILABLE', message: expect.stringMatching(/ComfyUI is not running at http:\/\/127\.0\.0\.1:9/) } });
  });

  it('says the service is unavailable when it lacks the model, and reports a failed run as failed', async () => {
    const comfy = await fakeComfy();
    const { jobs, finish } = await jobsWith([comfyProvider({ url: comfy.url, pollMs: 5 })]);
    comfy.mode = 'missing-model';
    expect(await finish(await jobs.submit(texture()))).toMatchObject({ state: 'failed', error: { code: 'GENERATOR_UNAVAILABLE', message: expect.stringMatching(/missing a model.*not in list/i) } });
    comfy.mode = 'error';
    expect(await finish(await jobs.submit(texture({ seed: 5 })))).toMatchObject({ state: 'failed', error: { code: 'GENERATION_FAILED', message: expect.stringMatching(/CUDA out of memory/) } });
  });

  it('stops ComfyUI\'s work when the job is cancelled', async () => {
    const comfy = await fakeComfy();
    comfy.mode = 'hang';
    const { jobs, finish } = await jobsWith([comfyProvider({ url: comfy.url, pollMs: 5 })]);
    const job = await jobs.submit(texture());
    await until('the prompt', () => comfy.prompts.length === 1);
    await jobs.cancel(job.id);
    expect((await finish(job)).state).toBe('cancelled');
    await until('the interrupt', () => comfy.calls.includes('POST /interrupt') && comfy.calls.includes('POST /queue'));
  });

  it('refuses a prop, which it cannot make', async () => {
    const comfy = await fakeComfy();
    const { jobs } = await jobsWith([comfyProvider({ url: comfy.url })]);
    await expect(jobs.submit(texture({ category: 'prop' }))).rejects.toMatchObject({ code: 'WRONG_CATEGORY' });
  });
});

/** A worker that behaves like the TRELLIS one, told what to do by environment variables. */
const FAKE_WORKER = `
import { copyFileSync, writeFileSync } from 'node:fs';
const args = process.argv.slice(2);
const get = (name) => args[args.indexOf(name) + 1];
const mode = process.env.YURI3D_FAKE_MODE ?? 'ok';
writeFileSync(process.env.YURI3D_FAKE_SEEN, JSON.stringify({ args, pid: process.pid }));
copyFileSync(get('--image'), process.env.YURI3D_FAKE_SEEN + '.png');
console.log('a library talking to stdout');
console.log(JSON.stringify({ stage: 'shape', progress: 0.2 }));
if (mode === 'fail') {
  console.log(JSON.stringify({ error: { code: 'GENERATION_FAILED', message: 'RuntimeError: out of memory' } }));
  process.exit(1);
}
if (mode === 'hang') {
  console.log(JSON.stringify({ stage: 'paint', progress: 0.5 }));
  setInterval(() => {}, 1000);
} else {
  copyFileSync(process.env.YURI3D_FAKE_GLB, get('--output'));
  console.log(JSON.stringify({ done: get('--output'), faces: 12, seconds: 0.1 }));
}
`;

async function fakeTrellis(mode: 'ok' | 'fail' | 'hang', options: TrellisOptions = {}) {
  const dir = await temp('yuri3d-m5-worker-');
  const worker = join(dir, 'worker.mjs');
  await writeFile(worker, FAKE_WORKER);
  const glb = join(dir, 'model.glb');
  await writeFile(glb, buildGlb(partsOf({ parts: [{ shape: 'box', size: [1, 1, 1], color: '#aa3322', position: [0, 0.5, 0] }] }), 'fake'));
  const seen = join(dir, 'seen.json');
  const before = { mode: process.env['YURI3D_FAKE_MODE'], glb: process.env['YURI3D_FAKE_GLB'], seen: process.env['YURI3D_FAKE_SEEN'] };
  Object.assign(process.env, { YURI3D_FAKE_MODE: mode, YURI3D_FAKE_GLB: glb, YURI3D_FAKE_SEEN: seen });
  cleanups.push(() => {
    for (const [key, value] of [['YURI3D_FAKE_MODE', before.mode], ['YURI3D_FAKE_GLB', before.glb], ['YURI3D_FAKE_SEEN', before.seen]] as const) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  });
  const calls = { pictures: 0, freed: 0 };
  const provider = trellisProvider({ worker, python: process.execPath, faces: 12_000 }, {
    picture: async (_prompt, _seed, context) => {
      calls.pictures += 1;
      context.progress(0.5, 'drawing');
      return encodePng(ramp(32));
    },
    beforeRun: async () => {
      calls.freed += 1;
    },
    memoryGb: () => 20,
    ...options,
  });
  return { provider, calls, seen: async () => JSON.parse(await readFile(seen, 'utf8')) as { args: string[]; pid: number }, seenImage: () => readFile(`${seen}.png`) };
}

const prop = (extra: Partial<GenerationRequest> = {}): GenerationRequest => ({ assetId: 'prop.bed', category: 'prop', provider: 'trellis', prompt: 'a double bed', seed: 2, ...extra });

describe('the TRELLIS provider', () => {
  it('draws a picture for a prompt, frees the GPU, and registers the model under its MIT licence', async () => {
    const fake = await fakeTrellis('ok');
    const { jobs, finish, sources } = await jobsWith([fake.provider]);
    const done = await finish(await jobs.submit(prop()));
    expect(done).toMatchObject({ state: 'succeeded', result: { metrics: { triangles: 12 } } });
    expect(fake.calls).toEqual({ pictures: 1, freed: 1 });
    expect((await fake.seen()).args).toEqual(expect.arrayContaining(['--faces', '12000', '--seed', '2']));
    const [source] = await sources();
    expect(source).toMatchObject({ kind: 'glb', license: { name: 'MIT License', status: 'terms', allowRedistribution: true, allowCommercial: true }, provenance: { provider: 'trellis', model: 'microsoft/TRELLIS-image-large' } });
    expect(source!.license!.credit).toMatch(/TRELLIS/);
  });

  it('works from a reference picture already in the project, without drawing one', async () => {
    const comfy = await fakeComfy();
    const fake = await fakeTrellis('ok');
    const { jobs, finish } = await jobsWith([comfyProvider({ url: comfy.url, pollMs: 5 }), fake.provider]);
    const picture = await finish(await jobs.submit({ assetId: 'reference.bed', category: 'image', provider: 'comfyui', prompt: 'a double bed', seed: 1 }));
    expect(picture.state).toBe('succeeded');
    expect(String(comfy.prompts[0]!['6']!.inputs['text'])).toMatch(/plain pure white background/);
    const done = await finish(await jobs.submit(prop({ prompt: undefined, references: [picture.result!.sha256] })));
    expect(done.state).toBe('succeeded');
    expect(fake.calls.pictures).toBe(0);
    expect(Buffer.from(await fake.seenImage()).equals(await readFile(join(jobs['projectDir' as never] as string, 'assets', picture.result!.file)))).toBe(true);
    await expect(jobs.submit(prop({ references: ['f'.repeat(64)] }))).rejects.toMatchObject({ code: 'UNKNOWN_REFERENCE' });
  });

  it('marks a material that does not say otherwise as not metal, keeping the rest of the file', () => {
    const glb = buildGlb(partsOf({ parts: [{ shape: 'box', size: [1, 1, 1], color: '#aa3322', position: [0, 0.5, 0] }] }), 'fake');
    // Remove what the procedural writer states, as some glTF exporters do.
    const length = new DataView(glb.buffer).getUint32(12, true);
    const json = JSON.parse(new TextDecoder().decode(glb.subarray(20, 20 + length)));
    delete json.materials[0].pbrMetallicRoughness.metallicFactor;
    const text = new TextEncoder().encode(JSON.stringify(json).padEnd(length, ' '));
    const unstated = new Uint8Array(glb);
    unstated.set(text, 20);
    const fixed = nonMetallic(unstated);
    const fixedLength = new DataView(fixed.buffer).getUint32(12, true);
    expect(JSON.parse(new TextDecoder().decode(fixed.subarray(20, 20 + fixedLength))).materials[0].pbrMetallicRoughness).toMatchObject({ metallicFactor: 0 });
    expect(inspectGlb(fixed).metrics).toEqual(inspectGlb(glb).metrics);
    expect(nonMetallic(fixed)).toBe(fixed);
  });

  it('passes on the worker\'s own error', async () => {
    const fake = await fakeTrellis('fail');
    const { jobs, finish } = await jobsWith([fake.provider]);
    expect(await finish(await jobs.submit(prop()))).toMatchObject({ state: 'failed', error: { code: 'GENERATION_FAILED', message: 'RuntimeError: out of memory' } });
  });

  it('refuses to start when memory is short, or when it is not set up', async () => {
    const short = await fakeTrellis('ok', { memoryGb: () => 6.2 });
    const { jobs, finish } = await jobsWith([short.provider]);
    expect(await finish(await jobs.submit(prop()))).toMatchObject({ state: 'failed', attempts: 1, error: { code: 'GENERATOR_UNAVAILABLE', message: expect.stringMatching(/needs about 10 GB of free memory, and 6\.2 GB is free/) } });

    const unset = await jobsWith([trellisProvider(null)]);
    expect(await unset.finish(await unset.jobs.submit(prop()))).toMatchObject({ state: 'failed', error: { code: 'GENERATOR_UNAVAILABLE', message: expect.stringMatching(/services\.json/) } });
  });

  it('reports its stage, and stops the worker process when cancelled', async () => {
    const fake = await fakeTrellis('hang');
    const { jobs, finish } = await jobsWith([fake.provider]);
    const job = await jobs.submit(prop());
    await until('the paint stage', () => jobs.status(job.id).stage === 'paint');
    expect(jobs.status(job.id).progress).toBeCloseTo(0.2 + 0.8 * 0.5, 5);
    const { pid } = await fake.seen();
    await jobs.cancel(job.id);
    expect((await finish(job)).state).toBe('cancelled');
    await until('the worker to stop', () => {
      try {
        process.kill(pid, 0);
        return false;
      } catch {
        return true;
      }
    });
  });
});

describe('timeouts', () => {
  it('uses the provider\'s own limit when the request sets none', async () => {
    const slow: GeneratorProvider = { id: 'slow', version: '1', timeoutMs: 40, generate: () => new Promise(() => {}) };
    const { jobs, finish } = await jobsWith([slow]);
    const done = await finish(await jobs.submit({ assetId: 'prop.slow', category: 'prop', provider: 'slow', maxAttempts: 1 }));
    expect(done).toMatchObject({ state: 'failed', error: { code: 'TIMEOUT', message: 'The provider took over 40 ms' } });
  });
});

describe('drawing a reference for image-to-3D', () => {
  it('asks for one object on white, and drops ComfyUI\'s stored graph from the PNG', async () => {
    const comfy = await fakeComfy();
    const png = await drawReference(new ComfyClient({ url: comfy.url, pollMs: 5 }), { url: comfy.url }, 'an oak wardrobe', 3, { signal: new AbortController().signal, progress: () => {} });
    expect(decodePng(png).width).toBe(512);
    expect(String(comfy.prompts[0]!['6']!.inputs['text'])).toMatch(/^an oak wardrobe\. A single object/);
  });
});
