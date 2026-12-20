/* When her body cannot be drawn at all (SPEC §6.5).
 *
 * Her stage is three.js over WebGL, and a display can refuse WebGL outright: a
 * virtual machine without 3D acceleration, where the only renderer is Mesa's
 * llvmpipe and Chromium (the desktop window's engine) blocklists it, or a
 * graphics driver that isn't working. `new VrmStage` then throws, and that throw
 * used to end the page's boot — no body, and no chat or voice either, with
 * nothing on screen saying why. She is still all there apart from the drawing,
 * so the page goes on without a stage: this is the stand-in the bus talks to,
 * and the note that takes her place. */

export const NO_BODY_TEXT =
  "Her body can't be drawn here: this display gives the page no WebGL — " +
  'a virtual machine without 3D acceleration, or a graphics driver that ' +
  "isn't working. You can still talk to her.";

/** The stage, or null and the error when this display cannot have one. */
export function stageOrNone(make) {
  try {
    return { stage: make(), error: null };
  } catch (error) {
    return { stage: null, error };
  }
}

const settled = () => Promise.resolve();

/** What the control bridge drives when there is no body: every avatar command
 *  lands and does nothing, so a `mouth` or an `animation` from the house is not
 *  an error, and the scene channel (the rain, which is heard) still plays. */
export const NO_STAGE = Object.freeze({
  setExpression() {},
  setExpressionRaw() {},
  lookAtMode() {},
  lookAtTarget() {},
  setBone() {},
  resetBone() {},
  setMouth() {},
  setMaterialColor() {},
  setVisemeSource() {},
  playAnimation: settled,
  loadModel: settled,
});

/** The note in her place, inside the stage's own element. */
export function showNoBody(scene, doc = document) {
  const note = doc.createElement('p');
  note.className = 'no-body';
  note.setAttribute('role', 'status');
  note.textContent = NO_BODY_TEXT;
  scene?.append(note);
  return note;
}
