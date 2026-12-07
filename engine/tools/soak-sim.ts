/**
 * Runs a world far faster than real time, with a view attached, and reports whether simulation
 * work or memory grows over time. No browser involved.
 * Usage: node tools/soak-sim.ts [scene] [simulated-minutes]
 */
import { WorldHost } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';

const [scene = 'trio', minutes = '30'] = process.argv.slice(2);
const host = await WorldHost.create({ data: await loadProject('examples/m0-fixture', scene), seed: 3 });
let bytes = 0;
host.attachView((message) => { bytes += JSON.stringify(message).length; });
host.pause();

const WINDOW_TICKS = 3600; // one simulated minute
const totalWindows = Number(minutes);
for (let window = 1; window <= totalWindows; window++) {
  bytes = 0;
  const times: number[] = [];
  for (let i = 0; i < WINDOW_TICKS; i++) {
    const started = performance.now();
    host.stepTicks(1);
    times.push(performance.now() - started);
  }
  times.sort((a, b) => a - b);
  const at = (fraction: number) => times[Math.floor(times.length * fraction)]!.toFixed(3);
  const memory = process.memoryUsage();
  if (window === 1 || window % Math.max(1, Math.floor(totalWindows / 10)) === 0) {
    console.log(`min ${String(window).padStart(4)}  tick p50 ${at(0.5)} ms  p99 ${at(0.99)} ms  heap ${(memory.heapUsed / 1048576).toFixed(0)} MB  rss ${(memory.rss / 1048576).toFixed(0)} MB  wasm+ext ${(memory.arrayBuffers / 1048576).toFixed(0)}/${(memory.external / 1048576).toFixed(0)} MB  sent ${(bytes / 1024 / 60).toFixed(1)} KB/s`);
  }
}
host.dispose();
