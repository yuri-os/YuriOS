// The rain is off unless the house sends weather (SPEC §6.2), and on this page it
// is heard, not drawn: the bridge hands every `rain` command to the sound bed and
// the page's chrome.
import { expect, it, vi } from 'vitest';
import { ControlBridge } from '../js/bridge.js';

it('passes a rain command to the bed and the page', () => {
  const sound = { setRainLevel: vi.fn() };
  const onRain = vi.fn();
  new ControlBridge({}, { sound, onRain }).dispatch({ op: 'rain', intensity: 0.4 });
  expect(sound.setRainLevel).toHaveBeenCalledWith(0.4);
  expect(onRain).toHaveBeenCalledWith(0.4);
});

it('needs no page hook at all', () => {
  expect(() => new ControlBridge({}, {}).dispatch({ op: 'rain', intensity: 0 })).not.toThrow();
});
