/** @vitest-environment jsdom */
/**
 * The preview is rendered as text. Only Save asks for the reviewed ZIP (SPEC §36.7).
 */
import { afterEach, expect, it, vi } from 'vitest';

import { sizeLabel, supportSection } from '../settings/support.js';

afterEach(() => { document.body.innerHTML = ''; });

const path = '/api/house/support-bundle';
const preview = { preview_id: 'sample', summary: '1 recent error',
  files: { 'log-tail.txt': '<img src=x onerror=bad()>' } };
const press = async (panel, label) => {
  [...panel.querySelectorAll('button')].find(node => node.textContent === label).click();
  await new Promise(resolve => setTimeout(resolve, 0));
};

it('shows only text until save and downloads the reviewed snapshot', async () => {
  const made = { filename: 'yurios-support-20261220-101500.zip', size: 11 * 1024,
    folder: '/home/me/.yurios/support', url: path + '/yurios-support-20261220-101500.zip' };
  const request = vi.fn().mockResolvedValueOnce(preview).mockResolvedValueOnce(made);
  const save = vi.fn();
  const panel = supportSection({ request, save });
  document.body.append(panel);
  await press(panel, 'Preview report');
  expect(request).toHaveBeenCalledWith(path + '/preview', { method: 'POST' });
  expect(save).not.toHaveBeenCalled();
  expect(panel.querySelector('img')).toBeNull();
  expect(panel.querySelector('pre').textContent).toBe(preview.files['log-tail.txt']);
  await press(panel, 'Save report');
  expect(request).toHaveBeenCalledWith(path, { method: 'POST', body: { preview_id: 'sample' } });
  expect(save.mock.calls[0][0].getAttribute('href')).toBe(made.url);
  expect(panel.textContent).toContain('11 KB');
  expect(panel.textContent).toContain(made.folder);
  expect(panel.textContent).toContain('Nothing was sent anywhere');
});

it('keeps a failed save reviewable and clears it on Cancel', async () => {
  const save = vi.fn();
  const request = vi.fn().mockResolvedValueOnce(preview).mockRejectedValueOnce(new Error('disk full'))
    .mockResolvedValueOnce({});
  const panel = supportSection({ request, save });
  document.body.append(panel);
  await press(panel, 'Preview report');
  await press(panel, 'Save report');
  expect(panel.textContent).toContain('disk full');
  await press(panel, 'Cancel');
  expect(panel.querySelector('pre')).toBeNull();
  expect(document.activeElement.textContent).toBe('Preview report');
  expect(request).toHaveBeenCalledWith(path + '/preview', { method: 'DELETE', body: { preview_id: 'sample' } });
  expect(save).not.toHaveBeenCalled();
});

it('offers another try if the report could not be prepared', async () => {
  const request = vi.fn().mockRejectedValue(new Error('busy'));
  const panel = supportSection({ request });
  await press(panel, 'Preview report');
  expect(panel.textContent).toContain('busy');
  expect(panel.querySelector('button').disabled).toBe(false);
});

it('labels sizes the way a person reads them', () => {
  expect(sizeLabel(900)).toBe('900 B');
  expect(sizeLabel(11 * 1024)).toBe('11 KB');
  expect(sizeLabel(3 * 1024 * 1024)).toBe('3.0 MB');
});
