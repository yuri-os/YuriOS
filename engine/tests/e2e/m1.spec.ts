import { copyFile, mkdir, writeFile } from 'node:fs/promises';
import { join } from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { REPO, bodiesReady, startPreview, waitFor, type Preview } from './helpers.ts';

const EVIDENCE = join(REPO, 'artifacts', 'm1');
const LEVER_TOP: [number, number, number] = [2.5, 0.9, -8];

async function open(page: Page, port: number): Promise<{ preview: Preview; problems: string[] }> {
  const problems: string[] = [];
  page.on('pageerror', (error) => problems.push(String(error)));
  page.on('console', (message) => { if (message.type() === 'error') problems.push(message.text()); });
  const preview = await startPreview({ port, scene: 'm1', seed: 3 });
  await page.setViewportSize({ width: 1280, height: 720 });
  await page.goto(preview.url);
  await bodiesReady(preview, 2);
  return { preview, problems };
}

const session = async (preview: Preview) => (await preview.call('game.observe')).session;
const player = async (preview: Preview) => (await preview.call('game.observe')).actors.find((actor: { id: string }) => actor.id === 'player');
const uses = async (preview: Preview, id: string) => (await session(preview)).interactables.find((item: { id: string }) => item.id === id).uses;
const screenOf = (page: Page, point: [number, number, number]) => page.evaluate((p) => (window as unknown as { __yuri3dScreenOf(q: number[]): [number, number] }).__yuri3dScreenOf(p), point);
const clickWorld = async (page: Page, point: [number, number, number]) => {
  const [x, y] = await screenOf(page, point);
  await page.mouse.click(x, y);
};
const isLocked = (page: Page) => page.evaluate(() => document.pointerLockElement !== null);
const capture = async (preview: Preview, name: string) => {
  await mkdir(EVIDENCE, { recursive: true });
  const result = await preview.call('game.capture');
  await copyFile(result.path, join(EVIDENCE, `${name}.png`));
  return result;
};

/** Switches with V, then takes the pointer the way a player does if the browser asks for a click. */
async function enterFirstPerson(page: Page, preview: Preview): Promise<void> {
  await page.keyboard.press('KeyV');
  await waitFor('first person', async () => (await session(preview)).camera === 'firstPerson' || null, 10_000);
  await expect(page.locator('#prompt')).toHaveText(/Click to control|^$/);
  if (!(await isLocked(page))) await page.mouse.click(640, 360);
  await waitFor('pointer capture', async () => (await isLocked(page)) || null, 10_000);
}

/** Aims the real pointer down at something near the feet, then sweeps until the view offers it. */
async function aimUntilPrompt(page: Page, text: RegExp): Promise<void> {
  await page.mouse.move(640, 360);
  await page.mouse.move(640, 360 + 190, { steps: 6 });
  for (let i = 0; i < 80; i++) {
    await page.waitForTimeout(80);
    if (text.test((await page.locator('#prompt').textContent()) ?? '')) return;
    await page.mouse.move(640 + (i % 2 === 0 ? i + 1 : -(i + 1)) * 8, 550);
  }
  throw new Error(`Never saw a prompt matching ${text}. Last: ${await page.locator('#prompt').textContent()}`);
}

test.describe('M1 exit evidence', () => {
  test('a real click uses an object in life-sim, then the real pointer and E use it in first person', async ({ page }) => {
    const { preview, problems } = await open(page, 8801);
    try {
      expect((await session(preview)).camera).toBe('lifeSim');
      await capture(preview, 'life-sim-start');

      await clickWorld(page, LEVER_TOP);
      await waitFor('the lever to be used by a click', async () => (await uses(preview, 'lever')) === 1 || null, 60_000);
      await capture(preview, 'life-sim-used-lever');
      expect((await player(preview)).position[2]).toBeLessThan(-4);

      await enterFirstPerson(page, preview);
      await aimUntilPrompt(page, /use Lever/);
      await page.keyboard.press('KeyE');
      await waitFor('the lever to be used again', async () => (await uses(preview, 'lever')) === 2 || null);
      expect(problems).toEqual([]);
    } finally {
      await preview.stop();
    }
  });

  test('first person shows no head or hair, standing, moving and looking around', async ({ page }) => {
    const { preview, problems } = await open(page, 8802);
    try {
      await enterFirstPerson(page, preview);
      await page.waitForTimeout(500);
      await capture(preview, 'first-person-idle');
      await page.keyboard.down('KeyW');
      await page.waitForTimeout(1200);
      await capture(preview, 'first-person-walking');
      expect((await player(preview)).mode).toBe('walk');
      await page.keyboard.up('KeyW');

      await page.evaluate(() => document.exitPointerLock());
      await preview.call('game.input', { keys: [], look: { yaw: 3.14159, pitch: -1.2 } });
      await page.waitForTimeout(600);
      await capture(preview, 'first-person-looking-down');
      await preview.call('game.input', { keys: [], look: { yaw: 0, pitch: 0.9 } });
      await page.waitForTimeout(600);
      await capture(preview, 'first-person-looking-up');
      expect(problems).toEqual([]);
    } finally {
      await preview.stop();
    }
  });

  test('authored walk and run clips play on VRM 0.x and 1.0', async ({ page }) => {
    let port = 8820;
    for (const [scene, name, bodies] of [['main', 'vrm0', 2], ['vrm1', 'vrm1', 2]] as const) {
      const preview = await startPreview({ port: port++, scene, seed: 3 });
      try {
        await page.setViewportSize({ width: 1280, height: 720 });
        await page.goto(preview.url);
        const ready = await bodiesReady(preview, bodies);
        expect(ready.diagnostics.filter((line: string) => line.includes('stand-in'))).toEqual([]);
        await page.waitForTimeout(500);
        await capture(preview, `motion-${name}-idle`);
        await preview.call('game.input', { keys: ['back'] });
        for (let i = 0; i < 4; i++) {
          await page.waitForTimeout(170);
          await capture(preview, `motion-${name}-walk-${i}`);
        }
        await preview.call('game.input', { keys: ['back', 'run'] });
        for (let i = 0; i < 4; i++) {
          await page.waitForTimeout(120);
          await capture(preview, `motion-${name}-run-${i}`);
        }
        await preview.call('game.input', { keys: [] });
      } finally {
        await preview.stop();
      }
    }
  });

  test('the life-sim camera stays out of walls when driven into one', async ({ page }) => {
    const { preview, problems } = await open(page, 8817);
    try {
      await page.mouse.move(640, 360);
      for (let i = 0; i < 16; i++) await page.mouse.wheel(0, -200); // closest zoom
      await page.mouse.down();
      await page.mouse.move(640, 60, { steps: 12 }); // lowest tilt
      await page.mouse.up();
      await page.keyboard.down('KeyD');
      await page.waitForTimeout(800); // over to the solid part of the room's front wall
      await page.keyboard.up('KeyD');
      await page.evaluate(() => {
        const state = window as unknown as { __samples: { position: number[]; target: number[] }[]; __yuri3dCamera(): { position: number[]; target: number[] } };
        state.__samples = [];
        const record = () => {
          state.__samples.push(state.__yuri3dCamera());
          requestAnimationFrame(record);
        };
        requestAnimationFrame(record);
      });
      await page.keyboard.down('KeyW');
      await page.waitForTimeout(3000); // the orbit crosses the wall on the way into the room
      await capture(preview, 'camera-against-wall');
      await page.keyboard.up('KeyW');
      await page.waitForTimeout(1200);
      await capture(preview, 'camera-past-wall');

      const samples = await page.evaluate(() => (window as unknown as { __samples: { position: number[]; target: number[] }[] }).__samples);
      const walls = [
        { center: [0, 1.25, -10], half: [5, 1.25, 0.15] },
        { center: [-5, 1.25, -7], half: [0.15, 1.25, 3.15] },
        { center: [5, 1.25, -7], half: [0.15, 1.25, 3.15] },
        { center: [-3.1, 1.25, -4], half: [2, 1.25, 0.15] },
        { center: [3.1, 1.25, -4], half: [2, 1.25, 0.15] },
      ];
      const inside = samples.filter(({ position }) => walls.some(({ center, half }) => position.every((value, axis) => Math.abs(value - center[axis]!) < half[axis]! + 0.25)));
      expect(samples.length).toBeGreaterThan(60);
      expect(inside).toEqual([]);
      // Proves the wall was really reached: the camera had to come in from its orbit distance.
      const reach = samples.map(({ position, target }) => Math.hypot(position[0]! - target[0]!, position[1]! - target[1]!, position[2]! - target[2]!));
      expect(Math.min(...reach)).toBeLessThan(3.8);
      expect(Math.max(...reach)).toBeGreaterThan(3.9);
      expect(problems).toEqual([]);
    } finally {
      await preview.stop();
    }
  });

  test('close-ups of feet standing and walking', async ({ page }) => {
    const { preview, problems } = await open(page, 8818);
    try {
      await page.mouse.move(640, 360);
      for (let i = 0; i < 16; i++) await page.mouse.wheel(0, -200);
      await page.mouse.down();
      await page.mouse.move(640, 240, { steps: 8 });
      await page.mouse.up();
      await page.keyboard.press('KeyF');
      await page.waitForTimeout(800);
      const feet: Record<string, [number, number]> = {};
      const shoot = async (name: string) => {
        await capture(preview, `feet-${name}`);
        const { position } = await player(preview);
        feet[name] = await screenOf(page, position);
      };
      for (let i = 0; i < 3; i++) {
        await shoot(`idle-${i}`);
        await page.waitForTimeout(1500); // far enough apart to show the idle sway
      }
      await preview.call('game.act', { type: 'MoveTo', actor: 'player', x: 3, z: -1.5 });
      await waitFor('walking', async () => (await player(preview)).speed > 1 || null, 5000);
      for (let i = 0; i < 4; i++) {
        await page.keyboard.press('KeyF');
        await page.waitForTimeout(170);
        await shoot(`walk-${i}`);
      }
      await writeFile(join(EVIDENCE, 'feet-positions.json'), JSON.stringify(feet));
      expect(problems).toEqual([]);
    } finally {
      await preview.stop();
    }
  });

  test('Tab in first person leaves the previous actor with a head', async ({ page }) => {
    const { preview, problems } = await open(page, 8830);
    try {
      await enterFirstPerson(page, preview);
      const before = (await session(preview)).controlled;
      await page.keyboard.press('Tab');
      await waitFor('next actor', async () => (await session(preview)).controlled !== before || null);
      const after = (await session(preview)).controlled;

      // Turn to face each actor from the other, for both directions of the switch.
      const faceOther = async (from: string, to: string) => {
        const { actors } = await preview.call('game.observe');
        const at = (id: string) => actors.find((actor: { id: string }) => actor.id === id).position;
        await page.evaluate(() => document.exitPointerLock());
        await preview.call('game.input', { keys: [], look: { yaw: Math.atan2(at(to)[0] - at(from)[0], at(to)[2] - at(from)[2]), pitch: 0 } });
        await page.waitForTimeout(700);
      };
      await faceOther(after, before);
      await capture(preview, 'first-person-tab-previous-actor');
      await page.keyboard.press('Tab');
      await waitFor('actor after another switch', async () => (await session(preview)).controlled !== after || null);
      const third = (await session(preview)).controlled;
      await faceOther(third, after);
      await capture(preview, 'first-person-tab-second-switch');
      expect(problems).toEqual([]);
    } finally {
      await preview.stop();
    }
  });

  test('every fixture VRM hides its head in first person', async ({ page }) => {
    const models: [string, string, string, number][] = [
      ['vrm1', 'player', 'seed-san', 2],
      ['vrm1', 'npc-avatar-d', 'avatar-sample-d', 2],
      ['trio', 'player', 'victoria', 3],
      ['trio', 'npc-darkness', 'darkness', 3],
      ['trio', 'npc-vita', 'vita', 3],
    ];
    await mkdir(EVIDENCE, { recursive: true });
    let port = 8810;
    for (const [scene, actor, name, bodies] of models) {
      const preview = await startPreview({ port: port++, scene, seed: 3 });
      try {
        await page.setViewportSize({ width: 1280, height: 720 });
        await page.goto(preview.url);
        await bodiesReady(preview, bodies);
        await preview.call('game.act', { type: 'SelectActor', actor });
        await preview.call('game.act', { type: 'SetCamera', camera: 'firstPerson' });
        for (const [view, pitch] of [['level', 0], ['down', -1.2]] as const) {
          await preview.call('game.input', { keys: [], look: { yaw: 0, pitch } });
          await page.waitForTimeout(700);
          await capture(preview, `first-person-${name}-${view}`);
        }
        const { performance } = await preview.call('game.observe');
        expect(performance.view.diagnostics.filter((line: string) => line.startsWith('firstPerson'))).toEqual([]);
      } finally {
        await preview.stop();
      }
    }
  });

  test('losing the pointer or focus releases control and clears held keys', async ({ page }) => {
    const { preview } = await open(page, 8803);
    try {
      await enterFirstPerson(page, preview);
      await page.keyboard.down('KeyW');
      await waitFor('walking', async () => (await player(preview)).mode === 'walk' || null);

      await page.evaluate(() => document.exitPointerLock());
      await waitFor('stopping when the pointer is released', async () => (await player(preview)).mode === 'idle' || null);
      await expect(page.locator('#prompt')).toHaveText(/Click to control/);
      await page.keyboard.up('KeyW');

      // A new gesture gets control back, and focus loss clears a held key.
      await page.mouse.click(640, 360);
      await waitFor('capture again', async () => (await isLocked(page)) || null);
      await page.keyboard.down('KeyW');
      await waitFor('walking again', async () => (await player(preview)).mode === 'walk' || null);
      await page.evaluate(() => window.dispatchEvent(new Event('blur')));
      await waitFor('stopping on focus loss', async () => (await player(preview)).mode === 'idle' || null);
      await page.keyboard.up('KeyW');
    } finally {
      await preview.stop();
    }
  });

  test('the interface takes clicks before the world, and dialogue works by real clicks', async ({ page }) => {
    const { preview, problems } = await open(page, 8804);
    try {
      const box = (await page.locator('#focus').boundingBox())!;
      await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
      await page.waitForTimeout(200);
      expect((await session(preview)).queue).toEqual([]);

      await clickWorld(page, [3, 1, 1.5]);
      await expect(page.locator('#dialogue')).toBeVisible({ timeout: 30_000 });
      await capture(preview, 'dialogue');
      await page.locator('#dialogue button').first().click();
      await expect(page.locator('#dialogue')).toContainText('count how many');
      await page.locator('#dialogue button').first().click();
      await expect(page.locator('#dialogue')).toBeHidden();
      expect(problems).toEqual([]);
    } finally {
      await preview.stop();
    }
  });

  test('clicking the ground walks there, and an unreachable target fails without hanging', async ({ page }) => {
    const { preview } = await open(page, 8805);
    try {
      await clickWorld(page, [1.5, 0, 2]);
      await waitFor('arrival', async () => {
        const { position } = await player(preview);
        return Math.hypot(position[0] - 1.5, position[2] - 2) < 0.4 || null;
      }, 30_000);

      await preview.call('game.act', { type: 'QueueAction', actor: 'player', action: { kind: 'interact', target: 'sealed-chest', verb: 'use' } });
      await waitFor('the failure to be reported', async () => {
        const { recentEvents } = await preview.call('game.observe');
        return recentEvents.some((event: { type: string; data: { code?: string } }) => event.type === 'queue.failed' && event.data.code === 'UNREACHABLE') || null;
      });
      expect((await session(preview)).queue).toEqual([]);
      expect(await uses(preview, 'sealed-chest')).toBe(0);
    } finally {
      await preview.stop();
    }
  });

  test('saves survive switching cameras, in the browser and through the bridge', async ({ page }) => {
    const { preview, problems } = await open(page, 8806);
    try {
      await clickWorld(page, [1.5, 0, 2]);
      await waitFor('moving', async () => (await player(preview)).mode !== 'idle' || null);
      await waitFor('arriving', async () => (await player(preview)).mode === 'idle' || null, 30_000);
      const saved = (await player(preview)).position;

      await page.keyboard.press('F5');
      await expect(page.locator('#notice')).toHaveText('Saved');
      await page.keyboard.press('KeyV');
      await waitFor('first person', async () => (await session(preview)).camera === 'firstPerson' || null);
      await page.keyboard.down('KeyW');
      await waitFor('moved away', async () => {
        const { position } = await player(preview);
        return Math.hypot(position[0] - saved[0], position[2] - saved[2]) > 0.5 || null;
      });
      await page.keyboard.up('KeyW');

      await page.keyboard.press('F9');
      await expect(page.locator('#notice')).toHaveText('Loaded');
      await waitFor('life-sim restored', async () => (await session(preview)).camera === 'lifeSim' || null);
      expect(await isLocked(page)).toBe(false);
      const restored = (await player(preview)).position;
      expect(Math.hypot(restored[0] - saved[0], restored[2] - saved[2])).toBeLessThan(0.01);

      await preview.call('game.checkpoint', { slot: 'e2e' });
      await preview.call('game.act', { type: 'SetCamera', camera: 'firstPerson' });
      await preview.call('game.restore', { slot: 'e2e' });
      expect((await session(preview)).camera).toBe('lifeSim');
      expect(problems).toEqual([]);
    } finally {
      await preview.stop();
    }
  });
});
