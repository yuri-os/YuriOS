// A display that refuses WebGL (a VM without 3D acceleration) used to end the
// page's boot at `new VrmStage`: no body, no chat, no voice, and no word why.
// SPEC §6.5: the page goes on without a stage, and says so in her place.
// @vitest-environment jsdom
import { expect, it, vi } from 'vitest';
import { ControlBridge } from '../js/bridge.js';
import { NO_BODY_TEXT, NO_STAGE, showNoBody, stageOrNone } from '../js/stage/no-body.js';

it('hands back the stage when one can be made', () => {
  const stage = { scene: {} };
  expect(stageOrNone(() => stage)).toEqual({ stage, error: null });
});

it('answers null and the error when WebGL is refused, instead of throwing', () => {
  const refused = new Error('THREE.WebGLRenderer: Error creating WebGL context.');
  const made = stageOrNone(() => { throw refused; });
  expect(made.stage).toBeNull();
  expect(made.error).toBe(refused);
});

it('takes every avatar command the house sends, and the rain still plays', async () => {
  const sound = { setRainLevel: vi.fn() };
  const bridge = new ControlBridge(NO_STAGE, { sound, onModel: vi.fn() });
  for (const cmd of [
    { op: 'expression', name: 'happy' }, { op: 'expression_raw', values: {} },
    { op: 'look_at', mode: 'camera' }, { op: 'look_at', target: [0, 1, 0] },
    { op: 'bone', name: 'head', euler: [0, 0, 0] }, { op: 'bone_reset', name: 'head' },
    { op: 'mouth', value: 0.5 }, { op: 'material_color', material: 'm', color: '#fff' },
    { op: 'animation', url: '/x.vrma' }, { op: 'load_model', url: '/y.vrm' },
  ]) expect(() => bridge.dispatch(cmd)).not.toThrow();
  bridge.dispatch({ op: 'rain', intensity: 0.3 });
  expect(sound.setRainLevel).toHaveBeenCalledWith(0.3);
  await expect(NO_STAGE.loadModel('/y.vrm')).resolves.toBeUndefined();
});

it('says why, in her place, as a status a screen reader announces', () => {
  const scene = document.createElement('div');
  const note = showNoBody(scene);
  expect(scene.contains(note)).toBe(true);
  expect(note.getAttribute('role')).toBe('status');
  expect(note.textContent).toBe(NO_BODY_TEXT);
  expect(NO_BODY_TEXT).toMatch(/WebGL/);
  expect(NO_BODY_TEXT).toMatch(/still talk to her/);
});
