/** @vitest-environment jsdom */
import { afterEach, expect, it, vi } from 'vitest';
import { choices, mountActivity } from '../shared/activity.js';

const profile = {
  id: 'yuri', name: 'Yuri', token: 'scope', mode: 'chat', allow: [],
  remote: true, utility_remote: true, memory: 'Local', chat: 'Chat',
  utility: 'Utility', research: 'off', images: 'off', counts: {},
};
const snapshot = { boot_id: 'boot', revision: 'first', characters: [profile] };
afterEach(() => {
  vi.unstubAllGlobals();
  document.body.replaceChildren();
});

it('starts with no permissions and drops hidden grants when changing mode', () => {
  const { node, read } = choices(profile);
  const mode = node.querySelector('select');
  expect(read()).toEqual({ mode: 'chat', allow: [] });
  mode.value = 'independent';
  mode.dispatchEvent(new Event('change'));
  for (const input of node.querySelectorAll('input')) input.checked = true;
  expect(read().allow).toContain('autonomy');
  mode.value = 'remember';
  mode.dispatchEvent(new Event('change'));
  expect(read().allow).toEqual(['replies', 'summaries', 'memory', 'reply_tools', 'voice']);
  mode.value = 'chat';
  mode.dispatchEvent(new Event('change'));
  expect(read().allow).toEqual(['replies', 'reply_tools', 'voice']);
});

it('quotes the reviewed revision and updates shared pause controls', async () => {
  const root = document.createElement('section');
  document.body.append(root);
  const fetch = vi.fn(async (_path, options) => Response.json(options.method ? {
    ...snapshot, paused: true, revision: 'second',
  } : snapshot));
  vi.stubGlobal('fetch', fetch);
  mountActivity(root, true);
  await vi.waitFor(() => expect(root.textContent).toContain('Pause background work'));
  root.querySelector('button').click();
  await vi.waitFor(() => expect(root.textContent).toContain('Resume background work'));
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({
    action: 'pause', boot_id: 'boot', revision: 'first',
  });
});

it('does not apply one companion’s activity choice to another', async () => {
  const root = document.createElement('section');
  document.body.append(root);
  const fetch = vi.fn(async () => Response.json({
    ...snapshot, characters: [profile, { ...profile, name: 'Mia', id: 'mia', token: 'another' }],
  }));
  vi.stubGlobal('fetch', fetch);
  mountActivity(root);
  await vi.waitFor(() => expect(root.textContent).toContain('Save for Mia'));
  const mia = root.querySelectorAll('details')[1];
  mia.querySelector('input[name=replies]').click();
  mia.querySelector('button').click();
  expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({
    id: 'mia', mode: 'chat', token: 'another', boot_id: 'boot', revision: 'first', allow: ['replies'],
  });
});
