/**
 * Measures a project's scene in a real browser and compares it with the budgets in docs/budgets.md.
 * Writes artifacts/profile/<project>-<scene>.json, and with --cpu a .cpuprofile that Chrome DevTools opens.
 * Usage: node tools/profile.ts <project-dir> [--scene <s>] [--seconds <n>] [--cpu] [--json]
 * Set YURI3D_HEADED=1 for numbers that mean anything: headless Chromium draws without the real GPU.
 */
import { mkdir, writeFile } from 'node:fs/promises';
import { arch, cpus, platform, release, totalmem } from 'node:os';
import { join, resolve } from 'node:path';
import { parseArgs } from 'node:util';
import { chromium } from '@playwright/test';
import { loadProject } from '@yuri3d/runtime/node';
import { GPU_ARGS } from '../playwright.config.ts';
import { REPO, startPreview, waitFor } from '../tests/e2e/helpers.ts';

/** The budgets frozen in docs/budgets.md, and the SPEC's frame target. */
export const BUDGETS = {
  frameMsP95: 20,
  tickMsP95: 8,
  characters: 9,
  drawCalls: 450,
};

const { values, positionals } = parseArgs({
  allowPositionals: true,
  options: {
    scene: { type: 'string' },
    seconds: { type: 'string', default: '20' },
    port: { type: 'string', default: '8795' },
    cpu: { type: 'boolean', default: false },
    json: { type: 'boolean', default: false },
  },
});
const projectDir = resolve(positionals[0] ?? '.');
const seconds = Math.max(3, Number(values.seconds));
const headless = process.env['YURI3D_HEADED'] !== '1';
const data = await loadProject(projectDir, values.scene);
const scene = values.scene ?? data.project.entryScene;
const characters = data.scene.entities.filter((entity) => entity.components['avatar']).length;
const story = data.scene.presentation === 'story';

const median = (list: number[]) => [...list].sort((a, b) => a - b)[Math.floor(list.length / 2)] ?? 0;
const preview = await startPreview({ project: projectDir, scene, port: Number(values.port), seed: 1 });
const browser = await chromium.launch({ headless, args: GPU_ARGS });
try {
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
  const started = Date.now();
  await page.goto(preview.url);
  const firstView = await waitFor('the view to load', async () => {
    const view = (await preview.call('game.observe')).performance.view;
    return view && (story || view.bodiesReady === characters) ? view : null;
  });
  const loadMs = Date.now() - started;
  await new Promise((done) => setTimeout(done, 3000));

  const cdp = values.cpu ? await page.context().newCDPSession(page) : null;
  if (cdp) {
    await cdp.send('Profiler.enable');
    await cdp.send('Profiler.setSamplingInterval', { interval: 200 });
    await cdp.send('Profiler.start');
  }
  const samples: Record<string, number>[] = [];
  for (let i = 0; i < seconds; i += 1) {
    await new Promise((done) => setTimeout(done, 1000));
    samples.push((await preview.call('game.observe')).performance.view ?? {});
  }
  const observed = (await preview.call('game.observe')).performance;
  const out = resolve(REPO, 'artifacts/profile');
  await mkdir(out, { recursive: true });
  const name = `${data.project.id}-${scene}`;
  if (cdp) await writeFile(join(out, `${name}.cpuprofile`), JSON.stringify((await cdp.send('Profiler.stop')).profile));
  await page.screenshot({ path: join(out, `${name}.png`) });

  const of = (key: string) => samples.map((sample) => sample[key]).filter((value): value is number => typeof value === 'number');
  const measured = {
    fpsMedian: median(of('fps')),
    fpsWorst: Math.min(...of('fps')),
    frameMsP95Median: median(of('frameMsP95')),
    frameMsP95Worst: Math.max(0, ...of('frameMsP95')),
    updateMsP50Median: median(of('updateMsP50')),
    renderMsP50Median: median(of('renderMsP50')),
    drawCallsMedian: median(of('drawCalls')),
    trianglesMedian: median(of('triangles')),
    heapMb: samples.at(-1)?.['heapMb'] ?? null,
    tickMsP95: observed.tick.p95,
    droppedSteps: observed.droppedSteps,
    characters,
    loadMs,
  };
  const checks = [
    { budget: 'p95 frame time, median of each second', limit: `${BUDGETS.frameMsP95} ms`, value: `${measured.frameMsP95Median.toFixed(1)} ms`, ok: measured.frameMsP95Median <= BUDGETS.frameMsP95 },
    { budget: 'p95 tick work', limit: `${BUDGETS.tickMsP95} ms`, value: `${measured.tickMsP95.toFixed(2)} ms`, ok: measured.tickMsP95 < BUDGETS.tickMsP95 },
    { budget: 'VRM characters', limit: String(BUDGETS.characters), value: String(characters), ok: characters <= BUDGETS.characters },
    { budget: 'draw calls, median', limit: String(BUDGETS.drawCalls), value: String(measured.drawCallsMedian), ok: measured.drawCallsMedian <= BUDGETS.drawCalls },
  ];
  const report = {
    measuredAt: new Date().toISOString(),
    project: data.project.id,
    scene,
    seconds,
    headless,
    gpu: firstView.gpu ?? null,
    host: { platform: platform(), release: release(), arch: arch(), cpu: cpus()[0]?.model, cores: cpus().length, memoryGb: Math.round(totalmem() / 2 ** 30) },
    measured,
    checks,
    ok: checks.every((check) => check.ok),
  };
  await writeFile(join(out, `${name}.json`), `${JSON.stringify(report, null, 2)}\n`);
  if (values.json) console.log(JSON.stringify(report, null, 2));
  else {
    console.log(`${name}: ${seconds} s at 1920 × 1080${headless ? ', headless, so frame times are not meaningful. Set YURI3D_HEADED=1' : ''}`);
    console.log(`  ${measured.fpsMedian} fps (worst ${measured.fpsWorst}), update ${measured.updateMsP50Median.toFixed(1)} ms, render ${measured.renderMsP50Median.toFixed(1)} ms, ${measured.trianglesMedian} triangles, loaded in ${(loadMs / 1000).toFixed(1)} s`);
    for (const check of checks) console.log(`  ${check.ok ? 'ok  ' : 'OVER'}  ${check.budget}: ${check.value} (budget ${check.limit})`);
    console.log(`Report in ${join(out, `${name}.json`)}${cdp ? `, CPU profile in ${join(out, `${name}.cpuprofile`)}` : ''}`);
  }
  process.exitCode = report.ok ? 0 : 1;
} finally {
  await browser.close();
  await preview.stop();
}
