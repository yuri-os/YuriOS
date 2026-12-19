/** @vitest-environment jsdom */
/**
 * House settings writes the support bundle without a terminal (SPEC §36.7): one
 * press asks the server for it, hands the file to the browser, and says where the
 * kept copy is and that nothing was sent.
 */
import { afterEach, expect, it } from 'vitest';

import { sizeLabel, supportSection } from '../settings/support.js';

afterEach(() => { document.body.innerHTML = ''; });

const press = async (panel) => {
  panel.querySelector('button').click();
  await new Promise((resolve) => setTimeout(resolve, 0));
};

it('writes the bundle, saves it and says nothing was sent', async () => {
  const asked = [];
  const saved = [];
  const panel = supportSection({
    request: async (path, options) => {
      asked.push(`${options.method} ${path}`);
      return { filename: 'yurios-support-20261220-101500.zip', size: 11 * 1024,
        folder: '/home/me/YuriOS/.yurios/support',
        url: '/api/house/support-bundle/yurios-support-20261220-101500.zip' };
    },
    save: (link) => saved.push(link),
  });
  document.body.append(panel);
  await press(panel);

  expect(asked).toEqual(['POST /api/house/support-bundle']);
  expect(saved).toHaveLength(1);
  expect(saved[0].getAttribute('download')).toBe('yurios-support-20261220-101500.zip');
  expect(saved[0].getAttribute('href'))
    .toBe('/api/house/support-bundle/yurios-support-20261220-101500.zip');
  const text = panel.textContent;
  expect(text).toContain('11 KB');
  expect(text).toContain('/home/me/YuriOS/.yurios/support');
  expect(text).toContain('Nothing was sent anywhere');
  expect(panel.querySelector('button').disabled).toBe(false);
});

it('says why when the server could not write it, and saves nothing', async () => {
  const saved = [];
  const panel = supportSection({
    request: async () => { throw new Error('a support bundle is already being written'); },
    save: (link) => saved.push(link),
  });
  document.body.append(panel);
  await press(panel);
  expect(saved).toHaveLength(0);
  expect(panel.textContent).toContain("Couldn't write the bundle: a support bundle is already being written");
});

it('labels sizes the way a person reads them', () => {
  expect(sizeLabel(900)).toBe('900 B');
  expect(sizeLabel(11 * 1024)).toBe('11 KB');
  expect(sizeLabel(3 * 1024 * 1024)).toBe('3.0 MB');
});
