import { expect, test } from '@playwright/test';
import { REPO, startPreview } from './helpers.ts';

test('cached PCF shadows match native moving shadows and redraw static casters only when dirty', async ({ page }) => {
  const preview = await startPreview({ port: 8951 });
  try {
    await page.route('**/shadow-check', route => route.fulfill({ contentType: 'text/html', body: '<html></html>' }));
    await page.goto(preview.base + '/shadow-check');
    const frames: { maxError: number; staticDraws: number }[] = await page.evaluate(async url =>
      (await import(url)).compareShadows(), '/@fs/' + REPO + '/tests/e2e/shadow-scene.ts');
    expect(frames.every(frame => frame.maxError <= 2)).toBe(true);
    expect(frames.map(frame => frame.staticDraws)).toEqual([2, 0, 0, 2]);
    const pool = await page.evaluate(async url => (await import(url)).crossSpotlightRange(),
      '/@fs/' + REPO + '/tests/e2e/shadow-scene.ts');
    expect(pool).toEqual([[true, true, 1], [true, false, 0], [true, true, 1]]);
  } finally {
    await preview.stop();
  }
});
