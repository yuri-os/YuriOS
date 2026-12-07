import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { expect, test } from '@playwright/test';
import { REPO, bodiesReady, startPreview } from './helpers.ts';

const EVIDENCE = resolve(REPO, 'artifacts/assets');
const evidence = (name: string) => {
  mkdirSync(EVIDENCE, { recursive: true });
  return resolve(EVIDENCE, `${name}.png`);
};

test.describe('The asset library', () => {
  test('files, imports, places and deletes assets with the pointer, and puts one back', async ({ page }) => {
    const root = mkdtempSync(join(tmpdir(), 'yuri3d-e2e-assets-'));
    const dir = join(root, 'cozy');
    execFileSync(process.execPath, ['tools/yuri3d.ts', 'new', 'cozy', dir], { cwd: REPO, stdio: 'pipe' });
    const preview = await startPreview({ project: dir, port: 8893, seed: 1 });
    const errors: string[] = [];
    page.on('pageerror', (error) => errors.push(error.message));
    const manifest = () => JSON.parse(readFileSync(join(dir, 'assets/manifest.json'), 'utf8')) as { assets: { id: string; label?: string; category?: string }[] };
    try {
      await page.goto(preview.url);
      await bodiesReady(preview, 1);
      await page.keyboard.press('F6');
      const library = page.locator('#asset-library');
      await expect(library).toBeVisible();
      await expect(page.locator('#library-shelves [data-shelf="category:Characters"]')).toContainText('1');
      await expect(page.locator('#library-shelves [data-shelf="category:Animations"]')).toContainText('4');
      // Pictures of models are drawn once each, then the cards show them.
      await expect(library.locator('.card[data-id="vrm.vita"] .thumb img')).toBeVisible({ timeout: 60_000 });
      await page.screenshot({ path: evidence('library-all') });

      // Import a model from a file, filed under a new category.
      await page.locator('#library-file').setInputFiles(resolve(REPO, 'examples/m0-fixture/assets/runtime/props/well.glb'));
      await page.locator('#import-category').fill('Garden/Water');
      await page.locator('#import-go').click();
      await expect(page.locator('#library-status')).toContainText('Imported');
      await expect(library.locator('.card[data-id="prop.well"]')).toHaveAttribute('aria-selected', 'true');
      await expect(page.locator('#library-shelves [data-shelf="category:Garden"]')).toBeVisible();
      expect(manifest().assets.find((asset) => asset.id === 'prop.well')).toMatchObject({ category: 'Garden/Water' });

      // Name it.
      await page.locator('#library-label').fill('Old stone well');
      await page.locator('#library-save').click();
      await expect(page.locator('#library-title')).toHaveText('Old stone well');
      expect(manifest().assets.find((asset) => asset.id === 'prop.well')!.label).toBe('Old stone well');

      // A clip the engine needs cannot be deleted.
      await page.locator('#library-shelves [data-shelf="category:Animations"]').click();
      await library.locator('.card[data-id="clip.walk"]').click();
      await expect(page.locator('#library-uses')).toContainText('The engine');
      await page.locator('#library-delete').click();
      await expect(page.locator('#library-details .confirm')).toContainText('still used');

      // Search finds the well; Place opens the world editor's Furnish tool with it chosen.
      await page.locator('#library-search').fill('stone well');
      await library.locator('[data-shelf="all"]').click();
      await expect(library.locator('.card')).toHaveCount(1);
      await library.locator('.card[data-id="prop.well"]').click();
      await page.locator('#library-place').click();
      await expect(library).toBeHidden();
      await expect(page.locator('#furnish-models [data-asset="prop.well"]')).toHaveAttribute('aria-pressed', 'true');
      await page.screenshot({ path: evidence('furnish-grouped') });
      await page.keyboard.press('F3');

      // Delete it, then put it back from Deleted.
      await page.keyboard.press('F6');
      await library.locator('.card[data-id="prop.well"]').click();
      await page.locator('#library-delete').click();
      await page.locator('#library-confirm-delete').click();
      await expect(page.locator('#library-status')).toContainText('Deleted');
      expect(manifest().assets.some((asset) => asset.id === 'prop.well')).toBe(false);
      await library.locator('[data-shelf="deleted"]').click();
      await library.locator('.card').first().click();
      await page.locator('#library-restore').click();
      await expect(page.locator('#library-status')).toContainText('is back');
      expect(manifest().assets.find((asset) => asset.id === 'prop.well')).toMatchObject({ label: 'Old stone well', category: 'Garden/Water' });
      await page.screenshot({ path: evidence('library-restored') });

      await page.keyboard.press('Escape');
      await page.keyboard.press('Escape');
      await expect(library).toBeHidden();
      expect(errors).toEqual([]);
    } finally {
      await preview.stop();
      rmSync(root, { recursive: true, force: true });
    }
  });
});
