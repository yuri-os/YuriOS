import { execFileSync, spawn } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { REPO, bodiesReady, startPreview, waitFor } from './helpers.ts';

const EVIDENCE = resolve(REPO, 'artifacts/m6');
const TEMPLATES = [
  { id: 'anime-life-sim', bodies: 3, port: 8881 },
  { id: 'survival-horror', bodies: 2, port: 8883 },
  { id: 'dating-sim', bodies: 0, port: 8885 },
  { id: 'cozy', bodies: 1, port: 8887 },
];
const yuri3d = (...args: string[]) => execFileSync(process.execPath, ['tools/yuri3d.ts', ...args], { cwd: REPO, stdio: 'pipe' });

/** Every request that leaves loopback is refused and noted, and every page error is kept. */
function watch(page: Page) {
  const elsewhere: string[] = [];
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(error.message));
  void page.route('**/*', (route) => {
    const url = new URL(route.request().url());
    if (url.hostname === '127.0.0.1') return route.continue();
    elsewhere.push(url.href);
    return route.abort();
  });
  return { elsewhere, errors };
}

test.describe('M6: a project from each template', () => {
  let root: string;
  test.beforeAll(() => {
    root = mkdtempSync(join(tmpdir(), 'yuri3d-e2e-templates-'));
    mkdirSync(EVIDENCE, { recursive: true });
  });
  test.afterAll(() => rmSync(root, { recursive: true, force: true }));

  for (const template of TEMPLATES) {
    test(`${template.id}: opens in the preview, then runs offline as a built game`, async ({ page }) => {
      const dir = join(root, template.id);
      yuri3d('new', template.id, dir);

      const seen = watch(page);
      const preview = await startPreview({ project: dir, port: template.port, seed: 1 });
      try {
        await page.goto(preview.url);
        if (template.bodies > 0) {
          await bodiesReady(preview, template.bodies);
          await expect(page.locator('#build')).toBeVisible();
        } else {
          await expect(page.locator('#story-text')).not.toBeEmpty();
        }
        await page.waitForTimeout(1500);
        await page.screenshot({ path: join(EVIDENCE, `${template.id}-preview.png`) });
      } finally {
        await preview.stop();
      }
      expect(seen.errors).toEqual([]);
      expect(seen.elsewhere).toEqual([]);

      const out = join(root, `${template.id}-game`);
      yuri3d('build', dir, '--out', out);
      const server = spawn(process.execPath, [join(out, 'serve.mjs'), String(template.port + 1)], { stdio: 'pipe' });
      try {
        await new Promise((done) => server.stdout.once('data', done));
        await page.goto(`http://127.0.0.1:${template.port + 1}/`);
        if (template.bodies > 0) await waitFor(`${template.bodies} bodies in the game`, () => page.evaluate((count) => (window as any).__yuri3dStats?.bodiesReady === count, template.bodies));
        else await expect(page.locator('#story-text')).not.toBeEmpty();
        // A built game has no editor, inspector or character page.
        await expect(page.locator('#build')).toBeHidden();
        await expect(page.locator('#inspect')).toBeHidden();
        await page.waitForTimeout(1500);
        await page.screenshot({ path: join(EVIDENCE, `${template.id}-game.png`) });
      } finally {
        server.kill('SIGTERM');
      }
      expect(seen.errors).toEqual([]);
      expect(seen.elsewhere).toEqual([]);
    });
  }
});
