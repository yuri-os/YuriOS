/**
 * Measures one player and eight NPCs on real hardware, with and without detail tiers.
 * Writes artifacts/m0/scale-report.json. Usage: npm run scale-test
 */
import { copyFile, mkdir, writeFile } from 'node:fs/promises';
import { arch, cpus, platform, release, totalmem } from 'node:os';
import { join } from 'node:path';
import { chromium } from '@playwright/test';
import { GPU_ARGS } from '../playwright.config.ts';
import { REPO, bodiesReady, startPreview } from '../tests/e2e/helpers.ts';

const SAMPLE_SECONDS = 30;
const EVIDENCE = join(REPO, 'artifacts', 'm0');
const headless = process.env['YURI3D_HEADED'] !== '1';

const median = (values: number[]) => [...values].sort((a, b) => a - b)[Math.floor(values.length / 2)] ?? 0;
const worst = (values: number[]) => Math.max(0, ...values);

async function measure(name: string, scene: string, bodies: number, query: string, port: number) {
  const preview = await startPreview({ port, scene, seed: 3 });
  const browser = await chromium.launch({ headless, args: GPU_ARGS });
  try {
    const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
    const started = Date.now();
    await page.goto(`${preview.url}${query}`);
    const ready = await bodiesReady(preview, bodies);
    const loadMs = Date.now() - started;

    const samples: { fps: number; frameMsP50: number; frameMsP95: number; updateMsP50: number; renderMsP50: number; drawCalls: number; triangles: number; textures: number; geometries: number; heapMb: number | null; tiers: unknown }[] = [];
    await new Promise((r) => setTimeout(r, 3000));
    for (let i = 0; i < SAMPLE_SECONDS; i++) {
      await new Promise((r) => setTimeout(r, 1000));
      samples.push((await preview.call('game.observe')).performance.view);
    }
    const observed = await preview.call('game.observe');
    const capture = await preview.call('game.capture');
    await mkdir(EVIDENCE, { recursive: true });
    await copyFile(capture.path, join(EVIDENCE, `scale-${name}.png`));

    const result = {
      name,
      scene,
      bodies,
      gpu: ready.gpu,
      viewport: ready.viewport,
      loadMs,
      bodyLoadMs: (samples.at(-1) as unknown as { bodyLoadMs: unknown }).bodyLoadMs,
      fpsMedian: median(samples.map((s) => s.fps)),
      fpsWorst: Math.min(...samples.map((s) => s.fps)),
      frameMsP50Median: median(samples.map((s) => s.frameMsP50)),
      frameMsP95Median: median(samples.map((s) => s.frameMsP95)),
      frameMsP95Worst: worst(samples.map((s) => s.frameMsP95)),
      updateMsP50Median: median(samples.map((s) => s.updateMsP50)),
      renderMsP50Median: median(samples.map((s) => s.renderMsP50)),
      drawCallsMedian: median(samples.map((s) => s.drawCalls)),
      trianglesMedian: median(samples.map((s) => s.triangles)),
      textures: samples.at(-1)?.textures,
      geometries: samples.at(-1)?.geometries,
      heapMb: samples.at(-1)?.heapMb,
      tiers: samples.at(-1)?.tiers,
      tickMs: observed.performance.tick,
      droppedSteps: observed.performance.droppedSteps,
    };
    console.log(JSON.stringify(result));
    return result;
  } finally {
    await browser.close();
    await preview.stop();
  }
}

const results = [
  await measure('two-bodies', 'main', 2, '', 8781),
  await measure('nine-bodies-tiers', 'scale', 9, '', 8782),
  await measure('farm-three-bodies', 'farm', 3, '', 8787),
  await measure('farm-nine-bodies', 'farm-crowd', 9, '', 8788),
  await measure('nine-bodies-all-full', 'scale', 9, '&tiers=off', 8783),
  await measure('nine-bodies-no-shadow', 'scale', 9, '&tiers=off&shadow=off', 8784),
  await measure('nine-bodies-no-outline', 'scale', 9, '&tiers=off&outline=off', 8785),
  await measure('nine-bodies-neither', 'scale', 9, '&tiers=off&shadow=off&outline=off', 8786),
];

await mkdir(EVIDENCE, { recursive: true });
const report = {
  measuredAt: new Date().toISOString(),
  host: { platform: platform(), release: release(), arch: arch(), cpu: cpus()[0]?.model, cores: cpus().length, memoryGb: Math.round(totalmem() / 2 ** 30) },
  headless,
  results,
};
await writeFile(join(EVIDENCE, 'scale-report.json'), `${JSON.stringify(report, null, 2)}\n`);
console.log('Wrote artifacts/m0/scale-report.json');
