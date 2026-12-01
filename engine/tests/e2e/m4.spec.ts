import { execFileSync, spawn } from 'node:child_process';
import { mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { expect, test } from '@playwright/test';
import { REPO, bodiesReady, startPreview, waitFor, type Preview } from './helpers.ts';

const EVIDENCE = resolve(REPO, 'artifacts/m4');
const observe = async (preview: Preview) => (await preview.call('game.observe')).session;
const packs = (session: any) => session.packs as Record<string, any>;
const player = async (preview: Preview) => (await preview.call('game.observe')).actors.find((actor: any) => actor.id === 'player');
const evidence = (name: string) => {
  mkdirSync(EVIDENCE, { recursive: true });
  return resolve(EVIDENCE, `${name}.png`);
};

test.describe('M4: genre portability', () => {
  test('horror: real keys keep moving through a camera cut, and the page shows the fight', async ({ page }) => {
    const preview = await startPreview({ scene: 'horror-room', port: 8871, seed: 1 });
    try {
      await page.goto(preview.url);
      await bodiesReady(preview, 2);
      await page.screenshot({ path: evidence('horror-west-room') });
      expect((await observe(preview)).cameraZone).toBe('west-room');
      await expect(page.locator('#horror-panel')).toContainText('Health 100 / 100');
      // This game has no money, so there is no funds label, and dying is the only time to offer a way back.
      await expect(page.locator('#game-status')).toBeHidden();
      await expect(page.locator('#restore-checkpoint')).toBeHidden();
      await expect(page.locator('#camera-life-sim')).toBeHidden();
      await expect(page.locator('#camera-fixed')).toHaveAttribute('aria-pressed', 'true');
      const west = await page.evaluate(() => (window as any).__yuri3dCamera());
      expect(west.position[0]).toBeCloseTo(-11.2, 1);

      // Forward in this camera heads into the room, away from the corner it looks out from.
      const start = (await player(preview)).position;
      await page.keyboard.down('KeyW');
      await waitFor('the player to move', async () => (await player(preview)).position[0] > start[0] + 0.5, 15_000);
      await page.keyboard.up('KeyW');

      // There is no ground to click under this camera, so the walks here come through the bridge.
      await preview.call('game.act', { type: 'QueueAction', actor: 'player', action: { kind: 'interact', target: 'key-on-floor', verb: 'collect' } });
      await waitFor('the key', async () => packs(await observe(preview))['gameplay.inventory'].items.some((item: any) => item.item === 'brass-key'));
      await waitFor('the key model to go', () => page.evaluate(() => (window as any).__yuri3dPlayModels() === 1));

      await preview.call('game.act', { type: 'QueueAction', actor: 'player', action: { kind: 'moveTo', x: -1, z: 0 } });
      await waitFor('the walk to the door', async () => (await observe(preview)).queue.length === 0, 60_000);

      // The real E key uses the door, and the door disappears from the view.
      await waitFor('the prompt', async () => (await page.locator('#prompt').textContent())?.includes('unlock Iron door'), 10_000);
      await page.keyboard.press('KeyE');
      await waitFor('the door to open', () => page.evaluate(() => (window as any).__yuri3dPropState().hidden.includes('door')), 10_000);
      await page.screenshot({ path: evidence('horror-door-open') });

      // Holding a key across the border: the camera changes, and the movement does not.
      const changesBefore = await page.evaluate(() => (window as any).__yuri3dZoneChanges());
      await page.keyboard.down('KeyD');
      await waitFor('a cut', async () => (await page.evaluate(() => (window as any).__yuri3dZoneChanges())) > changesBefore, 20_000);
      const during = await player(preview);
      await page.waitForTimeout(250);
      const after = await player(preview);
      await page.keyboard.up('KeyD');
      const dx = after.position[0] - during.position[0];
      const dz = after.position[2] - during.position[2];
      expect(Math.hypot(dx, dz)).toBeGreaterThan(0.1);
      await page.screenshot({ path: evidence('horror-after-cut') });
      await preview.call('game.act', { type: 'QueueAction', actor: 'player', action: { kind: 'moveTo', x: 5, z: 0 } });

      // Death and the way back, through the buttons a player has.
      await waitFor('the fight to end', async () => packs(await observe(preview))['gameplay.horror'].dead, 90_000);
      await expect(page.locator('#horror-panel')).toContainText('You died');
      await page.screenshot({ path: evidence('horror-dead') });
      await page.locator('#restore-checkpoint').click();
      await waitFor('the way back', async () => !packs(await observe(preview))['gameplay.horror'].dead, 10_000);
      await expect(page.locator('#horror-panel')).toContainText('Health 100 / 100');
      await expect(page.locator('#restore-checkpoint')).toBeHidden();
      await page.screenshot({ path: evidence('horror-restored') });
    } finally {
      await preview.stop();
    }
  });

  test('horror: the third-person camera follows the pointer and stays out of walls', async ({ page }) => {
    const preview = await startPreview({ scene: 'horror-room', port: 8872, seed: 1 });
    try {
      await page.goto(preview.url);
      await bodiesReady(preview, 2);
      await page.locator('#camera-third-person').click();
      await waitFor('the camera', async () => (await observe(preview)).camera === 'thirdPerson', 10_000);
      await waitFor('pointer capture', () => page.evaluate(() => document.pointerLockElement !== null), 10_000).catch(async () => {
        await page.mouse.click(640, 400);
        await waitFor('pointer capture on click', () => page.evaluate(() => document.pointerLockElement !== null), 10_000);
      });
      const before = (await observe(preview)).lookYaw;
      // The capture is real, but a move from Playwright while captured arrives as +x then -x, which
      // cancels out. A real mouse does not do that, so this sends the one event a mouse would.
      await waitFor('the view to turn', async () => {
        // Windows closing around this one can take the capture away, so it is checked each time.
        if (!(await page.evaluate(() => document.pointerLockElement !== null))) await page.mouse.click(640, 400);
        await page.evaluate(() => window.dispatchEvent(new PointerEvent('pointermove', { movementX: 120, movementY: 0 })));
        await page.waitForTimeout(200);
        return Math.abs((await observe(preview)).lookYaw - before) > 0.05;
      }, 20_000);
      await page.keyboard.down('KeyW');
      await page.waitForTimeout(1500);
      await page.keyboard.up('KeyW');
      const camera = await page.evaluate(() => (window as any).__yuri3dCamera());
      expect(Math.abs(camera.position[0])).toBeLessThan(12);
      expect(Math.abs(camera.position[2])).toBeLessThan(8);
      await page.screenshot({ path: evidence('horror-third-person') });
    } finally {
      await preview.stop();
    }
  });

  test('cozy: places and turns furniture with real clicks, and keeps it through a save', async ({ page }) => {
    const preview = await startPreview({ scene: 'cozy-room', port: 8873, seed: 1 });
    try {
      await page.goto(preview.url);
      await bodiesReady(preview, 1);
      await expect(page.locator('#building-panel')).toContainText('Lamp');
      // The funds are readable, not hidden under the panel.
      await expect(page.locator('#game-status')).toContainText(' g');
      const fundsBox = (await page.locator('#game-status').boundingBox())!;
      const panelBox = (await page.locator('#building-panel').boundingBox())!;
      expect(fundsBox.y + fundsBox.height).toBeLessThanOrEqual(panelBox.y);
      const screenOf = (x: number, z: number) => page.evaluate((p) => (window as any).__yuri3dScreenOf(p) as [number, number], [x, 0, z]);
      const clickFloor = async (x: number, z: number) => {
        const [sx, sy] = await screenOf(x, z);
        await page.mouse.click(sx, sy);
      };
      const building = async () => packs(await observe(preview))['gameplay.building'];

      await page.locator('[data-build="lamp"]').click();
      await expect(page.locator('[data-build="lamp"]')).toHaveAttribute('aria-pressed', 'true');
      await clickFloor(2, 0);
      await waitFor('the lamp', async () => (await building()).placed.length === 1, 10_000);
      await waitFor('the lamp to show', () => page.evaluate(() => (window as any).__yuri3dPropState().placed === 1), 10_000);
      // A second click on it is refused, and says why.
      await clickFloor(2, 0);
      await expect(page.locator('#notice')).toContainText('already there');
      expect((await observe(preview)).queue.length).toBe(0);
      await page.locator('[data-build="lamp"]').click();

      await page.locator('[data-build="sofa"]').click();
      await page.locator('[data-build="turn"]').click();
      await clickFloor(-2, 0);
      await waitFor('the sofa', async () => (await building()).placed.length === 2, 10_000);
      expect((await building()).placed[1].rotation).toBe(1);
      await page.locator('[data-build="sofa"]').click();
      await page.locator('[data-build="turn-last"]').click();
      await waitFor('the turn', async () => (await building()).placed[1].rotation === 2, 10_000);
      await page.screenshot({ path: evidence('cozy-furnished') });

      await page.locator('[data-build="undo"]').click();
      await waitFor('the undo', async () => (await building()).placed[1].rotation === 1, 10_000);

      await page.locator('#save').click();
      await expect(page.locator('#notice')).toContainText('Saved');
      await page.locator('[data-build="undo"]').click();
      await waitFor('the sofa to go', async () => (await building()).placed.length === 1, 10_000);
      await page.locator('#load').click();
      await waitFor('the room to return', async () => (await building()).placed.length === 2, 10_000);
      await waitFor('it to show again', () => page.evaluate(() => (window as any).__yuri3dPropState().placed === 2), 10_000);

      // The activity, played with a real key against the marker on screen.
      const [tableX, tableY] = await page.evaluate((p) => (window as any).__yuri3dScreenOf(p) as [number, number], [-3.5, 0.8, -3.5]);
      await page.mouse.click(tableX, tableY);
      await waitFor('the activity', async () => packs(await observe(preview))['gameplay.activities'].current, 60_000);
      await expect(page.locator('#activity-panel')).toBeVisible();
      await page.screenshot({ path: evidence('cozy-activity') });
      await waitFor('the marker in the window', async () => packs(await observe(preview))['gameplay.activities'].current?.inWindow, 30_000);
      await page.keyboard.press('Space');
      await waitFor('it to finish', async () => packs(await observe(preview))['gameplay.activities'].current === null, 30_000);
    } finally {
      await preview.stop();
    }
  });

  test('dating: plays through with clicks, and saves mid-conversation, with no 3D', async ({ page }) => {
    const preview = await startPreview({ scene: 'dating-route', port: 8874, seed: 1 });
    try {
      const requests: string[] = [];
      page.on('request', (request) => requests.push(request.url()));
      await page.goto(preview.url);
      await expect(page.locator('#story')).toBeVisible();
      await expect(page.locator('#story-text')).toContainText('Rain taps');
      await expect(page.locator('#scene')).toBeHidden();
      await page.screenshot({ path: evidence('dating-start') });

      await page.locator('#story-next').click();
      await expect(page.locator('#story-speaker')).toHaveText('Mika');
      await expect(page.locator('#story-portrait')).toBeVisible();
      await waitFor('the portrait to draw', () => page.locator('#story-portrait').evaluate((image: HTMLImageElement) => image.complete && image.naturalWidth > 0), 10_000);
      await page.screenshot({ path: evidence('dating-portrait') });
      await page.keyboard.press('Space');
      await expect(page.locator('#story-speaker')).toHaveText('Ren');
      await page.locator('#story-next').click();
      await expect(page.locator('#story-choices button')).toHaveCount(3);
      await page.locator('#story-choices button').first().click();
      await expect(page.locator('#story-points')).toContainText('Mika 2');
      await page.locator('#story-next').click();
      await expect(page.locator('#story-text')).toContainText('rain is easing');

      await page.locator('#story-save').click();
      await expect(page.locator('#notice')).toContainText('Saved');
      await page.locator('#story-choices button').first().click();
      await page.locator('#story-next').click();
      await expect(page.locator('#story-speaker')).toContainText('Tea for two');
      await page.screenshot({ path: evidence('dating-ending') });

      await page.locator('#story-load').click();
      await expect(page.locator('#story-text')).toContainText('rain is easing');
      await expect(page.locator('#story-points')).toContainText('Mika 2');
      await page.locator('#story-choices button').nth(1).click();
      await page.locator('#story-next').click();
      await expect(page.locator('#story-speaker')).toContainText('Another day');

      await page.locator('#story-history').click();
      await expect(page.locator('#story-log')).toContainText('Mika:');
      // A world view would have fetched the renderer's code and these models by now.
      expect(requests.filter((url) => /world-view|three|rapier|\.vrm|\.glb/.test(url))).toEqual([]);
    } finally {
      await preview.stop();
    }
  });

  test('dating: a packaged game runs from its own files and never loads the renderer or physics', async ({ page }) => {
    const out = mkdtempSync(join(tmpdir(), 'yuri3d-story-'));
    execFileSync(process.execPath, ['tools/build-game.ts', 'examples/m0-fixture', 'dating-route', out], { cwd: REPO, stdio: 'ignore' });
    const server = spawn(process.execPath, [join(out, 'serve.mjs'), '8875'], { stdio: 'ignore' });
    try {
      const outside: string[] = [];
      const scripts: string[] = [];
      page.on('request', (request) => {
        if (!request.url().startsWith('http://127.0.0.1:8875/')) outside.push(request.url());
        if (request.resourceType() === 'script') scripts.push(request.url());
      });
      await waitFor('the server', async () => (await fetch('http://127.0.0.1:8875/').catch(() => null))?.ok, 10_000);
      await page.goto('http://127.0.0.1:8875/');
      await expect(page.locator('#story-text')).toContainText('Rain taps');
      await page.locator('#story-next').click();
      await expect(page.locator('#story-speaker')).toHaveText('Mika');
      expect(outside).toEqual([]);
      expect(scripts.filter((url) => /world-view|inspector|rapier/i.test(url))).toEqual([]);
      await expect(page.locator('#panel')).toBeHidden();
    } finally {
      server.kill('SIGTERM');
      rmSync(out, { recursive: true, force: true });
    }
  });
});
