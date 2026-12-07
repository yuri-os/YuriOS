import { expect, it, vi } from 'vitest';
import { watchKeyboard } from './index.ts';

it('leaves editable fields alone and releases a movement key after focus changes', () => {
  const target = Object.assign(new EventTarget(), { tagName: 'CANVAS', isContentEditable: false });
  const change = vi.fn();
  const stop = watchKeyboard(target as never, change);
  const key = (type: string) => {
    const event = Object.assign(new Event(type, { cancelable: true }), { code: 'KeyW' });
    target.dispatchEvent(event);
    return event.defaultPrevented;
  };

  expect(key('keydown')).toBe(true);
  expect(change).toHaveBeenLastCalledWith(['forward']);
  target.tagName = 'INPUT';
  key('keyup');
  expect(change).toHaveBeenLastCalledWith([]);
  change.mockClear();
  for (const field of ['INPUT', 'TEXTAREA', 'SELECT']) {
    target.tagName = field;
    expect(key('keydown')).toBe(false);
  }
  target.tagName = 'DIV';
  target.isContentEditable = true;
  expect(key('keydown')).toBe(false);
  expect(change).not.toHaveBeenCalled();
  stop();
});
