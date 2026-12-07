// The performance system: turns "what the AI side says is going on" (conversation state, emotion, affection, speech,
// context flags) into movement. It owns no AI. Inputs come in through the methods below; a real stack calls the same
// methods the mock in mockai.js calls.
//
//   const yuri = new Companion(vrm, rig);
//   yuri.setState('listening' | 'thinking' | 'speaking' | 'idle');
//   yuri.setEmotion({ happy: 0.7, shy: 0.2 });     yuri.setAffection(0..100);     yuri.setPersonality('playful');
//   yuri.speak({ text, timeline?, clock?, emotion? });   yuri.stopSpeaking();    yuri.react('laugh');
//   yuri.setContext({ music: { bpm, energy }, screen: { position }, camera: true });
//   every frame:  yuri.update(dt, { phase, amount, time, speed, matrixWorld, user });  vrm.update(dt);  yuri.post();
//   yuri.on('speechend' | 'reactionend' | 'state' | ..., fn);     yuri.frame()  -> pose + morph weights
import * as THREE from 'three';
import { FaceRig, EMOTIONS } from './face.js';
import { Arms } from './gestures.js';
import { LipSync, textToTimeline } from './lipsync.js';

// Tail springs from base to tip: [stiffness, drag, gravity, hit radius]. VRM 0.x stores one setting per chain, so the
// gradient (stiff base, floppy laggy tip) is applied here. Gravity is far below the usual 0.05-0.35 on purpose: the
// rest pose rises, and the solver adds gravity straight onto the stiffness pull, so more than this lays the tail flat.
export const TAIL_SPRING = [[1.00, 0.30, 0.006, 0.030], [0.78, 0.34, 0.009, 0.028], [0.60, 0.38, 0.012, 0.025], [0.46, 0.42, 0.015, 0.022],
  [0.36, 0.46, 0.018, 0.020], [0.30, 0.50, 0.020, 0.019], [0.26, 0.52, 0.020, 0.018], [0.26, 0.52, 0, 0.018]];
const TAIL_SHARE = [0.07, 0.10, 0.13, 0.16, 0.18, 0.18, 0.18, 0];             // how a swing is shared out: most of it near the tip
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const lerp = (a, b, t) => a + (b - a) * t;
const smooth = (t) => { t = clamp(t, 0, 1); return t * t * (3 - 2 * t); };
const env = (u, a = 0.15, r = 0.3) => smooth(u / a) * (1 - smooth((u - (1 - r)) / r));      // in, hold, out over u = 0..1
const TAU = Math.PI * 2;
const v3 = (x = 0, y = 0, z = 0) => new THREE.Vector3(x, y, z);

export const STATES = ['idle', 'listening', 'thinking', 'speaking'];

/** character style: how big, how often, which gestures. Yuri's own is `playful`. */
export const PERSONALITIES = {
  playful:   { label: 'Playful cat (Yuri)', energy: 0.70, expressive: 0.90, playful: 0.90, shy: 0.25, warmth: 0.10, tempo: 1.05, tilt: 1.0, fang: 0.7,
               stance: 'hip', laughCover: false, think: ['chin+support', 'chin', 'hair'], talk: ['open', 'explain', 'pointUp', 'openLow', 'paw'], tail: 1.0, ears: 1.0 },
  gentle:    { label: 'Gentle / shy', energy: 0.40, expressive: 0.65, playful: 0.30, shy: 0.80, warmth: 0.15, tempo: 0.92, tilt: 0.8, fang: 0.0,
               stance: 'clasp', laughCover: true, think: ['hair', 'chin', 'none'], talk: ['openLow', 'self', 'explain'], tail: 0.5, ears: 0.8 },
  energetic: { label: 'Energetic', energy: 1.00, expressive: 1.00, playful: 0.70, shy: 0.10, warmth: 0.20, tempo: 1.15, tilt: 0.7, fang: 0.4,
               stance: 'hip', laughCover: false, think: ['chin', 'chin+support'], talk: ['open', 'chop', 'pointUp', 'explain', 'open'], tail: 1.3, ears: 1.2 },
  cool:      { label: 'Cool / reserved', energy: 0.30, expressive: 0.45, playful: 0.20, shy: 0.20, warmth: -0.10, tempo: 0.95, tilt: 0.4, fang: 0.2,
               stance: 'folded', laughCover: true, think: ['chin+support', 'none'], talk: ['openLow', 'chop', 'explain'], tail: 0.35, ears: 0.5 },
};

// ------------------------------------------------------------------ reactions
// dur seconds; face: morph targets while it lasts; motion(t, u, k, M, R): adds to the frame's motion (u = t / dur,
// k = intensity, R = the running reaction, R.s = a random side +-1); arms: gestures started along the way.
export const REACTIONS = {
  nod:       { dur: 0.95, motion: (t, u, k, M) => { M.head.pitch += 0.085 * k * Math.sin(Math.PI * u * 2) ** 2 * (1 - 0.35 * u); } },
  shake:     { dur: 1.2, face: { BRW_Sorrow: 0.3, MTH_Down: 0.2 }, motion: (t, u, k, M) => { M.head.yaw += 0.17 * k * Math.sin(TAU * 2 * u) * env(u, 0.1, 0.4); } },
  smile:     { dur: 1.9, face: { BRW_Fun: 0.6, EYE_Fun: 0.75, MTH_Fun: 0.95 }, blush: 0.15, motion: (t, u, k, M, R) => { M.head.roll += 0.06 * R.s * k * env(u); M.head.pitch += 0.02 * env(u); } },
  laugh:     { dur: 2.3, face: { EYE_Joy: 1, BRW_Joy: 0.8, MTH_Joy: 0.5, MTH_Fun: 0.3 }, faceIn: 0.08, blush: 0.2, vocal: 'laugh',
               motion: (t, u, k, M) => { const e = env(u, 0.1, 0.25), b = Math.sin(TAU * 5.2 * t); M.head.pitch += e * (-0.10 + 0.03 * b) * k; M.spine.pitch += e * (-0.035 + 0.012 * b) * k; M.shoulders.lift += e * 0.03 * (0.5 + 0.5 * b) * k; M.pelvis.drop += e * 0.005 * (0.5 + 0.5 * b); },
               arms: [{ at: 0.12, side: 'right', g: 'cover', hold: 1.5, when: (P) => P.laughCover }] },
  giggle:    { dur: 1.5, face: { EYE_Joy: 0.8, BRW_Fun: 0.6, MTH_Fun: 0.8, MTH_Joy: 0.2 }, blush: 0.2, vocal: 'giggle',
               motion: (t, u, k, M, R) => { const e = env(u, 0.12, 0.3), b = Math.sin(TAU * 6 * t); M.head.pitch += e * (0.05 + 0.015 * b) * k; M.head.roll += 0.05 * R.s * e; M.shoulders.lift += e * (0.035 + 0.02 * b) * k; },
               arms: [{ at: 0.08, side: 'right', g: 'cover', hold: 1.0 }] },
  blush:     { dur: 2.8, face: { BRW_Sorrow: 0.5, EYE_Fun: 0.3, MTH_Small: 0.45, MTH_Up: 0.35 }, blush: 1.0, gaze: { yaw: 0.35, pitch: 0.22, from: 0.08, to: 0.75 },
               motion: (t, u, k, M, R) => { const e = env(u, 0.15, 0.3); M.head.pitch += 0.10 * e * k; M.head.yaw += 0.10 * R.s * e * k; M.shoulders.lift += 0.05 * e * k; M.pelvis.lat += 0.008 * R.s * e; },
               arms: [{ at: 0.2, side: 'both', g: 'cheek', hold: 1.7, when: (P, k) => k > 0.75 || P.shy > 0.6 }] },
  surprised: { dur: 1.5, face: { BRW_Surprised: 1, EYE_Surprised: 0.6, EYE_Spread: 0.4, MTH_Surprised: 0.6 }, faceIn: 0.05, ears: 1, blink: 'after',
               motion: (t, u, k, M) => { const e = env(u, 0.06, 0.5), hop = Math.sin(Math.PI * clamp(t / 0.28, 0, 1)); M.head.pitch += -0.07 * e * k; M.spine.pitch += -0.05 * e * k; M.pelvis.fwd += -0.015 * e * k; M.shoulders.lift += 0.08 * e * k; M.pelvis.drop += -0.012 * hop * k; M.feet.left.lift += 0.012 * hop * k; M.feet.right.lift += 0.012 * hop * k; },
               arms: [{ at: 0.0, side: 'both', g: 'startle', hold: 0.8, in: 0.24, when: (P, k) => k > 0.6 }] },
  shy:       { dur: 2.6, face: { BRW_Sorrow: 0.45, MTH_Small: 0.4, MTH_Up: 0.4, EYE_Fun: 0.28 }, blush: 0.85, gaze: { yaw: 0.6, pitch: 0.15, from: 0.05, to: 0.68 },
               motion: (t, u, k, M, R) => { const e = env(u, 0.14, 0.32); M.head.yaw += 0.26 * R.s * e * k; M.head.pitch += 0.11 * e * k; M.head.roll += -0.07 * R.s * e * k; M.spine.yaw += 0.07 * R.s * e; M.pelvis.lat += -0.012 * R.s * e; M.shoulders.lift += 0.04 * e; },
               arms: [{ at: 0.25, side: 'away', g: 'hair', hold: 1.6 }] },
  bounce:    { dur: 1.9, face: { BRW_Joy: 0.8, EYE_Spread: 0.3, EYE_Fun: 0.35, MTH_Joy: 0.55 }, blush: 0.15, tail: 1,
               motion: (t, u, k, M) => { const w = env(u, 0.05, 0.2), c = (t / 0.42) % 1, air = Math.max(0, Math.sin(Math.PI * clamp((c - 0.25) / 0.6, 0, 1))), dip = Math.max(0, Math.sin(Math.PI * clamp(c / 0.25, 0, 1))) + Math.max(0, Math.sin(Math.PI * clamp((c - 0.85) / 0.15, 0, 1))) * 0.5;
                 M.pelvis.drop += w * k * (0.022 * dip - 0.030 * air); M.feet.left.lift += w * k * 0.030 * air; M.feet.right.lift += w * k * 0.030 * air; M.head.pitch += w * 0.02 * dip; },
               arms: [{ at: 0.05, side: 'both', g: 'cheer', hold: 1.5, in: 0.25 }] },
  wave:      { dur: 2.2, face: { BRW_Fun: 0.5, EYE_Fun: 0.5, MTH_Joy: 0.3, MTH_Fun: 0.5 }, motion: (t, u, k, M, R) => { M.head.roll += 0.07 * env(u); M.spine.roll += 0.02 * env(u); },
               arms: [{ at: 0.0, side: 'right', g: 'wave', hold: 1.7, in: 0.35 }] },
  wink:      { dur: 1.2, face: { MTH_Up: 0.8, MTH_Fun: 0.4, BRW_Fun: 0.5 }, wink: 0.25,
               motion: (t, u, k, M, R) => { M.head.roll += 0.09 * R.s * env(u, 0.2, 0.4); M.head.yaw += 0.05 * R.s * env(u, 0.2, 0.4); },
               arms: [{ at: 0.0, side: 'wink', g: 'peace', hold: 0.9, in: 0.3, when: (P) => P.playful > 0.6 }] },
  pout:      { dur: 2.4, face: { BRW_Angry: 0.6, EYE_Angry: 0.35, MTH_Angry: 0.75, MTH_Small: 0.2 }, blush: 0.3, gaze: { yaw: -0.1, pitch: 0, from: 0.3, to: 0.8 }, ears: -0.6,
               motion: (t, u, k, M, R) => { const e = env(u, 0.15, 0.3); M.head.yaw += 0.22 * R.s * e * k; M.head.pitch += -0.03 * e; M.spine.yaw += 0.05 * R.s * e; M.pelvis.lat += 0.012 * R.s * e; },
               arms: [{ at: 0.1, side: 'both', g: 'folded', hold: 1.9, in: 0.5 }] },
  sad:       { dur: 2.6, face: { BRW_Sorrow: 1, EYE_Sorrow: 0.85, MTH_Down: 0.7 }, ears: -1, gaze: { yaw: 0.1, pitch: 0.4, from: 0.1, to: 0.8 },
               motion: (t, u, k, M) => { const e = env(u, 0.2, 0.3); M.head.pitch += 0.15 * e * k; M.spine.pitch += 0.05 * e * k; M.shoulders.lift += -0.04 * e * k; } },
  heart:     { dur: 2.8, face: { BRW_Joy: 0.5, EYE_Fun: 0.6, EYE_Joy: 0.2, MTH_Fun: 0.8, MTH_Joy: 0.15 }, blush: 0.55, wink: 0.62, tail: 1,
               motion: (t, u, k, M, R) => { const e = env(u, 0.15, 0.25); M.head.roll += 0.08 * R.s * e; M.spine.pitch += 0.04 * e; M.pelvis.drop += 0.008 * Math.sin(Math.PI * clamp(t / 0.4, 0, 1)); },
               arms: [{ at: 0.1, side: 'both', g: 'heart', hold: 2.0, in: 0.45 }] },
  paw:       { dur: 1.9, face: { BRW_Fun: 0.5, EYE_Fun: 0.4, MTH_Joy: 0.35, MTH_Up: 0.5 }, tail: 1, ears: 0.6, vocal: 'nya',
               motion: (t, u, k, M, R) => { M.head.roll += 0.11 * R.s * env(u, 0.15, 0.3); M.spine.roll += 0.03 * R.s * env(u); },
               arms: [{ at: 0.0, side: 'both', g: 'paw', hold: 1.45, in: 0.3 }] },
  curious:   { dur: 1.8, face: { BRW_Surprised: 0.5, EYE_Spread: 0.3, MTH_Small: 0.3, MTH_Up: 0.2 }, ears: 0.8,
               motion: (t, u, k, M, R) => { const e = env(u, 0.2, 0.35); M.spine.pitch += 0.07 * e * k; M.head.roll += 0.09 * R.s * e; M.pelvis.fwd += 0.012 * e; } },
  outfit:    { dur: 2.4, face: { BRW_Fun: 0.5, EYE_Fun: 0.5, MTH_Fun: 0.8 }, blush: 0.2, gaze: { yaw: 0, pitch: 0.6, from: 0.05, to: 0.55 },
               motion: (t, u, k, M) => { const look = env(clamp(u / 0.62, 0, 1), 0.2, 0.3), hop = Math.sin(Math.PI * clamp((t - 0.05) / 0.32, 0, 1)); M.head.pitch += 0.20 * look; M.spine.pitch += 0.05 * look; M.pelvis.drop += -0.014 * hop; M.feet.left.lift += 0.014 * hop; M.feet.right.lift += 0.014 * hop; M.spine.yaw += 0.10 * Math.sin(TAU * clamp((t - 0.5) / 1.3, 0, 1)) * (t > 0.5 ? 1 : 0); },
               arms: [{ at: 0.05, side: 'both', g: 'present', hold: 1.5, in: 0.4 }] },
};
const VOCALS = {                                      // mouth movement without words
  laugh: () => vocalTimeline(6, 0.10, 0.075, 'aa', 0.75), giggle: () => vocalTimeline(4, 0.07, 0.07, 'ih', 0.5),
  nya: () => ({ duration: 0.62, segments: [{ t: 0.05, d: 0.07, v: 'ih', w: 0.6, stress: 0, word: 0 }, { t: 0.12, d: 0.30, v: 'aa', w: 0.85, stress: 0, word: 0 }], words: [], pauses: [], text: 'nya', question: false }),
};
function vocalTimeline(n, on, off, v, w) {
  const segments = [];
  for (let i = 0; i < n; i++) segments.push({ t: 0.08 + i * (on + off), d: on, v, w: w * (1 - 0.08 * i), stress: 0, word: 0 });
  return { duration: 0.2 + n * (on + off), segments, words: [], pauses: [], text: '', question: false };
}
// smooth noise that never repeats (unlike a sum of sines): random slopes at whole numbers, eased in between
function drift(x, seed) {
  const i = Math.floor(x), f = x - i, h = (n) => { let t = Math.imul(n ^ seed, 0x9E3779B1); t ^= t >>> 15; t = Math.imul(t, 0x85EBCA6B); t ^= t >>> 13; return ((t >>> 0) / 2147483648) - 1; };
  const u = f * f * f * (f * (f * 6 - 15) + 10);
  return 2 * ((1 - u) * h(i) * f + u * h(i + 1) * (f - 1));
}
function mulberry(seed) { let a = seed >>> 0; return () => { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
const blankMotion = () => ({ dt: 1 / 60, matrixWorld: null, look: { yaw: 0, pitch: 0 }, sway: 1,
  pelvis: { lat: 0, drop: 0, fwd: 0, yaw: 0, roll: 0, pitch: 0, rollFree: 0 }, spine: { yaw: 0, roll: 0, pitch: 0 }, head: { yaw: 0, roll: 0, pitch: 0, level: 0.9 },
  feet: { left: { lift: 0, lat: 0, fwd: 0, pitch: 0 }, right: { lift: 0, lat: 0, fwd: 0, pitch: 0 } }, shoulders: { lift: 0, fwd: 0, left: 0, right: 0 }, breath: { phase: 0, depth: 1 } });

export class Companion {
  constructor(vrm, rig, { seed = 20261113, personality = 'playful', affection = 50, face = {} } = {}) {
    this.vrm = vrm; this.rig = rig;
    this.rnd = mulberry(seed);
    this.face = new FaceRig(vrm, rig, this.rnd, face);
    this.arms = new Arms(vrm, rig);
    this.lips = new LipSync();
    this.listeners = new Map();
    this.time = 0;
    this.state = 'idle'; this.stateT = 0; this.afterSpeech = 'idle';
    this.emotionGoal = {}; this.emotion = {};
    this.valence = 0; this.arousal = 0.3;
    this.affection = affection; this.aff = affection / 100;
    this.context = { music: null, screen: null, camera: false };
    this.user = { position: null, expression: 'neutral' };
    this.quality = 2;
    this.M = blankMotion();
    this.breath = 0; this.sigh = 0;
    this.posture = { spinePitch: 0, spineRoll: 0, spineYaw: 0, headRoll: 0, headPitch: 0, headYaw: 0, pelvisFwd: 0, pelvisLat: 0, shLift: 0, bodyYaw: 0, lids: 0 };
    this.goal = { ...this.posture };
    this.nods = [];
    this.reaction = null;
    this.gazeMode = 'user'; this.gazeDir = { yaw: 0, pitch: 0 }; this.glance = null;
    this.timers = { glance: 2, nod: 3, micro: 6, shift: 5, stance: 1.5, point: 2, thinkShift: 1.5, earTwitch: 4, talkGesture: 0 };
    this.side = 1; this.tiltSide = 1; this.shiftLat = 0;
    this.dance = { w: 0, phase: 0, level: 0, move: 0, bar: -1 };
    this.speechPulse = { brow: 0 }; this.speechSide = 'right'; this.speechInfo = null;
    this.walk = 0;
    this._tail(); this._ears();
    this.setPersonality(personality);
    this.lips.onStress = (seg, word) => this._onStress(seg, word);
    this.lips.onPause = () => this._onPause();
    this.lips.onEnd = () => { if (this.state === 'speaking') this._speechEnded(false); };
    this.audioBeat = { slow: 0, quiet: 0, last: 0 };
  }

  // ------------------------------------------------------------------ events
  on(type, fn) { if (!this.listeners.has(type)) this.listeners.set(type, new Set()); this.listeners.get(type).add(fn); return () => this.listeners.get(type).delete(fn); }
  emit(type, detail = {}) { for (const fn of this.listeners.get(type) || []) fn(detail); for (const fn of this.listeners.get('*') || []) fn({ type, ...detail }); }
  /** what she is doing: a running reaction shows as 'reacting' */
  get activity() { return this.reaction ? 'reacting' : this.state; }

  // ------------------------------------------------------------------ inputs from the AI side
  setState(state) {
    if (!STATES.includes(state)) throw new Error('unknown state ' + state);
    if (state === this.state) return;
    const before = this.activity, old = this.state;
    if (old === 'speaking' && this.lips.active) { this.lips.stop(); this.arms.releaseTag('speech', 0.45); this.emit('speechend', { interrupted: true }); }
    if (old === 'thinking') this.arms.releaseTag('think', 0.5);
    this.state = state; this.stateT = 0;
    this.tiltSide = this.rnd() < 0.5 ? -1 : 1;
    if (state === 'thinking') this._startThinking();
    if (state === 'listening') { this.timers.nod = this.time + 1.2 + this.rnd() * 1.5; this.glance = null; }
    if (state === 'speaking' || state === 'thinking') this.arms.releaseTag('stance', 0.45);
    this.timers.stance = this.time + 1.6;
    if (this.activity !== before) this.emit('state', { state: this.activity, from: before });
  }
  /** emotion: a tag ('happy'), or a vector { happy: 0.6, shy: 0.3 }. Weights 0..1. */
  setEmotion(emotion, weight = 1) {
    this.emotionGoal = {};
    if (typeof emotion === 'string') { if (emotion !== 'neutral') this.emotionGoal[emotion] = clamp(weight, 0, 1); }
    else for (const [k, w] of Object.entries(emotion || {})) if (EMOTIONS[k] && k !== 'neutral' && w > 0) this.emotionGoal[k] = clamp(w, 0, 1);
    for (const k of Object.keys(this.emotionGoal)) if (!EMOTIONS[k]) throw new Error('unknown emotion ' + k);
    this.emit('emotion', { emotion: { ...this.emotionGoal } });
  }
  /** relationship score 0..100. celebrate: crossing 25 / 50 / 75 / 100 upwards plays a milestone reaction. */
  setAffection(value, { celebrate = false } = {}) {
    const before = this.affection;
    this.affection = clamp(value, 0, 100);
    if (celebrate) {
      for (const [mark, name] of [[100, 'heart'], [75, 'blush'], [50, 'bounce'], [25, 'smile']]) {
        if (before < mark && this.affection >= mark) { this.emit('milestone', { affection: mark, reaction: name }); this.react(name); break; }
      }
    }
    this.timers.stance = Math.min(this.timers.stance, this.time + 0.4);
  }
  setPersonality(id) {
    const P = typeof id === 'string' ? PERSONALITIES[id] : id;
    if (!P) throw new Error('unknown personality ' + id);
    this.personality = typeof id === 'string' ? id : 'custom';
    this.P = { ...PERSONALITIES.playful, ...P };
    this.face.fang = this.P.fang; this.face.expressiveness = 0.55 + 0.5 * this.P.expressive;
    this.arms.releaseTag('stance', 0.5); this.timers.stance = this.time + 0.8;
  }
  /** context flags from the AI side: music { bpm, energy 0..1 } or null, screen { position: Vector3 in model space } or
   *  null, camera: the user's face is being tracked (then `user.position` is where their face is) */
  setContext(c) {
    const had = !!this.context.screen;
    Object.assign(this.context, c);
    if (this.context.screen && !had) { this.timers.point = this.time + 1.0; this.react('curious'); }
    if (!this.context.screen && had) this.arms.releaseTag('screen', 0.5);
    this.emit('context', { context: this.context });
  }
  /** the user's face as the camera sees it: expression 'smile' | 'sad' | 'surprised' | 'neutral' (she answers it) */
  userExpression(expression) {
    if (expression === this.user.expression) return;
    this.user.expression = expression;
    if (expression === 'smile') this.react('smile', { intensity: 0.8 });
    else if (expression === 'surprised') this.react('curious');
    else if (expression === 'sad') { this.nods.push({ t0: this.time, dur: 1.4, amp: 0.05, n: 1 }); this.concern = this.time + 3; }
  }
  /** the user stopped talking for a moment while she listens: a nod of acknowledgement */
  userPause() { if (this.state === 'listening') { this._nod(0.065 + 0.03 * this.rnd(), this.rnd() < 0.3 ? 2 : 1); this.timers.nod = this.time + 2 + this.rnd() * 3; } }

  /** speak. input: text, or { text, timeline (visemes with times from a TTS engine), clock (() => seconds since the
   *  audio started), emotion, after: state to enter when done }. Returns a promise that resolves when it ends. */
  speak(input) {
    const o = typeof input === 'string' ? { text: input } : input;
    if (o.emotion) this.setEmotion(o.emotion, o.intensity ?? 0.8);
    const rate = (o.rate ?? 1) * this.P.tempo * (0.94 + 0.14 * this.arousal);
    const timeline = o.timeline || textToTimeline(o.text || '', { rate });
    if (this.lips.active) { this.lips.stop(); if (this.state === 'speaking') { this.emit('speechend', { interrupted: true }); if (this._speechDone) this._speechDone(false); this._speechDone = null; } }
    this.afterSpeech = o.after || 'idle';
    this.setState('speaking');
    this.lips.play(timeline, o.clock || null);
    this.speechInfo = { timeline, gestures: 0, text: timeline.text || '' };
    this.timers.talkGesture = this.time + 0.15;
    this.sigh = 0.6;                                                         // a breath in before the first word
    this.nods.push({ t0: this.time, dur: 0.5, amp: -0.025, n: 1 });
    this.emit('speechstart', { text: timeline.text, duration: timeline.duration, timeline });
    return new Promise((resolve) => { this._speechDone = resolve; });
  }
  /** speech that arrives as sound only (no phoneme timing): the mouth follows an AnalyserNode on that sound.
   *  Call stopSpeaking(next) when the sound ends.
   *  @param {any} analyser
   *  @param {{ emotion?: any, intensity?: number, after?: string }} [options] */
  speakAudio(analyser, { emotion, intensity = 0.8, after = 'idle' } = {}) {
    if (emotion) this.setEmotion(emotion, intensity);
    if (this.lips.active) { this.lips.stop(); if (this.state === 'speaking') { this.emit('speechend', { interrupted: true }); if (this._speechDone) this._speechDone(false); this._speechDone = null; } }
    this.afterSpeech = after;
    this.setState('speaking');
    this.lips.listen(analyser);
    this.speechInfo = { timeline: null, gestures: 0, text: '' };
    this.timers.talkGesture = this.time + 0.15;
    this.emit('speechstart', { text: '', duration: null, timeline: null });
    return new Promise((resolve) => { this._speechDone = resolve; });
  }
  /** an interruption: the mouth closes and the gesture lets go at once; she turns to listening */
  stopSpeaking(next = 'listening', interrupted = true) {
    if (this.state !== 'speaking') return;
    this.afterSpeech = next;
    this.lips.stop();
    this._speechEnded(interrupted);
  }
  _speechEnded(interrupted) {
    this.arms.releaseTag('speech', interrupted ? 0.35 : 0.6);
    this.emit('speechend', { interrupted });
    const done = this._speechDone; this._speechDone = null;
    this.speechInfo = null;
    if (this.state === 'speaking') { const before = this.activity; this.state = this.afterSpeech; this.stateT = 0; this.timers.stance = this.time + 1.6; if (this.activity !== before) this.emit('state', { state: this.activity, from: before }); }
    if (done) done(!interrupted);
  }

  /** play a reaction (see REACTIONS). Resolves true when it finished, false when another replaced it. */
  react(name, { intensity = 1 } = {}) {
    let def = REACTIONS[name];
    if (!def) throw new Error('unknown reaction ' + name);
    // affection decides how far she goes: the playful, intimate ones need some closeness first
    const need = { wink: 35, paw: 25, heart: 65 }[name];
    if (need && this.affection < need) { name = this.affection < 20 ? 'nod' : 'smile'; def = REACTIONS[name]; }
    if (this.reaction) this._endReaction(false);
    const before = this.activity;
    const s = this.rnd() < 0.5 ? -1 : 1;
    const R = this.reaction = { name, def, t: 0, k: clamp(intensity, 0.2, 1.5), s, started: new Set(), winked: false };
    R.promise = new Promise((resolve) => { R.resolve = resolve; });
    if (def.vocal && !this.lips.active) { const tl = VOCALS[def.vocal](); this.lips.play(tl); this.emit('vocal', { kind: def.vocal, timeline: tl }); R.vocal = true; }
    this.emit('reactionstart', { name });
    if (this.activity !== before) this.emit('state', { state: this.activity, from: before });
    return R.promise;
  }
  _endReaction(finished) {
    const R = this.reaction; if (!R) return;
    this.reaction = null;
    this.arms.releaseTag('reaction:' + R.name, 0.5);
    if (R.vocal && this.lips.active && this.state !== 'speaking') this.lips.stop();
    this.face.overlay = null;
    this.timers.stance = this.time + 1.2;
    this.emit('reactionend', { name: R.name, finished });                    // the feedback loop of the specification
    if (this.activity !== 'reacting') this.emit('state', { state: this.activity, from: 'reacting' });
    R.resolve(finished);
  }

  // ------------------------------------------------------------------ speech -> body
  _onStress(seg, word) {
    const P = this.P, energy = P.energy * (0.7 + 0.6 * this.arousal), strong = word ? word.stress : 0.7;
    this._nod((0.022 + 0.035 * energy) * strong, 1, 0.34);
    if (this.rnd() < 0.5 * P.expressive * strong) this.speechPulse.brow = 0.32 * P.expressive;
    this.arms.beat(strong);
    if (this.time < this.timers.talkGesture || this.reaction || this.walk > 0.5) return;
    const chance = (0.3 + 0.5 * energy) * (0.6 + 0.6 * this.aff) * strong;
    if (this.rnd() > chance) return;
    const text = word ? word.text.toLowerCase() : '', T = this.speechInfo ? this.speechInfo.timeline : null;
    let g = P.talk[Math.floor(this.rnd() * P.talk.length)], both = false;
    if (/^(i|me|my|mine|myself|im|ive)$/.test(text)) g = 'self';
    else if (T && T.question && seg.t > T.duration - 1.3) { g = 'shrug'; both = true; }
    else if (g === 'open' && this.rnd() < 0.25 + 0.3 * energy) both = true;
    if (g === 'paw' && this.aff < 0.3) g = 'open';
    const hold = 1.1 + this.rnd() * 1.4, amp = (0.65 + 0.5 * energy) * (0.8 + 0.4 * this.aff);
    this.speechSide = this.rnd() < 0.7 ? this.speechSide : (this.speechSide === 'right' ? 'left' : 'right');
    this.arms.play(both ? 'both' : this.speechSide, g, { hold, amp, tag: 'speech', phase: this.rnd() * TAU, in: 0.3 + 0.15 * (1 - energy) });
    if (!both && this.arms.ch[this.speechSide === 'right' ? 'left' : 'right'].inst?.tag === 'speech' && this.rnd() < 0.6) this.arms.release(this.speechSide === 'right' ? 'left' : 'right');
    this.timers.talkGesture = this.time + hold * (0.6 + 0.8 * (1 - energy)) + 0.4;
    if (this.speechInfo) this.speechInfo.gestures++;
  }
  _onPause() {
    if (this.rnd() < 0.55) this.face.blinkNow();
    if (this.rnd() < 0.18 + 0.25 * this.P.shy) this.glance = { yaw: (this.rnd() < 0.5 ? -1 : 1) * (0.25 + 0.2 * this.rnd()), pitch: 0.05 - 0.15 * this.rnd(), until: this.time + 0.45 + 0.5 * this.rnd() };
  }
  _nod(amp, n = 1, dur = 0.42) { this.nods.push({ t0: this.time, dur: dur * (n > 1 ? 1.7 : 1), amp, n }); }

  _startThinking() {
    const P = this.P, pick = P.think[Math.floor(this.rnd() * P.think.length)];
    this.side = this.rnd() < 0.5 ? -1 : 1;
    this.timers.thinkShift = this.time + 1.6 + this.rnd() * 1.5;
    if (this.walk > 0.3 || pick === 'none') return;
    const hand = this.side > 0 ? 'right' : 'left', other = hand === 'right' ? 'left' : 'right';
    if (pick.startsWith('chin')) {
      this.arms.play(hand, 'chin', { hold: Infinity, tag: 'think', in: 0.55 });
      if (pick === 'chin+support') this.arms.play(other, 'support', { hold: Infinity, tag: 'think', in: 0.5 });
    } else if (pick === 'hair') this.arms.play(hand, 'hair', { hold: Infinity, tag: 'think', in: 0.6 });
  }

  // ------------------------------------------------------------------ tail and ears (cat parts)
  _tail() {
    this.tail = [...(this.vrm.springBoneManager?.joints || [])].filter((j) => /^Yuri_Tail_/.test(j.bone.name)).sort((x, y) => x.bone.name.localeCompare(y.bone.name)).map((j, i) => {
      const s = TAIL_SPRING[Math.min(i, TAIL_SPRING.length - 1)];
      j.settings.stiffness = s[0]; j.settings.dragForce = s[1]; j.settings.gravityPower = s[2]; j.settings.hitRadius = s[3];
      return { j, s, share: TAIL_SHARE[Math.min(i, TAIL_SHARE.length - 1)], dir: j.settings.gravityDir.clone() };
    });
    this.tailSet = { stiffness: 1, drag: 1 };                                 // the user's multipliers (physics panel)
    this.tailPhase = 0; this.tailAmp = 0; this.tailLift = 0; this.tailBoost = 0; this.tailFirm = 1;
    this.tailTwitch = 0; this.tailTwitchSign = 1; this.tailNextTwitch = 3;
    this.tailRnd = mulberry(0x7a11);                                          // its own stream: tail flicks do not shift the rest of her behaviour
  }
  _ears() {
    this.ears = [];
    const inv = new THREE.Quaternion();
    this.vrm.scene.getWorldQuaternion(inv).invert();
    this.vrm.scene.traverse((o) => {
      const m = /^J_Opt_([LR])_CatEar1/.exec(o.name);
      if (!o.isBone || !m) return;
      const world = o.getWorldQuaternion(new THREE.Quaternion()).premultiply(inv);     // rest rotation in model space
      this.ears.push({ bone: o, rest: o.quaternion.clone(), world, worldInv: world.clone().invert(), sg: m[1] === 'L' ? 1 : -1, twitch: 0 });
    });
    this.earPose = 0;                                                         // -1 flat and out (sad, cross) .. +1 pricked up
  }
  _catParts(dt) {
    const P = this.P, e = this.emotion;
    // tail: the spring bones are pushed by a swinging force, so it swishes with real follow-through. The push on each
    // joint is sized from that joint's stiffness to give a chosen bend, and runs a little later towards the tip.
    const lively = clamp((e.excited || 0) + (e.playful || 0), 0, 1);
    const tense = clamp((e.angry || 0) + 0.5 * (e.curious || 0) + (this.state === 'thinking' ? 0.5 : 0), 0, 1);   // annoyed or focused: held high and still
    const soft = clamp((e.shy || 0) + (e.sad || 0), 0, 1);
    const want = clamp(0.2 + 0.45 * (e.happy || 0) + 0.9 * (e.excited || 0) + 0.7 * (e.playful || 0) + 0.4 * (e.affectionate || 0) + 0.6 * this.dance.w + this.tailBoost, 0, 1.5) * P.tail * (1 - 0.8 * tense) * (1 - 0.6 * soft);
    this.tailAmp += (want - this.tailAmp) * (1 - Math.exp(-dt * 2));
    this.tailBoost = Math.max(0, this.tailBoost - dt * 0.7);
    this.tailPhase += dt * (this.dance.w > 0.3 && this.context.music ? this.context.music.bpm / 60 * Math.PI : 1.3 + 3.4 * clamp(this.arousal, 0, 1));
    const lift = 0.35 * (e.excited || 0) + 0.2 * (e.happy || 0) + 0.25 * (e.surprised || 0) + 0.4 * tense - 0.5 * (e.sad || 0) - 0.25 * (e.shy || 0);
    this.tailLift += (lift - this.tailLift) * (1 - Math.exp(-dt * 3));
    this.tailFirm += (1 + 0.6 * tense - 0.15 * lively - this.tailFirm) * (1 - Math.exp(-dt * 3));
    if (this.time > this.tailNextTwitch) {                                    // a sharp flick of the tip: often when tense, rarely otherwise
      this.tailTwitch = 1; this.tailTwitchSign = this.tailRnd() < 0.5 ? -1 : 1;
      this.tailNextTwitch = this.time + (tense > 0.3 ? 1.2 + 2.5 * this.tailRnd() : 6 + 9 * this.tailRnd()) / Math.max(0.3, P.tail);
    }
    this.tailTwitch = Math.max(0, this.tailTwitch - dt * 6);
    const flick = Math.sin(this.tailTwitch * Math.PI) * this.tailTwitchSign * 0.5;
    const swingAll = 0.55 * this.tailAmp * (0.75 + 0.25 * Math.sin(this.tailPhase * 0.37 + 1));
    const rise = this.tailLift + 0.05 * Math.sin(this.tailPhase * 0.63 + 1);  // a very soft vertical bob on top of the mood
    _a.copy(this.rig.L).transformDirection(this.vrm.scene.matrixWorld);
    _c.copy(this.rig.U).transformDirection(this.vrm.scene.matrixWorld);
    this.tail.forEach((t, i) => {
      const stiff = t.s[0] * this.tailSet.stiffness * this.tailFirm;
      t.j.settings.stiffness = stiff;
      t.j.settings.dragForce = clamp(t.s[1] * this.tailSet.drag * (1 + 0.1 * lively), 0, 1);
      const side = Math.tan(clamp(swingAll * t.share * Math.sin(this.tailPhase - 0.5 * i) + (i >= 4 ? flick * t.share / 0.18 : 0), -1.2, 1.2));
      _b.copy(t.dir).multiplyScalar(t.s[2]).addScaledVector(_a, stiff * side).addScaledVector(_c, stiff * Math.tan(clamp(rise * 0.2, -0.6, 0.6)) * (t.share > 0 ? 1 : 0));
      const len = _b.length();
      t.j.settings.gravityPower = len;
      if (len > 1e-6) t.j.settings.gravityDir.copy(_b).divideScalar(len);
    });
    // ears: a quick flick now and then, flat when sad or cross, pricked when surprised or curious
    const pose = clamp(0.9 * (e.surprised || 0) + 0.6 * (e.curious || 0) + 0.3 * (e.excited || 0) - 0.9 * (e.sad || 0) - 0.6 * (e.angry || 0) - 0.4 * (e.shy || 0) + (this.reaction?.def.ears || 0) * env(this.reaction ? this.reaction.t / this.reaction.def.dur : 0), -1, 1);
    this.earPose += (pose - this.earPose) * (1 - Math.exp(-dt * 6));
    if (this.time > this.timers.earTwitch && this.ears.length) {
      this.ears[Math.floor(this.rnd() * this.ears.length)].twitch = 1;
      this.timers.earTwitch = this.time + (2.5 + 7 * this.rnd()) / Math.max(0.3, P.ears);
    }
    for (const ear of this.ears) {
      ear.twitch = Math.max(0, ear.twitch - dt * 7);
      const flick = Math.sin(ear.twitch * Math.PI) * 0.22;
      const out = -0.30 * Math.min(0, this.earPose) - 0.10 * Math.max(0, this.earPose) + flick;      // rad, tipping outwards
      const back = -0.20 * Math.min(0, this.earPose) - 0.08 * Math.max(0, this.earPose);
      _q.setFromAxisAngle(this.rig.F, -ear.sg * out).multiply(_q2.setFromAxisAngle(this.rig.L, -back));
      ear.bone.quaternion.copy(ear.rest).multiply(ear.worldInv).multiply(_q).multiply(ear.world);
    }
  }

  // ------------------------------------------------------------------ the frame
  /** dt seconds. loco: { phase, amount, time, speed, matrixWorld } for the walk rig; user: Vector3, where the user's
   *  face is in model space (the camera, or the tracked face). Poses the whole body. */
  update(dt, loco = {}) {
    const t = this.time += dt, P = this.P, rnd = this.rnd, M = this.M, face = this.face;
    this.stateT += dt;
    this.walk = loco.amount || 0;
    const standing = 1 - smooth(this.walk / 0.5);
    // ---- emotion and affection, eased
    const ke = 1 - Math.exp(-dt * 3.2);
    for (const k of new Set([...Object.keys(this.emotion), ...Object.keys(this.emotionGoal)])) {
      const v = (this.emotion[k] || 0) + ((this.emotionGoal[k] || 0) - (this.emotion[k] || 0)) * ke;
      if (v < 0.003 && !this.emotionGoal[k]) delete this.emotion[k]; else this.emotion[k] = v;
    }
    let val = 0, aro = 0, tot = 0;
    for (const [k, w] of Object.entries(this.emotion)) { val += EMOTIONS[k].valence * w; aro += (EMOTIONS[k].arousal - 0.3) * w; tot += w; }
    this.valence = clamp(val, -1, 1); this.arousal = clamp(0.3 + aro + 0.15 * this.dance.w, 0, 1);
    this.aff += (this.affection / 100 - this.aff) * (1 - Math.exp(-dt * 2));
    const aff = this.aff, warm = clamp(aff + P.warmth, 0, 1), energy = P.energy * (0.7 + 0.6 * this.arousal);
    const st = this.state, e = this.emotion;

    // ---- start the frame's motion from nothing
    const lookKeep = M.look;
    Object.assign(M, { dt, matrixWorld: loco.matrixWorld || null, sway: 0.35 + 0.4 * energy });
    for (const part of [M.pelvis, M.spine, M.head, M.shoulders, M.feet.left, M.feet.right]) for (const k of Object.keys(part)) part[k] = 0;
    M.head.level = 0.9; M.look = lookKeep;
    this.breath += dt * 1.6 * (0.85 + 0.6 * this.arousal - 0.15 * (e.sleepy || 0));
    this.sigh = Math.max(0, this.sigh - dt * 0.9);
    M.breath.phase = this.breath; M.breath.depth = 1 + 0.6 * this.arousal + 1.2 * this.sigh;

    // ---- posture goals from state, emotion and affection (eased below)
    const G = this.goal;
    G.spinePitch = 0.045 * Math.max(0, -this.valence) - 0.012 * Math.max(0, this.valence) + standing * (0.012 + 0.03 * warm) * (aff - 0.35);
    G.spineRoll = 0; G.spineYaw = 0; G.headYaw = 0; G.headPitch = 0.05 * (e.sad || 0) + 0.04 * (e.shy || 0) - 0.02 * (e.excited || 0);
    G.headRoll = 0.035 * P.tilt * this.tiltSide * (0.4 + 0.6 * warm) + 0.07 * (e.curious || 0) * this.tiltSide;
    G.pelvisFwd = standing * 0.026 * (aff - 0.4) * (1 + 0.5 * (e.affectionate || 0));
    G.shLift = -0.03 * (e.sad || 0) + 0.035 * (e.shy || 0) + 0.02 * (e.surprised || 0) - 0.01 * warm;
    G.lids = 0.3 * (e.sleepy || 0);
    if (st === 'listening') { G.spinePitch += standing * (0.03 + 0.03 * aff); G.pelvisFwd += standing * 0.008; G.headRoll += 0.03 * this.tiltSide; G.headPitch += 0.015; }
    if (st === 'thinking') { G.headRoll = 0.075 * this.side; G.headYaw = 0.06 * this.side; G.headPitch = -0.035; G.spinePitch -= 0.012; }
    if (this.concern && t < this.concern) { G.headRoll += 0.06 * this.tiltSide; G.spinePitch += 0.03; }
    // standing weight shifts: now and then she settles onto the other leg
    if (t > this.timers.shift) { this.shiftLat = (rnd() < 0.5 ? -1 : 1) * (0.008 + 0.016 * rnd()) * (rnd() < 0.2 ? 0 : 1); this.timers.shift = t + (5 + 9 * rnd()) / (0.6 + 0.8 * energy); }
    G.pelvisLat = this.shiftLat * standing * (this.dance.w > 0.3 ? 0 : 1);

    // ---- gaze: who or what she looks at
    const eyeRest = _eye.copy(this.rig.rp.head); eyeRest.y += 0.055;
    const user = loco.user || _user.copy(eyeRest).addScaledVector(this.rig.F, 2.5);
    this.user.position = user;
    const screen = this.context.screen;
    let mode = this.walk > 0.5 ? 'ahead' : 'user';
    if (screen && this.walk <= 0.5) { if (t > this.timers.glance) { this.gazeMode = this.gazeMode === 'screen' ? 'user' : 'screen'; this.timers.glance = t + (this.gazeMode === 'screen' ? 2 + 3 * rnd() : 0.8 + 1.2 * rnd()); } mode = this.gazeMode === 'screen' ? 'screen' : 'user'; }
    else if (st === 'thinking') mode = 'think';
    let tgt = mode === 'screen' ? screen.position : user;
    _d.copy(tgt).sub(eyeRest);
    let yaw = Math.atan2(_d.dot(this.rig.L), _d.dot(this.rig.F)), pitch = -Math.atan2(_d.y, Math.hypot(_d.dot(this.rig.F), _d.dot(this.rig.L)));
    const reach = 1 - smooth((Math.abs(yaw) - 1.25) / 0.6);                    // someone behind her is not stared at over the shoulder
    yaw *= reach; pitch *= reach;
    if (mode === 'ahead') { yaw *= 0.15; pitch = 0; }
    if (mode === 'think') {
      if (t > this.timers.thinkShift) { this.side = -this.side; this.timers.thinkShift = t + 1.4 + 1.8 * rnd(); }
      yaw = yaw * 0.3 + 0.30 * this.side; pitch = pitch * 0.3 - 0.20;
    }
    // idle glances away (less with affection, more when shy); none while listening
    if (mode === 'user' && (st === 'idle' || st === 'speaking') && !this.glance && t > this.timers.glance) {
      const contact = clamp(0.5 + 0.45 * aff - 0.25 * P.shy - 0.3 * (e.shy || 0), 0.15, 0.97);
      if (rnd() > contact) this.glance = { yaw: (rnd() < 0.5 ? -1 : 1) * (0.25 + 0.35 * rnd()), pitch: 0.12 - 0.3 * rnd(), until: t + 0.7 + 1.6 * rnd() };
      this.timers.glance = t + 2.2 + 4.5 * rnd();
    }
    if (this.glance) { if (t > this.glance.until || st === 'listening') this.glance = null; else { yaw += this.glance.yaw; pitch += this.glance.pitch; } }
    const R = this.reaction;
    if (R && R.def.gaze) { const g = R.def.gaze, u = R.t / R.def.dur, w = smooth((u - g.from) / 0.08) * (1 - smooth((u - g.to) / 0.1)); yaw += g.yaw * R.s * w * R.k; pitch += g.pitch * w * R.k; }
    this.gazeDir.yaw = yaw; this.gazeDir.pitch = pitch;
    // the body turns a little towards what she looks at, the head most of the way, the eyes the rest
    G.bodyYaw = standing * clamp(yaw * 0.34, -0.38, 0.38) * (Math.abs(yaw) > 0.2 ? 1 : 0.4);
    const p = this.posture, kp = 1 - Math.exp(-dt * 2.6);
    for (const k of Object.keys(p)) p[k] += (G[k] - p[k]) * (k === 'bodyYaw' ? 1 - Math.exp(-dt * 1.6) : kp);
    M.look.yaw = (yaw - p.bodyYaw) * 0.68; M.look.pitch = pitch * 0.62;
    M.spine.yaw += p.bodyYaw * 0.62 + p.spineYaw; M.pelvis.yaw += p.bodyYaw * 0.38;
    M.spine.pitch += p.spinePitch; M.spine.roll += p.spineRoll;
    M.head.yaw += p.headYaw; M.head.pitch += p.headPitch; M.head.roll += p.headRoll;
    M.pelvis.fwd += p.pelvisFwd; M.pelvis.lat += p.pelvisLat; M.pelvis.roll += p.pelvisLat * 1.2;
    M.shoulders.lift += p.shLift;
    face.lids = p.lids;
    // nobody stands perfectly still: slow, never-repeating drift of head and trunk
    const dr = standing * (0.5 + 0.7 * energy) * (st === 'listening' ? 0.6 : 1);
    M.head.yaw += 0.040 * dr * drift(t * 0.21, 11); M.head.pitch += 0.022 * dr * drift(t * 0.17, 23); M.head.roll += 0.020 * dr * drift(t * 0.13, 37);
    M.spine.yaw += 0.018 * dr * drift(t * 0.09, 41); M.spine.roll += 0.008 * dr * drift(t * 0.11, 53); M.pelvis.lat += 0.004 * dr * drift(t * 0.07, 67);

    // ---- per-state behaviour
    face.setBlinkRate(...(st === 'listening' ? [1.8, 3.4] : st === 'thinking' ? [3.5, 7] : st === 'speaking' ? [2.5, 5] : [3, 6]));
    if (st === 'listening' && t > this.timers.nod) { this._nod(0.05 + 0.035 * rnd(), rnd() < 0.25 ? 2 : 1); this.timers.nod = t + (2.4 + 3.2 * rnd()) / (0.7 + 0.6 * aff); }
    for (let i = this.nods.length - 1; i >= 0; i--) {
      const n = this.nods[i], u = (t - n.t0) / n.dur;
      if (u >= 1) { this.nods.splice(i, 1); continue; }
      M.head.pitch += n.amp * Math.sin(Math.PI * u * n.n) ** 2 * (1 - 0.4 * u);
    }
    // speech: lips, and the head keeps time with the words
    this.lips.update(dt);
    if (this.lips.mode === 'audio') {                                         // no word timing from sound alone: loud onsets stand in for stressed syllables
      const A = this.audioBeat, lv = this.lips.level;
      if (lv > 0.5 && A.slow < 0.28 && t - A.last > 0.32) { A.last = t; this._onStress({ t: 0 }, { stress: 0.6 + 0.4 * lv, text: '' }); }
      A.slow += (lv - A.slow) * (1 - Math.exp(-dt * 9));
      A.quiet = lv < 0.06 ? A.quiet + dt : 0;
      if (A.quiet > 0.28 && A.quiet - dt <= 0.28) this._onPause();
    }
    const talking = this.lips.active && (this.lips.mode !== 'audio' || this.lips.level > 0.03) ? 1 : 0;
    face.speech += (talking - face.speech) * (1 - Math.exp(-dt * (talking ? 14 : 7)));
    for (const k of Object.keys(face.visemes)) face.visemes[k] = this.lips.weights[k];
    if (this.lips.active) {
      const lv = this.lips.level, a = (0.5 + 0.8 * energy) * (0.5 + 0.5 * lv);
      M.head.yaw += 0.030 * a * (Math.sin(t * 1.31 + 0.7) + 0.6 * Math.sin(t * 2.23));
      M.head.roll += 0.020 * a * (Math.sin(t * 0.97 + 2.1) + 0.5 * Math.sin(t * 1.87));
      M.head.pitch += 0.012 * a * Math.sin(t * 1.63 + 1.1);
      M.spine.yaw += 0.012 * a * Math.sin(t * 0.83);
    }
    this.speechPulse.brow *= Math.exp(-dt * 5);
    face.extra.BRW_Surprised = this.speechPulse.brow + (st === 'listening' ? 0.10 : 0) + (st === 'thinking' ? 0.14 : 0);
    face.extra.EYE_Spread = st === 'listening' ? 0.06 : 0;
    face.extra.MTH_Small = st === 'thinking' ? 0.22 * (1 - face.speech) : 0;
    // ---- music: head-bob, light dancing, full dance
    this._dance(dt, standing, energy);
    // ---- shared screen: lean towards it, point now and then
    if (screen && standing > 0.5) {
      _d.copy(screen.position).sub(eyeRest);
      const sy = Math.atan2(_d.dot(this.rig.L), _d.dot(this.rig.F)), sgn = Math.sign(sy) || 1;
      M.spine.pitch += 0.045; M.spine.roll += -0.03 * sgn; M.pelvis.lat += 0.012 * sgn;
      if (t > this.timers.point && !R && st !== 'thinking') {
        const side = sgn > 0 ? 'left' : 'right';
        if (!this.arms.busy(side) || this.arms.ch[side].inst?.tag === 'stance') this.arms.play(side, 'point', { target: screen.position, hold: 1.4 + rnd(), tag: 'screen', in: 0.45 });
        this.timers.point = t + 6 + 7 * rnd();
      }
    }
    // ---- a running reaction
    if (R) this._reaction(dt, R);
    // ---- idle life: stance by affection, small gestures
    this._idle(dt, standing, energy, warm);

    // ---- pose the body
    this.rig.update(loco.phase || 0, loco.amount || 0, loco.time ?? t, loco.speed || 1, M);
    this.arms.update(dt, t);
    // eyes: whatever of the gaze the head has not turned yet
    _q.copy(this.rig.wq.head).invert();
    _d.set(0, 0, 0).addScaledVector(this.rig.F, Math.cos(pitch) * Math.cos(yaw)).addScaledVector(this.rig.L, Math.cos(pitch) * Math.sin(yaw)).addScaledVector(this.rig.U, -Math.sin(pitch)).applyQuaternion(_q);
    face.gaze(Math.atan2(_d.dot(this.rig.L), _d.dot(this.rig.F)), -Math.atan2(_d.y, Math.hypot(_d.dot(this.rig.F), _d.dot(this.rig.L))));
    // ---- face
    face.emotion = this.emotion; face.warmth = warm * (st === 'listening' ? 1.2 : 1); face.blushGain = 0.75 + 0.5 * P.shy + 0.3 * aff;
    face.saccades = this.quality > 0; this.arms.detail = this.quality > 0 ? 1 : 0;
    face.update(dt);
    this._catParts(dt);
  }
  /** after vrm.update(): morph weights go on (three-vrm resets the expression-bound ones in its update) */
  post() { this.face.apply(); }

  _reaction(dt, R) {
    const def = R.def, P = this.P, M = this.M;
    R.t += dt;
    const u = R.t / def.dur;
    if (u >= 1) { this._endReaction(true); return; }
    if (def.motion) def.motion(R.t, u, R.k, M, R);
    const w = smooth(R.t / (def.faceIn ?? 0.16)) * (1 - smooth((u - 0.72) / 0.28));
    this.face.overlay = { morphs: def.face || {}, weight: def.face ? w * clamp(R.k, 0, 1.15) : 0, blush: (def.blush || 0) * R.k, replace: 0.85 };
    if (def.wink != null && !R.winked && u >= def.wink) { R.winked = true; this.face.wink(R.s > 0 ? 'left' : 'right', 0.55); }
    if (def.blink === 'after' && !R.blinked && u > 0.55) { R.blinked = true; this.face.blinkNow(true); }
    if (def.tail) this.tailBoost = Math.max(this.tailBoost, 0.8);
    for (const [i, a] of (def.arms || []).entries()) {
      if (R.started.has(i) || R.t < a.at * def.dur) continue;
      R.started.add(i);
      if (a.when && !a.when(P, R.k)) continue;
      if (this.walk > 0.5) continue;
      const side = a.side === 'away' ? (R.s > 0 ? 'right' : 'left') : a.side === 'wink' ? (R.s > 0 ? 'left' : 'right') : a.side;
      this.arms.play(side, a.g, { hold: a.hold, in: a.in ?? 0.4, tag: 'reaction:' + R.name, amp: R.k });
    }
  }

  _dance(dt, standing, energy) {
    const D = this.dance, music = this.context.music, M = this.M, st = this.state;
    // 1: head-bob, 2: light dancing, 3: full dance. Talking or thinking keeps it to a head-bob.
    let level = 0;
    if (music) { level = music.energy < 0.34 ? 1 : music.energy < 0.67 ? 2 : 3; if (st === 'speaking' || st === 'thinking' || standing < 0.5) level = Math.min(level, 1); }
    D.level = level;
    D.w += ((level > 0 ? 1 : 0) - D.w) * (1 - Math.exp(-dt * 1.8));
    D.body = (D.body || 0) + ((level >= 2 ? 1 : 0) - (D.body || 0)) * (1 - Math.exp(-dt * 1.6));
    D.full = (D.full || 0) + ((level >= 3 ? 1 : 0) - (D.full || 0)) * (1 - Math.exp(-dt * 1.4));
    if (!music && D.w < 0.005) { this.arms.releaseTag('dance', 0.6); return; }
    if (music) D.bpm = music.bpm;
    if (music && music.clock) D.phase = music.clock() * (D.bpm || 110) / 60 * TAU;      // the beat of the sound that is playing
    else D.phase += dt * (D.bpm || 110) / 60 * TAU;
    const ph = D.phase, w = D.w, b = D.body, f = D.full, beat = 0.5 + 0.5 * Math.cos(ph), half = Math.sin(ph / 2);
    const bar = Math.floor(ph / TAU / 8);
    if (bar !== D.bar) { D.bar = bar; D.move = Math.floor(this.rnd() * 3); D.amp = 0.8 + 0.4 * this.rnd(); }   // every eight beats something changes
    const amp = (D.amp || 1) * (0.75 + 0.4 * energy);
    M.head.pitch += w * 0.065 * (beat - 0.5) * amp; M.head.roll += w * 0.03 * half * (D.move === 1 ? 1.6 : 1);
    M.pelvis.drop += b * 0.016 * beat * amp + f * 0.010 * beat;
    M.pelvis.lat += -b * 0.026 * half * amp - f * 0.012 * half; M.pelvis.roll += -b * 0.050 * half * amp;
    M.spine.roll += b * 0.035 * half; M.spine.yaw += b * 0.07 * Math.sin(ph / 2 + 0.6) * amp;
    M.shoulders.left += b * 0.045 * half; M.shoulders.right -= b * 0.045 * half;
    M.feet.left.lift += f * 0.032 * Math.max(0, half) ** 2; M.feet.right.lift += f * 0.032 * Math.max(0, -half) ** 2;
    M.sway *= 1 - 0.7 * b;
    if (level >= 2 && !this.reaction) {
      const g = level >= 3 && D.move === 2 ? 'handsUp' : 'groove';
      for (const side of ['left', 'right']) {
        const ch = this.arms.ch[side];
        if (ch.inst && ch.inst.tag === 'dance' && ch.inst.name !== g) this.arms.release(side, 0.35);
        if (!ch.inst || ch.inst.tag === 'stance') this.arms.play(side, g, { hold: Infinity, tag: 'dance', in: 0.5, amp });
        if (ch.inst && ch.inst.tag === 'dance') ch.inst.phase = ph + (side === 'right' ? Math.PI : 0);
      }
    } else this.arms.releaseTag('dance', 0.6);
  }

  _idle(dt, standing, energy, warm) {
    const t = this.time, P = this.P, rnd = this.rnd, st = this.state, arms = this.arms;
    if (standing < 0.5) { arms.releaseTag('stance', 0.4); arms.releaseTag('idle', 0.4); arms.releaseTag('think', 0.4); return; }
    const calm = (st === 'idle' || st === 'listening') && !this.reaction && this.dance.level < 2 && !this.context.screen;
    // how she holds herself when nothing else is going on: guarded at low affection, open at high
    if (calm && t > this.timers.stance) {
      const want = this.aff < 0.3 ? P.stance : this.aff > 0.78 && P.playful > 0.6 && st === 'idle' ? 'behind' : null;
      const has = ['left', 'right'].map((s) => arms.ch[s].inst?.tag === 'stance' ? arms.ch[s].inst.name : null);
      const sides = want === 'hip' ? [this.tiltSide > 0 ? 'left' : 'right'] : want ? ['left', 'right'] : [];
      for (const s of ['left', 'right']) {
        const need = sides.includes(s) ? want : null, cur = has[s === 'left' ? 0 : 1];
        if (cur && cur !== need) arms.release(s, 0.6);
        if (need && cur !== need && !arms.ch[s].inst) arms.play(s, need, { hold: Infinity, tag: 'stance', in: 0.7 });
      }
      this.timers.stance = t + 1.0;
    }
    if (!calm) { if (st === 'speaking' || st === 'thinking' || this.dance.level >= 2) arms.releaseTag('idle', 0.4); return; }
    // small things people do: touch their hair, roll the shoulders, sigh
    if (st === 'idle' && t > this.timers.micro) {
      const pick = rnd();
      const free = ['left', 'right'].filter((s) => !arms.ch[s].inst);
      if (pick < 0.3 && free.length && this.quality > 0) arms.play(free[Math.floor(rnd() * free.length)], 'hair', { hold: 1.6 + rnd(), tag: 'idle', in: 0.6, out: 0.7 });
      else if (pick < 0.5) this.sigh = 1;
      else if (pick < 0.7) this._nod(-0.03, 1, 1.2);
      else if (pick < 0.85) this.tailBoost = 0.7;
      else this.tiltSide = -this.tiltSide;
      this.timers.micro = t + (7 + 10 * rnd()) / (0.6 + 0.8 * energy);
    }
  }

  // ------------------------------------------------------------------ output
  /** the frame as data: normalized-bone rotations, hip position, face morph weights (for a consumer that renders elsewhere) */
  frame() {
    const bones = {};
    for (const k of Object.keys(this.vrm.humanoid.humanBones)) { const n = this.vrm.humanoid.getNormalizedBoneNode(k); if (n) bones[k] = n.quaternion.toArray(); }
    return { time: this.time, state: this.activity, emotion: { ...this.emotion }, affection: this.affection, bones, hips: this.vrm.humanoid.getNormalizedBoneNode('hips').position.toArray(),
      morphs: { ...this.face.value }, visemes: { ...this.face.visemes }, blush: this.face.blushValue, gaze: { ...this.gazeDir } };
  }
}
const _a = v3(), _b = v3(), _c = v3(), _d = v3(), _eye = v3(), _user = v3();
const _q = new THREE.Quaternion(), _q2 = new THREE.Quaternion();
