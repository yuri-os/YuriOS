/**
 * The companion performance layer: what makes one VRM read as a present, reacting character.
 * The modules in JavaScript were written for the Yuri character and are checked by their own
 * tests; `Performer` sets them up from a character definition and is the typed way in.
 */
export { ClipPlayer, CLIP_BONES, boneDegrees, type PlayingClip } from './clips.ts';
export { Companion, PERSONALITIES, REACTIONS, STATES, TAIL_SPRING } from './companion.js';
export { applySkinLook, applySprings, dressBody } from './dress.ts';
export { EMOTIONS, FACE_SHAPES, FaceRig, VISEMES, VISEME_CAP } from './face.js';
export { Arms, Envelope, GESTURES, HANDS } from './gestures.js';
export { LipSync, MockVoice, sampleTimeline, spectrumToVisemes, textToTimeline, timelineFromVisemes } from './lipsync.js';
export { CONTROLS as LOOK_CONTROLS, DEFAULTS as LOOK_DEFAULTS, Look, PRESETS as LOOK_PRESETS, START as LOOK_START, wrapPatchFits } from './look.js';
export { DEMO, MockBrain } from './mockai.js';
export { PIECES, SPRINGS, Wardrobe } from './outfit.js';
export { DEFAULT_SPRING_GROUPS, Performer, piecesFor, type Locomotion, type PerformerOptions, type SayHook, type Stage } from './performer.ts';
export { TUNE, WalkRig } from './walk.js';
