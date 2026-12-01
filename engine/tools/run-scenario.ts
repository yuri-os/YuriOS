/**
 * Plays a scenario headless and keeps its report and replay as evidence.
 * Usage: node tools/run-scenario.ts <project-dir> <scenario-id> [out-dir]
 */
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { WorldHost, playReplay, runScenario } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';

const [projectArg, id, outArg] = process.argv.slice(2);
if (!projectArg || !id) {
  console.error('Usage: node tools/run-scenario.ts <project-dir> <scenario-id> [out-dir]');
  process.exit(2);
}
const projectDir = resolve(projectArg);
const scenario = JSON.parse(await readFile(resolve(projectDir, 'scenarios', `${id}.scenario.json`), 'utf8')) as { scene: string };
const data = await loadProject(projectDir, scenario.scene);
const host = await WorldHost.create({ data });
const report = await runScenario(host, scenario);
host.dispose();
const replayMatches = (await playReplay(data, report.replay)) === report.replay.stateHash;

const out = resolve(outArg ?? 'artifacts/scenarios');
await mkdir(out, { recursive: true });
await writeFile(resolve(out, `${id}.json`), JSON.stringify({ ...report, replayMatches }, null, 2));

const failed = report.steps.find((step) => !step.ok);
console.log(`${id}: ${report.ok ? 'passed' : 'FAILED'}, ${report.steps.length} steps, ${report.tick} ticks. Replay ${replayMatches ? 'matches' : 'DOES NOT MATCH'}. Report in ${out}`);
if (failed) console.error(`Step ${failed.index} (${failed.do}): ${failed.detail}`);
process.exit(report.ok && replayMatches ? 0 : 1);
