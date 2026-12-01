import { cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { expect, test } from '@playwright/test';
import { REPO, startPreview, waitFor } from './helpers.ts';

const EVIDENCE = resolve(REPO, 'artifacts/studio');
const evidence = (name: string) => {
  mkdirSync(EVIDENCE, { recursive: true });
  return resolve(EVIDENCE, `${name}.png`);
};

test('the studio loads a character, edits it, saves versions and takes host commands', async ({ page }) => {
  test.setTimeout(300_000);
  const dir = mkdtempSync(join(tmpdir(), 'yuri3d-studio-'));
  cpSync(resolve(REPO, 'examples/m0-fixture'), dir, { recursive: true });
  const preview = await startPreview({ scene: 'yuri', port: 8884, seed: 1, project: dir });
  const studio = (character: string) => `${preview.url.replace('/?token=', '/studio.html?token=')}&character=${character}`;
  const file = (id: string) => JSON.parse(readFileSync(join(dir, `characters/${id}/character.json`), 'utf8'));
  const errors: string[] = [];
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text());
  });
  page.on('pageerror', (error) => errors.push(String(error)));
  const ready = () => expect(page.locator('#status')).toContainText('Ready', { timeout: 120_000 });
  try {
    await page.goto(studio('yuri'));
    await ready();
    await page.screenshot({ path: evidence('yuri') });
    expect(await page.evaluate(() => (window as any).studio.isDirty())).toBe(false);

    // an outfit piece off, a spring changed, saved as a version
    await page.locator('#pieces input[data-piece="boots"]').uncheck();
    await expect(page.locator('#dirty')).not.toBeEmpty();
    await page.locator('#versionnote').fill('Boots off');
    await page.locator('#saveversion').click();
    await waitFor('version 2 on disk', async () => existsSync(join(dir, 'characters/yuri/versions/v002.json')));
    expect(file('yuri').outfit.off).toContain('boots');
    expect(file('yuri').version).toBe(2);
    await page.screenshot({ path: evidence('yuri-boots-off') });

    // a custom animation plays and reports its end; a host command reaches the page
    const ended = await page.evaluate(() => new Promise<string>((done) => {
      const { performer } = (window as any).studio;
      performer.on((event: { type: string; name?: string }) => { if (event.type === 'animationend') done(event.name!); });
      performer.command({ type: 'animation', name: 'bow' });
    }));
    expect(ended).toBe('bow');
    await preview.call('companion.command', { character: 'yuri', command: { type: 'react', name: 'wave' } });
    await waitFor('the reaction to be reported', async () => {
      const { events } = await preview.call('companion.events', { since: 0 });
      return events.some((entry: { event: { type: string } }) => entry.event.type === 'reactionend');
    });

    // the other models open in the same page
    for (const id of ['victoria', 'seed-san', 'avatar-sample-d']) {
      await page.goto(studio(id));
      await ready();
      expect(await page.evaluate(() => (window as any).studio.performer.companion.face.names.length)).toBeGreaterThan(0);
      await page.screenshot({ path: evidence(id) });
    }
    expect(errors).toEqual([]);
  } finally {
    await preview.stop();
    rmSync(dir, { recursive: true, force: true });
  }
});
