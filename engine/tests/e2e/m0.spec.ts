import { copyFile, mkdir, stat } from 'node:fs/promises';
import { join } from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { REPO, bodiesReady, startPreview, waitFor, type Preview } from './helpers.ts';

const EVIDENCE = join(REPO, 'artifacts', 'm0');

const watchErrors = (page: Page) => {
  const errors: string[] = [];
  page.on('pageerror', (error) => errors.push(`pageerror: ${error.message}`));
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(`console: ${message.text()} (${message.location().url})`);
  });
  return errors;
};

async function keep(preview: Preview, name: string) {
  const capture = await preview.call('game.capture');
  await mkdir(EVIDENCE, { recursive: true });
  const target = join(EVIDENCE, `${name}.png`);
  await copyFile(capture.path, target);
  expect((await stat(target)).size).toBeGreaterThan(10_000);
  return capture;
}

const actor = async (preview: Preview, id: string) =>
  (await preview.call('game.observe')).actors.find((a: { id: string }) => a.id === id);

test.describe.serial('M0 exit evidence', () => {
  test('a VRM 0.x character is capsule-driven by real keys and by an agent, and is captured', async ({ page }) => {
    const errors = watchErrors(page);
    const preview = await startPreview({ port: 8771 });
    try {
      await page.goto(preview.url);
      const view = await bodiesReady(preview, 2);
      console.log('Renderer:', view.gpu, '| diagnostics:', view.diagnostics);
      expect(view.diagnostics.join()).not.toMatch(/procedural stand-in/);
      await keep(preview, 'vrm0-spawn');

      // The real browser input path.
      const start = await actor(preview, 'player');
      await page.locator('#scene').click();
      await page.keyboard.down('KeyW');
      await waitFor('player to walk', async () => {
        const now = await actor(preview, 'player');
        return now.position[2] < start.position[2] - 0.7 && now.mode === 'walk' ? now : null;
      }, 15_000);
      await keep(preview, 'vrm0-walking-keyboard');
      await waitFor('steady walk', async () => (await actor(preview, 'player')).position[2] < start.position[2] - 2.2, 15_000);
      await keep(preview, 'vrm0-walking-steady');
      await page.keyboard.up('KeyW');
      await waitFor('player to stop', async () => (await actor(preview, 'player')).mode === 'idle', 5_000);

      // Focus loss must not leave a key held.
      await page.keyboard.down('KeyS');
      await waitFor('player to move again', async () => (await actor(preview, 'player')).speed > 1, 5_000);
      await page.evaluate(() => window.dispatchEvent(new Event('blur')));
      await waitFor('player to stop on blur', async () => (await actor(preview, 'player')).mode === 'idle', 5_000);
      await page.keyboard.up('KeyS');

      // The semantic path, through the same rules.
      const act = await preview.call('game.act', { type: 'MoveTo', actor: 'player', x: -1, z: 1.5 });
      expect(act.requestId).toBeTruthy();
      await waitFor('agent move to finish', async () => {
        const now = await actor(preview, 'player');
        return Math.hypot(now.position[0] + 1, now.position[2] - 1.5) < 0.2 ? now : null;
      }, 15_000);
      await keep(preview, 'vrm0-after-agent-move');

      // Navigation takes it around the wall. Failing cleanly when no way exists is tested in M1.
      await preview.call('game.act', { type: 'MoveTo', actor: 'player', x: -1, z: -8 });
      await waitFor('arrival behind the wall', async () => {
        const now = await actor(preview, 'player');
        return Math.hypot(now.position[0] + 1, now.position[2] + 8) < 0.3 ? now : null;
      }, 30_000);
      await keep(preview, 'vrm0-around-wall');
      expect(errors).toEqual([]);
    } finally {
      await preview.stop();
    }
  });

  test('the world outlives its views, and a new view picks up current state', async ({ browser }) => {
    const preview = await startPreview({ port: 8772 });
    try {
      const first = await browser.newPage();
      await first.goto(preview.url);
      await bodiesReady(preview, 2);
      await preview.call('game.act', { type: 'MoveTo', actor: 'player', x: 3, z: 3 });
      await first.close();

      await waitFor('view to detach', async () => (await preview.call('game.observe')).performance.views === 0, 10_000);
      const before = await (await fetch(`${preview.base}/health`)).json() as { tick: number };
      await waitFor('player to arrive with no view', async () => {
        const now = await actor(preview, 'player');
        return Math.hypot(now.position[0] - 3, now.position[2] - 3) < 0.2 ? now : null;
      }, 15_000);
      const after = await (await fetch(`${preview.base}/health`)).json() as { tick: number; views: number };
      expect(after.views).toBe(0);
      expect(after.tick).toBeGreaterThan(before.tick + 30);
      await expect(preview.call('game.capture')).rejects.toThrow(/NO_VIEW/);

      const second = await browser.newPage();
      await second.goto(preview.url);
      await bodiesReady(preview, 2);
      const capture = await keep(preview, 'view-rejoined-current-state');
      expect(capture.viewport[0]).toBeGreaterThan(0);
      await second.close();
    } finally {
      await preview.stop();
    }
  });

  test('a VRM 1.0 model loads, walks and renders', async ({ page }) => {
    const errors = watchErrors(page);
    const preview = await startPreview({ port: 8773, scene: 'vrm1' });
    try {
      await page.goto(preview.url);
      await bodiesReady(preview, 2);
      await keep(preview, 'vrm1-spawn');
      await preview.call('game.act', { type: 'MoveTo', actor: 'player', x: 2, z: 2 });
      await waitFor('walk', async () => (await actor(preview, 'player')).mode === 'walk', 5_000);
      await keep(preview, 'vrm1-walking');
      expect(errors).toEqual([]);
    } finally {
      await preview.stop();
    }
  });

  test('a static build can run the same world inside the page', async ({ page }) => {
    const errors = watchErrors(page);
    const preview = await startPreview({ port: 8774 });
    try {
      await page.goto(`${preview.base}/?sim=page`);
      const stats = await waitFor('page world bodies', () => page.evaluate(() => {
        const current = (window as unknown as { __yuri3dStats?: { bodiesReady: number; fps: number } }).__yuri3dStats;
        return current?.bodiesReady === 2 ? current : null;
      }));
      expect(stats.fps).toBeGreaterThan(0);
      expect((await preview.call('game.observe')).performance.views).toBe(0);
      expect(errors).toEqual([]);
    } finally {
      await preview.stop();
    }
  });

  test('a missing or invalid token gets no view and shows why', async ({ page }) => {
    const preview = await startPreview({ port: 8775 });
    try {
      await page.goto(preview.base);
      await expect(page.locator('#error')).toContainText('view token');
      await page.goto(`${preview.base}/?token=wrong`);
      await expect(page.locator('#error')).toContainText('Disconnected');
      expect((await preview.call('game.observe')).performance.views).toBe(0);
    } finally {
      await preview.stop();
    }
  });
});
