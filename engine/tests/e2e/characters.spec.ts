import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { expect, test } from '@playwright/test';
import { REPO, bodiesReady, startPreview, waitFor } from './helpers.ts';

const EVIDENCE = resolve(REPO, 'artifacts/characters');
const evidence = (name: string) => {
  mkdirSync(EVIDENCE, { recursive: true });
  return resolve(EVIDENCE, `${name}.png`);
};

test('the character page takes clothes off, borrows another model\'s, and the world wears them', async ({ page }) => {
  test.setTimeout(240_000);
  const dir = mkdtempSync(join(tmpdir(), 'yuri3d-characters-'));
  cpSync(resolve(REPO, 'examples/m0-fixture'), dir, { recursive: true });
  const preview = await startPreview({ scene: 'main', port: 8883, seed: 1, project: dir });
  const avatar = () => JSON.parse(readFileSync(join(dir, 'scenes/main.scene.json'), 'utf8')).entities.find((entity: { id: string }) => entity.id === 'player').components.avatar;
  const errors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  const status = page.locator('#character-status');
  const shown = (text: string) => waitFor(`the page to show ${text}`, async () => (await page.locator('#character-editor canvas').getAttribute('data-shown'))?.includes(text));
  try {
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.goto(preview.url);
    await bodiesReady(preview, 2);
    await page.locator('#characters').click();
    await expect(page.locator('#character-editor')).toBeVisible();
    await expect(page.locator('#character-actor')).toHaveValue('player');
    await expect(page.locator('[data-part="Tops-002_01"]')).toBeChecked();
    await expect(page.locator('[data-part="body"]')).toBeDisabled();
    await shown('player:{}');
    await page.waitForTimeout(1000);
    await page.screenshot({ path: evidence('characters-as-it-comes') });

    // Her own top off.
    await page.locator('[data-part="Tops-002_01"]').uncheck();
    await expect(status).toHaveText(/Took top off\. Saved to scenes\/main\.scene\.json\./);
    expect(avatar().outfit).toEqual({ hide: ['F00_002_01_Tops_01_CLOTH'] });
    await shown('F00_002_01_Tops_01_CLOTH');

    // Another model's top and tail on.
    await page.locator('#character-source').selectOption('vrm.avatar-sample-d');
    await page.locator('[data-borrow="vrm.avatar-sample-d/Tops-002_03"]').click();
    await expect(status).toHaveText(/Put on avatar sample d's top\./);
    // Her corset is open over the chest, and goes over her blouse.
    await page.locator('[data-borrow="vrm.avatar-sample-d/Tops-007_01"]').click();
    await expect(status).toHaveText(/Put on avatar sample d's top 2\./);
    await page.locator('[data-borrow="vrm.avatar-sample-d/Accessory-FoxTail"]').click();
    await expect(status).toHaveText(/fox tail/);
    expect(avatar().outfit.wear.map((worn: { part: string }) => worn.part)).toContain('Accessory_FoxTail_01_CLOTH (Instance)');
    await shown('FoxTail');
    await expect(page.locator('[data-take-off="vrm.avatar-sample-d/Tops-002_03"]')).toBeVisible();
    await page.waitForTimeout(800);
    await page.screenshot({ path: evidence('characters-borrowed') });
    // From behind, where the tail is.
    const canvas = page.locator('#character-editor canvas');
    const box = (await canvas.boundingBox())!;
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width / 2 + 314, box.y + box.height / 2, { steps: 10 });
    await page.mouse.up();
    await page.waitForTimeout(500);
    await page.screenshot({ path: evidence('characters-borrowed-back') });

    // Undo takes the tail back off.
    await page.keyboard.press('Control+z');
    await expect(status).toHaveText(/Undone\./);
    expect(avatar().outfit.wear.some((worn: { part: string }) => worn.part.startsWith('Accessory_FoxTail'))).toBe(false);

    // The world wears what was saved.
    await page.keyboard.press('Escape');
    await expect(page.locator('#character-editor')).toBeHidden();
    // Undo replaced the world, so its bodies load again.
    await page.waitForTimeout(1000);
    await bodiesReady(preview, 2);
    await page.locator('#scene').focus();
    await page.keyboard.press('KeyF');
    await page.waitForTimeout(1500);
    await page.screenshot({ path: evidence('characters-in-the-world') });
    expect(errors).toEqual([]);
  } finally {
    await preview.stop();
    rmSync(dir, { recursive: true, force: true });
  }
});
