/** @vitest-environment jsdom */
/**
 * The switchboard's background strip (SPEC §44): what runs, what waits and why,
 * a held lane said plainly, and Set aside only on a job that is still waiting.
 */
import { expect, it } from 'vitest';

import { renderBackground } from '../dashboard/background.js';

const SNAPSHOT = {
  slots: 1,
  held: '',
  running: [{ id: 'bg1', name: 'Mia', what: 'dream', rank: 'maintenance',
    queued_at: 1, started_at: 1766225700 }],
  queued: [{ id: 'bg2', name: 'Yuri', what: 'goal:sort the shed notes', rank: 'asked for',
    position: 1, reason: 'behind Mia: dream', queued_at: 2, started_at: null }],
};

it('shows the running job and the waiting one with its reason', () => {
  const rows = renderBackground(SNAPSHOT, () => {});
  expect(rows).toHaveLength(2);
  expect(rows[0].textContent).toContain('Mia');
  expect(rows[0].textContent).toContain('running since');
  expect(rows[0].querySelector('button')).toBeNull();
  expect(rows[1].textContent).toContain('waiting (asked for) — behind Mia: dream');
});

it('sets aside only the waiting job it was pressed on', () => {
  const pressed = [];
  const rows = renderBackground(SNAPSHOT, (id) => pressed.push(id));
  rows[1].querySelector('button').click();
  expect(pressed).toEqual(['bg2']);
});

it('says when the lane is holding, and is empty when there is nothing to say', () => {
  const held = renderBackground({ held: 'background work paused: 1.5 GB free', running: [], queued: [] });
  expect(held).toHaveLength(1);
  expect(held[0].textContent).toContain('1.5 GB free');
  expect(renderBackground({ held: '', running: [], queued: [] })).toEqual([]);
});
