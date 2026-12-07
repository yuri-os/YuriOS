/**
 * CPU-profiles the browser view and prints where frame time goes.
 * Usage: node tools/profile-view.ts [scene] [bodies] [query]
 */
import { writeFile, mkdir } from 'node:fs/promises';
import { join } from 'node:path';
import { chromium } from '@playwright/test';
import { GPU_ARGS } from '../playwright.config.ts';
import { REPO, bodiesReady, startPreview } from '../tests/e2e/helpers.ts';

const [scene = 'scale', bodies = '9', query = ''] = process.argv.slice(2);
const preview = await startPreview({ port: 8789, scene, seed: 3 });
const browser = await chromium.launch({ headless: process.env['YURI3D_HEADED'] !== '1', args: GPU_ARGS });
try {
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
  await page.goto(`${preview.url}${query}`);
  await bodiesReady(preview, Number(bodies));
  await new Promise((r) => setTimeout(r, 3000));

  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Profiler.enable');
  await cdp.send('Profiler.setSamplingInterval', { interval: 200 });
  await cdp.send('Profiler.start');
  await new Promise((r) => setTimeout(r, 8000));
  const { profile } = await cdp.send('Profiler.stop') as { profile: { nodes: { id: number; callFrame: { functionName: string; url: string; lineNumber: number }; children?: number[] }[]; samples: number[]; timeDeltas: number[] } };

  const self = new Map<number, number>();
  profile.samples.forEach((id, i) => self.set(id, (self.get(id) ?? 0) + (profile.timeDeltas[i] ?? 0)));
  const total = [...self.values()].reduce((a, b) => a + b, 0);
  const byFunction = new Map<string, number>();
  const byId = new Map(profile.nodes.map((node) => [node.id, node]));
  for (const [id, time] of self) {
    const frame = byId.get(id)!.callFrame;
    const file = frame.url.split('/').pop()?.split('?')[0] ?? '';
    const key = `${frame.functionName || '(anonymous)'} ${file}${frame.url ? `:${frame.lineNumber + 1}` : ''}`;
    byFunction.set(key, (byFunction.get(key) ?? 0) + time);
  }

  const rows = [...byFunction].sort((a, b) => b[1] - a[1]).slice(0, 28);
  const seconds = total / 1e6;
  console.log(`Sampled ${seconds.toFixed(1)} s of the main thread`);
  for (const [name, time] of rows) console.log(`${((time / total) * 100).toFixed(1).padStart(5)}%  ${(time / 1000 / seconds / 60).toFixed(2).padStart(6)} ms/frame  ${name}`);

  // Inclusive time: a function plus everything it calls, counted once per stack.
  const parent = new Map<number, number>();
  for (const node of profile.nodes) for (const child of node.children ?? []) parent.set(child, node.id);
  const inclusive = new Map<string, number>();
  for (const [id, time] of self) {
    const seen = new Set<string>();
    for (let at: number | undefined = id; at !== undefined; at = parent.get(at)) {
      const name = byId.get(at)!.callFrame.functionName || '(anonymous)';
      if (seen.has(name)) continue;
      seen.add(name);
      inclusive.set(name, (inclusive.get(name) ?? 0) + time);
    }
  }
  console.log('\nInclusive:');
  for (const [name, time] of [...inclusive].sort((a, b) => b[1] - a[1]).slice(0, 40)) {
    console.log(`${(time / 1000 / seconds / 60).toFixed(2).padStart(6)} ms/frame  ${name}`);
  }

  // Exact call counts per frame, to tell work done once from work repeated on every draw.
  await cdp.send('Profiler.startPreciseCoverage', { callCount: true, detailed: false });
  await page.evaluate(() => new Promise((done) => {
    let left = 120;
    const tick = () => (--left > 0 ? requestAnimationFrame(tick) : done(null));
    requestAnimationFrame(tick);
  }));
  const coverage = await cdp.send('Profiler.takePreciseCoverage') as { result: { functions: { functionName: string; ranges: { count: number }[] }[] }[] };
  await cdp.send('Profiler.stopPreciseCoverage');
  const counts = new Map<string, number>();
  for (const script of coverage.result) {
    for (const fn of script.functions) counts.set(fn.functionName, (counts.get(fn.functionName) ?? 0) + (fn.ranges[0]?.count ?? 0));
  }
  console.log('\nCalls per frame:');
  for (const name of ['render', 'renderObject', 'renderBufferDirect', 'setProgram', 'getProgram', 'getParameters', 'getProgramCacheKey', 'getDepthMaterial', 'setupLights']) {
    console.log(`${((counts.get(name) ?? counts.get(`WebGLRenderer.${name}`) ?? 0) / 120).toFixed(1).padStart(8)}  ${name}`);
  }

  await mkdir(join(REPO, 'artifacts', 'm0'), { recursive: true });
  await writeFile(join(REPO, 'artifacts', 'm0', 'view.cpuprofile'), JSON.stringify(profile));
} finally {
  await browser.close();
  await preview.stop();
}
