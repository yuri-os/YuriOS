// Adjusting the model at run time: clothing pieces that can be taken off and put back (with a wipe, not a pop),
// the option to hide the skin that lies under clothing, and the spring-bone settings (bust, hair, tail, ears).
// Nothing here changes the VRM file.
import * as THREE from 'three';

const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const smooth = (t) => { t = clamp(t, 0, 1); return t * t * (3 - 2 * t); };

/** piece -> which meshes it is made of. `part` picks one region of a shared mesh (the thigh strap is joined to the boot leather). */
export const PIECES = {
  top:    { label: 'Top', meshes: [/^Outfit_Top/], wipe: 'up', covers: 'top' },
  shorts: { label: 'Shorts', meshes: [/^Outfit_Shorts/], wipe: 'down', covers: 'shorts' },
  belt:   { label: 'Belt', meshes: [/^Outfit_Belt/], wipe: 'down' },
  boots:  { label: 'Boots', meshes: [/^Yuri_Boot_leather_mesh$/, /^Yuri_Rubber_sole_mesh/, /^Yuri_Rib_knit_mesh/], wipe: 'down', covers: 'boots', floor: true },
  strap:  { label: 'Thigh strap', meshes: [/^Yuri_Boot_leather_mesh_strap$/, /^Yuri_Hardware_silver_mesh/], wipe: 'down' },
  tail:   { label: 'Tail', meshes: [/^Yuri_Tail/], wipe: 'down' },
  ears:   { label: 'Cat ears', meshes: [/^CatParts/], wipe: 'up' },
};
/** spring-bone groups by bone name */
export const SPRINGS = { bust: /_Bust/, hair: /_Sec_Hair/, tail: /^Yuri_Tail_/, ears: /CatEar/ };

/** how far outside the skin a garment may lie and still count as covering it, and the rim of skin kept inside its edge (m) */
const COVER = { boots: [0.064, 0.030], default: [0.024, 0.022] };
const firstMaterial = (o) => ((Array.isArray(o.material) ? o.material[0] : o.material)?.name || '').replace(/ \(Outline\)$/, '');

export class Wardrobe {
  /** options.pieces: piece -> { label, meshes: [RegExp] and/or materials: [exact names], wipe, covers, floor }; without it, Yuri's own.
   *  options.springs: group -> RegExp of bone names; without it, VRoid's names and Yuri's tail. */
  constructor(vrm, rig, options = {}) {
    this.vrm = vrm; this.rig = rig;
    const PIECE_TABLE = options.pieces || PIECES, SPRING_TABLE = options.springs || SPRINGS;
    this.onChange = null;                          // (piece, on) after a piece finished appearing / disappearing
    this._splitStrap();
    this.pieces = {};
    const inv = new THREE.Matrix4().copy(vrm.scene.matrixWorld).invert(), p = new THREE.Vector3();
    const taken = new Set();
    for (const [id, def] of Object.entries(PIECE_TABLE)) {
      const meshes = [];
      vrm.scene.traverse((o) => { if (o.isMesh && !o.userData.wardrobeSkip && ((def.meshes || []).some((r) => r.test(o.name)) || (def.materials || []).includes(firstMaterial(o)))) meshes.push(o); });
      if (!meshes.length) continue;
      let y0 = Infinity, y1 = -Infinity;
      for (const m of meshes) {
        const pos = m.geometry.attributes.position, idx = m.geometry.index;
        for (let i = 0; idx && i < idx.count; i += 7) { p.fromBufferAttribute(pos, idx.getX(i)).applyMatrix4(m.matrixWorld).applyMatrix4(inv); y0 = Math.min(y0, p.y); y1 = Math.max(y1, p.y); }
      }
      // a material shared with an earlier piece is copied, so a wipe on one piece cannot clip the other
      const materials = [];
      for (const m of meshes) {
        const own = (Array.isArray(m.material) ? m.material : [m.material]).map((x) => { const c = taken.has(x) ? x.clone() : x; taken.add(x); c.clipping = true; c.clipShadows = true; return c; });
        m.material = Array.isArray(m.material) ? own : own[0];
        materials.push(...own);
      }
      this.pieces[id] = { id, def, meshes, materials, on: true, shown: 1, goal: 1, y0: y0 - 0.02, y1: y1 + 0.02, plane: new THREE.Plane(new THREE.Vector3(0, def.wipe === 'up' ? 1 : -1, 0), 0) };
    }
    // springs
    this.springs = {};
    for (const [id, re] of Object.entries(SPRING_TABLE)) {
      const joints = [...(vrm.springBoneManager?.joints || [])].filter((j) => re.test(j.bone.name));
      this.springs[id] = { joints, base: joints.map((j) => ({ stiffness: j.settings.stiffness, drag: j.settings.dragForce, gravity: j.settings.gravityPower })), set: { stiffness: 1, drag: 1, gravity: 0 } };
    }
    this.hideSkin = false; this.cover = null;
    this.floor = { y: 0 };
  }

  /** the thigh strap is part of the boot-leather mesh in the file; give it a mesh of its own */
  _splitStrap() {
    let leather = null;
    this.vrm.scene.traverse((o) => { if (o.isSkinnedMesh && o.name === 'Yuri_Boot_leather_mesh') leather = o; });
    if (!leather) return;
    const g = leather.geometry, pos = g.attributes.position, idx = g.index, cut = this.rig.rp.leftLowerLeg.y + 0.08;
    const inv = new THREE.Matrix4().copy(this.vrm.scene.matrixWorld).invert().multiply(leather.matrixWorld), p = new THREE.Vector3();
    const boots = [], strap = [];
    for (let i = 0; i < idx.count; i += 3) {
      const a = idx.getX(i), b = idx.getX(i + 1), c = idx.getX(i + 2);
      (p.fromBufferAttribute(pos, a).applyMatrix4(inv).y > cut ? strap : boots).push(a, b, c);
    }
    if (!strap.length || !boots.length) return;
    const sub = (list) => { const n = new THREE.BufferGeometry(); for (const [k, a] of Object.entries(g.attributes)) n.setAttribute(k, a); n.setIndex(list); for (const gr of g.groups) n.addGroup(gr.start, gr.count, gr.materialIndex); return n; };
    const mesh = new THREE.SkinnedMesh(sub(strap), leather.material);
    mesh.name = 'Yuri_Boot_leather_mesh_strap';
    mesh.bind(leather.skeleton, leather.bindMatrix);
    mesh.castShadow = leather.castShadow; mesh.receiveShadow = leather.receiveShadow; mesh.frustumCulled = false; mesh.renderOrder = leather.renderOrder;
    mesh.userData.scanSkip = true;                  // its vertex buffer still holds the boots; the walk rig must not measure them here
    leather.parent.add(mesh);
    leather.geometry = sub(boots);
  }

  list() { return Object.values(this.pieces).map((p) => ({ id: p.id, label: p.def.label, on: p.on })); }
  isOn(id) { return !!this.pieces[id]?.on; }
  /** show or hide a piece. animate: wipe it on / off over `seconds`; otherwise at once. */
  set(id, on, { animate = true, seconds = 0.7 } = {}) {
    const P = this.pieces[id];
    if (!P || P.on === on) return false;
    P.on = on; P.goal = on ? 1 : 0; P.speed = 1 / Math.max(0.05, seconds);
    if (!animate) P.shown = P.goal;
    if (on) for (const m of P.meshes) m.visible = true;
    if (!on && P.def.covers) this._applySkin();     // the skin under it comes back before the cloth goes
    this._clip(P);
    if (!animate) this._settled(P);
    return true;
  }
  _clip(P) {
    const moving = P.shown > 0.001 && P.shown < 0.999;
    // 'up': the piece leaves upwards (what is still shown is above the line); 'down': it leaves downwards
    const h = P.def.wipe === 'up' ? P.y1 - (P.y1 - P.y0) * smooth(P.shown) : P.y0 + (P.y1 - P.y0) * smooth(P.shown);
    P.plane.constant = (P.def.wipe === 'up' ? -1 : 1) * (h + this.floor.y);
    for (const m of P.materials) { const want = moving ? 1 : 0; if ((m.clippingPlanes ? m.clippingPlanes.length : 0) !== want) { m.clippingPlanes = moving ? [P.plane] : []; m.needsUpdate = true; } }
  }
  _settled(P) {
    for (const m of P.meshes) { m.visible = P.on; if (P.def.floor) m.userData.scanSkip = !P.on; }
    if (P.def.floor) { this.rig.refit(); }           // without boots she stands on her own soles
    if (P.def.covers) this._applySkin();
    if (this.onChange) this.onChange(P.id, P.on);
  }
  /** call every frame; worldY: height of the model's origin in the scene (for the wipe line) */
  update(dt, worldY = 0) {
    this.floor.y = worldY - (this.rig.floorY - this.rig.groundY - this.rig.lift);
    for (const P of Object.values(this.pieces)) {
      if (P.shown === P.goal) continue;
      const d = dt * (P.speed || 1.4);
      P.shown = P.goal > P.shown ? Math.min(P.goal, P.shown + d) : Math.max(P.goal, P.shown - d);
      this._clip(P);
      if (P.shown === P.goal) this._settled(P);
    }
    if (this.rig.lift) { this.rig.lift *= Math.exp(-dt * 6); if (Math.abs(this.rig.lift) < 1e-5) this.rig.lift = 0; }
  }
  /** piece ids that are off, and the material names only those pieces use (a world scene hides parts by material) */
  state() {
    const off = Object.values(this.pieces).filter((P) => !P.on), worn = new Set();
    for (const P of Object.values(this.pieces)) if (P.on) for (const m of P.meshes) worn.add(firstMaterial(m));
    const hide = new Set();
    for (const P of off) for (const m of P.meshes) { const name = firstMaterial(m); if (name && !worn.has(name)) hide.add(name); }
    return { off: off.map((P) => P.id), hide: [...hide], hideSkin: this.hideSkin };
  }
  get changing() { return Object.values(this.pieces).some((P) => P.shown !== P.goal); }

  // ------------------------------------------------------------------ skin under clothing
  /** true: skin that lies under a garment she is wearing is not drawn (nothing can poke through the cloth; from some
   *  angles you can see into an opening). false: the whole body is drawn, as the model is built. */
  setHideSkin(on) { this.hideSkin = !!on; this._applySkin(); }
  _coverMap() {
    let skin = null;
    this.vrm.scene.traverse((o) => { if (!skin && o.isSkinnedMesh && o.geometry.index && /Body_00_SKIN/.test(firstMaterial(o))) skin = o; });
    if (!skin) return (this.cover = { skin: null });
    const g = skin.geometry, pos = g.attributes.position, nor = g.attributes.normal, full = g.index.array.slice(), nv = pos.count, nt = full.length / 3;
    const P = new Float32Array(nv * 3), N = new Float32Array(nv * 3), v = new THREE.Vector3(), nm = new THREE.Matrix3().getNormalMatrix(skin.matrixWorld);
    for (let i = 0; i < nv; i++) { v.fromBufferAttribute(pos, i).applyMatrix4(skin.matrixWorld).toArray(P, i * 3); v.fromBufferAttribute(nor, i).applyMatrix3(nm).normalize().toArray(N, i * 3); }
    // vertices at the same place are one point of the surface (the file splits them along texture seams)
    const key = new Map(), id = new Int32Array(nv);
    for (let i = 0; i < nv; i++) { const k = `${Math.round(P[i * 3] * 2e4)},${Math.round(P[i * 3 + 1] * 2e4)},${Math.round(P[i * 3 + 2] * 2e4)}`; if (!key.has(k)) key.set(k, key.size); id[i] = key.get(k); }
    const edges = [];
    for (let t = 0; t < nt; t++) for (let e = 0; e < 3; e++) { const a = full[t * 3 + e], b = full[t * 3 + (e + 1) % 3]; edges.push(id[a], id[b], Math.hypot(P[a * 3] - P[b * 3], P[a * 3 + 1] - P[b * 3 + 1], P[a * 3 + 2] - P[b * 3 + 2])); }
    const hidden = {};
    for (const piece of Object.values(this.pieces)) {
      const name = piece.def.covers;
      if (!name || hidden[name]) continue;
      const [reach, margin] = COVER[name] || (piece.def.floor ? COVER.boots : COVER.default);
      // the garment's vertices in a grid
      const CELL = 0.012, grid = new Map(), R2 = 0.0088 ** 2;
      for (const m of piece.meshes) {
        const gp = m.geometry.attributes.position, used = new Set(m.geometry.index ? m.geometry.index.array : []);
        for (const i of used) { v.fromBufferAttribute(gp, i).applyMatrix4(m.matrixWorld); const k = `${Math.floor(v.x / CELL)},${Math.floor(v.y / CELL)},${Math.floor(v.z / CELL)}`; let c = grid.get(k); if (!c) grid.set(k, c = []); c.push(v.x, v.y, v.z); }
      }
      const near = (x, y, z) => {
        const cx = Math.floor(x / CELL), cy = Math.floor(y / CELL), cz = Math.floor(z / CELL);
        for (let a = cx - 1; a <= cx + 1; a++) for (let b = cy - 1; b <= cy + 1; b++) for (let c = cz - 1; c <= cz + 1; c++) {
          const cell = grid.get(`${a},${b},${c}`); if (!cell) continue;
          for (let i = 0; i < cell.length; i += 3) if ((cell[i] - x) ** 2 + (cell[i + 1] - y) ** 2 + (cell[i + 2] - z) ** 2 < R2) return true;
        }
        return false;
      };
      // a point of skin is covered when the garment lies just outside it, along its normal
      const dist = new Float32Array(key.size).fill(Infinity), steps = Math.round(reach / 0.008);
      for (let i = 0; i < nv; i++) {
        let covered = false;
        for (let s = 0; s <= steps && !covered; s++) covered = near(P[i * 3] + N[i * 3] * s * 0.008, P[i * 3 + 1] + N[i * 3 + 1] * s * 0.008, P[i * 3 + 2] + N[i * 3 + 2] * s * 0.008);
        if (!covered) dist[id[i]] = 0;
      }
      // keep a rim of skin inside every edge of the garment: distance along the surface from the nearest bare point
      for (let pass = 0, changed = true; changed && pass < 60; pass++) {
        changed = false;
        for (let e = 0; e < edges.length; e += 3) {
          const a = edges[e], b = edges[e + 1], w = edges[e + 2];
          if (dist[a] + w < dist[b] - 1e-6) { dist[b] = dist[a] + w; changed = true; }
          if (dist[b] + w < dist[a] - 1e-6) { dist[a] = dist[b] + w; changed = true; }
        }
      }
      const tri = new Uint8Array(nt);
      let n = 0;
      for (let t = 0; t < nt; t++) if (dist[id[full[t * 3]]] > margin && dist[id[full[t * 3 + 1]]] > margin && dist[id[full[t * 3 + 2]]] > margin) { tri[t] = 1; n++; }
      hidden[name] = { tri, count: n };
    }
    return (this.cover = { skin, full, hidden, triangles: nt });
  }
  _applySkin() {
    if (!this.hideSkin && !this.cover) return;      // never asked for: leave the mesh alone
    const C = this.cover || this._coverMap();
    if (!C.skin) return;
    const active = this.hideSkin ? Object.values(this.pieces).filter((P) => P.def.covers && P.on && P.shown >= 0.999 && C.hidden[P.def.covers]).map((P) => C.hidden[P.def.covers].tri) : [];
    let index = C.full, drawn = C.triangles;
    if (active.length) {
      const keep = [];
      for (let t = 0; t < C.triangles; t++) if (!active.some((a) => a[t])) keep.push(C.full[t * 3], C.full[t * 3 + 1], C.full[t * 3 + 2]);
      index = keep; drawn = keep.length / 3;
    }
    C.skin.geometry.setIndex(Array.from(index));
    this.skinDrawn = drawn;
  }
  /** numbers for the panel / tests */
  skinReport() { const C = this.cover || this._coverMap(); return { triangles: C.triangles, hiddenBy: Object.fromEntries(Object.entries(C.hidden || {}).map(([k, v]) => [k, v.count])), drawn: this.skinDrawn ?? C.triangles }; }

  // ------------------------------------------------------------------ physics (spring bones)
  /** group: 'bust' | 'hair' | 'tail' | 'ears'. stiffness / drag: multiples of the model's own value; gravity: added pull (0..1) */
  setSpring(group, values) {
    const S = this.springs[group];
    if (!S) return;
    Object.assign(S.set, values);
    S.joints.forEach((j, i) => {
      const b = S.base[i];
      j.settings.stiffness = Math.max(0, b.stiffness * S.set.stiffness);
      j.settings.dragForce = clamp(b.drag * S.set.drag, 0, 1);
      if (group !== 'tail') j.settings.gravityPower = Math.max(0, b.gravity + S.set.gravity);      // the tail's pull is animated (wagging)
    });
  }
  springInfo(group) { const S = this.springs[group]; return S && S.joints.length ? { joints: S.joints.length, ...S.base[0], set: { ...S.set } } : null; }
}
