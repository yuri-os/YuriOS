import { execFileSync, spawn } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { DEFAULT_LOOK } from '@yuri3d/camera';
import { REPO, bodiesReady, startPreview, waitFor, type Preview } from './helpers.ts';

const EVIDENCE = resolve(REPO, 'artifacts/m3');
const PACKS = (session: any) => session.packs as Record<string, any>;
const session = async (preview: Preview) => (await preview.call('game.observe')).session;

const screenOf = (page: Page, point: readonly [number, number, number]) =>
  page.evaluate((p) => (window as any).__yuri3dScreenOf(p) as [number, number], point as [number, number, number]);

async function clickWorld(page: Page, point: readonly [number, number, number]) {
  const [x, y] = await screenOf(page, point);
  await page.mouse.click(x, y);
}

const plot = (state: any, id: string) => PACKS(state)['gameplay.farming'].plots.find((entry: any) => entry.id === id);

test.describe('M3: the playable slice', () => {
  test('plays with real clicks and keys, in both camera modes', async ({ page }) => {
    const preview = await startPreview({ scene: 'village', port: 8861, seed: 1 });
    try {
      await page.goto(preview.url);
      await bodiesReady(preview, 3);
      await expect(page.locator('#game-status')).toContainText('Day 1');
      await expect(page.locator('#game-status')).toContainText('60 g');

      // The hotbar takes the click, so nothing is ordered in the world behind it.
      const before = (await session(preview)).queue.length;
      await page.locator('#hotbar button[data-item="watering-can"]').click();
      await expect(page.locator('#hotbar button[data-item="watering-can"]')).toHaveAttribute('aria-pressed', 'true');
      expect((await session(preview)).queue.length).toBe(before);
      await page.keyboard.press('Digit2');
      await expect(page.locator('#hotbar button[data-item="radish-seeds"]')).toHaveAttribute('aria-pressed', 'true');

      // Planting, from a click on the soil.
      await clickWorld(page, plot(await session(preview), 'plot-0').position);
      await waitFor('planting', async () => plot(await session(preview), 'plot-0').crop === 'radish');
      await waitFor('the crop to show', () => page.evaluate(() => (window as any).__yuri3dPlayModels() === 4));

      // A person has two verbs, so the click asks which.
      const vita = () => session(preview).then(() => preview.call('game.observe')).then((seen) => seen.actors.find((actor: any) => actor.id === 'npc-vita').position as [number, number, number]);
      const [vx, vy, vz] = await vita();
      await clickWorld(page, [vx, vy + 1, vz]);
      await expect(page.locator('#verb-menu button')).toHaveCount(2);
      await page.locator('#verb-menu button[data-verb="talk"]').click();
      await waitFor('conversation', async () => (await session(preview)).conversation?.partner === 'npc-vita');
      await page.locator('#dialogue button').first().click();
      await expect(page.locator('#quest-log')).toContainText('First harvest');
      await page.locator('#dialogue button').first().click();
      await waitFor('the conversation to end', async () => (await session(preview)).conversation === null);

      // The stall, through its panel.
      const stall = (await session(preview)).interactables.find((item: any) => item.id === 'stall');
      await preview.call('game.act', { type: 'QueueAction', actor: 'player', action: { kind: 'interact', target: stall.id, verb: 'shop' } });
      await expect(page.locator('#shop-panel')).toBeVisible();
      await page.locator('button[data-trade="buy-radish-seeds"]').click();
      await expect(page.locator('#game-status')).toContainText('50 g');
      await page.screenshot({ path: join(EVIDENCE, 'shop-panel.png') });
      await page.locator('#shop-close').click();
      await expect(page.locator('#shop-panel')).toBeHidden();

      // First person: the same watering, aimed and pressed. Stand beside the plot first.
      await preview.call('game.act', { type: 'QueueAction', actor: 'player', action: { kind: 'interact', target: 'plot-1', verb: 'plant' } });
      await waitFor('second planting', async () => plot(await session(preview), 'plot-1').crop === 'radish');
      await page.locator('#camera-first-person').click();
      await waitFor('first person', async () => (await session(preview)).camera === 'firstPerson');
      if (!(await page.evaluate(() => document.pointerLockElement !== null))) await page.mouse.click(640, 360);
      await waitFor('pointer lock', () => page.evaluate(() => document.pointerLockElement !== null));
      // The real pointer, because a captured pointer decides where the view looks. It corrects itself
      // from what the world reports, since a browser may scale or drop movement.
      const seen = await preview.call('game.observe');
      const me = seen.actors.find((actor: any) => actor.id === 'player').position;
      const aim = plot(seen.session, 'plot-1').position;
      const wantedYaw = Math.atan2(aim[0] - me[0], aim[2] - me[2]);
      const wantedPitch = -Math.atan2(1.3, Math.max(0.3, Math.hypot(aim[0] - me[0], aim[2] - me[2])));
      let pointer = [640, 360] as [number, number];
      await page.mouse.move(pointer[0], pointer[1]);
      for (let i = 0; i < 12 && !/water/.test((await page.locator('#prompt').textContent()) ?? ''); i++) {
        const look = await session(preview);
        const yawError = Math.atan2(Math.sin(wantedYaw - look.lookYaw), Math.cos(wantedYaw - look.lookYaw));
        pointer = [pointer[0] - yawError / DEFAULT_LOOK.sensitivity, pointer[1] - (wantedPitch - look.lookPitch) / DEFAULT_LOOK.sensitivity];
        await page.mouse.move(pointer[0], pointer[1], { steps: 4 });
        await page.waitForTimeout(150);
      }
      await expect(page.locator('#prompt')).toContainText('water');
      await page.keyboard.press('KeyE');
      await waitFor('watering in first person', async () => PACKS(await session(preview))['gameplay.farming'].plots.some((entry: any) => entry.watered));
      await page.screenshot({ path: join(EVIDENCE, 'first-person-watered.png') });
    } finally {
      await preview.stop();
    }
  });

  test('plays the whole day loop through the bridge, with a view capturing it', async ({ page }) => {
    const preview = await startPreview({ scene: 'village', port: 8863, seed: 1 });
    try {
      await page.goto(preview.url);
      await bodiesReady(preview, 3);
      const report = await preview.call('scenario.run', { scenario: 'village-day-loop' });
      expect(report.steps.filter((step: any) => !step.ok)).toEqual([]);
      expect(report.ok).toBe(true);
      expect(report.replayMatches).toBe(true);
      expect(report.captures.filter((capture: any) => capture.skipped)).toEqual([]);
      expect(report.captures).toHaveLength(6);

      mkdirSync(EVIDENCE, { recursive: true });
      const artifacts = resolve(REPO, 'artifacts/captures');
      for (const capture of report.captures) copyFileSync(join(artifacts, capture.artifact), join(EVIDENCE, capture.artifact));
      copyFileSync(join(artifacts, report.artifact), join(EVIDENCE, report.artifact));

      // The view must show what the world says, including after a reload.
      await expect(page.locator('#game-status')).toContainText('Day 3');
      await expect(page.locator('#game-status')).toContainText('185 g');
      await expect(page.locator('#quest-log [data-quest="first-harvest"]')).toHaveAttribute('data-state', 'done');
    } finally {
      await preview.stop();
    }
  });

  test('a packaged game runs with no network, and saves and loads in the browser', async ({ page }) => {
    const out = mkdtempSync(join(tmpdir(), 'yuri3d-game-'));
    execFileSync(process.execPath, ['tools/build-game.ts', 'examples/m0-fixture', 'village', out], { cwd: REPO, stdio: 'pipe' });
    const server = spawn(process.execPath, [join(out, 'serve.mjs'), '8864'], { stdio: 'pipe' });
    try {
      await new Promise((done) => server.stdout.once('data', done));
      const elsewhere: string[] = [];
      await page.route('**/*', (route) => {
        const url = new URL(route.request().url());
        if (url.hostname === '127.0.0.1') return route.continue();
        elsewhere.push(url.href);
        return route.abort();
      });
      const errors: string[] = [];
      page.on('pageerror', (error) => errors.push(error.message));
      await page.goto('http://127.0.0.1:8864/');
      await waitFor('all three bodies', () => page.evaluate(() => (window as any).__yuri3dStats?.bodiesReady === 3));
      await expect(page.locator('#game-status')).toContainText('Day 1');
      await expect(page.locator('#inspect')).toBeHidden();
      await page.keyboard.press('F2');
      await expect(page.locator('#inspector')).toBeHidden();

      await page.locator('#hotbar button[data-item="radish-seeds"]').click();
      await page.locator('#save').click();
      await expect(page.locator('#notice')).toContainText('Saved');
      await page.locator('#load').click();
      await expect(page.locator('#notice')).toContainText('Loaded');
      await expect(page.locator('#game-status')).toContainText('60 g');
      await page.screenshot({ path: join(EVIDENCE, 'packaged-game.png') });

      expect(elsewhere).toEqual([]);
      expect(errors).toEqual([]);
    } finally {
      server.kill();
      rmSync(out, { recursive: true, force: true });
    }
  });
});
