/** @vitest-environment jsdom */
/**
 * House settings' Program panel (SPEC §45.8): the version, a check that installs
 * nothing, an install that hands off to its own process and is followed through
 * its event stream, and a rollback that says when it means restoring her data.
 */
import { afterEach, expect, it } from 'vitest';

import { programSection, sizeLabel, stepLine } from '../settings/program.js';

afterEach(() => { document.body.innerHTML = ''; });
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));
const pressTwice = async (node) => { node.click(); node.click(); await tick(); };

const INFO = { version: '0.2.0', commit: 'abc123', packaged: true, can_update: true,
  program: '/home/me/Downloads/YuriOS-0.2.0-x86_64.AppImage', state: null, busy: false,
  previous: null, rollback_needs_data: false, snapshots: [] };

function panelWith(routes, { listen = () => () => {} } = {}) {
  const asked = [];
  const panel = programSection({
    request: async (path, options = {}) => {
      asked.push(`${options.method || 'GET'} ${path}`);
      const answer = routes[path];
      if (answer instanceof Error) throw answer;
      return typeof answer === 'function' ? answer(options) : answer;
    },
    listen,
    reload: () => asked.push('reload'),
  });
  document.body.append(panel);
  return { panel, asked };
}

it('shows the version and links to the changelog and the licenses', async () => {
  const { panel } = panelWith({ '/api/house/update': INFO });
  await tick();
  expect(panel.textContent).toContain('YuriOS 0.2.0 (abc123)');
  const hrefs = [...panel.querySelectorAll('a')].map((a) => a.getAttribute('href'));
  expect(hrefs).toEqual(['/help/changelog', '/help/licenses']);
});

it('a checkout is told to use git, with nothing to press', async () => {
  const { panel } = panelWith({ '/api/house/update': { ...INFO, packaged: false } });
  await tick();
  expect(panel.textContent).toContain('git pull');
  expect(panel.querySelector('button')).toBeNull();
});

it('a check shows the newer version with its notes, and installing hands off', async () => {
  let follow = null;
  const { panel, asked } = panelWith({
    '/api/house/update': INFO,
    '/api/house/update/check': { verdict: 'newer', current: '0.2.0',
      release: { version: '0.3.0', notes: '- updates\n- rollback' },
      artifact: { size: 1100 * 1024 * 1024 } },
    '/api/house/update/install': { started: true },
  }, { listen: (onState) => { follow = onState; return () => {}; } });
  await tick();
  panel.querySelector('button').click();
  await tick();
  expect(panel.textContent).toContain('YuriOS 0.3.0 is out');
  expect(panel.textContent).toContain('1.1 GB');
  expect(panel.querySelector('.release-notes').textContent).toBe('- updates\n- rollback');
  await pressTwice([...panel.querySelectorAll('button')].at(-1));
  expect(asked).toContain('POST /api/house/update/install');
  follow({ state: { phase: 'downloading', to_version: '0.3.0', done: 512 * 1024 * 1024,
    total: 1024 * 1024 * 1024 } });
  expect(panel.textContent).toContain('512 MB of 1.0 GB (50%)');
  follow({ state: { phase: 'done', to_version: '0.3.0' } });
  expect(panel.textContent).toContain('Updated to YuriOS 0.3.0. Reload the page');
  [...panel.querySelectorAll('button')].find((b) => b.textContent === 'Reload').click();
  expect(asked).toContain('reload');
});

it('the latest version says so, and a failed check says why', async () => {
  const routes = { '/api/house/update': INFO,
    '/api/house/update/check': { verdict: 'current', current: '0.2.0', release: { version: '0.2.0' } } };
  const { panel } = panelWith(routes);
  await tick();
  panel.querySelector('button').click();
  await tick();
  expect(panel.textContent).toContain('YuriOS 0.2.0 is the latest version');
  routes['/api/house/update/check'] = new Error('No release has been published yet.');
  panel.querySelector('button').click();
  await tick();
  expect(panel.textContent).toContain('No release has been published yet.');
});

it('a rollback past a data change says it restores her data', async () => {
  const { panel, asked } = panelWith({
    '/api/house/update': { ...INFO, previous: 'YuriOS-0.1.9-x86_64.AppImage',
      previous_version: '0.1.9', rollback_needs_data: true,
      snapshots: [{ name: 'a.tar', size: 10 }] },
    '/api/house/update/rollback': (options) => ({ started: true, body: options.body }),
  });
  await tick();
  expect(panel.textContent).toContain('newer layout than YuriOS 0.1.9 reads');
  expect(panel.textContent).toContain('undoes what she has done since');
  expect(panel.textContent).toContain('A copy of her data from before the update is kept');
  const back = [...panel.querySelectorAll('button')]
    .find((b) => b.textContent === 'Go back to YuriOS 0.1.9 and restore her data');
  await pressTwice(back);
  expect(asked).toContain('POST /api/house/update/rollback');
});

it('words each step of an update', () => {
  expect(stepLine({ phase: 'snapshot', to_version: '0.3.0' })).toBe('Copying her data (YuriOS 0.3.0)…');
  expect(stepLine({ phase: 'rolled-back', from_version: '0.2.0',
    error: 'YuriOS 0.2.1 did not start.' }))
    .toBe('Not updated; YuriOS 0.2.0 is back. YuriOS 0.2.1 did not start.');
  expect(stepLine({ phase: 'rolled-back', from_version: '0.2.0', error: 'it refused to start' }))
    .toBe('Not updated; YuriOS 0.2.0 is back. it refused to start.');
  expect(stepLine({ phase: 'rolled-back', from_version: '0.2.0', rolled_back_to_version: '0.2.1' }))
    .toBe('Went back to YuriOS 0.2.1.');
  expect(stepLine({ phase: 'failed', error: 'Cancelled.' })).toBe('Not updated: Cancelled.');
  expect(sizeLabel(300)).toBe('1 KB');
});

it('the outcome already on record is not taken for the new run', async () => {
  let follow = null;
  const finished = { phase: 'done', to_version: '0.2.0', finished: '2026-12-20T12:43:30Z' };
  const { panel } = panelWith({
    '/api/house/update': { ...INFO, state: finished, previous: 'YuriOS-0.1.9-x86_64.AppImage',
      previous_version: '0.1.9' },
    '/api/house/update/rollback': { started: true },
  }, { listen: (onState) => { follow = onState; return () => {}; } });
  await tick();
  await pressTwice([...panel.querySelectorAll('button')]
    .find((b) => b.textContent === 'Go back to YuriOS 0.1.9'));
  follow({ state: finished });
  expect(panel.textContent).toContain('Going back to YuriOS 0.1.9');
  follow({ state: { ...finished, phase: 'rolled-back', rolled_back_to_version: '0.1.9',
    finished: '2026-12-20T12:50:00Z' } });
  expect(panel.textContent).toContain('Back on YuriOS 0.1.9. Reload the page');
});
