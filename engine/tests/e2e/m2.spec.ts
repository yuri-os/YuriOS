import { copyFile, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { copyFixture } from '../support/fixture.ts';
import { join } from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { REPO, bodiesReady, startPreview, waitFor, type Preview } from './helpers.ts';

const EVIDENCE = join(REPO, 'artifacts', 'm2');

test.describe('M2 art profiles', () => {
  for (const [index, profile] of ['anime-life-sim', 'atmospheric-horror', 'cozy-painted'].entries()) {
    test(`${profile} renders in both camera modes`, async ({ page }) => {
      const problems: string[] = [];
      page.on('pageerror', (error) => problems.push(String(error)));
      page.on('console', (message) => { if (message.type() === 'error') problems.push(message.text()); });
      const preview = await startPreview({ port: 8840 + index, scene: 'm1', seed: 3 });
      const capture = async (name: string) => {
        await mkdir(EVIDENCE, { recursive: true });
        await copyFile((await preview.call('game.capture')).path, join(EVIDENCE, `${profile}-${name}.png`));
      };
      try {
        await page.setViewportSize({ width: 1280, height: 720 });
        await page.goto(`${preview.url}&profile=${profile}`);
        await bodiesReady(preview, 2);
        expect(await page.evaluate(() => (window as unknown as { __yuri3dArtProfile(): string }).__yuri3dArtProfile())).toBe(profile);
        await page.waitForTimeout(500);
        await capture('life-sim');

        // Face the other actor, so the character can be judged from the first-person camera too.
        const { actors } = await preview.call('game.observe');
        const at = (id: string) => actors.find((actor: { id: string }) => actor.id === id).position;
        const other = actors.find((actor: { id: string }) => actor.id !== 'player').id;
        await preview.call('game.act', { type: 'SetCamera', camera: 'firstPerson' });
        await waitFor('first person', async () => (await preview.call('game.observe')).session.camera === 'firstPerson' || null);
        await preview.call('game.input', { keys: [], look: { yaw: Math.atan2(at(other)[0] - at('player')[0], at(other)[2] - at('player')[2]), pitch: 0 } });
        await page.waitForTimeout(700);
        await capture('first-person');
        expect(problems).toEqual([]);
      } finally {
        await preview.stop();
      }
    });
  }

  test('an unknown profile keeps the project default and reports it', async ({ page }) => {
    const preview = await startPreview({ port: 8843, scene: 'm1', seed: 3 });
    try {
      await page.goto(`${preview.url}&profile=not-a-profile`);
      await bodiesReady(preview, 2);
      expect(await page.evaluate(() => (window as unknown as { __yuri3dArtProfile(): string }).__yuri3dArtProfile())).toBe('anime-life-sim');
      await waitFor('diagnostic', async () => (await preview.call('game.observe')).performance.view.diagnostics.some((line: string) => line.includes('not-a-profile')) || null);
    } finally {
      await preview.stop();
    }
  });
});

test.describe('M2 farm scene', () => {
  const open = async (page: Page, port: number, project?: string) => {
    const problems: string[] = [];
    page.on('pageerror', (error) => problems.push(String(error)));
    page.on('console', (message) => { if (message.type() === 'error') problems.push(message.text()); });
    const preview = await startPreview({ port, scene: 'farm', seed: 3, ...(project ? { project } : {}) });
    await page.setViewportSize({ width: 1280, height: 720 });
    await page.goto(preview.url);
    await bodiesReady(preview, 3);
    return { preview, problems };
  };
  const capture = async (preview: Preview, name: string) => {
    await mkdir(EVIDENCE, { recursive: true });
    await copyFile((await preview.call('game.capture')).path, join(EVIDENCE, `${name}.png`));
  };

  test('renders placed models in both camera modes, and they cost few draws', async ({ page }) => {
    const { preview, problems } = await open(page, 8850);
    try {
      await page.waitForTimeout(1500);
      await capture(preview, 'farm-life-sim');
      const { performance } = await preview.call('game.observe');
      expect(performance.view.diagnostics.filter((line: string) => line.startsWith('asset'))).toEqual([]);
      expect(performance.view.drawCalls).toBeLessThan(450);

      await preview.call('game.act', { type: 'SetCamera', camera: 'firstPerson' });
      await waitFor('first person', async () => (await preview.call('game.observe')).session.camera === 'firstPerson' || null);
      await preview.call('game.input', { keys: [], look: { yaw: 1.57, pitch: -0.15 } });
      await page.waitForTimeout(700);
      await capture(preview, 'farm-first-person-field');
      await preview.call('game.input', { keys: [], look: { yaw: -2.3, pitch: 0.05 } });
      await page.waitForTimeout(700);
      await capture(preview, 'farm-first-person-house');
      expect(problems).toEqual([]);
    } finally {
      await preview.stop();
    }
  });

  test('a reload swaps the world in an open page, and a broken project changes nothing', async ({ page }) => {
    const dir = await copyFixture('yuri3d-reload-', () => true);
    const { preview, problems } = await open(page, 8851, dir);
    try {
      const scenePath = join(dir, 'scenes/farm.scene.json');
      const original = await readFile(scenePath, 'utf8');
      const scene = JSON.parse(original);
      const modelCount = () => page.evaluate(() => (window as unknown as { __yuri3dModelCount(): number }).__yuri3dModelCount());
      await waitFor('models placed', async () => (await modelCount()) > 0 || null);
      const before = await modelCount();

      // Broken file: the bridge reports it, and the world keeps running with its models.
      await writeFile(scenePath, '{ not json');
      const tick = (await preview.call('game.observe')).tick;
      await expect(preview.call('project.reload')).rejects.toThrow(/RELOAD_FAILED|previous world/);
      await page.waitForTimeout(400);
      expect((await preview.call('game.observe')).tick).toBeGreaterThan(tick);
      expect(await modelCount()).toBe(before);

      // Valid but bad content: refused the same way.
      await writeFile(scenePath, JSON.stringify({ ...scene, models: [{ id: 'x', asset: 'prop.nothing', position: [0, 0, 0] }] }));
      await expect(preview.call('project.reload')).rejects.toThrow(/unknown asset/);
      expect(await modelCount()).toBe(before);

      // A good edit shows up in the open page.
      const moved = { ...scene, entities: scene.entities.filter((entity: { id: string }) => entity.id !== 'npc-vita'), models: scene.models.filter((model: { asset: string }) => model.asset !== 'prop.tree') };
      await writeFile(scenePath, JSON.stringify(moved));
      await preview.call('project.reload');
      await waitFor('fewer models', async () => (await modelCount()) < before || null);
      await bodiesReady(preview, 2);
      const { actors } = await preview.call('game.observe');
      expect(actors.map((actor: { id: string }) => actor.id)).not.toContain('npc-vita');
      await page.waitForTimeout(800);
      await capture(preview, 'farm-after-reload');
      expect(problems).toEqual([]);
    } finally {
      await preview.stop();
      await rm(dir, { recursive: true, force: true });
    }
  });
});

test.describe('M2 inspector', () => {
  test('shows the world, draws overlays, steps time and takes a screenshot', async ({ page }) => {
    const problems: string[] = [];
    page.on('pageerror', (error) => problems.push(String(error)));
    page.on('console', (message) => { if (message.type() === 'error') problems.push(message.text()); });
    const preview = await startPreview({ port: 8852, scene: 'farm', seed: 3 });
    const overlays = () => page.evaluate(() => (window as unknown as { __yuri3dOverlays(): string[] }).__yuri3dOverlays());
    try {
      await page.setViewportSize({ width: 1280, height: 720 });
      await page.goto(preview.url);
      await bodiesReady(preview, 3);
      await expect(page.locator('#inspector')).toBeHidden();

      await page.locator('#inspect').click();
      await expect(page.locator('#inspect-tree')).toContainText('house');
      await expect(page.locator('#inspect-summary')).toContainText('anime-life-sim');
      await expect(page.locator('#inspect-tree')).toContainText('player');

      await page.locator('#inspect-tree button[data-id="npc-vita"]').click();
      await expect(page.locator('#inspect-properties')).toContainText('This well has never run dry');
      expect(await overlays()).toContain('selection');

      await page.locator('#inspect-colliders').check();
      await page.locator('#inspect-nav').check();
      await waitFor('overlays', async () => ((await overlays()).includes('nav') && (await overlays()).includes('invisible-colliders')) || null);
      // Sampled before any capture, because a capture blocks the page and shows up as a slow frame.
      await page.waitForTimeout(3500);
      const open = (await preview.call('game.observe')).performance.view;
      console.log(`Panel open with overlays: ${open.fps} fps, p95 ${open.frameMsP95} ms, update ${open.updateMsP50} ms, render ${open.renderMsP50} ms, ${open.drawCalls} draws`);
      await copyFile((await preview.call('game.capture')).path, join(EVIDENCE, 'inspector-overlays.png'));
      await page.screenshot({ path: join(EVIDENCE, 'inspector-panel.png') });

      await page.locator('#inspect-pause').click();
      await waitFor('paused', async () => (await preview.call('game.observe')).paused || null);
      const tick = (await preview.call('game.observe')).tick;
      await page.locator('#inspector button', { hasText: 'Step 10' }).click();
      await waitFor('stepped', async () => (await preview.call('game.observe')).tick === tick + 10 || null);
      await page.waitForTimeout(300);
      expect((await preview.call('game.observe')).tick).toBe(tick + 10);
      await expect(page.locator('#inspect-summary')).toContainText('(paused)');
      await page.locator('#inspect-pause').click();
      await waitFor('running', async () => !(await preview.call('game.observe')).paused || null);

      const [download] = await Promise.all([page.waitForEvent('download'), page.locator('#inspector button', { hasText: 'Screenshot' }).click()]);
      expect(download.suggestedFilename()).toMatch(/^yuri3d-farm-\d+\.png$/);

      // A key pressed in the panel must not also act on the world.
      await page.locator('#inspect-pause').focus();
      await page.keyboard.press('KeyV');
      await page.waitForTimeout(200);
      expect((await preview.call('game.observe')).session.camera).toBe('lifeSim');

      await page.keyboard.press('F2');
      await expect(page.locator('#inspector')).toBeHidden();
      expect(await overlays()).toEqual([]);
      await page.waitForTimeout(3500);
      const closed = (await preview.call('game.observe')).performance.view;
      console.log(`Panel closed: ${closed.fps} fps, p95 ${closed.frameMsP95} ms, update ${closed.updateMsP50} ms, render ${closed.renderMsP50} ms, ${closed.drawCalls} draws`);
      expect(problems).toEqual([]);
    } finally {
      await preview.stop();
    }
  });

  test('edits the project: preview, apply, refuse, undo and redo, keeping the file readable', async ({ page }) => {
    const dir = await copyFixture('yuri3d-edit-', () => true);
    const problems: string[] = [];
    page.on('pageerror', (error) => problems.push(String(error)));
    page.on('console', (message) => { if (message.type() === 'error') problems.push(message.text()); });
    const preview = await startPreview({ port: 8853, scene: 'farm', seed: 3, project: dir });
    try {
      await page.setViewportSize({ width: 1280, height: 720 });
      await page.goto(preview.url);
      await bodiesReady(preview, 3);
      const scenePath = join(dir, 'scenes/farm.scene.json');
      const original = await readFile(scenePath, 'utf8');
      const status = page.locator('#inspect-edit-status');
      const source = page.locator('#inspect-source');
      const apply = page.locator('#inspect-edit-apply');

      await page.keyboard.press('F2');
      await expect(page.locator('#inspect-edit-undo')).toBeDisabled();
      await expect(source).toBeDisabled();
      await page.locator('#inspect-tree button[data-id="well"]').click();
      await expect(source).toHaveValue(/"asset": "prop.well"/);
      const authored = await source.inputValue();

      // Typing in the box must not reach the game, whose keys include V for the camera.
      await source.fill(authored.replace(/"position": \[[^\]]*\]/, '"position": [8, 0, 8]'));
      await source.press('v');
      await source.press('Backspace');
      await page.waitForTimeout(200);
      expect((await preview.call('game.observe')).session.camera).toBe('lifeSim');

      await page.locator('#inspect-edit-preview').click();
      await expect(page.locator('#inspect-diff')).toContainText('+      "position": [8, 0, 8]');
      await expect(status).toContainText('Nothing is saved');
      expect(await readFile(scenePath, 'utf8')).toBe(original);

      await apply.click();
      await expect(status).toContainText('Applied');
      await expect(page.locator('#inspect-edit-undo')).toBeEnabled();
      const edited = await readFile(scenePath, 'utf8');
      expect(edited.split('\n').filter((line, i) => line !== original.split('\n')[i])).toEqual(['      "position": [8, 0, 8],']);
      // The selection outlasts the world being replaced, and shows the new value.
      await expect(source).toHaveValue(/"position": \[8, 0, 8\]/);
      await expect(page.locator('#inspect-tree button[data-id="well"]')).toHaveAttribute('aria-current', 'true');

      await source.fill('{ not json');
      await apply.click();
      await expect(status).toContainText('not valid JSON');
      await expect(source).toHaveValue('{ not json');
      await source.fill(authored.replace('"prop.well"', '"prop.missing"'));
      await apply.click();
      await expect(status).toContainText('INVALID_EDIT');
      expect(await readFile(scenePath, 'utf8')).toBe(edited);

      await page.locator('#inspect-edit-undo').click();
      await expect(status).toContainText('Undone');
      expect(await readFile(scenePath, 'utf8')).toBe(original);
      await page.locator('#inspect-edit-redo').click();
      await expect(status).toContainText('Redone');
      expect(await readFile(scenePath, 'utf8')).toBe(edited);

      await page.locator('#inspect-edit-delete').click();
      await expect(status).toContainText('Deleted');
      await expect(page.locator('#inspect-tree button[data-id="well"]')).toHaveCount(0);
      await expect(source).toBeDisabled();
      await page.locator('#inspect-edit-undo').click();
      await expect(page.locator('#inspect-tree button[data-id="well"]')).toHaveCount(1);
      expect(await readFile(scenePath, 'utf8')).toBe(edited);

      await page.screenshot({ path: join(EVIDENCE, 'inspector-edit.png') });
      expect(problems).toEqual([]);
    } finally {
      await preview.stop();
      await rm(dir, { recursive: true, force: true });
    }
  });

  test('a generated prop can be placed in the running scene, and shows up', async ({ page }) => {
    const dir = await copyFixture('yuri3d-generate-', () => true);
    const problems: string[] = [];
    page.on('pageerror', (error) => problems.push(String(error)));
    page.on('console', (message) => { if (message.type() === 'error') problems.push(message.text()); });
    const preview = await startPreview({ port: 8854, scene: 'farm', seed: 3, project: dir });
    try {
      await page.setViewportSize({ width: 1280, height: 720 });
      await page.goto(preview.url);
      await bodiesReady(preview, 3);
      const modelCount = () => page.evaluate(() => (window as unknown as { __yuri3dModelCount(): number }).__yuri3dModelCount());
      await waitFor('models placed', async () => (await modelCount()) > 0 || null);
      const before = await modelCount();

      const job = await preview.call('asset.generate', {
        assetId: 'prop.tower',
        category: 'prop',
        provider: 'procedural',
        params: { parts: [
          { shape: 'box', size: [1.6, 3, 1.6], color: '#d94f4f', position: [0, 1.5, 0] },
          { shape: 'cylinder', radiusTop: 0, radiusBottom: 1.3, height: 1.2, sides: 4, color: '#3c6fd1', position: [0, 3.6, 0] },
        ] },
      });
      const done = await waitFor('the job to finish', async () => {
        const status = await preview.call('asset.status', { job: job.id });
        return status.state === 'succeeded' || status.state === 'failed' ? status : null;
      });
      expect(done.error).toBeUndefined();
      expect(done.state).toBe('succeeded');

      await preview.call('project.edit', { action: 'apply', edits: [{ ops: [{ op: 'add', path: 'models', value: { id: 'tower', asset: 'prop.tower', position: [1.5, 0, 4] } }] }] });
      await bodiesReady(preview, 3);
      await waitFor('the new model', async () => (await modelCount()) === before + 1 || null);

      await page.locator('#inspect').click();
      await page.locator('#inspect-assets button[data-asset="prop.tower"]').click();
      await expect(page.locator('#asset-preview')).toBeVisible();
      await mkdir(EVIDENCE, { recursive: true });
      await page.screenshot({ path: join(EVIDENCE, 'generated-prop.png') });
      expect(problems).toEqual([]);
    } finally {
      await preview.stop();
      await rm(dir, { recursive: true, force: true });
    }
  });

  test('previews assets: models, materials, played motion and art profiles', async ({ page }) => {
    const problems: string[] = [];
    page.on('pageerror', (error) => problems.push(String(error)));
    page.on('console', (message) => { if (message.type() === 'error') problems.push(message.text()); });
    const preview = await startPreview({ port: 8853, scene: 'farm', seed: 3 });
    const shot = (name: string) => page.locator('#asset-preview').screenshot({ path: join(EVIDENCE, `${name}.png`) });
    try {
      await page.setViewportSize({ width: 1280, height: 720 });
      await page.goto(preview.url);
      await bodiesReady(preview, 3);
      await page.keyboard.press('F2');
      await expect(page.locator('#inspector')).toBeVisible();

      await page.locator('#inspect-assets button[data-asset="prop.house"]').click();
      await expect(page.locator('#preview-materials')).toContainText('MeshStandardMaterial');
      await expect(page.locator('#preview-info')).toContainText('triangles');
      await page.waitForTimeout(500);
      await shot('preview-model');

      await page.locator('#preview-close').click();
      await expect(page.locator('#asset-preview')).toBeHidden();

      await page.locator('#inspect-assets button[data-asset="vrm.seed-san"]').click();
      await expect(page.locator('#preview-info')).toContainText('VRM 1', { timeout: 30_000 });
      await expect(page.locator('#preview-materials')).toContainText('(outline)');
      await expect(page.locator('#preview-materials')).toContainText('MToon');
      await expect(page.locator('#preview-materials')).not.toContainText(/hair\n\s+MToon, #[0-9a-f]+, 0 textures/);
      await page.waitForTimeout(500);
      await shot('preview-character-idle');
      await page.locator('[data-motion="walk"]').click();
      await page.waitForTimeout(1000);
      await shot('preview-character-walk');
      await page.locator('[data-motion="interact"]').click();
      await page.waitForTimeout(700);
      await shot('preview-character-interact');
      await page.locator('#preview-profile').selectOption('atmospheric-horror');
      await page.waitForTimeout(500);
      await shot('preview-character-horror');

      // A clip has no body, so it plays on a character.
      await page.locator('#preview-close').click();
      await page.locator('#inspect-assets button[data-asset="clip.run"]').click();
      await expect(page.locator('#preview-info')).toContainText('Shown on', { timeout: 30_000 });
      await page.waitForTimeout(600);
      await shot('preview-clip-run');

      // Closing frees the renderer, and the world behind it keeps running.
      await page.keyboard.press('F2');
      await expect(page.locator('#asset-preview')).toBeHidden();
      const before = (await preview.call('game.observe')).tick;
      await page.waitForTimeout(300);
      expect((await preview.call('game.observe')).tick).toBeGreaterThan(before);
      const { performance } = await preview.call('game.observe');
      expect(performance.view.bodiesReady).toBe(3);
      expect(problems).toEqual([]);
    } finally {
      await preview.stop();
    }
  });
});
