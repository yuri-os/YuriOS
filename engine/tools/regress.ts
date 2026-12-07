/**
 * The whole regression suite: types, architecture rules, unit and integration tests, the production
 * build, a fresh project from every template made, validated, played and built through the command
 * line, and the browser tests. Every stage runs, even after a failure, and a summary ends the run.
 * Writes artifacts/regress/report.json.
 * Usage: npm run regress [-- --no-browser]
 * The browser tests open Chromium. Set YURI3D_HEADED=1 to use a visible window and the real GPU.
 */
import { spawn } from 'node:child_process';
import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { listTemplates } from '@yuri3d/authoring';

const repo = resolve(import.meta.dirname, '..');
const browser = !process.argv.includes('--no-browser');
const node = process.execPath;
const npx = resolve(repo, 'node_modules/.bin');

interface Stage { name: string; ok: boolean; seconds: number; skipped?: boolean }
const stages: Stage[] = [];

function run(command: string, args: string[]): Promise<boolean> {
  return new Promise((done) => {
    const child = spawn(command, args, { cwd: repo, stdio: 'inherit' });
    child.on('exit', (code) => done(code === 0));
    child.on('error', () => done(false));
  });
}

async function stage(name: string, command: string, args: string[]): Promise<boolean> {
  console.log(`\n=== ${name}`);
  const started = Date.now();
  const ok = await run(command, args);
  stages.push({ name, ok, seconds: Math.round((Date.now() - started) / 100) / 10 });
  return ok;
}

await stage('Types', node, [resolve(repo, 'node_modules/typescript/bin/tsc'), '--noEmit', '-p', 'tsconfig.json']);
await stage('Architecture rules', node, ['tools/check-architecture.ts']);
await stage('Unit and integration tests', node, [resolve(repo, 'node_modules/vitest/vitest.mjs'), 'run']);
await stage('Production build', node, [resolve(repo, 'node_modules/vite/bin/vite.js'), 'build', 'apps/preview']);

const scratch = await mkdtemp(join(tmpdir(), 'yuri3d-regress-'));
try {
  for (const template of await listTemplates(resolve(repo, 'templates'))) {
    const dir = join(scratch, template.id);
    const cli = (...args: string[]) => [resolve(repo, 'tools/yuri3d.ts'), ...args];
    // Each step needs the one before it, so a template stops at its first failure.
    const ok = await stage(`${template.id}: new`, node, cli('new', template.id, dir))
      && await stage(`${template.id}: validate`, node, cli('validate', dir))
      && await stage(`${template.id}: scenario ${template.scenario}`, node, cli('scenario', dir, template.scenario))
      && await stage(`${template.id}: build and release checks`, node, cli('build', dir, '--out', join(scratch, `${template.id}-game`)));
    if (!ok) console.error(`${template.id} stopped at its first failure`);
  }
} finally {
  await rm(scratch, { recursive: true, force: true });
}

if (browser) await stage('Browser tests', resolve(npx, 'playwright'), ['test']);
else stages.push({ name: 'Browser tests', ok: true, seconds: 0, skipped: true });

const failed = stages.filter((each) => !each.ok);
const version = (JSON.parse(await readFile(resolve(repo, 'package.json'), 'utf8')) as { version: string }).version;
await mkdir(resolve(repo, 'artifacts/regress'), { recursive: true });
await writeFile(resolve(repo, 'artifacts/regress/report.json'), `${JSON.stringify({ ranAt: new Date().toISOString(), version, headed: process.env['YURI3D_HEADED'] === '1', ok: failed.length === 0, stages }, null, 2)}\n`);

console.log('\n=== Summary');
for (const each of stages) console.log(`${each.skipped ? 'skip' : each.ok ? 'ok  ' : 'FAIL'}  ${each.name}${each.skipped ? '' : ` (${each.seconds} s)`}`);
console.log(failed.length === 0 ? `\nAll ${stages.filter((each) => !each.skipped).length} stages passed.` : `\n${failed.length} stages failed.`);
process.exit(failed.length === 0 ? 0 : 1);
