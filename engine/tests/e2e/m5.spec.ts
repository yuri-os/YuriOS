import { cpSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { REPO, bodiesReady, startPreview, waitFor, type Preview } from './helpers.ts';

const EVIDENCE = resolve(REPO, 'artifacts/m5');
const evidence = (name: string) => {
  mkdirSync(EVIDENCE, { recursive: true });
  return resolve(EVIDENCE, `${name}.png`);
};
const observe = async (preview: Preview) => (await preview.call('game.observe')) as { actors: { id: string; position: number[] }[]; session: { queue: unknown[] } };

test.describe('M5: structures', () => {
  test('the house draws its walls, openings, floors and textures in every camera', async ({ page }) => {
    const preview = await startPreview({ scene: 'house', port: 8881, seed: 1 });
    const errors: string[] = [];
    page.on('console', (message) => {
      if (message.type() === 'error') errors.push(message.text());
    });
    try {
      await page.goto(preview.url);
      await bodiesReady(preview, 1);
      // Textures load after the welcome, so give them a moment before looking.
      await page.waitForTimeout(1500);
      await page.screenshot({ path: evidence('house-life-sim-outside') });

      await page.locator('#camera-third-person').click();
      await page.waitForTimeout(800);
      await page.screenshot({ path: evidence('house-third-person-outside') });

      // In through the front door by a click-to-walk, as a player would.
      await preview.call('game.act', { type: 'QueueAction', actor: 'player', action: { kind: 'moveTo', x: -2, z: 0 } });
      // The queue is empty both before the walk starts and after it ends, so wait for where she is.
      await waitFor('the walk inside', async () => {
        const state = await observe(preview);
        const at = state.actors.find((actor) => actor.id === 'player')!.position;
        return state.session.queue.length === 0 && Math.hypot(at[0]! + 2, at[2]!) < 0.6;
      }, 60_000);
      await page.waitForTimeout(800);
      await page.screenshot({ path: evidence('house-third-person-inside') });

      // Follow captures the pointer, and a captured pointer clicks wherever it was captured.
      await page.evaluate(() => document.exitPointerLock());
      await page.locator('#camera-life-sim').click();
      await page.waitForTimeout(800);
      await page.screenshot({ path: evidence('house-life-sim-inside') });

      await page.locator('#camera-first-person').click();
      await page.waitForTimeout(800);
      await page.screenshot({ path: evidence('house-first-person-inside') });
      expect(errors.filter((error) => error.includes('structures'))).toEqual([]);
    } finally {
      await preview.stop();
    }
  });
});

/** Clicks where a world point is drawn, as a player would. */
async function clickWorld(page: Page, point: [number, number, number]) {
  const [x, y] = await page.evaluate((at) => (window as unknown as { __yuri3dScreenOf: (p: number[]) => [number, number] }).__yuri3dScreenOf(at), point);
  const size = page.viewportSize()!;
  expect(x > 340 && x < size.width && y > 0 && y < size.height, `${point.join(', ')} is on screen, right of the panel, at ${x}, ${y}`).toBe(true);
  await page.mouse.click(x, y);
}

test.describe('M5: the world editor', () => {
  test('builds a room, cuts a door, paints, furnishes and undoes, and says plainly when generation is not running', async ({ page }) => {
    // A copy, because the editor writes the project's files.
    const dir = mkdtempSync(join(tmpdir(), 'yuri3d-editor-'));
    cpSync(resolve(REPO, 'examples/m0-fixture'), dir, { recursive: true });
    // ComfyUI pointed at a closed port, so the test means the same whether or not it runs here.
    const services = join(dir, 'services.json');
    writeFileSync(services, JSON.stringify({ comfyui: { url: 'http://127.0.0.1:9' } }));
    const before = process.env['YURI3D_SERVICES'];
    process.env['YURI3D_SERVICES'] = services;
    const preview = await startPreview({ scene: 'house', port: 8882, seed: 1, project: dir });
    if (before === undefined) delete process.env['YURI3D_SERVICES'];
    else process.env['YURI3D_SERVICES'] = before;
    const scene = () => JSON.parse(readFileSync(join(dir, 'scenes/house.scene.json'), 'utf8'));
    const status = page.locator('#build-status');
    try {
      await page.goto(preview.url);
      await bodiesReady(preview, 1);
      await page.locator('#build').click();
      await expect(page.locator('#world-editor')).toBeVisible();

      // A room east of the player, who stands south of the house.
      await page.locator('#tool-room').click();
      await page.locator('#build-outside').selectOption('brick');
      await page.locator('#build-inside').selectOption('wallpaper');
      await clickWorld(page, [3, 0, 5.5]);
      await clickWorld(page, [6, 0, 8.5]);
      await expect(status).toHaveText(/Built\./);
      await waitFor('the room', async () => scene().structures.walls.some((wall: { id: string }) => wall.id === 'room-1-west'));
      await page.waitForTimeout(800);
      await page.screenshot({ path: evidence('editor-room') });

      await page.locator('#tool-door').click();
      await clickWorld(page, [3, 1, 7]);
      await expect(status).toHaveText(/Added a door/);
      const west = scene().structures.walls.find((wall: { id: string }) => wall.id === 'room-1-west');
      expect(west.openings).toEqual([expect.objectContaining({ kind: 'door' })]);

      await page.locator('#tool-paint').click();
      await page.locator('[data-material="tiles"]').click();
      await clickWorld(page, [3, 1.5, 6.2]);
      await expect(status).toHaveText(/Painted\./);
      expect(Object.values(scene().structures.walls.find((wall: { id: string }) => wall.id === 'room-1-west').materials)).toContain('tiles');

      await page.locator('#tool-furnish').click();
      await page.locator('[data-asset="prop.rock"]').click();
      await page.locator('#build-size').fill('0.8');
      await clickWorld(page, [4.5, 0, 7]);
      await expect(status).toHaveText(/Placed\./);
      expect(scene().models.find((model: { id: string }) => model.id === 'rock-1')).toBeTruthy();

      // The player walks in through the new door, around the rock.
      await preview.call('game.act', { type: 'QueueAction', actor: 'player', action: { kind: 'moveTo', x: 5.3, z: 6.2 } });
      await waitFor('the walk into the room', async () => {
        const state = await observe(preview);
        const at = state.actors.find((actor) => actor.id === 'player')!.position;
        return state.session.queue.length === 0 && Math.hypot(at[0]! - 5.3, at[2]! - 6.2) < 0.6;
      }, 60_000);
      // Looking at the room fades the walls in front of it, so what is inside can be seen.
      await page.locator('#scene').focus();
      await page.keyboard.press('KeyF');
      await page.waitForTimeout(1500);
      await page.screenshot({ path: evidence('editor-furnished') });

      await page.locator('#build-undo').click();
      await expect(status).toHaveText(/Undone\./);
      expect(scene().models.find((model: { id: string }) => model.id === 'rock-1')).toBeUndefined();

      await page.locator('#tool-generate').click();
      await page.locator('#texture-prompt').fill('pale green plaster');
      await page.locator('#generate-texture').click();
      await expect(page.locator('#build-jobs')).toContainText('GENERATOR_UNAVAILABLE', { timeout: 15_000 });
      await expect(page.locator('#build-jobs')).toContainText('ComfyUI is not running');
      await page.screenshot({ path: evidence('editor-generate-unavailable') });
    } finally {
      await preview.stop();
      rmSync(dir, { recursive: true, force: true });
    }
  });
});
