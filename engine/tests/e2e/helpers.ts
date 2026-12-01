import { spawn, type ChildProcess } from 'node:child_process';
import { resolve } from 'node:path';

export const REPO = resolve(import.meta.dirname, '../..');

export interface Preview {
  url: string;
  base: string;
  bridgeToken: string;
  process: ChildProcess;
  call(op: string, body?: unknown): Promise<any>;
  stop(): Promise<void>;
}

/** Starts the real preview server, the same way `npm run preview` does. */
export async function startPreview(options: { scene?: string; port: number; seed?: number; paused?: boolean; project?: string }): Promise<Preview> {
  const args = ['apps/preview/serve.ts', '--port', String(options.port)];
  if (options.scene) args.push('--scene', options.scene);
  if (options.project) args.push('--project', options.project);
  if (options.seed !== undefined) args.push('--seed', String(options.seed));
  if (options.paused) args.push('--paused');
  const child = spawn(process.execPath, args, { cwd: REPO, stdio: ['ignore', 'pipe', 'pipe'] });

  const info = await new Promise<{ url: string; bridgeToken: string }>((done, fail) => {
    let output = '';
    let errors = '';
    const timer = setTimeout(() => fail(new Error(`Preview did not start. ${errors}`)), 120_000);
    child.stderr!.on('data', (chunk) => { errors += String(chunk); });
    child.stdout!.on('data', (chunk) => {
      output += String(chunk);
      const line = output.split('\n').find((candidate) => candidate.startsWith('{"status"'));
      if (line) {
        clearTimeout(timer);
        done(JSON.parse(line));
      }
    });
    child.once('exit', (code) => {
      clearTimeout(timer);
      fail(new Error(`Preview exited with ${code}. ${errors}`));
    });
  });

  const base = `http://127.0.0.1:${options.port}`;
  return {
    url: info.url,
    base,
    bridgeToken: info.bridgeToken,
    process: child,
    async call(op, body = {}) {
      const response = await fetch(`${base}/v1/${op}`, {
        method: 'POST',
        headers: { authorization: `Bearer ${info.bridgeToken}` },
        body: JSON.stringify(body),
      });
      const json = await response.json() as any;
      if (json.status !== 'ok') throw new Error(`${op} failed: ${JSON.stringify(json.error)}`);
      return json.result;
    },
    stop: () => new Promise((done) => {
      if (child.exitCode !== null) return done();
      child.once('exit', () => done());
      child.kill('SIGTERM');
    }),
  };
}

export async function waitFor<T>(what: string, probe: () => Promise<T | null | undefined | false>, timeoutMs = 120_000): Promise<T> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const value = await probe();
    if (value) return value;
    if (Date.now() > deadline) throw new Error(`Timed out waiting for ${what}`);
    await new Promise((r) => setTimeout(r, 250));
  }
}

export const bodiesReady = (preview: Preview, expected: number) =>
  waitFor(`${expected} bodies`, async () => {
    const { performance } = await preview.call('game.observe');
    return performance.view?.bodiesReady === expected ? performance.view : null;
  });
