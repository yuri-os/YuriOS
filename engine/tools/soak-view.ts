/**
 * Watches a browser view over minutes and reports whether it slows down. Medians over 30 seconds
 * cannot show this, so it records a time series and compares the first third with the last third.
 * It also profiles an early and a late window, and records GPU, CPU and thermal state, so a decline
 * can be attributed to JavaScript, garbage collection, the GPU or the machine.
 *
 * Usage: node tools/soak-view.ts [scene] [bodies] [minutes] [--walk] [--uncapped] [--query=&tiers=off]
 * Writes artifacts/soak/<scene>[-walk][-uncapped].json. Exits 1 if the view degraded.
 */
import { execFile } from 'node:child_process';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { promisify } from 'node:util';
import { chromium, type CDPSession } from '@playwright/test';
import { GPU_ARGS } from '../playwright.config.ts';
import { REPO, bodiesReady, startPreview } from '../tests/e2e/helpers.ts';

const SAMPLE_MS = 2000;
const PROFILE_MS = 8000;
const SETTLE_MS = 20_000;
const WALK_LEG_MS = 8000;
/** Growth between the first and last thirds that counts as a decline. */
const MAX_GROWTH = 0.1;
/** Smaller changes are measurement noise, however large they are as a percentage. */
const MIN_GROWTH_MS = 1;

const flags = process.argv.slice(2).filter((arg) => arg.startsWith('--'));
const [scene = 'trio', bodiesArg = '3', minutesArg = '10'] = process.argv.slice(2).filter((arg) => !arg.startsWith('--'));
const walk = flags.includes('--walk');
const uncapped = flags.includes('--uncapped');
const query = flags.find((flag) => flag.startsWith('--query='))?.slice('--query='.length) ?? '';
const durationMs = Number(minutesArg) * 60_000;
const headless = process.env['YURI3D_HEADED'] === '0';

interface Sample {
  t: number;
  profiling: boolean;
  fps: number;
  frameP50: number;
  frameP95: number;
  updateP50: number;
  renderP50: number;
  longFrames: number;
  worstFrame: number;
  mainBusy: number;
  scriptBusy: number;
  heapMb: number;
  nodes: number;
  listeners: number;
  draws: number;
  textures: number;
  geometries: number;
  tiers: unknown;
  player: number[] | undefined;
  tick: number;
  droppedSteps: number;
  gpu: string;
  cpuMhz: number;
  cpuLoad: number;
}

const run = promisify(execFile);
const gpuState = async () => {
  try {
    const { stdout } = await run('nvidia-smi', ['--query-gpu=utilization.gpu,clocks.gr,temperature.gpu,memory.used', '--format=csv,noheader,nounits']);
    return stdout.trim();
  } catch {
    return 'unavailable';
  }
};
const cpuState = async () => {
  const info = await readFile('/proc/cpuinfo', 'utf8');
  const speeds = [...info.matchAll(/cpu MHz\s*:\s*([\d.]+)/g)].map((match) => Number(match[1]));
  const load = Number((await readFile('/proc/loadavg', 'utf8')).split(' ')[0]);
  return { cpuMhz: Math.round(speeds.reduce((a, b) => a + b, 0) / Math.max(1, speeds.length)), cpuLoad: load };
};

async function metrics(cdp: CDPSession): Promise<Record<string, number>> {
  const { metrics: list } = await cdp.send('Performance.getMetrics');
  return Object.fromEntries(list.map((metric) => [metric.name, metric.value]));
}

type Profile = { nodes: { id: number; callFrame: { functionName: string; url: string } }[]; samples: number[]; timeDeltas: number[] };

/** Self time per function, in milliseconds per wall-clock second. */
function summarize(profile: Profile): Map<string, number> {
  const byId = new Map(profile.nodes.map((node) => [node.id, node]));
  const out = new Map<string, number>();
  let total = 0;
  profile.samples.forEach((id, i) => {
    const delta = profile.timeDeltas[i] ?? 0;
    total += delta;
    const frame = byId.get(id)!.callFrame;
    const key = `${frame.functionName || '(anonymous)'} ${frame.url.split('/').pop()?.split('?')[0] ?? ''}`.trim();
    out.set(key, (out.get(key) ?? 0) + delta);
  });
  for (const [key, value] of out) out.set(key, (value / total) * 1000);
  return out;
}

const preview = await startPreview({ port: 8790, scene, seed: 3 });
// The display caps frame rate, which hides any slowdown that still fits inside its frame time.
const UNCAPPED_ARGS = ['--disable-frame-rate-limit', '--disable-gpu-vsync'];
const browser = await chromium.launch({ headless, args: uncapped ? [...GPU_ARGS, ...UNCAPPED_ARGS] : GPU_ARGS });
let degraded = false;
try {
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
  await page.addInitScript(() => {
    const state = { long: 0, worst: 0 };
    (window as unknown as { __soak: typeof state }).__soak = state;
    let previous = performance.now();
    const tick = (now: number) => {
      const delta = now - previous;
      previous = now;
      if (delta > 25) state.long += 1;
      if (delta > state.worst) state.worst = delta;
      requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
  await page.goto(`${preview.url}${query}`);
  await bodiesReady(preview, Number(bodiesArg));

  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Performance.enable');
  await cdp.send('Profiler.enable');
  await cdp.send('Profiler.setSamplingInterval', { interval: 500 });

  const profiles: Record<string, Map<string, number>> = {};
  const profileWindow = async (name: string, at: number, elapsed: number, active: { name: string | null }) => {
    if (active.name || profiles[name] || elapsed < at) return;
    active.name = name;
    await cdp.send('Profiler.start');
    setTimeout(() => {
      void cdp.send('Profiler.stop').then((result) => {
        profiles[name] = summarize((result as { profile: Profile }).profile);
        active.name = null;
      });
    }, PROFILE_MS);
  };

  const samples: Sample[] = [];
  const started = Date.now();
  const active: { name: string | null } = { name: null };
  const directions = [['forward'], ['left'], ['back'], ['right']];
  let leg = -1;
  let last = await metrics(cdp);
  let lastAt = Date.now();

  while (Date.now() - started < durationMs) {
    await new Promise((done) => setTimeout(done, SAMPLE_MS));
    const elapsed = Date.now() - started;
    if (walk) {
      const nextLeg = Math.floor(elapsed / WALK_LEG_MS);
      if (nextLeg !== leg) {
        leg = nextLeg;
        await preview.call('game.input', { keys: directions[leg % directions.length] });
      }
    }
    await profileWindow('early', SETTLE_MS, elapsed, active);
    await profileWindow('late', durationMs - PROFILE_MS - SAMPLE_MS * 2, elapsed, active);

    const now = await metrics(cdp);
    const wall = (Date.now() - lastAt) / 1000;
    const previous = last;
    const busy = (name: string) => ((now[name] ?? 0) - (previous[name] ?? 0)) / wall;
    last = now;
    lastAt = Date.now();

    const observed = await preview.call('game.observe');
    const view = observed.performance.view;
    const frames = await page.evaluate(() => {
      const state = (window as unknown as { __soak: { long: number; worst: number } }).__soak;
      const copy = { ...state };
      state.long = 0;
      state.worst = 0;
      return copy;
    });
    const sample: Sample = {
      t: Math.round(elapsed / 1000),
      profiling: active.name !== null,
      fps: view.fps,
      frameP50: view.frameMsP50,
      frameP95: view.frameMsP95,
      updateP50: view.updateMsP50,
      renderP50: view.renderMsP50,
      longFrames: frames.long,
      worstFrame: Math.round(frames.worst),
      mainBusy: Number(busy('TaskDuration').toFixed(3)),
      scriptBusy: Number(busy('ScriptDuration').toFixed(3)),
      heapMb: Math.round((now['JSHeapUsedSize'] ?? 0) / 1048576),
      nodes: now['Nodes'] ?? 0,
      listeners: now['JSEventListeners'] ?? 0,
      draws: view.drawCalls,
      textures: view.textures,
      geometries: view.geometries,
      tiers: view.tiers,
      player: observed.actors.find((actor: { id: string }) => actor.id === observed.controlled)?.position.map((value: number) => Number(value.toFixed(1))),
      tick: observed.performance.tick?.p95 ?? 0,
      droppedSteps: observed.performance.droppedSteps,
      gpu: await gpuState(),
      ...(await cpuState()),
    };
    samples.push(sample);
    if (samples.length % 15 === 1) {
      console.log(`t=${String(sample.t).padStart(4)}s  ${String(sample.fps).padStart(3)} fps  p95 ${sample.frameP95} ms  update ${sample.updateP50}  render ${sample.renderP50}  long ${sample.longFrames}  busy ${(sample.mainBusy * 100).toFixed(0)}%  heap ${sample.heapMb} MB  draws ${sample.draws}  tex ${sample.textures}  geo ${sample.geometries}  gpu ${sample.gpu}  cpu ${sample.cpuMhz} MHz load ${sample.cpuLoad}`);
    }
  }
  while (active.name) await new Promise((done) => setTimeout(done, 200));

  // Thirds, leaving out the settling period and profiled samples, which run slower by design.
  const usable = samples.filter((sample) => !sample.profiling && sample.t * 1000 >= SETTLE_MS);
  const third = Math.max(1, Math.floor(usable.length / 3));
  const mean = (rows: Sample[], read: (sample: Sample) => number) => rows.reduce((sum, row) => sum + read(row), 0) / Math.max(1, rows.length);
  const first = usable.slice(0, third);
  const final = usable.slice(-third);
  const measures: Record<string, (sample: Sample) => number> = {
    'frame p50 ms': (s) => s.frameP50,
    'frame p95 ms': (s) => s.frameP95,
    'update ms': (s) => s.updateP50,
    'render ms': (s) => s.renderP50,
    'main thread busy': (s) => s.mainBusy,
    'long frames per sample': (s) => s.longFrames,
    'heap MB': (s) => s.heapMb,
    'draws': (s) => s.draws,
    'textures': (s) => s.textures,
    'geometries': (s) => s.geometries,
  };
  const trend = Object.entries(measures).map(([name, read]) => {
    const before = mean(first, read);
    const after = mean(final, read);
    return { name, first: Number(before.toFixed(2)), last: Number(after.toFixed(2)), growth: before > 0 ? Number(((after - before) / before).toFixed(3)) : 0 };
  });
  console.log(`\nFirst third against last third (${usable.length} samples over ${Math.round(durationMs / 60000)} min, ${scene}${walk ? ', walking' : ''}):`);
  for (const row of trend) console.log(`${row.name.padEnd(24)} ${String(row.first).padStart(9)} -> ${String(row.last).padStart(9)}  ${(row.growth * 100).toFixed(1).padStart(6)}%`);

  const gated = trend.filter((row) => ['frame p50 ms', 'frame p95 ms', 'update ms', 'render ms'].includes(row.name) && row.growth > MAX_GROWTH && row.last - row.first > MIN_GROWTH_MS);
  degraded = gated.length > 0;
  console.log(degraded ? `\nDEGRADED: ${gated.map((row) => row.name).join(', ')}` : '\nSTABLE: no frame measure grew by more than both 10% and 1 ms');

  const early = profiles['early'];
  const late = profiles['late'];
  let growers: { name: string; earlyMsPerSecond: number; lateMsPerSecond: number }[] = [];
  if (early && late) {
    growers = [...new Set([...early.keys(), ...late.keys()])]
      .map((name) => ({ name, earlyMsPerSecond: Number((early.get(name) ?? 0).toFixed(1)), lateMsPerSecond: Number((late.get(name) ?? 0).toFixed(1)) }))
      .sort((a, b) => Math.abs(b.lateMsPerSecond - b.earlyMsPerSecond) - Math.abs(a.lateMsPerSecond - a.earlyMsPerSecond))
      .slice(0, 15);
    console.log('\nLargest changes in self time, early to late (ms per second):');
    for (const row of growers) console.log(`${String(row.earlyMsPerSecond).padStart(7)} -> ${String(row.lateMsPerSecond).padStart(7)}  ${row.name}`);
  }

  const directory = join(REPO, 'artifacts', 'soak');
  await mkdir(directory, { recursive: true });
  const report = join(directory, `${scene}${walk ? '-walk' : ''}${uncapped ? '-uncapped' : ''}.json`);
  await writeFile(report, `${JSON.stringify({ scene, walk, uncapped, query, headless, measuredAt: new Date().toISOString(), trend, degraded, growers, samples }, null, 1)}\n`);
  console.log(`\nWrote ${report}`);
} finally {
  await browser.close();
  await preview.stop();
}
process.exit(degraded ? 1 : 0);
