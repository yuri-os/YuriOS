// Face layer for the Yuri VRM: emotion shapes, blinking, eyes, speech visemes and blush, written straight to the
// face mesh's own morph targets (VRoid "Fcl_*" set), so brows, eyes and mouth are controlled independently -
// the VRM expression presets move the whole face at once and cannot smile while talking.
import * as THREE from 'three';

const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const smooth = (t) => { t = clamp(t, 0, 1); return t * t * (3 - 2 * t); };

/** emotion tag -> face targets at full intensity (morph names without the "Fcl_" prefix), blush, and how it colours
 *  the body: valence (-1..1), arousal (0..1) */
export const EMOTIONS = {
  neutral:      { morphs: {}, blush: 0, valence: 0, arousal: 0.3 },
  happy:        { morphs: { BRW_Fun: 0.55, EYE_Fun: 0.55, MTH_Fun: 0.80 }, blush: 0.10, valence: 0.7, arousal: 0.5 },
  excited:      { morphs: { BRW_Joy: 0.75, EYE_Spread: 0.30, EYE_Fun: 0.25, MTH_Joy: 0.50, MTH_Fun: 0.30 }, blush: 0.15, valence: 0.9, arousal: 1.0 },
  playful:      { morphs: { BRW_Fun: 0.45, BRW_Angry: 0.12, EYE_Fun: 0.42, MTH_Up: 0.85, MTH_Fun: 0.25 }, blush: 0.06, valence: 0.6, arousal: 0.65 },
  affectionate: { morphs: { BRW_Joy: 0.40, BRW_Sorrow: 0.15, EYE_Fun: 0.55, EYE_Joy: 0.12, MTH_Fun: 0.65 }, blush: 0.40, valence: 0.8, arousal: 0.4 },
  shy:          { morphs: { BRW_Sorrow: 0.55, EYE_Fun: 0.22, EYE_Close: 0.10, MTH_Small: 0.45, MTH_Up: 0.30 }, blush: 0.75, valence: 0.3, arousal: 0.45 },
  surprised:    { morphs: { BRW_Surprised: 1.0, EYE_Surprised: 0.55, EYE_Spread: 0.35, MTH_Surprised: 0.55 }, blush: 0.05, valence: 0.1, arousal: 0.9 },
  curious:      { morphs: { BRW_Surprised: 0.45, EYE_Spread: 0.22, MTH_Small: 0.25, MTH_Up: 0.20 }, blush: 0, valence: 0.3, arousal: 0.55 },
  sad:          { morphs: { BRW_Sorrow: 0.95, EYE_Sorrow: 0.80, MTH_Down: 0.65, MTH_Small: 0.20 }, blush: 0, valence: -0.7, arousal: 0.15 },
  angry:        { morphs: { BRW_Angry: 1.0, EYE_Angry: 0.80, MTH_Angry: 0.80 }, blush: 0.10, valence: -0.8, arousal: 0.8 },
  sleepy:       { morphs: { BRW_Sorrow: 0.20, EYE_Close: 0.38, MTH_Up: 0.15 }, blush: 0, valence: 0.1, arousal: 0.0 },
};

/** viseme -> mouth morphs. The seven shapes of the specification: A, E, O, U, I (wide), M/B/P closure, F/V. */
export const VISEMES = ['aa', 'ee', 'ih', 'oh', 'ou', 'pp', 'ff'];
const VISEME_MORPHS = {
  aa: { MTH_A: 1 }, ee: { MTH_E: 1 }, ih: { MTH_I: 1 }, oh: { MTH_O: 1 }, ou: { MTH_U: 1 },
  pp: { MTH_Close: 0.7 }, ff: { MTH_I: 0.30, MTH_U: 0.18, MTH_Down: 0.15 },
};
export const VISEME_CAP = 0.8;                    // the specification asks for 0.7 - 0.85 to avoid over-articulation
// mouth shapes of an emotion that open the jaw: speech takes the jaw over, the corners of the mouth keep smiling
const JAW_SHAPES = new Set(['MTH_Joy', 'MTH_Surprised', 'MTH_A', 'MTH_O', 'MTH_E', 'MTH_Sorrow']);
const EYE_CLOSERS = { EYE_Joy: 1.0, EYE_Fun: 0.30, EYE_Sorrow: 0.20, EYE_Angry: 0.15, EYE_Close: 1.0 };   // how far each already closes the lids

/** Shapes the rig drives. A model that lacks one gets it from `FALLBACKS`, from the character's own map, or not at all. */
export const FACE_SHAPES = ['BRW_Angry', 'BRW_Fun', 'BRW_Joy', 'BRW_Sorrow', 'BRW_Surprised', 'EYE_Angry', 'EYE_Close', 'EYE_Close_L', 'EYE_Close_R', 'EYE_Fun', 'EYE_Joy',
  'EYE_Sorrow', 'EYE_Surprised', 'EYE_Spread', 'MTH_A', 'MTH_I', 'MTH_U', 'MTH_E', 'MTH_O', 'MTH_Fun', 'MTH_Joy', 'MTH_Sorrow', 'MTH_Surprised', 'MTH_Angry', 'MTH_Up', 'MTH_Down',
  'MTH_Small', 'MTH_Close'];
/** Older VRoid exports lack a few shapes; these stand in, at the given strength. */
const FALLBACKS = { EYE_Fun: [['EYE_Joy', 0.45]], EYE_Spread: [['EYE_Surprised', 0.7]], MTH_Small: [['MTH_U', 0.35]], MTH_Close: [['MTH_Neutral', 1]] };
/** Last resort: a VRM expression that only moves the mouth or the lids, so it cannot fight the rest of the face. */
const EXPRESSIONS = { MTH_A: 'aa', MTH_I: 'ih', MTH_U: 'ou', MTH_E: 'ee', MTH_O: 'oh', EYE_Close: 'blink', EYE_Close_L: 'blinkLeft', EYE_Close_R: 'blinkRight' };

export class FaceRig {
  /** options.map: face shape -> [[the model's morph target name, strength], ...], for a model with other morph names. */
  constructor(vrm, rig, random = Math.random, options = {}) {
    this.vrm = vrm; this.rig = rig; this.random = random;
    // every mesh that carries the face morphs. A slot is one morph of one mesh; several shapes may share it.
    this.targets = new Map();                     // shape name -> [[slot, strength], ...]
    this.names = [];
    this.slots = [];
    const byName = new Map();                     // the model's morph name -> its slots
    const slotsOf = (name) => byName.get(name) || byName.get('Fcl_' + name) || [];
    const bind = (key, slot, gain) => { if (!this.targets.has(key)) { this.targets.set(key, []); this.names.push(key); } this.targets.get(key).push([slot, gain]); };
    vrm.scene.traverse((o) => {
      if (!o.isMesh || !o.morphTargetDictionary) return;
      // older VRoid exports name their morphs on the primitive, where the loader leaves them on the geometry and numbers the dictionary
      const named = o.geometry.userData?.targetNames;
      for (const [key0, index] of Object.entries(o.morphTargetDictionary)) {
        const name = named && /^\d+$/.test(key0) && named[index] ? named[index] : key0;
        const slot = { influences: o.morphTargetInfluences, index, v: 0 };
        this.slots.push(slot);
        if (!byName.has(name)) byName.set(name, []);
        byName.get(name).push(slot);
        const key = name.replace(/^.*Fcl_/, '');   // VRoid: "Fcl_MTH_A", or "Face.M_F00_000_00_Fcl_MTH_A" in older exports
        if (key !== name) { if (!byName.has(key)) byName.set(key, []); byName.get(key).push(slot); bind(key, slot, 1); }
      }
    });
    this.native = this.names.length;              // shapes found under their VRoid names
    for (const [key, list] of Object.entries(options.map || {})) {
      if (this.targets.has(key)) { this.targets.delete(key); this.names.splice(this.names.indexOf(key), 1); }
      for (const [name, gain] of list) for (const slot of slotsOf(name)) bind(key, slot, gain);
    }
    for (const key of FACE_SHAPES) {
      if (this.targets.has(key)) continue;
      for (const [name, gain] of FALLBACKS[key] || []) for (const slot of slotsOf(name)) bind(key, slot, gain);
    }
    // shapes still missing that a VRM expression can stand in for
    this.viaExpression = {};
    const manager = vrm.expressionManager;
    for (const [key, expression] of Object.entries(EXPRESSIONS)) {
      if (this.targets.has(key) || !manager || !manager.getExpression(expression)) continue;
      this.viaExpression[key] = expression; this.targets.set(key, []); this.names.push(key);
    }
    this.value = Object.fromEntries(this.names.map((k) => [k, 0]));     // what is on the face now
    this.goal = Object.fromEntries(this.names.map((k) => [k, 0]));
    // inputs, set by the performance system every frame
    this.emotion = {};                            // tag -> weight
    this.overlay = null;                          // { morphs, weight, blush } from a reaction; replaces the emotion by weight
    this.clip = null;                             // { shape: weight } from the custom animation that is playing
    this.extra = {};                              // small additive pulses (brow raise on emphasis ...)
    this.visemes = Object.fromEntries(VISEMES.map((v) => [v, 0]));
    this.speech = 0;                              // 0..1: she is talking
    this.fang = 0;                                // personality: cat fangs instead of flat teeth
    this.warmth = 0;                              // baseline smile from affection
    this.expressiveness = 1;
    this.blushGain = 1;
    this.blink = { value: 0, t: -1, next: 1.5, min: 3, max: 6, double: false, hold: 0 };
    this.winkSide = null; this.winkT = -1; this.winkDur = 0.5;
    this.lids = 0;                                // extra lid closing (sleepy, looking down)
    this.eye = { yaw: 0, pitch: 0, goalYaw: 0, goalPitch: 0, jitterYaw: 0, jitterPitch: 0, nextJitter: 0.5 };
    this.eyeLimit = { yaw: 0.20, up: 0.13, down: 0.16 };
    this.saccades = true;
    this.blushValue = 0; this.blushGoal = 0;
    this.time = 0;
    this.eyes = ['leftEye', 'rightEye'].map((k) => vrm.humanoid.getNormalizedBoneNode(k)).filter(Boolean);
    if (vrm.lookAt) vrm.lookAt.autoUpdate = false;                      // the eyes are driven here
    this._blushMesh();
  }

  /** a soft pink patch on each cheek: the face skin's own triangles again, drawn over it with a small texture in the
   *  same UV layout, so it follows every morph and costs no texture upload while it fades */
  _blushMesh() {
    this.blushMesh = null;
    let skin = null;
    this.vrm.scene.traverse((o) => {
      if (!o.isSkinnedMesh) return;
      const m = Array.isArray(o.material) ? o.material[0] : o.material;
      if (/Face_00_SKIN/.test(m.name)) skin = o;
    });
    const eye = this.vrm.humanoid.getNormalizedBoneNode('leftEye'), eyeR = this.vrm.humanoid.getNormalizedBoneNode('rightEye');
    if (!skin || !eye || !eyeR || !skin.geometry.attributes.uv) return;
    const g = skin.geometry, pos = g.attributes.position, uv = g.attributes.uv, index = g.index;
    const s = this.rig.leg / 0.843;                                     // metres on this model, scaled with the figure
    const up = new THREE.Vector3(0, 1, 0).transformDirection(this.vrm.scene.matrixWorld);
    const fwd = this.rig.F.clone().transformDirection(this.vrm.scene.matrixWorld);
    const left = this.rig.L.clone().transformDirection(this.vrm.scene.matrixWorld);
    const mid = eye.getWorldPosition(new THREE.Vector3()).add(eyeR.getWorldPosition(new THREE.Vector3())).multiplyScalar(0.5);
    const p = new THREE.Vector3(), w = new THREE.Vector3(), centres = [];
    for (const side of [1, -1]) {
      // the cheek: below the eye and outwards; the frontmost skin on the line straight ahead of that spot
      const want = mid.clone().addScaledVector(up, -0.030 * s).addScaledVector(left, side * 0.040 * s);
      let best = -1, bf = -Infinity;
      for (let i = 0; i < pos.count; i++) {
        w.fromBufferAttribute(pos, i).applyMatrix4(skin.matrixWorld).sub(want);
        const f = w.dot(fwd);
        if (w.addScaledVector(fwd, -f).length() < 0.007 * s && f > bf) { bf = f; best = i; }
      }
      if (best < 0) return;
      centres.push({ i: best, p: new THREE.Vector3().fromBufferAttribute(pos, best), uv: new THREE.Vector2().fromBufferAttribute(uv, best) });
    }
    // triangles near either cheek, and how much UV one metre is there
    const R = 0.045 * s, keep = [], q = new THREE.Vector2();
    let scale = 0, count = 0;
    for (let t = 0; t < index.count; t += 3) {
      const a = index.getX(t), b = index.getX(t + 1), c = index.getX(t + 2);
      for (const ctr of centres) {
        if ([a, b, c].some((i) => p.fromBufferAttribute(pos, i).distanceTo(ctr.p) < R)) {
          keep.push(a, b, c);
          for (const i of [a, b, c]) { const d = p.fromBufferAttribute(pos, i).distanceTo(ctr.p); if (d > R * 0.3 && d < R) { scale += q.fromBufferAttribute(uv, i).distanceTo(ctr.uv) / d; count++; } }
          break;
        }
      }
    }
    if (!keep.length || !count) return;
    scale /= count;
    const N = 256, data = new Uint8Array(N * N * 4);
    const rx = 0.030 * s * scale, ry = 0.017 * s * scale;           // an oval, wider than tall
    for (let y = 0; y < N; y++) {
      for (let x = 0; x < N; x++) {
        const u = (x + 0.5) / N, v = (y + 0.5) / N;
        let a = 0;
        for (const ctr of centres) { const d = Math.hypot((u - ctr.uv.x) / rx, (v - ctr.uv.y) / ry); a = Math.max(a, 1 - smooth(d)); }
        const k = (y * N + x) * 4;
        data[k] = 255; data[k + 1] = 96; data[k + 2] = 122; data[k + 3] = Math.round(255 * a * a);
      }
    }
    const tex = new THREE.DataTexture(data, N, N, THREE.RGBAFormat);
    tex.colorSpace = THREE.SRGBColorSpace; tex.magFilter = tex.minFilter = THREE.LinearFilter; tex.flipY = false; tex.needsUpdate = true;
    const geo = new THREE.BufferGeometry();
    for (const [k, a] of Object.entries(g.attributes)) geo.setAttribute(k, a);
    geo.morphAttributes = g.morphAttributes; geo.morphTargetsRelative = g.morphTargetsRelative;
    geo.setIndex(keep);
    const mat = new THREE.MeshBasicMaterial({ map: tex, transparent: true, opacity: 0, depthWrite: false, polygonOffset: true, polygonOffsetFactor: -2, polygonOffsetUnits: -2, toneMapped: false });
    mat.name = 'Yuri_Blush';
    const mesh = new THREE.SkinnedMesh(geo, mat);
    mesh.name = 'Yuri_Blush'; mesh.frustumCulled = false; mesh.visible = false;
    mesh.userData.scanSkip = true;
    mesh.morphTargetInfluences = skin.morphTargetInfluences;            // the same array: it follows the face for free
    mesh.morphTargetDictionary = skin.morphTargetDictionary;
    mesh.bind(skin.skeleton, skin.bindMatrix);
    mesh.renderOrder = skin.renderOrder - 5;                            // after the skin (not transparent), before lashes and brows
    skin.parent.add(mesh);
    this.blushMesh = mesh;
    this.blushInfo = { cheeksUV: centres.map((c) => c.uv.toArray()), triangles: keep.length / 3, uvPerMetre: scale };
  }

  /** start a blink now (also used when the gaze jumps: people blink on large eye movements) */
  blinkNow(double = false) { if (this.blink.t < 0) { this.blink.t = 0; this.blink.double = double; } }
  wink(side = 'left', dur = 0.55) { this.winkSide = side; this.winkT = 0; this.winkDur = dur; }
  setBlinkRate(min, max) { this.blink.min = min; this.blink.max = max; this.blink.next = Math.min(this.blink.next, this.time + max); }

  /** eye direction relative to the head (rad): yaw > 0 towards her left, pitch > 0 down */
  gaze(yaw, pitch) { this.eye.goalYaw = yaw; this.eye.goalPitch = pitch; }

  update(dt) {
    const t = this.time += dt, B = this.blink, E = this.eye, rnd = this.random;
    // ---- blink: lids close fast, open more slowly
    if (B.t < 0 && t >= B.next) { B.t = 0; B.double = rnd() < 0.15; }
    if (B.t >= 0) {
      B.t += dt;
      const close = 0.075, hold = 0.035 + B.hold, open = 0.15, u = B.t;
      if (u < close) B.value = smooth(u / close);
      else if (u < close + hold) B.value = 1;
      else if (u < close + hold + open) B.value = 1 - smooth((u - close - hold) / open);
      else {
        B.value = 0; B.t = -1; B.hold = 0;
        if (B.double) { B.double = false; B.next = t + 0.12; } else B.next = t + B.min + rnd() * (B.max - B.min);
      }
    }
    let wink = 0;
    if (this.winkT >= 0) {
      this.winkT += dt;
      const u = this.winkT / this.winkDur;
      wink = u < 0.2 ? smooth(u / 0.2) : u < 0.7 ? 1 : 1 - smooth((u - 0.7) / 0.3);
      if (u >= 1) { this.winkT = -1; wink = 0; }
    }
    // ---- emotion (or a reaction's own face) -> goals
    const G = this.goal, ex = this.expressiveness;
    for (const k of this.names) G[k] = 0;
    let blush = 0, total = 0;
    for (const [tag, w] of Object.entries(this.emotion)) {
      const e = EMOTIONS[tag]; if (!e || w <= 0) continue;
      total += w;
      for (const [m, v] of Object.entries(e.morphs)) if (m in G) G[m] += v * w * ex;
      blush += e.blush * w;
    }
    G.MTH_Fun += 0.30 * this.warmth * Math.max(0, 1 - total); G.EYE_Fun += 0.14 * this.warmth * Math.max(0, 1 - total);   // resting warmth
    const O = this.overlay;
    if (O && O.weight > 0) {
      const w = clamp(O.weight, 0, 1);
      for (const k of this.names) G[k] *= 1 - w * (O.replace ?? 0.85);
      for (const [m, v] of Object.entries(O.morphs || {})) if (m in G) G[m] += v * w;
      blush = blush * (1 - w) + (O.blush || 0) * w + blush * w * 0.5;
    }
    for (const [m, v] of Object.entries(this.extra)) if (m in G) G[m] += v;
    for (const [m, v] of Object.entries(this.clip || {})) if (m in G) G[m] += v;   // a custom animation's face keys
    // ---- speech: visemes on the lower face, the emotional mouth stays underneath (smiling while talking)
    const S = clamp(this.speech, 0, 1);
    for (const k of this.names) {
      if (!k.startsWith('MTH_')) continue;
      G[k] *= 1 - S * (JAW_SHAPES.has(k) ? 0.85 : 0.45);
    }
    let open = 0;
    for (const v of VISEMES) open += this.visemes[v];
    const cap = open > VISEME_CAP ? VISEME_CAP / open : 1;
    const closure = clamp(this.visemes.pp / 0.6, 0, 1);
    for (const v of VISEMES) {
      const w = Math.min(this.visemes[v], VISEME_CAP) * cap;
      if (w <= 0) continue;
      for (const [m, k] of Object.entries(VISEME_MORPHS[v])) if (m in G) G[m] += k * w;
    }
    if (closure > 0) for (const k of ['MTH_Joy', 'MTH_Surprised']) G[k] *= 1 - 0.8 * closure;   // lips really meet on m / b / p
    if ('HA_Fung1' in G) G.HA_Fung1 = this.fang;
    // ---- eyes: an emotion's eye shape and the blink share the lids
    let closed = this.lids;
    for (const [k, c] of Object.entries(EYE_CLOSERS)) if (k !== 'EYE_Close' && k in G) closed += G[k] * c;
    const lidRoom = clamp(1 - closed, 0, 1);
    for (const k of this.names) if (k.startsWith('EYE_') && k !== 'EYE_Close' && !/Hide/.test(k)) G[k] *= 1 - 0.85 * B.value;
    G.EYE_Close = clamp((G.EYE_Close || 0) + this.lids, 0, 0.9) * (1 - B.value) + B.value;
    if (wink > 0) {
      const one = this.winkSide === 'left' ? 'EYE_Close_L' : 'EYE_Close_R';
      if (one in G) { G[one] = wink * lidRoom * (1 - G.EYE_Close); }
    }
    // ---- ease towards the goals: mouth fast (speech), blink immediate, the rest at expression speed
    for (const k of this.names) {
      let rate = 7;
      if (k === 'EYE_Close' || k === 'EYE_Close_L' || k === 'EYE_Close_R') rate = 90;
      else if (k.startsWith('MTH_')) rate = S > 0.02 || this.value[k] > G[k] ? 34 : 9;
      else if (k.startsWith('EYE_') && B.value > 0) rate = 60;
      else if (k === 'BRW_Surprised' || k === 'EYE_Surprised' || k === 'EYE_Spread') rate = G[k] > this.value[k] ? 16 : 6;
      this.value[k] = clamp(this.value[k] + (G[k] - this.value[k]) * (1 - Math.exp(-dt * rate)), 0, 1);
    }
    // ---- eyes: quick jumps, small restless offsets
    if (this.saccades && t >= E.nextJitter) {
      const big = rnd() < 0.25;
      E.jitterYaw = (rnd() - 0.5) * (big ? 0.06 : 0.022); E.jitterPitch = (rnd() - 0.5) * (big ? 0.035 : 0.014);
      E.nextJitter = t + 0.35 + rnd() * 1.1;
    }
    if (!this.saccades) E.jitterYaw = E.jitterPitch = 0;
    const L = this.eyeLimit;
    const gy = clamp(E.goalYaw + E.jitterYaw, -L.yaw, L.yaw), gp = clamp(E.goalPitch + E.jitterPitch, -L.up, L.down);
    const jump = Math.hypot(gy - E.yaw, gp - E.pitch);
    if (jump > 0.16 && B.t < 0 && rnd() < 0.3) { this.blinkNow(); B.next = Math.max(B.next, t + B.min); }
    const k = 1 - Math.exp(-dt * 38);
    E.yaw += (gy - E.yaw) * k; E.pitch += (gp - E.pitch) * k;
    for (const eye of this.eyes) eye.quaternion.setFromAxisAngle(this.rig.U, E.yaw).multiply(_q.setFromAxisAngle(this.rig.L, E.pitch));
    // ---- blush
    this.blushGoal = clamp(blush * this.blushGain, 0, 1);
    this.blushValue += (this.blushGoal - this.blushValue) * (1 - Math.exp(-dt * (this.blushGoal > this.blushValue ? 3.2 : 1.1)));
    // shapes this model only has as VRM expressions: set before vrm.update(), which is what applies them
    for (const [k, expression] of Object.entries(this.viaExpression)) this.vrm.expressionManager.setValue(expression, this.value[k]);
  }

  /** write the morphs; call after vrm.update(), which resets the ones bound to VRM expressions */
  apply() {
    for (const slot of this.slots) slot.v = 0;
    let driven = false;
    for (const k of this.names) {
      const v = this.value[k];
      for (const [slot, gain] of this.targets.get(k)) { slot.v += v * gain; slot.on = driven = true; }
    }
    if (driven) for (const slot of this.slots) if (slot.on) slot.influences[slot.index] = clamp(slot.v, 0, 1);
    if (this.blushMesh) {
      this.blushMesh.visible = this.blushValue > 0.01;
      this.blushMesh.material.opacity = this.blushValue * 0.62;
    }
  }

  /** mouth opening as one number (for tests and for the speech-latency readout) */
  get mouthOpen() { const v = this.value; return (v.MTH_A || 0) + 0.8 * (v.MTH_O || 0) + 0.6 * (v.MTH_E || 0) + 0.35 * (v.MTH_I || 0) + 0.35 * (v.MTH_U || 0) + 0.7 * (v.MTH_Joy || 0); }
}
const _q = new THREE.Quaternion();
