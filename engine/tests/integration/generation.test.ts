import { spawnSync } from 'node:child_process';
import { copyFixture } from '../support/fixture.ts';
import { mkdir, mkdtemp, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { partsOf, proceduralProvider, buildGlb } from '@yuri3d/adapter-generator-procedural';
import { createBridgeHandler } from '@yuri3d/agent-bridge';
import { GeneratorError, inspectGlb, type AssetSource, type GeneratorOutput, type GeneratorProvider } from '@yuri3d/asset-pipeline';
import { GenerationJobs } from '@yuri3d/asset-pipeline/jobs';
import { Backups, ProjectEditor } from '@yuri3d/authoring';
import { WorldHost } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import type { AssetEntry, GenerationJob, GenerationRequest, HostToView, Welcome } from '@yuri3d/schema';
import { startWorldServer } from '@yuri3d/world-host';
import { afterEach, describe, expect, it } from 'vitest';

const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');
const cleanups: (() => Promise<void> | void)[] = [];

afterEach(async () => {
  for (const cleanup of cleanups.splice(0).reverse()) await cleanup();
});

const box = { parts: [{ shape: 'box', size: [1, 1, 1], color: '#aa3322', position: [0, 0.5, 0] }] };
const tall = { parts: [{ shape: 'box', size: [1, 2, 1], color: '#2233aa', position: [0, 1, 0] }] };
const glbOf = (recipe: typeof box) => buildGlb(partsOf(recipe as never), 'test');
const request = (extra: Partial<GenerationRequest> = {}): GenerationRequest => ({ assetId: 'prop.made', category: 'prop', provider: 'procedural', params: box, ...extra });

/** A project with no assets, so that each test's import is fast and only about what it made. */
async function project(): Promise<string> {
  const dir = await mkdtemp(join(tmpdir(), 'yuri3d-jobs-'));
  cleanups.push(() => rm(dir, { recursive: true, force: true }));
  await mkdir(join(dir, 'assets'));
  await writeFile(join(dir, 'assets/sources.json'), '[]\n');
  await writeFile(join(dir, 'assets/manifest.json'), '{ "schemaVersion": 1, "assets": [] }\n');
  return dir;
}

async function start(providers: GeneratorProvider[] = [proceduralProvider], options: { dir?: string; write?: (path: string, data: string | Uint8Array) => Promise<void> } = {}) {
  const dir = options.dir ?? await project();
  const jobs = new GenerationJobs({ projectDir: dir, providers, ...(options.write ? { write: options.write } : {}) });
  await jobs.start();
  cleanups.push(async () => {
    jobs.dispose();
    await jobs.whenIdle();
  });
  const manifest = async () => JSON.parse(await readFile(join(dir, 'assets/manifest.json'), 'utf8')) as { assets: AssetEntry[] };
  const sources = async () => JSON.parse(await readFile(join(dir, 'assets/sources.json'), 'utf8')) as AssetSource[];
  const finish = async (job: { id: string }) => {
    await jobs.whenIdle();
    return jobs.status(job.id);
  };
  return { dir, jobs, manifest, sources, finish };
}

/** A provider whose next outcomes a test decides, and which records how often it ran. */
function scripted(steps: ((context: { signal: AbortSignal; progress(fraction: number): void }) => Promise<GeneratorOutput>)[]): GeneratorProvider & { calls: number } {
  const provider = {
    id: 'scripted',
    version: '1',
    calls: 0,
    generate(_request: GenerationRequest, context: { signal: AbortSignal; progress(fraction: number): void }) {
      const step = steps[Math.min(provider.calls, steps.length - 1)]!;
      provider.calls += 1;
      return step(context);
    },
  };
  return provider;
}
const fine = async (): Promise<GeneratorOutput> => ({ bytes: glbOf(box) });
const never = () => new Promise<GeneratorOutput>(() => {});
const scriptedRequest = (extra: Partial<GenerationRequest> = {}) => request({ provider: 'scripted', params: undefined, ...extra });

describe('the procedural provider', () => {
  const context = { signal: new AbortController().signal, progress() {}, reference: () => Promise.reject(new Error('no references')) };

  it('makes a valid, grounded GLB, the same every time', async () => {
    const first = await proceduralProvider.generate(request(), context);
    const second = await proceduralProvider.generate(request(), context);
    expect(Buffer.from(first.bytes).equals(Buffer.from(second.bytes))).toBe(true);
    const { metrics, warnings } = inspectGlb(first.bytes);
    expect(warnings).toEqual([]);
    expect(metrics.triangles).toBe(12);
    expect(metrics.bounds).toEqual({ min: [-0.5, 0, -0.5], max: [0.5, 1, 0.5] });
  });

  it('makes a repeatable variation from a seed', async () => {
    const plain = await proceduralProvider.generate(request(), context);
    const one = await proceduralProvider.generate(request({ seed: 7 }), context);
    const again = await proceduralProvider.generate(request({ seed: 7 }), context);
    const other = await proceduralProvider.generate(request({ seed: 8 }), context);
    expect(Buffer.from(one.bytes).equals(Buffer.from(again.bytes))).toBe(true);
    expect(Buffer.from(one.bytes).equals(Buffer.from(plain.bytes))).toBe(false);
    expect(Buffer.from(one.bytes).equals(Buffer.from(other.bytes))).toBe(false);
    expect(one.seed).toBe(7);
  });

  it.each([
    ['no recipe', undefined],
    ['no parts', { parts: [] }],
    ['an unknown shape', { parts: [{ shape: 'blob', color: '#000000' }] }],
    ['a bad colour', { parts: [{ shape: 'ball', radius: 1, color: 'red' }] }],
    ['a zero size', { parts: [{ shape: 'box', size: [0, 1, 1], color: '#000000' }] }],
  ])('refuses %s', async (_name, params) => {
    await expect(proceduralProvider.generate(request({ params }), context)).rejects.toMatchObject({ code: 'BAD_PARAMS', retryable: false });
  });
});

describe('a successful job', () => {
  it('registers an immutable file with its provenance, and the project still loads', async () => {
    const { jobs, manifest, sources, finish, dir } = await start();
    const job = await jobs.submit(request({ prompt: 'a crate', seed: 3, artProfile: 'anime-life-sim' }));
    expect(job.state).toBe('queued');
    expect(job.duplicate).toBe(false);
    const done = await finish(job);
    expect(done).toMatchObject({ state: 'succeeded', progress: 1, attempts: 1 });
    expect(done.result!.file).toMatch(/^runtime\/generated\/prop\.made\/[0-9a-f]{16}\.glb$/);
    expect(done.result!.metrics!.triangles).toBe(12);

    const entry = (await manifest()).assets[0]!;
    expect(entry).toMatchObject({ id: 'prop.made', kind: 'glb', uri: `assets/${done.result!.file}`, sha256: done.result!.sha256 });
    expect(entry.provenance).toMatchObject({ provider: 'procedural', providerVersion: '1', seed: 3, artProfile: 'anime-life-sim' });
    expect(entry.provenance!.promptHash).toMatch(/^[0-9a-f]{64}$/);
    expect(JSON.stringify(await sources())).not.toContain('a crate');
    expect(await readFile(join(dir, 'assets/import-report.json'), 'utf8')).toContain('"ok": true');
  });

  it('keeps the previous revision, which can be restored', async () => {
    const { jobs, manifest, sources, finish, dir } = await start();
    const first = await finish(await jobs.submit(request()));
    const second = await finish(await jobs.submit(request({ params: tall })));
    expect(second.result!.sha256).not.toBe(first.result!.sha256);
    expect((await manifest()).assets[0]!.sha256).toBe(second.result!.sha256);
    expect((await sources())[0]!.revisions!.map((revision) => revision.sha256)).toEqual([first.result!.sha256]);
    expect(await readdir(join(dir, 'assets/runtime/generated/prop.made'))).toHaveLength(2);

    expect(await jobs.rollback('prop.made')).toMatchObject({ sha256: first.result!.sha256 });
    expect((await manifest()).assets[0]!.sha256).toBe(first.result!.sha256);
    expect((await sources())[0]!.revisions).toBeUndefined();
    await expect(jobs.rollback('prop.made')).rejects.toMatchObject({ code: 'NO_PREVIOUS_REVISION' });
    await expect(jobs.rollback('prop.none')).rejects.toMatchObject({ code: 'NOT_FOUND' });
  });
});

describe('a duplicate request', () => {
  it('returns the same job while it is pending, and after it finished', async () => {
    const provider = scripted([fine]);
    const { jobs, finish } = await start([provider]);
    const first = await jobs.submit(scriptedRequest());
    expect(await jobs.submit(scriptedRequest({ timeoutMs: 5000 }))).toMatchObject({ id: first.id, duplicate: true }); // waiting longer makes the same thing
    await finish(first);
    expect(await jobs.submit(scriptedRequest())).toMatchObject({ id: first.id, duplicate: true, state: 'succeeded' });
    expect(provider.calls).toBe(1);
  });

  it('ignores key order, but not content', async () => {
    const { jobs, finish } = await start();
    const first = await jobs.submit(request({ params: { parts: [{ shape: 'ball', radius: 1, color: '#000000' }] } }));
    await finish(first);
    const reordered = await jobs.submit(request({ params: { parts: [{ color: '#000000', radius: 1, shape: 'ball' }] } }));
    expect(reordered.id).toBe(first.id);
    const different = await jobs.submit(request({ params: { parts: [{ shape: 'ball', radius: 2, color: '#000000' }] } }));
    expect(different.id).not.toBe(first.id);
    await finish(different);
  });

  it('reuses the output, without running the provider, when it is asked for again after a rollback', async () => {
    const provider = scripted([async () => ({ bytes: glbOf(box) }), async () => ({ bytes: glbOf(tall) })]);
    const { jobs, manifest, finish } = await start([provider]);
    const first = await finish(await jobs.submit(scriptedRequest({ seed: 1 })));
    await finish(await jobs.submit(scriptedRequest({ seed: 2 })));
    await jobs.rollback('prop.made');
    const third = await finish(await jobs.submit(scriptedRequest({ seed: 2 })));
    expect(provider.calls).toBe(2);
    expect(third.state).toBe('succeeded');
    expect(third.result!.reusedOutput).toBe(true);
    expect((await manifest()).assets[0]!.sha256).not.toBe(first.result!.sha256);
  });
});

describe('a failed job never replaces a working asset', () => {
  const unchanged = async (run: (setup: Awaited<ReturnType<typeof start>>) => Promise<GenerationJob>, code: string, providers: GeneratorProvider[]) => {
    const setup = await start([proceduralProvider, ...providers]);
    const good = await setup.finish(await setup.jobs.submit(request()));
    const before = await readFile(join(setup.dir, 'assets/manifest.json'), 'utf8');
    const job = await run(setup);
    expect(job.state).toBe('failed');
    expect(job.error!.code).toBe(code);
    expect(await readFile(join(setup.dir, 'assets/manifest.json'), 'utf8')).toBe(before);
    expect((await setup.manifest()).assets[0]!.sha256).toBe(good.result!.sha256);
    expect((await setup.sources())[0]!.revisions).toBeUndefined();
  };
  const output = (bytes: Uint8Array) => scripted([async () => ({ bytes })]);

  it('when the output is not a GLB', () => unchanged(async ({ jobs, finish }) => finish(await jobs.submit(scriptedRequest())), 'NOT_GLB', [output(new Uint8Array(64))]));

  it('when the output is over budget', () => unchanged(async ({ jobs, finish }) => finish(await jobs.submit(scriptedRequest({ budget: { triangles: 5 } }))), 'OVER_BUDGET', [output(glbOf(box))]));

  it('when the output is larger than asked for', () => unchanged(async ({ jobs, finish }) => finish(await jobs.submit(scriptedRequest({ maxSize: [0.5, 0.5, 0.5] }))), 'TOO_LARGE', [output(glbOf(box))]));

  it('when the provider refuses the request, without retrying', async () => {
    const provider = scripted([async () => { throw new GeneratorError('BAD_PARAMS', 'no'); }]);
    await unchanged(async ({ jobs, finish }) => finish(await jobs.submit(scriptedRequest())), 'BAD_PARAMS', [provider]);
    expect(provider.calls).toBe(1);
  });

  it('when another asset no longer imports', async () => {
    const setup = await start();
    await setup.finish(await setup.jobs.submit(request()));
    const before = await readFile(join(setup.dir, 'assets/manifest.json'), 'utf8');
    const [made] = await setup.sources();
    await writeFile(join(setup.dir, 'assets', made!.file), 'damaged');
    const job = await setup.finish(await setup.jobs.submit(request({ assetId: 'prop.other' })));
    expect(job).toMatchObject({ state: 'failed', error: { code: 'IMPORT_FAILED' } });
    expect(job.error!.message).toContain('prop.made');
    expect(await readFile(join(setup.dir, 'assets/manifest.json'), 'utf8')).toBe(before);
  });

  it('when a write fails partway, restoring what was written', async () => {
    let failing = false;
    const setup = await start([proceduralProvider], {
      write: async (path, data) => {
        if (failing && path.endsWith('manifest.json')) throw new Error('disk full');
        await mkdir(resolve(path, '..'), { recursive: true });
        await writeFile(path, data);
      },
    });
    await setup.finish(await setup.jobs.submit(request()));
    const before = await setup.sources();
    const manifest = await setup.manifest();
    failing = true;
    const job = await setup.finish(await setup.jobs.submit(request({ params: tall })));
    expect(job).toMatchObject({ state: 'failed', error: { code: 'WRITE_FAILED' } });
    expect(await setup.sources()).toEqual(before);
    expect(await setup.manifest()).toEqual(manifest);
  });

  it('refuses to replace a character or clip with a prop', async () => {
    const dir = await project();
    await writeFile(join(dir, 'assets/sources.json'), JSON.stringify([{ id: 'vrm.a', kind: 'vrm', file: 'a.vrm', sha256: '0', source: 'x' }]));
    const { jobs } = await start([proceduralProvider], { dir });
    await expect(jobs.submit(request({ assetId: 'vrm.a' }))).rejects.toMatchObject({ code: 'WRONG_KIND' });
  });

  it('refuses a provider it does not have, and an ID that climbs out of the folder', async () => {
    const { jobs, finish, manifest } = await start();
    await expect(jobs.submit(request({ provider: 'nope' }))).rejects.toMatchObject({ code: 'UNKNOWN_PROVIDER' });
    const climbing = await finish(await jobs.submit(request({ assetId: '..' })));
    expect(climbing).toMatchObject({ state: 'failed', error: { code: 'BAD_ASSET_ID' } });
    expect((await manifest()).assets).toEqual([]);
  });
});

describe('job control', () => {
  it('retries a retryable failure, and gives up after its attempts', async () => {
    const flaky = scripted([async () => { throw new GeneratorError('BUSY', 'try later', true); }, fine]);
    const first = await start([flaky]);
    expect(await first.finish(await first.jobs.submit(scriptedRequest()))).toMatchObject({ state: 'succeeded', attempts: 2 });

    const broken = scripted([async () => { throw new GeneratorError('BUSY', 'try later', true); }]);
    const second = await start([broken]);
    expect(await second.finish(await second.jobs.submit(scriptedRequest({ maxAttempts: 3 })))).toMatchObject({ state: 'failed', attempts: 3, error: { code: 'BUSY' } });
    expect(broken.calls).toBe(3);
  });

  it('times out a provider that never answers, and the queue moves on', async () => {
    const provider = scripted([never, fine]);
    const { jobs, finish } = await start([provider]);
    const stuck = await jobs.submit(scriptedRequest({ timeoutMs: 20, maxAttempts: 1 }));
    const next = await jobs.submit(scriptedRequest({ seed: 2 }));
    await finish(next);
    expect(jobs.status(stuck.id)).toMatchObject({ state: 'failed', error: { code: 'TIMEOUT' } });
    expect(jobs.status(next.id).state).toBe('succeeded');
  });

  it('tells the provider to stop on timeout and on cancel', async () => {
    let signal: AbortSignal | undefined;
    const provider = scripted([async (context) => { signal = context.signal; return never(); }]);
    const { jobs, finish } = await start([provider]);
    const job = await jobs.submit(scriptedRequest());
    await expect.poll(() => signal).toBeDefined();
    await jobs.cancel(job.id);
    expect(signal!.aborted).toBe(true);
    expect(await finish(job)).toMatchObject({ state: 'cancelled', attempts: 1 });
  });

  it('honours a cancel that arrives as the job starts, before the provider is called', async () => {
    const provider = scripted([never]);
    const { jobs, finish } = await start([provider]);
    const job = await jobs.submit(scriptedRequest());
    await expect.poll(() => jobs.status(job.id).state).toBe('running');
    await jobs.cancel(job.id);
    expect(await finish(job)).toMatchObject({ state: 'cancelled' });
  });

  it('cancels a queued job before it starts, and refuses a finished one', async () => {
    const provider = scripted([never]);
    const { jobs, finish, manifest } = await start([provider]);
    const running = await jobs.submit(scriptedRequest());
    const queued = await jobs.submit(scriptedRequest({ seed: 2 }));
    expect(await jobs.cancel(queued.id)).toMatchObject({ state: 'cancelled' });
    await jobs.cancel(running.id);
    await finish(running);
    expect(provider.calls).toBe(1);
    expect((await manifest()).assets).toEqual([]);
    await expect(jobs.cancel(queued.id)).rejects.toMatchObject({ code: 'ALREADY_FINISHED' });
    await expect(jobs.cancel('nope')).rejects.toMatchObject({ code: 'NOT_FOUND' });
  });

  it('reports progress within range, whatever the provider says', async () => {
    let report: ((fraction: number) => void) | undefined;
    let release: (() => void) | undefined;
    const provider = scripted([(context) => {
      report = context.progress;
      return new Promise((done) => { release = () => void fine().then(done); });
    }]);
    const { jobs, finish } = await start([provider]);
    const job = await jobs.submit(scriptedRequest());
    await expect.poll(() => report).toBeDefined();
    report!(0.5);
    expect(jobs.status(job.id).progress).toBe(0.5);
    report!(7);
    expect(jobs.status(job.id).progress).toBe(1);
    report!(Number.NaN);
    expect(jobs.status(job.id).progress).toBe(1);
    release!();
    await finish(job);
  });

  it('runs one job at a time', async () => {
    let active = 0;
    let peak = 0;
    const step = async () => {
      peak = Math.max(peak, ++active);
      await new Promise((done) => setTimeout(done, 5));
      active -= 1;
      return { bytes: glbOf(box) };
    };
    const { jobs } = await start([scripted([step])]);
    await Promise.all([1, 2, 3].map((seed) => jobs.submit(scriptedRequest({ seed }))));
    await jobs.whenIdle();
    expect(peak).toBe(1);
  });

  it('carries on after a restart with what was unfinished, and remembers what finished', async () => {
    const dir = await project();
    const first = await start([scripted([fine]), proceduralProvider], { dir });
    const finished = await first.finish(await first.jobs.submit(request()));
    first.jobs.dispose();

    const hung = await start([scripted([never])], { dir });
    const interrupted = await hung.jobs.submit(scriptedRequest());
    await expect.poll(() => hung.jobs.status(interrupted.id).state).toBe('running');
    hung.jobs.dispose();
    await hung.jobs.whenIdle();

    const provider = scripted([fine]);
    const resumed = await start([provider, proceduralProvider], { dir });
    expect(resumed.jobs.status(finished.id).state).toBe('succeeded');
    const after = await resumed.finish(interrupted);
    expect(after).toMatchObject({ state: 'succeeded', attempts: 2 });
    expect(provider.calls).toBe(1);
  });

  it('leaves the jobs to the process that runs them, and takes over with what was left once it has ended', async () => {
    const dir = await project();
    const hung = await start([scripted([never])], { dir });
    const left = await hung.jobs.submit(scriptedRequest());
    await expect.poll(() => hung.jobs.status(left.id).state).toBe('running');
    hung.jobs.dispose();
    await hung.jobs.whenIdle();
    const lock = join(dir, '.yuri3d/jobs/runner.lock');
    await expect(readFile(lock)).rejects.toThrow();

    // The test runner's own parent stands in for a preview that is still running on this project.
    await writeFile(lock, JSON.stringify({ pid: process.ppid, dir }));
    const provider = scripted([fine, fine]);
    const second = await start([provider, proceduralProvider], { dir });
    await second.jobs.whenIdle();
    expect(provider.calls).toBe(0);
    await expect(second.jobs.submit(request())).rejects.toMatchObject({ code: 'BUSY', message: expect.stringContaining(String(process.ppid)) });

    // Once that process has ended, the next request takes the queue, and what it left runs here.
    const ended = spawnSync(process.execPath, ['-e', '']).pid;
    await writeFile(lock, JSON.stringify({ pid: ended, dir }));
    const made = await second.finish(await second.jobs.submit(request()));
    expect(made.state).toBe('succeeded');
    expect(second.jobs.status(left.id)).toMatchObject({ state: 'succeeded' });
    expect(provider.calls).toBe(1);
    expect(JSON.parse(await readFile(lock, 'utf8'))).toMatchObject({ pid: process.pid });

    // A lock copied along with a project names a process that runs a different folder.
    second.jobs.dispose();
    await writeFile(lock, JSON.stringify({ pid: process.ppid, dir: '/somewhere/else' }));
    const third = await start([proceduralProvider], { dir });
    expect((await third.finish(await third.jobs.submit(request({ assetId: 'prop.other' })))).state).toBe('succeeded');
  });
});

describe('through the bridge, and into a scene', () => {
  it('generates, places and shows a prop in a running world, while time keeps moving', async () => {
    const dir = await copyFixture('yuri3d-jobs-', () => true);
    cleanups.push(() => rm(dir, { recursive: true, force: true }));
    // Every asset is copied, since registering one imports them all again. Machine-local state is not.
    const host = await WorldHost.create({ data: await loadProject(dir, 'farm'), seed: 1 });
    cleanups.push(() => host.dispose());
    const jobs = new GenerationJobs({ projectDir: dir, providers: [proceduralProvider] });
    cleanups.push(async () => {
      jobs.dispose();
      await jobs.whenIdle();
    });
    const editor = new ProjectEditor({ projectDir: dir, sceneName: 'farm', world: host });
    const server = await startWorldServer({ host, projectDir: dir, viewToken: 'v', port: 0, handlers: [createBridgeHandler({ host, token: 't', artifactDir: join(dir, 'artifacts'), editor, assets: jobs })] });
    cleanups.push(() => server.close());
    const call = async (op: string, body: unknown = {}) => (await fetch(`http://127.0.0.1:${server.port}/v1/${op}`, {
      method: 'POST',
      headers: { authorization: 'Bearer t', 'content-type': 'application/json' },
      body: JSON.stringify(body),
    })).json() as Promise<{ status: string; result: Record<string, unknown>; error: { code: string } }>;

    const job = (await call('asset.generate', request())).result;
    await jobs.whenIdle();
    const status = (await call('asset.status', { job: job['id'] })).result as unknown as GenerationJob;
    expect(status.state).toBe('succeeded');
    expect(((await call('asset.status')).result['jobs'] as unknown[]).length).toBe(1);

    expect((await call('project.edit', { action: 'apply', edits: [{ ops: [{ op: 'add', path: 'models', value: { id: 'made', asset: 'prop.made', position: [1, 0, 1] } }] }] })).status).toBe('ok');
    expect(host.data.scene.models!.map((model) => model.id)).toContain('made');
    expect(host.data.manifest.assets.find((asset) => asset.id === 'prop.made')!.provenance!.provider).toBe('procedural');

    const served = await fetch(`http://127.0.0.1:${server.port}/world/assets/${status.result!.file}?token=v`);
    expect(served.status).toBe(200);
    expect(inspectGlb(new Uint8Array(await served.arrayBuffer())).metrics.triangles).toBe(12);

    expect((await call('asset.import')).result).toMatchObject({ ok: true });
    expect((await call('asset.rollback', { asset: 'prop.made' })).error.code).toBe('NO_PREVIOUS_REVISION');
    expect((await call('asset.cancel', { job: 'nope' })).error.code).toBe('NOT_FOUND');
    expect((await call('asset.generate', { assetId: 'a' })).error.code).toBe('INVALID_PARAMS');
    // The fixture itself is untouched, and its committed report still matches.
    expect(await readFile(join(FIXTURE, 'assets/sources.json'), 'utf8')).not.toContain('prop.made');
  }, 30_000);

  it('offers a new model to open views as soon as it is registered, without restarting the world', async () => {
    const dir = await copyFixture('yuri3d-jobs-', () => true);
    cleanups.push(() => rm(dir, { recursive: true, force: true }));
    // Every asset is copied, since registering one imports them all again. Machine-local state is not.
    const host = await WorldHost.create({ data: await loadProject(dir, 'farm'), seed: 1 });
    cleanups.push(() => host.dispose());
    host.pause();
    const backups = new Backups(dir);
    const manifestBefore = await readFile(join(dir, 'assets/manifest.json'), 'utf8');
    const jobs = new GenerationJobs({ projectDir: dir, providers: [proceduralProvider], onManifest: (manifest) => host.useManifest(manifest), backups });
    cleanups.push(async () => {
      jobs.dispose();
      await jobs.whenIdle();
    });
    const welcomes: Welcome[] = [];
    host.attachView((message: HostToView) => {
      if (message.type === 'welcome') welcomes.push(message);
    });
    host.stepTicks(30);
    const before = welcomes.length;

    await jobs.submit(request());
    await jobs.whenIdle();
    expect(welcomes.length).toBe(before + 1);
    const latest = welcomes.at(-1)!;
    expect(latest.assets.some((asset) => asset.id === 'prop.made')).toBe(true);
    // The same world carries on: a reload would have started again from tick 0.
    expect(latest.snapshot.tick).toBe(30);
    // The asset list it replaced was kept first.
    expect(await readFile(join(backups.folder, 'assets/manifest.json'), 'utf8')).toBe(manifestBefore);
    expect((await readdir(join(backups.folder, 'assets'))).sort()).toEqual(['import-report.json', 'manifest.json', 'sources.json']);
  }, 30_000);

  it('reports that generation is off for a host without a job service', async () => {
    const host = await WorldHost.create({ data: await loadProject(FIXTURE, 'main'), seed: 1 });
    cleanups.push(() => host.dispose());
    const dir = await project();
    const server = await startWorldServer({ host, projectDir: FIXTURE, viewToken: 'v', port: 0, handlers: [createBridgeHandler({ host, token: 't', artifactDir: dir })] });
    cleanups.push(() => server.close());
    const reply = await fetch(`http://127.0.0.1:${server.port}/v1/asset.status`, { method: 'POST', headers: { authorization: 'Bearer t' }, body: '{}' });
    expect(((await reply.json()) as { error: { code: string } }).error.code).toBe('GENERATION_DISABLED');
  });
});
