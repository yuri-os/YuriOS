// Procedural idle + walk for a VRM humanoid (three-vrm normalized bones). No animation files needed.
//
// Walk: each foot follows a real gait path (heel strike -> flat -> heel lifts and the foot rolls over the toes ->
// swing), the pelvis bobs, sways, turns and tilts, and the legs are solved with two-bone IK so a planted foot stays
// exactly where it was put. The spine counter-rotates, the head stays level, the arms swing against the legs.
// Hands never enter the hips: a side-profile map of the body (taken from the model's own mesh, clothes and belt
// included) is checked every frame and the arms are held just far enough out to clear it.
// All axes and sizes are measured from the model, so this works for any VRM 0.x / 1.0 humanoid.
import * as THREE from 'three';

const v3 = (x = 0, y = 0, z = 0) => new THREE.Vector3(x, y, z);
const quat = () => new THREE.Quaternion();
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const lerp = (a, b, t) => a + (b - a) * t;
const smooth = (t) => { t = clamp(t, 0, 1); return t * t * (3 - 2 * t); };
const frac = (x) => x - Math.floor(x);
const TAU = Math.PI * 2;
const hermite = (p0, m0, p1, m1, t) => {
  const t2 = t * t, t3 = t2 * t;
  return (2 * t3 - 3 * t2 + 1) * p0 + (t3 - 2 * t2 + t) * m0 + (-2 * t3 + 3 * t2) * p1 + (t3 - t2) * m1;
};
const SIDES = ['left', 'right'];
const FINGERS = ['Thumb', 'Index', 'Middle', 'Ring', 'Little'];
const TORSO = ['hips', 'spine', 'chest', 'upperChest'];

export const TUNE = {
  strideLegs: 1.40,        // stride (two steps) at 1 m/s, in leg lengths
  strideExp: 0.42,         // stride grows with speed^this
  stance: 0.62,            // part of the cycle a foot is on the floor at 1 m/s
  heelStrike: 0.30,        // toes-up angle at heel strike (rad)
  toeOff: 0.95,            // heel-up angle when the foot leaves the floor (rad)
  flatAt: 0.09, heelOffAt: 0.30,
  lead: 0.0,               // shifts the feet forward under the body (m)
  swingLift: 0.030,        // extra ankle lift in mid swing (m)
  stepWidth: 0.55,         // walking foot spacing as a fraction of the standing spacing
  toeOut: 0.10,            // rad
  kneeMin: 0.14,           // smallest knee bend the walk plans for (rad)
  pelvisYaw: 0.10, pelvisList: 0.065, pelvisSway: 0.014, pelvisTilt: 0.03,
  chestYaw: 1.55, chestRoll: 1.15, lean: 0.035,
  armSwing: 0.34, armBias: -0.04, armLag: 0.04,
  elbow: 0.24, elbowSwing: 0.26,
  armOut: 0.10,            // smallest angle the arms hang away from vertical (rad)
  armTwist: 0.12,          // inward turn of the upper arm, so the palms face the thighs / slightly back
  wristHang: 0.45,          // how far the wrist lets the hand drop back towards vertical when the arm is held out
  clearance: 0.018,        // gap kept between hand / forearm and the body (m)
  idleDrop: 0.0015,
};

export class WalkRig {
  constructor(vrm, tune = {}) {
    this.vrm = vrm;
    this.T = { ...TUNE, ...tune };
    const H = vrm.humanoid;
    const n = (name) => H.getNormalizedBoneNode(name);
    this.n = n;
    vrm.scene.updateMatrixWorld(true);
    const inv = new THREE.Matrix4().copy(vrm.scene.matrixWorld).invert();     // world -> model space
    const P = (name) => n(name).getWorldPosition(v3()).applyMatrix4(inv);

    // ---- model-space axes
    const f = v3();
    if (n('leftToes')) f.copy(P('leftToes')).sub(P('leftFoot'));
    f.x = 0; f.y = 0;
    if (f.lengthSq() < 1e-8) f.set(0, 0, vrm.meta && vrm.meta.metaVersion === '0' ? -1 : 1);
    const F = this.F = this.forward = f.normalize();
    const U = this.U = v3(0, 1, 0);
    const L = this.L = this.left = v3().crossVectors(U, F).normalize();       // her left
    this.sgn = { left: 1, right: -1 };

    // ---- skeleton at rest: positions, parents, offsets
    const names = [...TORSO, 'neck', 'head'];
    for (const s of SIDES) {
      for (const b of ['Shoulder', 'UpperArm', 'LowerArm', 'Hand', 'UpperLeg', 'LowerLeg', 'Foot', 'Toes']) names.push(s + b);
    }
    this.names = names.filter((k) => n(k));
    const byNode = new Map(this.names.map((k) => [n(k), k]));
    this.rp = {}; this.par = {}; this.off = {};
    for (const k of this.names) this.rp[k] = P(k);
    for (const k of this.names) {
      let p = n(k).parent;
      while (p && !byNode.has(p)) p = p.parent;
      this.par[k] = p ? byNode.get(p) : null;
      this.off[k] = this.par[k] ? this.rp[k].clone().sub(this.rp[this.par[k]]) : v3();
    }
    this.hipsLocalRest = n('hips').position.clone();
    this.wq = {}; this.wp = {};
    for (const k of this.names) { this.wq[k] = quat(); this.wp[k] = v3(); }
    this.top = n('upperChest') ? 'upperChest' : 'chest';

    // ---- legs
    this.l1 = this.rp.leftUpperLeg.distanceTo(this.rp.leftLowerLeg);
    this.l2 = this.rp.leftLowerLeg.distanceTo(this.rp.leftFoot);
    this.leg = this.l1 + this.l2;
    const frame = (dirDown) => {
      const y = dirDown.clone().negate().normalize();
      const x = L.clone().addScaledVector(y, -L.dot(y)).normalize();
      return quat().setFromRotationMatrix(new THREE.Matrix4().makeBasis(x, y, v3().crossVectors(x, y)));
    };
    this.legRest = {};
    for (const s of SIDES) {
      this.legRest[s] = {
        thigh: frame(this.rp[s + 'LowerLeg'].clone().sub(this.rp[s + 'UpperLeg'])).invert(),
        shin: frame(this.rp[s + 'Foot'].clone().sub(this.rp[s + 'LowerLeg'])).invert(),
      };
    }

    // ---- the mesh: floor level, foot size, body side profile, hand / forearm sample points
    const scan = this._scan(inv);
    this.groundY = 0;                                                         // height of the floor she stands on, in model space
    this.lift = 0;                                                            // extra height of the whole body (m); eased to 0 after refit()
    this._feet(scan);

    // ---- relaxed hands (static), then sample the hand / forearm surface for the hip-clearance check
    for (const s of SIDES) {
      const curl = v3().crossVectors(U, L).multiplyScalar(this.sgn[s]);       // curls the fingers towards the palm
      const amt = { Index: 0.85, Middle: 1.0, Ring: 1.12, Little: 1.25 };
      for (const finger of Object.keys(amt)) {
        for (const [seg, ang] of [['Proximal', 0.30], ['Intermediate', 0.36], ['Distal', 0.22]]) {
          const b = n(s + finger + seg);
          if (b) b.quaternion.setFromAxisAngle(curl, ang * amt[finger]);
        }
      }
      const tp = n(s + 'ThumbProximal'), td = n(s + 'ThumbDistal');
      if (tp) tp.quaternion.setFromAxisAngle(U, this.sgn[s] * 0.12);
      if (td) td.quaternion.setFromAxisAngle(U, this.sgn[s] * 0.18);
    }
    vrm.scene.updateMatrixWorld(true);
    this.samples = { left: { fore: [], hand: [] }, right: { fore: [], hand: [] } };
    const m4 = new THREE.Matrix4(), handInv = {};
    for (const s of SIDES) handInv[s] = new THREE.Matrix4().copy(n(s + 'Hand').matrixWorld).invert();
    for (const s of SIDES) {
      const pick = (arr, max) => { const k = Math.max(1, Math.ceil(arr.length / max)); return arr.filter((_, i) => i % k === 0); };
      for (const a of pick(scan.arm[s].filter((q) => q.bone === s + 'LowerArm'), 90)) {
        this.samples[s].fore.push(a.p.clone().sub(this.rp[s + 'LowerArm']));
      }
      for (const a of pick(scan.arm[s].filter((q) => q.bone !== s + 'LowerArm'), 160)) {
        const node = n(a.bone), rest = scan.restWorld.get(a.bone);
        m4.multiplyMatrices(node.matrixWorld, rest);                           // rest world -> curled world
        const w = a.p.clone().applyMatrix4(vrm.scene.matrixWorld).applyMatrix4(m4);
        this.samples[s].hand.push(w.applyMatrix4(handInv[s]));
      }
    }
    this.alpha = { left: this.T.armOut, right: this.T.armOut };
    this.contacts = { left: null, right: null };
    this.look = { yaw: 0, pitch: 0 };
    this.update(0, 0, 0, 1);
  }

  /** floor level and foot size from a scan of the mesh */
  _feet(scan) {
    const F = this.F, L = this.L;
    this.floorY = scan.floorY;
    const ankle = this.rp.leftFoot;
    this.ha = ankle.y - this.floorY;                                          // ankle height
    this.ah = Math.max(0.02, ankle.dot(F) - scan.heelBack - 0.018);           // ankle -> heel pivot
    const toes = this.rp.leftToes;
    this.ab = toes ? toes.dot(F) - ankle.dot(F) : 0.10;                       // ankle -> toe joint
    this.ht = toes ? clamp(toes.y - this.floorY, 0.004, this.ha) : 0.015;     // toe joint height
    this.at = Math.max(this.ab + 0.02, scan.toeTip - ankle.dot(F));           // ankle -> toe tip
    this.footW = Math.abs(ankle.dot(L));
    this.hipS = this.rp.leftUpperLeg.dot(F);
    this.Sref = this.T.strideLegs * this.leg;
    this.gaits = new Map();
  }

  /** measure the mesh again after clothing was shown or hidden (meshes with userData.scanSkip are left out):
   *  the floor level and foot size follow the boots, the body profile follows the clothes. Returns the change in
   *  floor level; `lift` is set so the body does not jump, ease it back to 0. */
  refit() {
    const before = this.floorY;
    const inv = new THREE.Matrix4().copy(this.vrm.scene.matrixWorld).invert();
    this._feet(this._scan(inv));
    this.lift += this.floorY - before;
    this.contacts.left = this.contacts.right = null;
    return this.floorY - before;
  }

  /** read every skinned vertex once (rest pose) */
  _scan(inv) {
    const H = this.vrm.humanoid, n = this.n, F = this.F, L = this.L;
    const rawName = new Map();
    for (const k of Object.keys(H.humanBones)) { const nd = H.getRawBoneNode(k); if (nd) rawName.set(nd, k); }
    const nameOf = (b) => { while (b && !rawName.has(b)) b = b.parent; return b ? rawName.get(b) : null; };
    const restWorld = new Map();                                               // inverse rest world matrix per normalized bone
    for (const k of rawName.values()) { const nd = n(k); if (nd) restWorld.set(k, new THREE.Matrix4().copy(nd.matrixWorld).invert()); }
    const CELL = 0.01, Y0 = this.rp.leftLowerLeg.y - 0.10, Y1 = this.rp[this.top].y + 0.05, F0 = -0.32, F1 = 0.32;
    const ny = Math.ceil((Y1 - Y0) / CELL) + 1, nf = Math.ceil((F1 - F0) / CELL) + 1;
    const map = { left: new Float32Array(ny * nf), right: new Float32Array(ny * nf) };
    const arm = { left: [], right: [] };
    let floorY = Infinity, heelBack = Infinity, toeTip = -Infinity;
    const p = v3(), r = v3(), m = new THREE.Matrix4();
    const isArm = (k, s) => k.startsWith(s) && (k.endsWith('LowerArm') || k.endsWith('Hand') || FINGERS.some((fg) => k.includes(fg)));
    const body = new Set([...TORSO, 'leftUpperLeg', 'rightUpperLeg', 'leftLowerLeg', 'rightLowerLeg']);
    this.vrm.scene.traverse((o) => {
      if (!o.isSkinnedMesh) return;
      // A tail is attached to the hips but is not the torso envelope that the
      // hands must clear. Including it forces both arms into a wide A-pose.
      if (/Yuri_Tail/.test(o.name) || o.userData.scanSkip) return;
      const pos = o.geometry.attributes.position, si = o.geometry.attributes.skinIndex, sw = o.geometry.attributes.skinWeight;
      if (!pos || !si || !sw) return;
      m.multiplyMatrices(inv, o.matrixWorld);
      const boneName = o.skeleton.bones.map(nameOf);
      for (let i = 0; i < pos.count; i++) {
        let best = 0, bw = -1;
        for (let j = 0; j < 4; j++) { const w = sw.getComponent(i, j); if (w > bw) { bw = w; best = si.getComponent(i, j); } }
        const k = boneName[best];
        if (!k) continue;
        p.fromBufferAttribute(pos, i).applyMatrix4(m);
        if (p.y < floorY) floorY = p.y;
        if (k === 'leftFoot' || k === 'leftToes') { const s = p.dot(F); if (s < heelBack) heelBack = s; if (s > toeTip) toeTip = s; }
        if (body.has(k)) {
          // a thigh is entered at every angle it swings through, so the profile covers the walking leg too
          const thigh = k.endsWith('UpperLeg');
          for (let ang = thigh ? -0.60 : 0; ang <= (thigh ? 0.301 : 0); ang += 0.15) {
            if (thigh) r.copy(p).sub(this.rp[k]).applyAxisAngle(L, ang).add(this.rp[k]); else r.copy(p);
            const iy = Math.round((r.y - Y0) / CELL), jf = Math.round((r.dot(F) - F0) / CELL);
            if (iy < 0 || iy >= ny || jf < 0 || jf >= nf) continue;
            const l = r.dot(L);
            if (l > -0.01 && l > map.left[iy * nf + jf]) map.left[iy * nf + jf] = l;
            if (l < 0.01 && -l > map.right[iy * nf + jf]) map.right[iy * nf + jf] = -l;
          }
        }
        for (const s of SIDES) if (isArm(k, s)) arm[s].push({ bone: k, p: p.clone() });
      }
    });
    // make the profile a gentle envelope that falls away slowly in front of and behind the body (and at 45 degrees
    // above and below), so the hands are steered around the hips smoothly and stay on their own side when they
    // swing forward, instead of being flicked out at the last moment
    const FALL = 0.3;
    for (const s of SIDES) {
      const a = map[s];
      for (let pass = 0; pass < 2; pass++) {
        for (let i = 0; i < ny; i++) {
          for (let j = 1; j < nf; j++) a[i * nf + j] = Math.max(a[i * nf + j], a[i * nf + j - 1] - CELL * FALL);
          for (let j = nf - 2; j >= 0; j--) a[i * nf + j] = Math.max(a[i * nf + j], a[i * nf + j + 1] - CELL * FALL);
        }
        for (let j = 0; j < nf; j++) {
          for (let i = 1; i < ny; i++) a[i * nf + j] = Math.max(a[i * nf + j], a[(i - 1) * nf + j] - CELL);
          for (let i = ny - 2; i >= 0; i--) a[i * nf + j] = Math.max(a[i * nf + j], a[(i + 1) * nf + j] - CELL);
        }
      }
    }
    this.map = { ...map, ny, nf, Y0, F0, CELL };
    return { floorY, heelBack, toeTip, arm, restWorld };
  }

  /** half width of the body (m) at height y and forward position f, on one side, in the pelvis' rest frame */
  bodyHalfWidth(side, y, f) {
    const M = this.map, a = M[side];
    const gy = clamp((y - M.Y0) / M.CELL, 0, M.ny - 1.001), gf = clamp((f - M.F0) / M.CELL, 0, M.nf - 1.001);
    const i = Math.floor(gy), j = Math.floor(gf), ty = gy - i, tf = gf - j;
    return lerp(lerp(a[i * M.nf + j], a[i * M.nf + j + 1], tf), lerp(a[(i + 1) * M.nf + j], a[(i + 1) * M.nf + j + 1], tf), ty);
  }

  /** distance covered by one full cycle (two steps) at a walking speed in m/s */
  stride(speed = 1) { return this.Sref * Math.pow(clamp(speed, 0.25, 2.4), this.T.strideExp); }
  get cycleLength() { return this.stride(1); }
  calibrate() { return this.cycleLength; }

  // ------------------------------------------------------------------ gait
  _gait(speed) {
    const key = Math.round(clamp(speed, 0.25, 2.4) * 50);
    let g = this.gaits.get(key);
    if (g) return g;
    const T = this.T, S = this.stride(key / 50), k = clamp(S / this.Sref, 0.5, 1.3);
    g = { S, k, beta: clamp(T.stance - 0.04 * (key / 50 - 1), 0.56, 0.68), hs: T.heelStrike * k, to: T.toeOff * Math.min(k, 1.1), u1: T.flatAt, u2: T.heelOffAt, sHS: 0 };
    const front = this._stance(g, 0).s, rear = this._stance(g, 0.5).s;
    g.sHS = -(front + rear) / 2 + T.lead;
    // swing: join the end of one stance to the start of the next with matching speeds
    const h = 1e-3, b = g.beta, a0 = this._stance(g, b), a0m = this._stance(g, b - h), a1 = this._stance(g, 0), a1p = this._stance(g, h);
    const sw = 1 - b;
    g.swing = {
      s0: a0.s, y0: a0.y, p0: a0.phi, s1: a1.s, y1: a1.y, p1: a1.phi,
      ds0: (a0.s - a0m.s) / h * sw, dy0: (a0.y - a0m.y) / h * sw, dp0: (a0.phi - a0m.phi) / h * sw,
      ds1: (a1p.s - a1.s) / h * sw, dy1: (a1p.y - a1.y) / h * sw,
    };
    g.yaw = T.pelvisYaw * Math.min(k, 1.2); g.list = T.pelvisList * Math.sqrt(Math.min(k, 1.2)); g.sway = T.pelvisSway;
    // pelvis height: as high as the legs allow, rising over the standing leg and dipping when both feet are down
    const N = 48, lim = [], Dmax = this._reach(T.kneeMin);
    for (let i = 0; i < N; i++) {
      const u = i / N, pv = this._pelvis(g, u, 1);
      g.u0 = 0; lim.push(this._ceiling(pv, this._ankle('left', this._foot(g, u), 1), this._ankle('right', this._foot(g, frac(u + 0.5)), 1), Dmax));
    }
    const restTop = this.rp.hips.y - 0.004;
    let bestA = 0, bestC = -Infinity, bestU = 0;
    for (let u0 = -0.03; u0 <= 0.0701; u0 += 0.01) {
      for (let A = 0; A <= 0.045; A += 0.0025) {
        let c = Infinity;
        for (let i = 0; i < N; i++) c = Math.min(c, lim[i] + A * Math.cos(2 * TAU * (i / N - u0)));
        c = Math.min(c, restTop - A);
        if (c > bestC + 1e-6) { bestC = c; bestA = A; bestU = u0; }
      }
    }
    g.A = bestA; g.c = bestC; g.u0 = bestU; g.lim = lim;
    this.gaits.set(key, g);
    return g;
  }

  _reach(knee) { return Math.sqrt(this.l1 * this.l1 + this.l2 * this.l2 + 2 * this.l1 * this.l2 * Math.cos(knee)); }

  /** ankle of a planted foot, u = part of the cycle since its heel touched down. s forward of the hip joints, y above the floor */
  _stance(g, u) {
    const Gh = g.sHS - g.S * u;
    let phi;
    if (u < g.u1) phi = g.hs * (1 - u / g.u1) ** 2;
    else if (u < g.u2) phi = 0;
    else phi = -g.to * ((u - g.u2) / (g.beta - g.u2)) ** 2;
    const c = Math.cos(phi), sn = Math.sin(phi);
    if (phi >= 0) return { s: Gh + this.ah * c - this.ha * sn, y: this.ah * sn + this.ha * c, phi, toe: 0 };
    const hh = this.ha - this.ht;                                              // rolling over the toe joint
    return { s: Gh + this.ah + this.ab - this.ab * c - hh * sn, y: this.ht - this.ab * sn + hh * c, phi, toe: -phi };
  }

  _foot(g, u) {
    if (u <= g.beta) return this._stance(g, u);
    const w = (u - g.beta) / (1 - g.beta), q = g.swing, T = this.T;
    const s = hermite(q.s0, q.ds0, q.s1, q.ds1, w);
    const wp = Math.min(1, w / 0.85);
    const phi = hermite(q.p0, q.dp0 * 0.85 * 0.5, q.p1, 0, wp);
    let y = hermite(q.y0, q.dy0, q.y1, q.dy1, w) + T.swingLift * g.k * Math.sin(Math.PI * w) ** 2;
    const toe = -q.p0 * (1 - smooth(w / 0.3));
    // keep heel, ball and toe tip off the floor
    const c = Math.cos(phi), sn = Math.sin(phi), tw = phi + toe;
    const jy = this.ab * sn - (this.ha - this.ht) * c;                         // toe joint below the ankle
    const low = Math.min(-(this.ah + 0.018) * sn - this.ha * c, jy - this.ht, jy + (this.at - this.ab) * Math.sin(tw) - this.ht);
    y = Math.max(y, 0.012 * Math.sin(Math.PI * w) - low);
    return { s, y, phi, toe };
  }

  /** ankle target in model space for a foot state; a = walk amount (0 = standing spot) */
  _ankle(side, ft, a, out = v3()) {
    const rest = this.rp[side + 'Foot'], sg = this.sgn[side];
    const s = lerp(rest.dot(this.F), this.hipS + ft.s, a);
    const l = sg * lerp(this.footW, this.footW * this.T.stepWidth, a);
    const y = lerp(rest.y, this.floorY + ft.y, a);
    return out.set(0, 0, 0).addScaledVector(this.F, s).addScaledVector(this.L, l).addScaledVector(this.U, y);
  }

  /** pelvis turn / tilt / side shift for the walk (without height) */
  _pelvis(g, u, a) {
    const T = this.T;
    return {
      yaw: -g.yaw * Math.cos(TAU * u) * a,
      roll: g.list * Math.sin(TAU * (u - 0.04)) * a,
      pitch: T.pelvisTilt * a,
      lat: g.sway * Math.sin(TAU * (u - 0.06)) * a,
    };
  }

  _pelvisQuat(pv, out = quat()) {
    return out.setFromAxisAngle(this.U, pv.yaw).multiply(_q1.setFromAxisAngle(this.F, pv.roll)).multiply(_q2.setFromAxisAngle(this.L, pv.pitch));
  }

  /** highest the pelvis may sit so that both legs still reach their ankles with the knee bent at least a little */
  _ceiling(pv, ankleL, ankleR, Dmax) {
    const q = this._pelvisQuat(pv, _q3);
    let top = Infinity;
    for (const [side, ank] of [['left', ankleL], ['right', ankleR]]) {
      _a.copy(this.off[side + 'UpperLeg']).applyQuaternion(q);                 // hip joint relative to the pelvis bone
      const ds = this.rp.hips.dot(this.F) + _a.dot(this.F) - ank.dot(this.F);
      const dl = this.rp.hips.dot(this.L) + pv.lat + _a.dot(this.L) - ank.dot(this.L);
      const h2 = Dmax * Dmax - ds * ds - dl * dl;
      top = Math.min(top, ank.y + Math.sqrt(Math.max(h2, 1e-6)) - _a.y);
    }
    return top;
  }

  // ------------------------------------------------------------------ pose
  /** phase: radians along the walk cycle (0 = left heel touches down); amount: 0 standing .. 1 walking; time: s; speed: m/s */
  update(phase, amount, time = 0, speed = 1, motion = null) {
    const T = this.T, n = this.n, F = this.F, U = this.U, L = this.L;
    const a = clamp(amount, 0, 1), u = frac(phase / TAU), g = this._gait(speed);
    // optional layers from the performance system (companion.js): all additive, all zero when absent
    const X = motion || NONE, xp = X.pelvis || NONE, xs = X.spine || NONE, xh = X.head || NONE, xf = X.feet || NONE, xsh = X.shoulders || NONE;
    const breath = (X.breath ? Math.sin(X.breath.phase) * X.breath.depth : Math.sin(time * 1.6));
    const shift = Math.sin(time * 0.55) * (1 - a) * (X.sway ?? 1);              // slow weight shift while standing

    // ---- feet and pelvis
    const fl = this._foot(g, u), fr = this._foot(g, frac(u + 0.5));
    const ankL = this._ankle('left', fl, a, _ankL), ankR = this._ankle('right', fr, a, _ankR);
    for (const [side, ankle] of [['left', ankL], ['right', ankR]]) {           // dance steps, hops
      const e = xf[side];
      if (e) ankle.addScaledVector(F, e.fwd || 0).addScaledVector(L, e.lat || 0).addScaledVector(U, Math.max(0, e.lift || 0));
    }
    // A stance ankle must stay fixed in the room, not merely on a straight
    // model-space treadmill. Release its offset smoothly during heel lift.
    if (motion?.matrixWorld && a > .98) {
      const inv = motion.matrixWorld.clone().invert();
      for (const [side, ankle, cycle] of [['left', ankL, u], ['right', ankR, frac(u + .5)]]) {
        let contact = this.contacts[side];
        if (cycle < g.u1 || cycle >= g.beta) contact = this.contacts[side] = null;
        if (cycle >= g.u1 && cycle < g.u2 && !contact) {
          const world = ankle.clone(); world.y -= this.floorY - this.groundY;
          contact = this.contacts[side] = { world: world.applyMatrix4(motion.matrixWorld), offset: v3(), rotation: new THREE.Quaternion().setFromRotationMatrix(motion.matrixWorld) };
        }
        if (contact) {
          if (cycle < g.u2) {
            const locked = contact.world.clone().applyMatrix4(inv); locked.y += this.floorY - this.groundY;
            contact.offset.copy(locked).sub(ankle);
          }
          const weight = cycle < g.u2 ? 1 : 1 - smooth((cycle - g.u2) / (g.beta - g.u2));
          ankle.addScaledVector(contact.offset, weight);
          contact.weight = weight;
        }
      }
    } else { this.contacts.left = this.contacts.right = null; }
    const pv = this._pelvis(g, u, a);
    pv.lat += shift * 0.007 + (xp.lat || 0); pv.roll += shift * 0.008 + (xp.roll || 0);
    pv.yaw += xp.yaw || 0; pv.pitch += xp.pitch || 0;
    const yWalk = g.c - g.A * Math.cos(2 * TAU * (u - g.u0));
    let py = lerp(this.rp.hips.y - T.idleDrop + breath * 0.0008, yWalk, a) - (xp.drop || 0);
    const fwd = xp.fwd || 0;
    if (fwd) { ankL.addScaledVector(F, -fwd); ankR.addScaledVector(F, -fwd); }   // the ceiling is measured with the pelvis over its rest spot
    py = Math.min(py, this._ceiling(pv, ankL, ankR, this._reach(0.07)));
    if (fwd) { ankL.addScaledVector(F, fwd); ankR.addScaledVector(F, fwd); }
    const qP = this._pelvisQuat(pv, this.wq.hips);
    this.wp.hips.copy(this.rp.hips).addScaledVector(L, pv.lat).addScaledVector(F, fwd); this.wp.hips.y = py;
    const hips = n('hips');
    hips.position.copy(this.hipsLocalRest).add(_a.copy(this.wp.hips).sub(this.rp.hips));
    hips.position.y -= this.floorY - this.groundY - this.lift;                 // soles on the ground even if the model's rest pose floats
    hips.quaternion.copy(qP);

    for (const [side, ft, ank] of [['left', fl, ankL], ['right', fr, ankR]]) {
      const sg = this.sgn[side];
      const footYaw = sg * T.toeOut;
      const qFoot = _q4.setFromAxisAngle(U, footYaw).multiply(_q1.setFromAxisAngle(L, -ft.phi * a - (xf[side]?.pitch || 0)));
      const contact = this.contacts[side];
      if (contact && motion?.matrixWorld) {
        const correction = new THREE.Quaternion().setFromRotationMatrix(motion.matrixWorld).invert().multiply(contact.rotation);
        correction.slerp(new THREE.Quaternion(), 1 - contact.weight);
        qFoot.premultiply(correction);
      }
      _kf.copy(F).applyAxisAngle(U, 0.5 * (pv.yaw + footYaw));
      this._leg(side, ank, _kf, qFoot);
      const toes = n(side + 'Toes');
      if (toes) toes.quaternion.setFromAxisAngle(L, -clamp(ft.toe * a, 0, 1.1));
    }

    // ---- spine: shoulders turn and tilt against the pelvis, head stays level and looks ahead
    const yawUp = -T.chestYaw * (pv.yaw - (xp.yaw || 0)) + (xs.yaw || 0), rollUp = -T.chestRoll * (pv.roll - (xp.roll || 0) * (xp.rollFree || 0)) + (xs.roll || 0);
    const lean = T.lean * a * g.k - T.pelvisTilt * a + (xs.pitch || 0);
    const split = n('upperChest') ? { spine: 0.40, chest: 0.35, upperChest: 0.25 } : { spine: 0.5, chest: 0.5 };
    for (const k of Object.keys(split)) {
      const w = split[k];
      const pitch = lean * w - (k === 'spine' ? 0 : breath * 0.010);
      this._local(k, _q4.setFromAxisAngle(U, yawUp * w).multiply(_q1.setFromAxisAngle(F, rollUp * w)).multiply(_q2.setFromAxisAngle(L, pitch)));
    }
    const attention = motion?.look || { yaw: 0, pitch: 0 };
    const response = motion ? 1 - Math.exp(-Math.min(motion.dt || 1/60,.05) * 5) : 1;
    this.look.yaw += (clamp(attention.yaw || 0,-.35,.35)-this.look.yaw)*response;
    this.look.pitch += (clamp(attention.pitch || 0,-.18,.18)-this.look.pitch)*response;
    const drift = X.sway ?? 1, level = xh.level ?? 0.9;                         // level: how much the head cancels the body's turn and lean
    const headYaw = -(pv.yaw + yawUp) * level + this.look.yaw + (1-a)*.035*Math.sin(time*.37)*drift + (xh.yaw || 0);
    const headRoll = -(pv.roll + rollUp) * level + (1-a)*.018*Math.sin(time*.43)*drift + (xh.roll || 0);
    const headPitch = -lean * 0.8 * (level / 0.9) + breath * 0.012 + 0.01 * a + this.look.pitch + (xh.pitch || 0);
    for (const [k, w] of [['neck', 0.4], ['head', 0.6]]) {
      if (!n(k)) continue;
      this._local(k, _q4.setFromAxisAngle(U, headYaw * w).multiply(_q1.setFromAxisAngle(F, headRoll * w)).multiply(_q2.setFromAxisAngle(L, headPitch * w)));
    }

    // ---- arms
    let depthMax = -Infinity;
    for (const side of SIDES) {
      const sg = this.sgn[side];
      const ua = frac(u + (side === 'left' ? 0 : 0.5));                        // this side's leg cycle
      const c = Math.cos(TAU * (ua - T.armLag));                               // +1: leg forward, arm back
      const sigma = (T.armBias - T.armSwing * g.k * c) * a + 0.02 * (1 - a) + breath * 0.004;
      const elbow = T.elbow + T.elbowSwing * g.k * a * (0.5 - 0.5 * Math.cos(TAU * (ua - T.armLag - 0.05)));
      if (n(side + 'Shoulder')) {
        this._local(side + 'Shoulder', _q4.setFromAxisAngle(F, sg * (breath * 0.006 + (xsh.lift || 0) + (xsh[side] || 0))).multiply(_q1.setFromAxisAngle(U, -sg * (sigma * 0.10 + (xsh.fwd || 0)))));
      }
      let alpha = T.armOut, low = alpha, worst = 0;
      for (let it = 0; it < 6; it++) {
        const pen = this._arm(side, sigma, elbow, alpha);
        worst = pen.depth;
        if (pen.depth <= 1e-4) break;
        low = alpha;
        alpha += 1.05 * pen.depth / Math.max(0.2, pen.lever);
      }
      // The clearance estimate can overshoot when the limiting sample switches
      // from a hand to a sleeve. Refine the bracket instead of leaving that
      // overshoot as a visible jump in the arm's outward angle.
      if (worst <= 1e-4 && alpha > low) {
        for (let it = 0; it < 6; it++) {
          const mid = (low + alpha) / 2;
          if (this._arm(side, sigma, elbow, mid).depth > 1e-4) low = mid;
          else alpha = mid;
        }
      }
      worst = this._arm(side, sigma, elbow, alpha).depth;
      this.alpha[side] = alpha;
      depthMax = Math.max(depthMax, worst);
    }
    this.armDepth = depthMax;                                                  // > 0 would mean a hand is inside the body profile
  }

  /** set a bone's local rotation and follow it down the chain (model-space world rotation and position) */
  _local(k, q) {
    const p = this.par[k];
    this.n(k).quaternion.copy(q);
    this.wq[k].copy(this.wq[p]).multiply(q);
    this.wp[k].copy(this.off[k]).applyQuaternion(this.wq[p]).add(this.wp[p]);
  }

  _leg(side, ankle, kneeFwd, qFootW) {
    const up = side + 'UpperLeg', lo = side + 'LowerLeg', ft = side + 'Foot';
    const hip = this.wp[up].copy(this.off[up]).applyQuaternion(this.wq.hips).add(this.wp.hips);
    const d = _d.copy(ankle).sub(hip);
    const len = d.length(), D = Math.min(len, this.l1 + this.l2 - 1e-4);
    d.divideScalar(len);
    const a1 = Math.acos(clamp((this.l1 * this.l1 + D * D - this.l2 * this.l2) / (2 * this.l1 * D), -1, 1));
    const h = _h.crossVectors(kneeFwd, d).normalize();
    const thigh = _t.copy(d).applyAxisAngle(h, -a1);
    const knee = this.wp[lo].copy(hip).addScaledVector(thigh, this.l1);
    const shin = _s.copy(hip).addScaledVector(d, D).sub(knee).normalize();
    const R = this.legRest[side];
    const fr = (down, rest, out) => {
      _y.copy(down).negate();
      _m.makeBasis(h, _y, _z.crossVectors(h, _y));
      return out.setFromRotationMatrix(_m).multiply(rest);
    };
    fr(thigh, R.thigh, this.wq[up]);
    fr(shin, R.shin, this.wq[lo]);
    this.wp[ft].copy(knee).addScaledVector(shin, this.l2);
    this.wq[ft].copy(qFootW);
    this.n(up).quaternion.copy(_q1.copy(this.wq.hips).invert()).multiply(this.wq[up]);
    this.n(lo).quaternion.copy(_q1.copy(this.wq[up]).invert()).multiply(this.wq[lo]);
    this.n(ft).quaternion.copy(_q1.copy(this.wq[lo]).invert()).multiply(qFootW);
  }

  /** pose one arm (swing forward sigma, elbow bend, hanging alpha out from vertical); returns how deep it is in the body */
  _arm(side, sigma, elbow, alpha) {
    const sg = this.sgn[side], T = this.T, F = this.F, U = this.U, L = this.L;
    const ua = side + 'UpperArm', la = side + 'LowerArm', hd = side + 'Hand';
    if (!this.n(side + 'Shoulder')) { /* upper arm hangs straight off the chest */ }
    _q4.setFromAxisAngle(L, -sigma).multiply(_q1.setFromAxisAngle(F, -sg * (Math.PI / 2 - alpha))).multiply(_q2.setFromAxisAngle(L, T.armTwist));
    this._local(ua, _q4);
    this._local(la, _q4.setFromAxisAngle(U, -sg * elbow));
    this._local(hd, _q4.setFromAxisAngle(F, -sg * (0.04 + T.wristHang * alpha)).multiply(_q1.setFromAxisAngle(U, -sg * 0.06)));
    // deepest sample point inside the body's side profile (in the pelvis' rest frame)
    const qi = _q1.copy(this.wq.hips).invert(), S = this.samples[side];
    const top = this.top, qt = _q2.copy(this.wq[top]).invert(), waist = this.rp.spine.y;
    let depth = -Infinity, lever = 0.5;
    const test = (pts, bone) => {
      const q = this.wq[bone], o = this.wp[bone];
      for (let i = 0; i < pts.length; i++) {
        _a.copy(pts[i]).applyQuaternion(q).add(o);
        _b.copy(_a).sub(this.wp.hips).applyQuaternion(qi).add(this.rp.hips);
        let dpt = this.bodyHalfWidth(side, _b.y, _b.dot(F)) + T.clearance - sg * _b.dot(L);
        _b.copy(_a).sub(this.wp[top]).applyQuaternion(qt).add(this.rp[top]);    // the ribs turn with the chest, not the pelvis
        if (_b.y > waist) dpt = Math.max(dpt, this.bodyHalfWidth(side, _b.y, _b.dot(F)) + T.clearance - sg * _b.dot(L));
        if (dpt > depth) { depth = dpt; lever = _a.distanceTo(this.wp[ua]); }
      }
    };
    test(S.fore, la); test(S.hand, hd);
    return { depth, lever };
  }
}

const NONE = Object.freeze({});
const _q1 = quat(), _q2 = quat(), _q3 = quat(), _q4 = quat();
const _a = v3(), _b = v3(), _d = v3(), _h = v3(), _t = v3(), _s = v3(), _y = v3(), _z = v3(), _kf = v3(), _ankL = v3(), _ankR = v3();
const _m = new THREE.Matrix4();
