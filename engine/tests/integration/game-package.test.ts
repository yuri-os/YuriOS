import { execFileSync, spawn } from 'node:child_process';
import { appendFileSync, cpSync, mkdtempSync, readFileSync, readdirSync, rmSync, statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { WorldHost, runScenario } from '@yuri3d/runtime';
import { loadProject } from '@yuri3d/runtime/node';
import { DEVELOPMENT_MARKERS, checkRelease } from '../../tools/release-check.ts';

const REPO = resolve(import.meta.dirname, '../..');
const FIXTURE = resolve(REPO, 'examples/m0-fixture');
let out: string;

const files = (dir: string): string[] => readdirSync(dir).flatMap((name) => {
  const full = join(dir, name);
  return statSync(full).isDirectory() ? files(full) : [full];
});

describe('a packaged game', () => {
  beforeAll(() => {
    out = mkdtempSync(join(tmpdir(), 'yuri3d-game-'));
    execFileSync(process.execPath, ['tools/build-game.ts', 'examples/m0-fixture', 'village', out], { cwd: REPO, stdio: 'pipe' });
  }, 180_000);
  afterAll(() => rmSync(out, { recursive: true, force: true }));

  it('leaves out the authoring and development tools', () => {
    const code = files(out).filter((file) => file.endsWith('.js')).map((file) => readFileSync(file, 'utf8')).join('\n');
    expect(code.length).toBeGreaterThan(100_000);
    for (const marker of DEVELOPMENT_MARKERS) expect(code, marker).not.toContain(marker);
    expect(checkRelease(out)).toEqual([]);
  });

  it('fails the release check when development code or a stray file gets in', () => {
    const copy = mkdtempSync(join(tmpdir(), 'yuri3d-tampered-'));
    try {
      cpSync(out, copy, { recursive: true });
      const script = files(copy).find((file) => file.endsWith('.js'))!;
      appendFileSync(script, '\nconsole.log("world.build");');
      writeFileSync(join(copy, 'world/notes.txt'), 'left behind');
      rmSync(join(copy, 'world/assets/runtime/walk.vrma'));
      expect(checkRelease(copy)).toEqual(expect.arrayContaining([
        expect.stringContaining('holds development code: "world.build"'),
        'world/notes.txt is in the game, but nothing in it uses that file',
        'world/assets/runtime/walk.vrma is missing',
      ]));
    } finally {
      rmSync(copy, { recursive: true, force: true });
    }
  });

  it('holds only what its scene can reach', () => {
    const names = files(join(out, 'world')).map((file) => file.slice(out.length));
    expect(names.some((name) => name.endsWith('victoria.vrm'))).toBe(true);
    expect(names.some((name) => name.endsWith('seed-san.vrm'))).toBe(false);
    expect(names.some((name) => name.includes('farm.scene'))).toBe(false);
  });

  it('plays the whole loop from its own files', async () => {
    const data = await loadProject(join(out, 'world'), 'village');
    const host = await WorldHost.create({ data });
    const report = await runScenario(host, JSON.parse(readFileSync(join(FIXTURE, 'scenarios/village-day-loop.scenario.json'), 'utf8')));
    expect(report.steps.filter((step) => !step.ok)).toEqual([]);
    host.dispose();
  }, 60_000);

  it('serves itself on loopback, and nothing outside its folder', async () => {
    const child = spawn(process.execPath, [join(out, 'serve.mjs'), '8862'], { stdio: 'pipe' });
    try {
      await new Promise<void>((done, fail) => {
        child.stdout.once('data', () => done());
        child.once('exit', (code) => fail(new Error(`Server exited with ${code}`)));
      });
      const base = 'http://127.0.0.1:8862';
      expect((await fetch(`${base}/`)).headers.get('content-type')).toMatch(/html/);
      expect((await fetch(`${base}/world/project.json`)).status).toBe(200);
      expect((await fetch(`${base}/serve.mjs`)).status).toBe(404);
      expect((await fetch(`${base}/%2e%2e/%2e%2e/etc/passwd`)).status).toBe(404);
    } finally {
      child.kill();
    }
  }, 30_000);
});
