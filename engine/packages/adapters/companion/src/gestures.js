// Arm and hand gestures on top of the walk rig. A gesture names where the wrist should be (relative to the chest,
// the head or the hips, so it follows the body), which way the palm and fingers face and what the fingers do; the
// arm is solved with two-bone IK and kept outside the body by a measured envelope of the torso and head, so a hand
// rests on the chest or under the chin instead of inside it. Gestures blend in and out of whatever the arm was doing.
import * as THREE from 'three';

const v3 = (x = 0, y = 0, z = 0) => new THREE.Vector3(x, y, z);
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const lerp = (a, b, t) => a + (b - a) * t;
const smoother = (t) => { t = clamp(t, 0, 1); return t * t * t * (t * (t * 6 - 15) + 10); };
const TAU = Math.PI * 2;
const SIDES = ['left', 'right'];
const TORSO = new Set(['hips', 'spine', 'chest', 'upperChest', 'neck', 'head', 'leftUpperLeg', 'rightUpperLeg', 'leftShoulder', 'rightShoulder']);

/** The body as a stack of rounded cross-sections (one per centimetre of height), measured from the mesh in the rest
 *  pose, clothes included. push() moves a point that is inside out to the surface plus a margin. */
export class Envelope {
  constructor(vrm, rig) {
    this.rig = rig;
    const H = vrm.humanoid, F = rig.F, L = rig.L;
    const rawName = new Map();
    for (const k of Object.keys(H.humanBones)) { const nd = H.getRawBoneNode(k); if (nd) rawName.set(nd, k); }
    const nameOf = (b) => { while (b && !rawName.has(b)) b = b.parent; return b ? rawName.get(b) : null; };
    const CELL = this.CELL = 0.01, Y0 = this.Y0 = rig.rp.leftLowerLeg.y - 0.05, Y1 = rig.rp.head.y + 0.21;
    const n = this.n = Math.ceil((Y1 - Y0) / CELL) + 1;
    const fmax = new Float32Array(n).fill(-Infinity), fmin = new Float32Array(n).fill(Infinity), lmax = new Float32Array(n);
    const inv = new THREE.Matrix4().copy(vrm.scene.matrixWorld).invert(), m = new THREE.Matrix4(), p = v3();
    vrm.scene.traverse((o) => {
      if (!o.isSkinnedMesh || o.userData.scanSkip || /^Hair$|Yuri_Tail|CatParts|Yuri_Blush/.test(o.name)) return;
      const pos = o.geometry.attributes.position, si = o.geometry.attributes.skinIndex, sw = o.geometry.attributes.skinWeight;
      if (!pos || !si || !sw) return;
      m.multiplyMatrices(inv, o.matrixWorld);
      const boneName = o.skeleton.bones.map(nameOf);
      for (let i = 0; i < pos.count; i++) {
        let best = 0, bw = -1;
        for (let j = 0; j < 4; j++) { const w = sw.getComponent(i, j); if (w > bw) { bw = w; best = si.getComponent(i, j); } }
        if (!TORSO.has(boneName[best])) continue;
        p.fromBufferAttribute(pos, i).applyMatrix4(m);
        const k = Math.round((p.y - Y0) / CELL);
        if (k < 0 || k >= n) continue;
        const f = p.dot(F), l = Math.abs(p.dot(L));
        if (f > fmax[k]) fmax[k] = f;
        if (f < fmin[k]) fmin[k] = f;
        if (l > lmax[k]) lmax[k] = l;
      }
    });
    let last = -1;
    for (let k = 0; k < n; k++) { if (fmax[k] > -Infinity) last = k; else if (last >= 0) { fmax[k] = fmax[last]; fmin[k] = fmin[last]; lmax[k] = lmax[last]; } }
    for (let k = n - 1, nx = -1; k >= 0; k--) { if (fmax[k] > -Infinity) nx = k; else if (nx >= 0) { fmax[k] = fmax[nx]; fmin[k] = fmin[nx]; lmax[k] = lmax[nx]; } }
    this.cf = new Float32Array(n); this.rf = new Float32Array(n); this.rl = new Float32Array(n);
    for (let k = 0; k < n; k++) {                                           // a little smoothing up and down, so a hand sliding along does not catch
      let a = -Infinity, b = Infinity, c = 0;
      for (let j = Math.max(0, k - 2); j <= Math.min(n - 1, k + 2); j++) { a = Math.max(a, fmax[j]); b = Math.min(b, fmin[j]); c = Math.max(c, lmax[j]); }
      this.cf[k] = (a + b) / 2; this.rf[k] = Math.max(0.01, (a - b) / 2); this.rl[k] = Math.max(0.01, c);
    }
  }
  _at(y, out) {
    const g = clamp((y - this.Y0) / this.CELL, 0, this.n - 1.001), i = Math.floor(g), t = g - i;
    out.cf = lerp(this.cf[i], this.cf[i + 1], t); out.rf = lerp(this.rf[i], this.rf[i + 1], t); out.rl = lerp(this.rl[i], this.rl[i + 1], t);
    return out;
  }
  front(y) { const s = this._at(y, _slice); return s.cf + s.rf; }
  back(y) { const s = this._at(y, _slice); return s.cf - s.rf; }
  half(y) { return this._at(y, _slice).rl; }
  /** p: a point in the rest pose (model space). If it is inside the body (plus margin) it is moved out sideways;
   *  returns how deep it was (m). */
  push(p, margin = 0.02) {
    const Y1 = this.Y0 + (this.n - 1) * this.CELL;
    if (p.y < this.Y0 || p.y > Y1 + margin) return 0;
    const s = this._at(p.y, _slice), F = this.rig.F, L = this.rig.L;
    let top = 1;                                                            // the crown of the head closes like a dome
    if (p.y > Y1 - 0.04) top = Math.sqrt(clamp((Y1 + margin - p.y) / (0.04 + margin), 0.02, 1));
    const a = (s.rl + margin) * top, b = (s.rf + margin) * top;
    const f = p.dot(F) - s.cf, l = p.dot(L);
    const N = 2.6, rho = Math.pow(Math.pow(Math.abs(l / a), N) + Math.pow(Math.abs(f / b), N), 1 / N);
    if (rho >= 1) return 0;
    if (rho < 0.05) { p.addScaledVector(F, b - f); return b; }
    const k = 1 / rho - 1;
    p.addScaledVector(F, f * k).addScaledVector(L, l * k);
    return (1 - rho) * Math.min(a, b);
  }
}
const _slice = {};

// finger poses: [thumb, index, middle, ring, little, spread, first-joint share]. A value is a multiple of the relaxed curl.
export const HANDS = {
  relaxed: [0.0, 0.85, 1.0, 1.12, 1.25, 0.0, 1],
  open:    [-0.1, 0.12, 0.10, 0.14, 0.20, 0.5, 1],
  soft:    [0.1, 0.55, 0.65, 0.75, 0.90, 0.15, 1],
  point:   [0.9, 0.05, 4.2, 4.4, 4.4, 0.0, 1],
  fist:    [1.0, 4.2, 4.3, 4.4, 4.4, 0.0, 1],
  paw:     [0.7, 3.2, 3.3, 3.4, 3.4, 0.2, 0.3],
  peace:   [1.0, 0.0, 0.05, 4.3, 4.4, 0.9, 1],
  chin:    [0.15, 0.5, 3.4, 3.8, 3.9, 0.0, 1],
  heart:   [0.5, 1.9, 2.0, 2.1, 2.2, 0.0, 0.8],
};
const SEG = [['Proximal', 0.30], ['Intermediate', 0.36], ['Distal', 0.22]];
const FING = ['Index', 'Middle', 'Ring', 'Little'];

/** The gestures. Each returns the wrist position [forward, height, outward] in the rest pose (outward is measured
 *  from the middle of the body towards this arm's side, so one definition serves both arms), the direction the
 *  palm faces and the fingers point (same axes), where the elbow should go (pole), and the finger pose.
 *  A: measurements of this body. g: the running gesture (t seconds, beat 0..1 on a stressed syllable, amp, phase). */
export const GESTURES = {
  // ---- speaking
  open:    (A, g) => ({ frame: 'chest', scalable: true, pos: [A.sh.f + 0.23 + 0.03 * g.beat, A.sh.y - 0.215 - 0.03 * g.beat, A.sh.l + 0.07], palm: [0.25, 0.92, -0.25], fingers: [0.85, 0.05, 0.5], pole: [-0.3, -0.75, 0.6], hand: 'open' }),
  openLow: (A, g) => ({ frame: 'chest', scalable: true, pos: [A.sh.f + 0.19 + 0.02 * g.beat, A.sh.y - 0.30 - 0.02 * g.beat, A.sh.l + 0.08], palm: [0.3, 0.9, -0.2], fingers: [0.8, -0.15, 0.55], pole: [-0.4, -0.7, 0.55], hand: 'open' }),
  explain: (A, g) => { const a = TAU * 1.25 * g.t + g.phase, r = 0.032 * g.amp; return { frame: 'chest', scalable: true, pos: [A.sh.f + 0.24 + r * Math.cos(a), A.sh.y - 0.17 + r * Math.sin(a) - 0.02 * g.beat, A.sh.l + 0.05], palm: [0, 0.15, -1], fingers: [0.82, 0.5, -0.1], pole: [-0.3, -0.8, 0.5], hand: 'soft' }; },
  pointUp: (A, g) => ({ frame: 'chest', scalable: true, pos: [A.sh.f + 0.17, A.sh.y - 0.05 + 0.025 * g.beat, A.sh.l + 0.07], palm: [0.55, 0, -0.83], fingers: [0.18 + 0.2 * g.beat, 1, 0], pole: [-0.2, -0.9, 0.4], hand: 'point' }),
  chop:    (A, g) => ({ frame: 'chest', scalable: true, pos: [A.sh.f + 0.22, A.sh.y - 0.19 - 0.05 * g.beat, A.sh.l + 0.04], palm: [0, -0.1, -1], fingers: [0.95, -0.25 - 0.3 * g.beat, 0], pole: [-0.3, -0.8, 0.5], hand: 'open' }),
  self:    (A, g) => { const y = A.sh.y - 0.075; return { frame: 'chest', pos: [A.front(y) + 0.005, y, 0.05], palm: [-1, 0, 0], fingers: [0.05, 0.3, -1], pole: [-0.2, -0.6, 0.8], hand: 'soft', margin: 0.016 }; },
  shrug:   (A, g) => ({ frame: 'chest', pos: [A.sh.f + 0.19, A.sh.y - 0.235 + 0.02 * g.env, A.sh.l + 0.11], palm: [0.15, 1, 0], fingers: [0.72, -0.05, 0.69], pole: [-0.4, -0.8, 0.3], hand: 'open', lift: 0.13 * g.env }),
  point:   (A, g, C) => { const d = C.aim(g.side, g.target, _dir); return { frame: 'chest', pos: [A.sh.f + d[0] * A.arm * 0.86, A.sh.y + d[1] * A.arm * 0.86, A.sh.l + d[2] * A.arm * 0.86], palm: [0, -1, 0], fingers: d, pole: [-0.2, -0.8, 0.6], hand: 'point' }; },
  // ---- touching herself: thinking, shy, playful
  chin:    (A, g) => ({ frame: 'head', pos: [A.chin.f + 0.022, A.chin.y - 0.118, 0.036], palm: [-0.75, 0.1, -0.65], fingers: [0.0, 1, -0.25], pole: [0.1, -1, 0.35], hand: 'chin', margin: 0.012 }),
  support: (A, g) => { const y = A.sh.y - 0.255; return { frame: 'chest', pos: [A.front(y) + 0.04, y, -0.07], palm: [-0.3, 0.95, 0], fingers: [0.05, 0.1, -1], pole: [-0.1, -0.6, 0.8], hand: 'soft' }; },
  hair:    (A, g) => { const s = 0.5 - 0.5 * Math.cos(TAU * g.t / 1.5); return { frame: 'head', pos: [A.head.f + 0.055, A.head.y - 0.125 - 0.035 * s, 0.11], palm: [-0.25, 0, -1], fingers: [-0.1, 1, -0.12], pole: [0.5, -0.6, 0.65], hand: 'soft', margin: 0.012 }; },
  cheek:   (A, g) => ({ frame: 'head', pos: [A.head.f + 0.05, A.head.y - 0.085, 0.082], palm: [-0.3, 0, -0.95], fingers: [-0.05, 1, 0.12], pole: [0.3, -0.9, 0.35], hand: 'soft', margin: 0.010 }),
  cover:   (A, g) => ({ frame: 'head', pos: [A.chin.f + 0.05, A.chin.y - 0.06, 0.03], palm: [-1, 0.1, 0], fingers: [-0.1, 0.8, -0.6], pole: [0.2, -0.85, 0.5], hand: 'soft', margin: 0.014 }),
  hip:     (A, g) => { const y = A.hipY + 0.045; return { frame: 'hips', pos: [A.hip.f - 0.01, y, A.half(y) + 0.012], palm: [0, -0.15, -1], fingers: [0.75, -0.65, 0.1], pole: [-0.55, 0.1, 1], hand: 'soft', margin: 0.014 }; },
  behind:  (A, g) => { const y = A.hipY + 0.07; return { frame: 'hips', pos: [A.back(y) - 0.035, y, 0.04 + 0.02 * g.sideSign], palm: [-1, 0, 0], fingers: [-0.1, -0.6, -0.8], pole: [-0.6, 0.2, 1], hand: 'soft' }; },
  folded:  (A, g) => { const y = A.sh.y - 0.205, lead = g.side === 'right' ? 1 : 0; return { frame: 'chest', pos: [A.front(y) + 0.04 + 0.04 * lead, y - 0.028 * lead, -0.01 + 0.012 * lead], palm: [-1, 0, 0], fingers: [-0.1, 0.22, -1], pole: [0.1, -0.65, 0.75], hand: 'soft' }; },
  clasp:   (A, g) => { const y = A.hipY - 0.07, lead = g.side === 'right' ? 1 : 0; return { frame: 'hips', pos: [A.front(y) + 0.03 + 0.016 * lead, y, 0.012], palm: [-1, 0, 0], fingers: [0.25, -0.8, -0.55], pole: [-0.3, -0.2, 1], hand: 'soft' }; },
  // ---- reactions
  wave:    (A, g) => { const s = Math.sin(TAU * 2.4 * g.t); return { frame: 'chest', pos: [A.sh.f + 0.12, A.sh.y + 0.14, A.sh.l + 0.13 + 0.05 * s], palm: [1, 0, 0], fingers: [0, 1, 0.3 * s], pole: [-0.1, -0.7, 0.7], hand: 'open' }; },
  paw:     (A, g) => { const s = Math.max(0, Math.sin(TAU * 1.6 * g.t)) ** 2; return { frame: 'chest', pos: [A.sh.f + 0.15 + 0.035 * s, A.sh.y + 0.0 - 0.02 * s, A.sh.l + 0.03], palm: [0.83 - 0.3 * s, -0.55 - 0.3 * s, 0], fingers: [0.55 + 0.3 * s, 0.83 - 0.3 * s, 0], pole: [-0.1, -0.8, 0.6], hand: 'paw' }; },
  peace:   (A, g) => ({ frame: 'head', pos: [A.head.f + 0.10, A.head.y - 0.02, 0.13], palm: [1, 0, 0.1], fingers: [-0.05, 0.95, -0.3], pole: [0.2, -0.8, 0.6], hand: 'peace' }),
  cheer:   (A, g) => { const s = Math.max(0, Math.sin(TAU * 2.4 * g.t + g.phase)); return { frame: 'chest', pos: [A.sh.f + 0.12, A.sh.y + 0.02 + 0.06 * s, A.sh.l + 0.10], palm: [0, 0, -1], fingers: [0, 1, 0], pole: [0, -1, 0.3], hand: 'fist' }; },
  startle: (A, g) => ({ frame: 'chest', pos: [A.sh.f + 0.17, A.sh.y - 0.03, A.sh.l + 0.05], palm: [1, 0, 0], fingers: [0, 1, 0.1], pole: [-0.1, -0.9, 0.45], hand: 'open' }),
  heart:   (A, g) => ({ frame: 'chest', pos: [A.sh.f + 0.21, A.sh.y - 0.085, 0.062], palm: [0.25, -0.95, 0], fingers: [0.1, 0.22, -0.97], pole: [-0.2, -0.5, 0.85], hand: 'heart' }),
  present: (A, g) => ({ frame: 'chest', pos: [A.sh.f + 0.08, A.sh.y - 0.31, A.sh.l + 0.20], palm: [1, 0.2, 0], fingers: [0.1, -0.75, 0.65], pole: [-0.5, -0.5, 0.7], hand: 'open' }),
  // ---- dancing
  groove:  (A, g) => { const s = Math.sin(g.phase); return { frame: 'chest', pos: [A.sh.f + 0.17 + 0.03 * s, A.sh.y - 0.17 + 0.06 * s * g.amp, A.sh.l + 0.09], palm: [0, 0, -1], fingers: [0.75, 0.6, -0.1], pole: [-0.3, -0.7, 0.65], hand: 'paw' }; },
  handsUp: (A, g) => { const s = Math.sin(g.phase); return { frame: 'chest', pos: [A.sh.f + 0.06, A.sh.y + 0.22 + 0.03 * Math.abs(s), A.sh.l + 0.10 + 0.05 * s * g.sideSign], palm: [1, 0, 0], fingers: [0, 1, 0.15 * s * g.sideSign], pole: [-0.2, -0.6, 0.8], hand: 'open' }; },
};
const _dir = [0, 0, 0];

export class Arms {
  constructor(vrm, rig) {
    this.vrm = vrm; this.rig = rig;
    this.env = new Envelope(vrm, rig);
    const R = rig.rp, F = rig.F, L = rig.L, env = this.env;
    this.a = rig.off.leftLowerArm.length(); this.b = rig.off.leftHand.length();
    const chinY = R.head.y - 0.027 * rig.leg / 0.843;
    this.A = {
      sh: { f: R.leftUpperArm.dot(F), y: R.leftUpperArm.y, l: Math.abs(R.leftUpperArm.dot(L)) },
      head: { f: R.head.dot(F), y: R.head.y }, chin: { f: env.front(chinY), y: chinY },
      hip: { f: R.hips.dot(F) }, hipY: R.hips.y, arm: this.a + this.b,
      front: (y) => env.front(y), back: (y) => env.back(y), half: (y) => env.half(y),
    };
    this.top = rig.top;
    this.frameBone = { chest: rig.top, head: 'head', hips: 'hips' };
    this.waist = R.spine.y;
    // model axes (L, U, F) -> the columns of a rotation
    this.M0inv = new THREE.Matrix4().makeBasis(L, rig.U, F).invert();
    this.ch = {};
    for (const side of SIDES) {
      this.ch[side] = { side, sg: rig.sgn[side], inst: null, k: 1, dur: 0.4, weight: 0,
        from: this._pose(), cur: this._pose(), base: this._pose(), goal: this._pose() };
    }
    this.fingers = {};
    for (const side of SIDES) {
      this.fingers[side] = { thumb: [rig.n(side + 'ThumbProximal'), rig.n(side + 'ThumbDistal')],
        rows: FING.map((f) => SEG.map(([seg]) => rig.n(side + f + seg))) };
    }
    this.context = { aim: (side, target, out) => this._aim(side, target, out) };
    this.detail = 1;                               // 0: fingers are not animated (low quality)
  }
  _pose() { return { sh: new THREE.Quaternion(), ua: new THREE.Quaternion(), la: new THREE.Quaternion(), hd: new THREE.Quaternion(), shape: HANDS.relaxed.slice() }; }

  /** start a gesture on one arm ('left' / 'right') or on both. opts: hold (s, Infinity = until released), in, out,
   *  amp, target (a point in model space, for pointing), phase. Returns the running gesture(s). */
  play(side, name, opts = {}) {
    if (side === 'both') return SIDES.map((s) => this.play(s, name, opts));
    const fn = GESTURES[name];
    if (!fn) throw new Error('unknown gesture ' + name);
    const ch = this.ch[side];
    const inst = { name, fn, side, sideSign: ch.sg, t: 0, hold: opts.hold ?? 1.6, in: opts.in ?? 0.42, out: opts.out ?? 0.55, amp: opts.amp ?? 1,
      beat: 0, env: 0, phase: opts.phase ?? 0, target: opts.target || null, onEnd: opts.onEnd || null, tag: opts.tag || null };
    this._copy(ch.from, ch.cur);
    if (ch.inst && ch.inst.onEnd) ch.inst.onEnd(false);
    ch.inst = inst; ch.k = 0; ch.dur = inst.in;
    return inst;
  }
  /** let an arm go back to hanging / swinging */
  release(side = 'both', out) {
    if (side === 'both') { for (const s of SIDES) this.release(s, out); return; }
    const ch = this.ch[side];
    if (!ch.inst) return;
    this._copy(ch.from, ch.cur);
    ch.dur = out ?? ch.inst.out; ch.k = 0;
    if (ch.inst.onEnd) ch.inst.onEnd(true);
    ch.inst = null;
  }
  /** release only gestures carrying this tag (a state lets go of its own gestures, not of a reaction's) */
  releaseTag(tag, out) { for (const s of SIDES) if (this.ch[s].inst && this.ch[s].inst.tag === tag) this.release(s, out); }
  playing(side) { return this.ch[side].inst ? this.ch[side].inst.name : null; }
  busy(side) { const c = this.ch[side]; return !!c.inst || c.k < 1; }
  /** a stressed syllable: running gestures make a small stroke */
  beat(strength = 1) { for (const s of SIDES) if (this.ch[s].inst) this.ch[s].inst.beat = Math.max(this.ch[s].inst.beat, strength); }

  _copy(a, b) { a.sh.copy(b.sh); a.ua.copy(b.ua); a.la.copy(b.la); a.hd.copy(b.hd); for (let i = 0; i < 7; i++) a.shape[i] = b.shape[i]; }

  /** direction (rest pose axes: forward, up, outward for that arm) from the shoulder to a point in model space */
  _aim(side, target, out) {
    const rig = this.rig, sg = rig.sgn[side], top = this.top;
    if (!target) { out[0] = 1; out[1] = 0; out[2] = 0; return out; }
    _p.copy(target).sub(rig.wp[top]).applyQuaternion(_q.copy(rig.wq[top]).invert()).add(rig.rp[top]).sub(rig.rp[side + 'UpperArm']);
    _p.normalize();
    out[0] = _p.dot(rig.F); out[1] = _p.y; out[2] = sg * _p.dot(rig.L);
    return out;
  }
  _basis(Lp, Up, out) {
    _x.copy(Lp).normalize(); _y.copy(Up).addScaledVector(_x, -Up.dot(_x));
    if (_y.lengthSq() < 1e-8) _y.copy(this.rig.U).addScaledVector(_x, -this.rig.U.dot(_x));
    _y.normalize(); _z.crossVectors(_x, _y);
    _m.makeBasis(_x, _y, _z).multiply(this.M0inv);
    return out.setFromRotationMatrix(_m);
  }
  _vec(a, sg, out) { const r = this.rig; return out.set(0, 0, 0).addScaledVector(r.F, a[0]).addScaledVector(r.U, a[1]).addScaledVector(r.L, sg * a[2]); }

  /** solve one arm for a gesture; writes local rotations for shoulder, upper arm, forearm and hand into `out` */
  _solve(ch, inst, out) {
    const rig = this.rig, side = ch.side, sg = ch.sg, env = this.env, top = this.top;
    const P = inst.fn(this.A, inst, this.context);
    const bone = this.frameBone[P.frame], qF = rig.wq[bone], pF = rig.wp[bone], rF = rig.rp[bone];
    const pos = P.pos;
    if (P.scalable && inst.amp !== 1) {                                      // smaller gestures stay nearer the body
      const k = clamp(0.72 + 0.28 * inst.amp, 0.5, 1.15), A = this.A, home = [A.sh.f + 0.12, A.sh.y - 0.27, A.sh.l + 0.05];
      for (let i = 0; i < 3; i++) pos[i] = lerp(home[i], pos[i], k);
    }
    // wrist and palm in the rest pose, moved out of the body
    const rest = this._vec(pos, sg, _rest), fingers = this._vec(P.fingers, sg, _fing).normalize(), palm = this._vec(P.palm, sg, _palm).normalize();
    const margin = P.margin ?? 0.022;
    env.push(rest, margin + 0.006);
    _c.copy(rest).addScaledVector(fingers, 0.07);
    _d.copy(_c); env.push(_c, margin); rest.add(_c.sub(_d));
    const T = _T.copy(rest).sub(rF).applyQuaternion(qF).add(pF);             // where the wrist goes, with the body as it is now
    fingers.applyQuaternion(qF); palm.applyQuaternion(qF);
    const pole = this._vec(P.pole, sg, _pole).normalize().applyQuaternion(rig.wq[top]);
    // shoulder: lifts a little when the hand is high (and for a shrug)
    const sh = side + 'Shoulder', ua = side + 'UpperArm';
    const S0 = _S.copy(rig.off[ua]).applyQuaternion(rig.wq[sh]).add(rig.wp[sh]);
    const lift = 0.32 * clamp((T.y - S0.y) / (this.a + this.b) + 0.12, 0, 0.8) + (P.lift || 0);
    out.sh.copy(ch.base.sh).multiply(_q.setFromAxisAngle(rig.F, sg * lift));
    const wqSh = _wqSh.copy(rig.wq[top]).multiply(out.sh);
    const S = _S.copy(rig.off[ua]).applyQuaternion(wqSh).add(rig.wp[sh]);
    const a = this.a, b = this.b;
    let e1 = _e1, e2 = _e2, E = _E;
    for (let it = 0; it < 4; it++) {
      const d = _dv.copy(T).sub(S);
      const len = clamp(d.length(), Math.abs(a - b) + 0.02, a + b - 0.004);
      d.normalize();
      const cosA = clamp((a * a + len * len - b * b) / (2 * a * len), -1, 1), A = Math.acos(cosA);
      _pp.copy(pole).addScaledVector(d, -pole.dot(d));
      if (_pp.lengthSq() < 1e-6) _pp.copy(rig.U).negate().addScaledVector(d, rig.U.dot(d));
      _pp.normalize();
      e1.copy(d).multiplyScalar(cosA).addScaledVector(_pp, Math.sin(A));
      E.copy(S).addScaledVector(e1, a);
      e2.copy(S).addScaledVector(d, len).sub(E).normalize();
      if (it === 3 || P.clear === false) break;
      // forearm and elbow against the body (in the rest pose of the chest or the hips)
      let moved = 0;
      _push.set(0, 0, 0);
      for (const [u, m] of [[0.0, 0.040], [0.5, 0.040]]) {
        _c.copy(E).addScaledVector(e2, b * u);
        const fb = _c.y > rig.wp.spine.y ? top : 'hips';
        _d.copy(_c).sub(rig.wp[fb]).applyQuaternion(_q.copy(rig.wq[fb]).invert()).add(rig.rp[fb]);
        _r.copy(_d);
        const depth = env.push(_d, m);
        if (depth > 0.002) { _push.add(_d.sub(_r).applyQuaternion(rig.wq[fb])); moved += depth; }
      }
      if (moved <= 0) break;
      pole.addScaledVector(_push.normalize(), Math.min(1.2, moved * 22)).normalize();   // swing the elbow away from the body
    }
    const h = _h.crossVectors(e2, e1);
    if (h.lengthSq() < 1e-5) h.crossVectors(e1, _pp); else h.normalize();
    h.normalize().multiplyScalar(sg);
    const Qua = this._basis(_a.copy(e1).multiplyScalar(sg), h, _Qua), Qla = this._basis(_a.copy(e2).multiplyScalar(sg), h, _Qla);
    out.ua.copy(wqSh).invert().multiply(Qua);
    out.la.copy(Qua).invert().multiply(Qla);
    // hand: wanted direction of fingers and palm; part of the turn about the forearm's length is given to the forearm
    const Qhd = this._basis(_a.copy(fingers).multiplyScalar(sg), _b.copy(palm).negate(), _Qhd);
    out.hd.copy(Qla).invert().multiply(Qhd);
    const ax = _ax.copy(rig.L), q = out.hd, proj = q.x * ax.x + q.y * ax.y + q.z * ax.z;
    let tw = 2 * Math.atan2(proj, q.w);
    if (tw > Math.PI) tw -= TAU; if (tw < -Math.PI) tw += TAU;
    const share = clamp(tw * 0.6, -1.5, 1.5);
    _q.setFromAxisAngle(ax, share);
    out.la.multiply(_q); out.hd.premultiply(_q.invert());
    const bend = 2 * Math.acos(clamp(Math.abs(out.hd.w), 0, 1));              // a wrist does not fold in half
    if (bend > 1.25) out.hd.slerp(_qi.identity(), 1 - 1.25 / bend);
    const shape = HANDS[P.hand] || HANDS.relaxed;
    for (let i = 0; i < 7; i++) out.shape[i] = shape[i];
  }

  /** call after rig.update(): blends each arm between the walk rig's pose and its gesture */
  update(dt, time = 0) {
    const rig = this.rig;
    this.context.time = time;
    for (const side of SIDES) {
      const ch = this.ch[side], B = ch.base;
      B.sh.copy(rig.n(side + 'Shoulder').quaternion); B.ua.copy(rig.n(side + 'UpperArm').quaternion);
      B.la.copy(rig.n(side + 'LowerArm').quaternion); B.hd.copy(rig.n(side + 'Hand').quaternion);
      const inst = ch.inst;
      let goal = B;
      if (inst) {
        inst.t += dt;
        inst.beat *= Math.exp(-dt * 7);
        inst.env = smoother(inst.t / inst.in) * (inst.hold === Infinity ? 1 : 1 - smoother((inst.t - inst.hold + 0.25) / 0.25));
        this._solve(ch, inst, ch.goal);
        goal = ch.goal;
        if (inst.t >= inst.hold) this.release(side);
      }
      if (ch.k < 1) {
        ch.k = Math.min(1, ch.k + dt / Math.max(0.05, ch.dur));
        const e = smoother(ch.k), C = ch.cur, Fm = ch.from;
        C.sh.slerpQuaternions(Fm.sh, goal.sh, e); C.ua.slerpQuaternions(Fm.ua, goal.ua, e);
        C.la.slerpQuaternions(Fm.la, goal.la, e); C.hd.slerpQuaternions(Fm.hd, goal.hd, e);
        for (let i = 0; i < 7; i++) C.shape[i] = lerp(Fm.shape[i], goal.shape[i], e);
        ch.weight = ch.inst ? e : 1 - e;
      } else { this._copy(ch.cur, goal); ch.weight = ch.inst ? 1 : 0; }
      if (ch.weight > 0) {
        rig._local(side + 'Shoulder', ch.cur.sh); rig._local(side + 'UpperArm', ch.cur.ua);
        rig._local(side + 'LowerArm', ch.cur.la); rig._local(side + 'Hand', ch.cur.hd);
      }
      if (this.detail > 0 || ch.weight > 0) this._fingers(side, ch.cur.shape);
    }
  }
  _fingers(side, s) {
    const rig = this.rig, sg = rig.sgn[side], Fi = this.fingers[side];
    _a.copy(rig.F).multiplyScalar(-sg);                                      // curls the fingers towards the palm
    const amt = [0, s[1], s[2], s[3], s[4]];
    for (let f = 0; f < 4; f++) {
      for (let j = 0; j < 3; j++) {
        const b = Fi.rows[f][j]; if (!b) continue;
        const ang = clamp(SEG[j][1] * amt[f + 1] * (j === 0 ? s[6] : 1), -0.2, 1.55);
        b.quaternion.setFromAxisAngle(_a, ang);
        if (j === 0 && s[5]) b.quaternion.premultiply(_q.setFromAxisAngle(rig.U, sg * s[5] * (0.5 - f) * 0.16));
      }
    }
    if (Fi.thumb[0]) Fi.thumb[0].quaternion.setFromAxisAngle(rig.U, sg * (0.12 + 0.5 * s[0]));
    if (Fi.thumb[1]) Fi.thumb[1].quaternion.setFromAxisAngle(rig.U, sg * (0.18 + 0.5 * s[0]));
  }
  /** wrist position in model space right now (for tests) */
  wrist(side) { return this.rig.wp[side + 'Hand']; }
}

const _p = v3(), _x = v3(), _y = v3(), _z = v3(), _rest = v3(), _fing = v3(), _palm = v3(), _pole = v3(), _c = v3(), _d = v3(), _r = v3(), _T = v3(), _S = v3();
const _e1 = v3(), _e2 = v3(), _E = v3(), _dv = v3(), _pp = v3(), _push = v3(), _h = v3(), _a = v3(), _b = v3(), _ax = v3();
const _q = new THREE.Quaternion(), _qi = new THREE.Quaternion(), _wqSh = new THREE.Quaternion(), _Qua = new THREE.Quaternion(), _Qla = new THREE.Quaternion(), _Qhd = new THREE.Quaternion();
const _m = new THREE.Matrix4();
