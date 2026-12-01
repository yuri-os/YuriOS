/**
 * The character studio: one character of the project on a stage, with everything about it to edit
 * and save: look, springs, outfit, custom animations, companion settings, versions. The panel on
 * the right also plays the part of the AI side, through the same commands a real host would send.
 */
import { VRMLoaderPlugin, VRMUtils, type VRM } from '@pixiv/three-vrm';
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { CLIP_BONES, EMOTIONS, FACE_SHAPES, LOOK_CONTROLS, LOOK_PRESETS, MockBrain, PERSONALITIES, Performer, REACTIONS, boneDegrees } from '@yuri3d/adapter-companion';
import type { AssetManifest, Character, CharacterAnimation, CharacterSummary, CompanionCommand, DeletedCharacter } from '@yuri3d/schema';
import { duplicateAnimation, keyAt, newAnimation, setBone, setDuration, setFace, setKeyTime, setPose, withKey, withoutKey } from './animation-model.ts';
import { StudioApi } from './api.ts';
import { createStage } from './stage.ts';
import { createVoice } from './voice.ts';

type Input = HTMLInputElement;
const $ = (id: string) => document.getElementById(id) as Input;
const clamp = THREE.MathUtils.clamp;
const make = <K extends keyof HTMLElementTagNameMap>(tag: K, props: Partial<HTMLElementTagNameMap[K]> = {}, ...kids: (Node | string)[]) => {
  const element = document.createElement(tag);
  Object.assign(element, props);
  element.append(...kids);
  return element;
};
const option = (select: HTMLElement, value: string, label: string) => select.append(make('option', { value, textContent: label }));
const title = (text: string) => text[0]!.toUpperCase() + text.slice(1);
const status = (text: string) => { $('status').textContent = text; };

interface RigLike {
  forward: THREE.Vector3; F: THREE.Vector3; U: THREE.Vector3; L: THREE.Vector3;
  rp: Record<string, THREE.Vector3>;
  contacts: { left: unknown; right: unknown };
  stride(speed: number): number;
}

const params = new URLSearchParams(location.search);
const token = params.get('token');
if (!token) throw new Error('Open this page with the studio URL the preview server printed. It carries the token the server asks for.');
const api = new StudioApi(token);
const stage = createStage();
const { renderer, scene, camera, controls, walker, sharedScreen } = stage;

let vrm: VRM | null = null;
let performer: Performer | null = null;
let rig: RigLike | null = null;
let brain: MockBrain | null = null;
/** The character as it was loaded, and as it would be saved now. */
let loaded: Character | null = null;
let savedJson = '';
let summaries: CharacterSummary[] = [];
let deletedList: DeletedCharacter[] = [];
let manifest: AssetManifest | null = null;
let animations: CharacterAnimation[] = [];
let startAffection = 50;
let baseYaw = 0;
const state = { walking: false, mode: 'idle', follow: false, amount: 0, dist: 0, phase: 0, speed: 1, actualSpeed: 0, paused: false, view: 'talk', turnRate: 0 };
const pointer = new THREE.Vector2();
renderer.domElement.addEventListener('pointermove', (e) => { pointer.set(e.clientX / innerWidth * 2 - 1, e.clientY / innerHeight * 2 - 1); });
renderer.domElement.addEventListener('pointerleave', () => pointer.set(0, 0));
const screenPos = new THREE.Vector3();                               // where the shared screen is, in the model's own space

// ---------------------------------------------------------------- log, voice
const logBox = $('log');
function log(kind: string, text: string | number) {
  const row = document.createElement('div');
  if (kind === 'user' || kind === 'yuri') row.append(make('b', { textContent: kind === 'user' ? 'You: ' : `${loaded?.name ?? 'She'}: ` }), String(text));
  else row.append(make('i', { textContent: kind === 'affection' ? `· affection ${Math.round(Number(text))}` : '· ' + text }));
  logBox.append(row);
  while (logBox.children.length > 80) logBox.firstChild!.remove();
  logBox.scrollTop = logBox.scrollHeight;
}
const voice = createVoice({ companion: () => performer?.companion ?? null, random: stage.rnd, log });
window.addEventListener('pointerdown', voice.ensureAudio, true);     // browsers only start sound after a click or key press
window.addEventListener('keydown', voice.ensureAudio, true);

function applyScreen() {
  if (!performer) return;
  const on = $('screen').checked;
  sharedScreen.visible = on;
  performer.companion.setContext({ screen: on ? { position: screenPos } : null });
}

// ---------------------------------------------------------------- placing her, and the camera
const pos = new THREE.Vector3(), tan = new THREE.Vector3(0, 0, 1), prev = new THREE.Vector3();
function place(dt = 1) {
  prev.copy(walker.position);
  if (state.mode !== 'room') {
    state.turnRate = 0;
    walker.position.set(0, 0, 0); walker.rotation.y = -baseYaw; tan.set(0, 0, 1); walker.updateMatrixWorld(true); return;
  }
  const u = ((state.dist % stage.pathLength) + stage.pathLength) % stage.pathLength / stage.pathLength;
  stage.path.getPointAt(u, pos);
  stage.path.getTangentAt(u, tan);
  walker.position.copy(pos);
  const target = Math.atan2(tan.x, tan.z) - baseYaw;
  const angle = Math.atan2(Math.sin(target - walker.rotation.y), Math.cos(target - walker.rotation.y));
  const change = angle * (1 - Math.exp(-dt * 9));
  state.turnRate = dt > 0 ? change / dt : 0; walker.rotation.y += change;
  walker.updateMatrixWorld(true);
}
// view: [height looked at as a share of her eye height, distance, angle round her, camera lift]
const VIEW: Record<string, [number, number, number, number]> = { front: [0.57, 3.3, 0, 0.08], quarter: [0.57, 3.3, 0.55, 0.08], back: [0.57, 3.3, Math.PI, 0.08], face: [0.99, 0.8, 0, 0.01], talk: [0.79, 2.15, 0, 0.05] };
let eyeHeight = 1.48;
const UP = new THREE.Vector3(0, 1, 0);
function viewGoal(name: string, target: THREE.Vector3, position: THREE.Vector3) {
  const [height, distance, angle, lift] = VIEW[name]!;
  target.copy(walker.position); target.y += height * eyeHeight;
  position.copy(tan).setY(0).normalize().applyAxisAngle(UP, angle).multiplyScalar(distance * eyeHeight / 1.48).add(target); position.y += lift;
}
const views: Record<string, () => void> = {
  room: () => { state.follow = false; controls.target.set(0, 1.0, 0); camera.position.set(0.5, 2.0, 8.2); },
};
function setView(name: string) {
  state.view = name;
  if (views[name]) views[name]();
  else { state.follow = true; viewGoal(name, controls.target, camera.position); }
  $('follow').classList.toggle('on', state.follow);
}
function setMode(mode: string) {
  const relocate = (state.mode === 'room') !== (mode === 'room');
  state.mode = mode; state.walking = mode !== 'idle'; state.follow = mode === 'room';
  stage.room.visible = mode === 'room'; stage.studio.visible = !stage.room.visible; stage.lamp.visible = stage.room.visible;
  if (relocate) { state.dist = 0; state.amount = 0; state.actualSpeed = 0; state.phase = 0; if (rig) rig.contacts.left = rig.contacts.right = null; }
  place(); if (relocate) vrm?.springBoneManager?.reset();
  for (const b of document.querySelectorAll<HTMLElement>('[data-mode]')) b.classList.toggle('on', b.dataset['mode'] === mode);
  if (mode === 'room') { state.view = 'room'; views['room']!(); } else setView(mode === 'walk' ? 'front' : 'talk');
  $('follow').classList.toggle('on', state.follow);
}
for (const b of document.querySelectorAll<HTMLElement>('[data-mode]')) b.onclick = () => setMode(b.dataset['mode']!);
for (const b of document.querySelectorAll<HTMLElement>('[data-view]')) b.onclick = () => setView(b.dataset['view']!);
$('pause').onclick = () => { state.paused = !state.paused; $('pause').textContent = state.paused ? 'Resume' : 'Pause'; $('pause').setAttribute('aria-pressed', String(state.paused)); };
$('follow').onclick = () => { state.follow = !state.follow; $('follow').classList.toggle('on', state.follow); };
const showSpeed = () => { state.speed = +$('speed').value; $('speedv').textContent = state.speed.toFixed(2) + ' m/s'; };
$('speed').oninput = showSpeed; showSpeed();
controls.addEventListener('start', () => { state.view = 'free'; });

// ---------------------------------------------------------------- the character as it would be saved
function currentCharacter(): Character {
  const from = loaded!, now = performer!.definition();
  const { notes: _notes, physics: _physics, outfit: _outfit, animations: _animations, look: _look, companion: _companion, ...rest } = from;
  const outfit = { ...(from.outfit?.pieces ? { pieces: from.outfit.pieces } : {}), ...now.outfit };
  const notes = $('notes').value.trim();
  return {
    ...rest,
    name: $('name').value.trim() || from.name,
    ...(notes ? { notes } : {}),
    look: now.look!,
    ...(Object.keys(now.physics ?? {}).length ? { physics: now.physics! } : {}),
    ...(Object.keys(outfit).length ? { outfit } : {}),
    companion: { ...from.companion, personality: now.companion!.personality!, affection: startAffection },
    ...(animations.length ? { animations } : {}),
  };
}
const isDirty = () => !!performer && JSON.stringify(currentCharacter()) !== savedJson;
function showDirty() {
  $('dirty').textContent = isDirty() ? 'Changes not saved yet' : '';
}
/** Runs a library action, and says what went wrong in the page instead of failing silently. */
async function attempt(what: string, run: () => Promise<void>) {
  try {
    await run();
  } catch (error) {
    status(`${what} did not work: ${(error as Error).message}`);
  }
}
const open = (id: string) => { const next = new URLSearchParams(location.search); next.set('character', id); location.search = next.toString(); };

// ---------------------------------------------------------------- library panel
function showLibrary() {
  const select = $('character');
  select.replaceChildren();
  for (const entry of summaries) option(select, entry.id, `${entry.name}${entry.usedBy.length ? ` (in ${entry.usedBy.join(', ')})` : ''}`);
  if (loaded) select.value = loaded.id;
  const assets = $('newasset');
  assets.replaceChildren();
  for (const asset of manifest?.assets ?? []) if (asset.kind === 'vrm') option(assets, asset.id, (asset as { label?: string }).label ?? asset.id);
  const mine = summaries.find((entry) => entry.id === loaded?.id);
  const rows = (mine?.versions ?? []).slice().reverse().map((saved) => make('div', { className: saved.version === loaded?.version ? 'now' : '' },
    make('span', { textContent: `v${saved.version} · ${saved.saved.slice(0, 10)}${saved.note ? ` · ${saved.note}` : ''}`, title: `Model ${saved.asset}` }),
    make('span', {},
      make('button', { textContent: 'Restore', title: 'Makes this version the working copy again', onclick: () => void attempt('Restoring', async () => {
        if (isDirty()) { status('Save or revert your changes before restoring a version'); return; }
        await api.restoreVersion(loaded!.id, saved.version); open(loaded!.id);
      }) }),
      make('button', { textContent: '×', title: 'Deletes this saved version', onclick: () => void attempt('Deleting the version', async () => { await api.deleteVersion(loaded!.id, saved.version); await refreshLibrary(); }) }))));
  $('versions').replaceChildren(...(rows.length ? rows : [make('div', {}, make('span', { textContent: 'No saved versions yet' }))]));
  $('deleted').replaceChildren(...deletedList.map((gone) => make('div', { className: 'row small' },
    make('span', { className: 'note', textContent: `Deleted: ${gone.name}` }),
    make('button', { textContent: 'Put back', onclick: () => void attempt('Putting it back', async () => { await api.restore(gone.entry); open(gone.id); }) }))));
  if (loaded && mine) {
    const asset = manifest?.assets.find((entry) => entry.id === loaded!.model.asset);
    const info = asset?.character;
    $('modelinfo').replaceChildren(
      make('div', {}, 'Model: ', make('b', { textContent: loaded.model.asset })),
      make('div', {}, 'Working on version ', make('b', { textContent: loaded.version ? String(loaded.version) : 'none saved yet' }), loaded.parent ? ` · cloned from ${loaded.parent.id} v${loaded.parent.version}` : ''),
      ...(info ? [make('div', {}, `VRM ${info.vrmVersion} · ${info.height.toFixed(2)} m · ${info.triangles.toLocaleString()} triangles`)] : []),
      ...(asset?.license ? [make('div', {}, `Licence: ${asset.license.name}`)] : []));
  }
}
async function refreshLibrary() {
  const answer = await api.list();
  summaries = answer.characters; deletedList = answer.deleted;
  manifest = await api.manifest();
  showLibrary();
}
function wireLibrary() {
  $('character').onchange = () => {
    if (isDirty()) { status('Save or revert your changes before opening another character'); $('character').value = loaded!.id; return; }
    open($('character').value);
  };
  for (const id of ['name', 'notes']) $(id).oninput = showDirty;
  const save = async () => { loaded = await api.save(currentCharacter()); savedJson = JSON.stringify(currentCharacter()); $('charname').textContent = loaded.name; showDirty(); };
  $('save').onclick = () => void attempt('Saving', async () => { await save(); await refreshLibrary(); status(`Saved ${loaded!.name}`); });
  $('revert').onclick = () => open(loaded!.id);
  $('saveversion').onclick = () => void attempt('Saving the version', async () => {
    await save();
    const saved = await api.saveVersion(loaded!.id, $('versionnote').value);
    loaded = saved.character; savedJson = JSON.stringify(currentCharacter()); $('versionnote').value = '';
    await refreshLibrary(); showDirty(); status(`Saved version ${saved.version}`);
  });
  const newName = () => { const name = $('newname').value.trim(); if (!name) status('Type a name for the new character first'); return name; };
  $('clone').onclick = () => void attempt('Cloning', async () => {
    const name = newName(); if (!name) return;
    if (isDirty()) { status('Save or revert your changes first, so the clone is of what you see'); return; }
    open((await api.clone(loaded!.id, name)).id);
  });
  $('create').onclick = () => void attempt('Creating', async () => { const name = newName(); if (name) open((await api.create(name, $('newasset').value)).id); });
  let armed = 0;
  $('delete').onclick = () => void attempt('Deleting', async () => {
    if (Date.now() > armed) { armed = Date.now() + 4000; $('delete').textContent = 'Click again to delete'; setTimeout(() => { $('delete').textContent = 'Delete this one'; }, 4000); return; }
    await api.remove(loaded!.id);
    const next = new URLSearchParams(location.search); next.delete('character'); location.search = next.toString();
  });
  let fileFor: 'new' | 'replace' = 'new';
  $('importnew').onclick = () => { if (newName()) { fileFor = 'new'; $('vrmfile').click(); } };
  $('replacemodel').onclick = () => { if (isDirty()) { status('Save or revert your changes before replacing the model'); return; } fileFor = 'replace'; $('vrmfile').click(); };
  $('vrmfile').onchange = () => void attempt('Importing the model', async () => {
    const file = $('vrmfile').files?.[0];
    $('vrmfile').value = '';
    if (!file) return;
    status(`Importing ${file.name}…`);
    if (fileFor === 'new') { const asset = await api.importModel(file); open((await api.create($('newname').value.trim(), asset.id)).id); return; }
    // The model becomes a new asset, so the versions saved before it still open with the model they had.
    const next = (summaries.find((entry) => entry.id === loaded!.id)?.versions.at(-1)?.version ?? 0) + 1;
    const asset = await api.importModel(file, `vrm.${loaded!.id}-v${next}`);
    const before = loaded!.model.asset;
    await api.save({ ...loaded!, model: { asset: asset.id } });
    await api.saveVersion(loaded!.id, `Model changed from ${before} to ${asset.id} (${file.name})`);
    open(loaded!.id);
  });
}

// ---------------------------------------------------------------- right panel: the mock AI side
const LINES = ['Hi! I was just thinking about you. How was your day?', 'Okay, so here is my plan: first we eat, then we watch a movie. What do you think?',
  'My big blue bubble pops, of very fine fluff. Mama! Peter Piper picked a peck of pickled peppers.', 'Honestly? I really like it when you talk to me like this.'];
const quality = { mode: 'auto', level: 2, slow: 0, good: 0, raises: 0 };
function setQuality(level: number) {
  quality.level = level;
  if (performer) { performer.companion.quality = level; performer.physicsEvery = level === 2 ? 1 : level === 1 ? 2 : 3; performer.look.post = level > 0; }
  renderer.setPixelRatio(level === 2 ? stage.pixelRatio : level === 1 ? Math.min(stage.pixelRatio, 1.5) : 1);
  stage.lights.sun.castShadow = level > 0;
}
function emotionVector() {
  const v: Record<string, number> = {}, a = $('emotion').value, b = $('emotion2').value;
  if (a && a !== 'neutral') v[a] = +$('emotionw').value;
  if (b && b !== a) v[b] = +$('emotion2w').value;
  return v;
}
function showState() {
  const yuri = performer!.companion;
  $('activity').textContent = yuri.activity;
  for (const b of document.querySelectorAll<HTMLElement>('[data-state]')) b.classList.toggle('on', b.dataset['state'] === yuri.state);
}
const say = (text: string, emotion?: Record<string, number>, after = 'idle') => voice.say(text, emotion, after);

const lookUI: Record<string, { input: Input; val: HTMLElement | null; row: HTMLElement }> = {};
function syncLook() {
  const look = performer!.look, S = look.S as Record<string, string | number | boolean>;
  for (const c of LOOK_CONTROLS as { key?: string; check?: boolean; step?: number; mode?: string }[]) {
    if (!c.key) continue;
    const u = lookUI[c.key]!, v = S[c.key]!;
    if (c.check) u.input.checked = v as boolean; else u.input.value = String(v);
    if (u.val) u.val.textContent = (v as number).toFixed((c.step ?? 0.01) >= 1 ? 0 : 2);
    u.row.style.display = c.mode && c.mode !== S['skinMode'] ? 'none' : '';
  }
  $('lookpreset').value = performer!.lookPreset;
  showDirty();
}
const springUI: { group: string; key: 'stiffness' | 'drag' | 'gravity'; input: Input; val: HTMLElement }[] = [];
function syncSprings() {
  for (const u of springUI) {
    const set = performer!.wardrobe.springInfo(u.group)!.set as Record<string, number>;
    u.input.value = String(set[u.key]);
    u.val.textContent = u.key === 'gravity' ? set[u.key]!.toFixed(2) : '×' + set[u.key]!.toFixed(2);
  }
}
function syncOutfit() {
  for (const box of document.querySelectorAll<Input>('#pieces input')) box.checked = performer!.wardrobe.isOn(box.dataset['piece']);
  $('hideskin').checked = performer!.wardrobe.hideSkin;
}

function wire() {
  const p = performer!, yuri = p.companion, wardrobe = p.wardrobe, look = p.look;
  // conversation
  const send = () => { const box = $('usertext'), text = box.value.trim(); if (!text) return; box.value = ''; voice.ensureAudio(); brain!.hear(text); };
  $('usertext').oninput = () => brain!.userTyping();                 // typing stands in for the user talking: she listens
  $('usertext').onkeydown = (e) => { if (e.key === 'Enter') send(); };
  $('send').onclick = send;
  let line = 0;
  const speakBox = () => { const text = $('yuritext').value.trim() || LINES[line++ % LINES.length]!; log('yuri', text); void say(text, emotionVector()); };
  $('yuritext').onkeydown = (e) => { if (e.key === 'Enter') speakBox(); };
  $('speak').onclick = speakBox;
  $('interrupt').onclick = () => { if (yuri.state === 'speaking') { log('note', 'you cut in'); brain!.userTyping(); } };
  $('demo').onclick = () => { const on = !brain!.demo.on; brain!.startDemo(on); $('demo').textContent = on ? 'Stop the demo' : 'Play demo conversation'; $('demo').classList.toggle('on', on); };
  $('audiopick').onclick = () => $('audiofile').click();
  $('audiofile').onchange = () => { const file = $('audiofile').files?.[0]; if (file) void voice.playFile(file, emotionVector()); $('audiofile').value = ''; };
  yuri.on('speechend', ({ interrupted }: { interrupted: boolean }) => voice.onSpeechEnd(interrupted));
  yuri.on('vocal', ({ timeline }: { timeline: unknown }) => voice.vocal(timeline));
  yuri.on('reactionstart', ({ name }: { name: string }) => log('note', 'reaction: ' + name));
  yuri.on('milestone', ({ affection, reaction }: { affection: number; reaction: string }) => log('note', `affection reached ${affection}: ${reaction}`));

  // state, emotion, affection, personality
  for (const b of document.querySelectorAll<HTMLElement>('[data-state]')) b.onclick = () => {
    const next = b.dataset['state']!;
    if (next === 'speaking') speakBox(); else if (yuri.state === 'speaking') yuri.stopSpeaking(next); else yuri.setState(next);
  };
  yuri.on('state', showState); showState();
  const names = Object.keys(EMOTIONS);
  for (const n of names) option($('emotion'), n, title(n));
  option($('emotion2'), '', 'Nothing');
  for (const n of names) if (n !== 'neutral') option($('emotion2'), n, title(n));
  const showEmotion = () => { $('emotionwv').textContent = (+$('emotionw').value).toFixed(2); $('emotion2wv').textContent = (+$('emotion2w').value).toFixed(2); };
  const applyEmotion = () => { showEmotion(); yuri.setEmotion(emotionVector()); };
  for (const id of ['emotion', 'emotion2']) $(id).onchange = applyEmotion;
  for (const id of ['emotionw', 'emotion2w']) $(id).oninput = applyEmotion;
  $('emotion').value = 'neutral'; $('emotion2').value = ''; showEmotion();
  yuri.on('emotion', ({ emotion }: { emotion: Record<string, number> }) => {     // the AI side changed her mood: show it on the controls
    const top = Object.entries(emotion).sort((a, b) => b[1] - a[1]);
    $('emotion').value = top[0] ? top[0][0] : 'neutral'; if (top[0]) $('emotionw').value = String(top[0][1]);
    $('emotion2').value = top[1] ? top[1][0] : ''; if (top[1]) $('emotion2w').value = String(top[1][1]);
    showEmotion();
  });
  $('affection').value = String(startAffection);
  $('affection').oninput = () => { startAffection = +$('affection').value; yuri.setAffection(startAffection, { celebrate: true }); $('affectionv').textContent = String(Math.round(yuri.affection)); showDirty(); };
  $('affectionv').textContent = String(Math.round(yuri.affection));
  for (const [id, P] of Object.entries(PERSONALITIES as Record<string, { label?: string }>)) option($('personality'), id, P.label || title(id));
  $('personality').value = yuri.personality ?? 'playful';
  $('personality').onchange = () => { yuri.setPersonality($('personality').value); showDirty(); };

  // reactions
  for (const name of Object.keys(REACTIONS)) $('reactions').append(make('button', { textContent: title(name), onclick: () => void yuri.react(name) }));

  // context
  $('music').onchange = () => { voice.ensureAudio(); voice.applyMusic(); };
  $('bpm').oninput = voice.applyMusic; $('musicenergy').oninput = voice.applyMusic; $('beat').onchange = voice.applyMusic;
  voice.applyMusic();
  $('screen').onchange = applyScreen;
  $('gaze').onchange = () => yuri.setContext({ camera: $('gaze').checked });
  yuri.setContext({ camera: $('gaze').checked });
  $('userexp').onchange = () => yuri.userExpression($('userexp').value);

  // outfit: whatever pieces this model has
  for (const piece of wardrobe.list()) {
    const box = make('input', { type: 'checkbox', checked: piece.on });
    box.dataset['piece'] = piece.id;
    box.onchange = () => { wardrobe.set(piece.id, box.checked); showDirty(); };
    $('pieces').append(make('label', { className: 'check' }, box, ' ' + piece.label));
  }
  if (!wardrobe.list().length) $('pieces').append(make('div', { className: 'note', textContent: 'This model has no parts that can be taken off.' }));
  wardrobe.onChange = (piece: string, on: boolean) => {
    log('note', `${piece} ${on ? 'on' : 'off'}`);
    if (piece !== 'tail' && piece !== 'ears' && !wardrobe.changing) void yuri.react('outfit');     // she notices the change
    showDirty();
  };
  $('hideskin').onchange = () => { wardrobe.setHideSkin($('hideskin').checked); const r = wardrobe.skinReport(); log('note', `skin triangles drawn: ${r.drawn} of ${r.triangles}`); showDirty(); };
  syncOutfit();

  // physics: one block per spring group this model has
  const SPRING_LABELS: Record<string, string> = { bust: 'Bust', hair: 'Hair', skirt: 'Skirt', sleeves: 'Sleeves', tail: 'Tail', ears: 'Ears' };
  for (const group of p.springGroups) {
    $('springs').append(make('div', { className: 'label', textContent: `${SPRING_LABELS[group] ?? title(group)} · ${wardrobe.springInfo(group)!.joints} joints` }));
    const slider = (key: 'stiffness' | 'drag' | 'gravity', label: string, min: number, max: number, step: number) => {
      const input = make('input', { type: 'range', min: String(min), max: String(max), step: String(step) }), val = make('span', { className: 'val' });
      input.oninput = () => { p.setSpring(group, { [key]: +input.value }); syncSprings(); showDirty(); };
      springUI.push({ group, key, input, val });
      return make('div', {}, make('label', {}, label + ' ', val), input);
    };
    $('springs').append(make('div', { className: 'pair' }, slider('stiffness', 'Firmness', 0.3, 4, 0.05), slider('drag', 'Damping', 0.2, 5, 0.05)));
    if (group !== 'tail') $('springs').append(slider('gravity', 'Weight', 0, 0.5, 0.01));     // the tail's pull is animated
  }
  if (!p.springGroups.length) $('springs').append(make('div', { className: 'note', textContent: 'This model has no spring bones the studio knows by name. Name its groups in the character file (companion.springGroups).' }));
  $('physreset').onclick = () => { for (const group of p.springGroups) p.setSpring(group, { stiffness: 1, drag: 1, gravity: 0 }); syncSprings(); showDirty(); };
  $('jolt').onclick = () => void yuri.react('bounce');
  syncSprings();

  // look: the controls are built from the table in the look module
  for (const c of LOOK_CONTROLS as { head?: string; key?: string; label?: string; options?: Record<string, string>; check?: boolean; color?: boolean; min?: number; max?: number; step?: number }[]) {
    if (c.head) { $('lookbox').append(make('div', { className: 'label', textContent: c.head })); continue; }
    let input: Input, val: HTMLElement | null = null, row: HTMLElement;
    if (c.options) { input = make('select') as unknown as Input; for (const [value, text] of Object.entries(c.options)) option(input, value, text); row = make('label', {}, c.label!, input); }
    else if (c.check || c.color) { input = make('input', { type: c.check ? 'checkbox' : 'color' }); row = make('label', { className: 'check' }, input, c.label!); }
    else { input = make('input', { type: 'range', min: String(c.min), max: String(c.max), step: String(c.step || 0.01) }); val = make('span', { className: 'val' }); row = make('label', {}, c.label!, val, input); }
    const changed = () => { look.set({ [c.key!]: c.check ? input.checked : c.options || c.color ? input.value : +input.value }); p.lookPreset = 'custom'; syncLook(); };
    if (c.options || c.check) input.onchange = changed; else input.oninput = changed;
    lookUI[c.key!] = { input, val, row };
    $('lookbox').append(row);
  }
  for (const [id, preset] of Object.entries(LOOK_PRESETS as Record<string, { label: string }>)) option($('lookpreset'), id, preset.label);
  option($('lookpreset'), 'custom', 'Custom');
  $('lookpreset').onchange = () => { const id = $('lookpreset').value; if (id in LOOK_PRESETS) { look.preset(id); p.lookPreset = id; } syncLook(); };
  $('lookreset').textContent = 'Back to the saved look';
  $('lookreset').onclick = () => { look.preset('original'); look.set(loaded!.look?.set ?? {}); p.lookPreset = loaded!.look?.preset ?? (Object.keys(loaded!.look?.set ?? {}).length ? 'custom' : 'original'); syncLook(); };
  $('lookcopy').onclick = () => { const text = JSON.stringify(look.changed()); log('note', 'look: ' + text); void navigator.clipboard?.writeText(text)?.catch(() => {}); };
  syncLook();

  // performance
  $('quality').onchange = () => { const v = $('quality').value; quality.mode = v === 'auto' ? 'auto' : 'fixed'; quality.slow = quality.good = quality.raises = 0; setQuality(v === 'auto' ? 2 : +v); };
  wireAnimations();
}

// ---------------------------------------------------------------- animations panel
const edit = { index: 0, key: 0, time: 0 };
const selected = () => animations[edit.index] ?? null;
function changeAnimation(next: CharacterAnimation | null, structure = false) {
  if (next) animations = animations.map((animation, i) => (i === edit.index ? next : animation));
  performer!.setAnimations(animations);
  showAnimations(structure);
  showDirty();
}
function showAnimations(structure = true) {
  const animation = selected();
  if (structure) {
    $('anim').replaceChildren();
    for (const [i, item] of animations.entries()) option($('anim'), String(i), item.name);
    $('anim').value = String(edit.index);
  }
  for (const id of ['animname', 'animdur', 'animfade', 'animloop', 'animadd', 'animedit', 'animtime', 'animcopy', 'animdel', 'animplay', 'animstop', 'keyadd', 'keydel', 'keycapture', 'keytime', 'keyease', 'bone', 'bonex', 'boney', 'bonez', 'boneclear', 'shape', 'shapew']) $(id).disabled = !animation;
  if (!animation) { $('animkeys').replaceChildren(make('span', { className: 'note', textContent: 'No animations yet. Press New.' })); $('bonesin').textContent = $('shapesin').textContent = ''; return; }
  edit.key = clamp(edit.key, 0, animation.keys.length - 1);
  edit.time = clamp(edit.time, 0, animation.duration);
  const key = animation.keys[edit.key]!;
  if (document.activeElement !== $('animname')) $('animname').value = animation.name;
  $('animdur').value = String(animation.duration); $('animdurv').textContent = animation.duration.toFixed(1) + ' s';
  $('animfade').value = String(animation.fade ?? 0.25); $('animfadev').textContent = (animation.fade ?? 0.25).toFixed(2) + ' s';
  $('animloop').checked = animation.loop ?? false; $('animadd').checked = animation.additive ?? true;
  for (const id of ['animtime', 'keytime']) $(id).max = String(animation.duration);
  $('animtime').value = String(edit.time); $('animtimev').textContent = edit.time.toFixed(2) + ' s';
  $('keytime').value = String(key.t); $('keytimev').textContent = key.t.toFixed(2) + ' s';
  $('keyease').value = key.ease ?? 'smooth';
  $('animkeys').replaceChildren(...animation.keys.map((item, i) => make('button', { textContent: item.t.toFixed(2), className: i === edit.key ? 'on' : '', onclick: () => { edit.key = i; edit.time = item.t; showAnimations(false); } })));
  const [x, y, z] = key.bones?.[$('bone').value] ?? [0, 0, 0];
  for (const [id, value] of [['bonex', x], ['boney', y], ['bonez', z]] as const) { $(id).value = String(value); $(id + 'v').textContent = value.toFixed(0) + '°'; }
  $('bonesin').textContent = `Bones in this key: ${Object.keys(key.bones ?? {}).join(', ') || 'none'}`;
  $('shapew').value = String(key.face?.[$('shape').value] ?? 0);
  $('shapesin').textContent = `Face in this key: ${Object.entries(key.face ?? {}).map(([shape, w]) => `${shape} ${w}`).join(', ') || 'nothing'}`;
}
function wireAnimations() {
  const p = performer!;
  for (const bone of CLIP_BONES) if (vrm!.humanoid.getNormalizedBoneNode(bone)) option($('bone'), bone, bone.replace(/([A-Z])/g, ' $1').toLowerCase());
  for (const shape of FACE_SHAPES) if (p.companion.face.names.includes(shape)) option($('shape'), shape, shape.replace('BRW_', 'Brows: ').replace('EYE_', 'Eyes: ').replace('MTH_', 'Mouth: '));
  const ids = () => animations.map((animation) => animation.id);
  $('anim').onchange = () => { edit.index = +$('anim').value; edit.key = 0; edit.time = 0; showAnimations(); };
  $('animnew').onclick = () => { animations = [...animations, newAnimation(`Animation ${animations.length + 1}`, ids())]; edit.index = animations.length - 1; edit.key = 0; edit.time = 0; changeAnimation(null, true); };
  $('animcopy').onclick = () => { animations = [...animations, duplicateAnimation(selected()!, ids())]; edit.index = animations.length - 1; changeAnimation(null, true); };
  $('animdel').onclick = () => { p.clips.stop(selected()!.id); animations = animations.filter((_, i) => i !== edit.index); edit.index = Math.max(0, edit.index - 1); edit.key = 0; changeAnimation(null, true); };
  $('animname').oninput = () => { const name = $('animname').value.trim(); if (name) changeAnimation({ ...selected()!, name }, true); };
  $('animdur').oninput = () => changeAnimation(setDuration(selected()!, +$('animdur').value));
  $('animfade').oninput = () => changeAnimation({ ...selected()!, fade: +$('animfade').value });
  $('animloop').onchange = () => changeAnimation({ ...selected()!, loop: $('animloop').checked });
  $('animadd').onchange = () => changeAnimation({ ...selected()!, additive: $('animadd').checked });
  $('animplay').onclick = () => { $('animedit').checked = false; p.command({ type: 'animation', name: selected()!.id }); log('note', `animation: ${selected()!.name}`); };
  $('animstop').onclick = () => p.clips.stop();
  $('animedit').onchange = () => { if ($('animedit').checked) p.clips.stop(); };
  $('animtime').oninput = () => { edit.time = +$('animtime').value; $('animedit').checked = true; const at = keyAt(selected()!, edit.time, 0.03); if (at >= 0) edit.key = at; showAnimations(false); };
  $('keyadd').onclick = () => { const made = withKey(selected()!, edit.time); edit.key = made.index; changeAnimation(made.animation); };
  $('keydel').onclick = () => changeAnimation(withoutKey(selected()!, edit.key));
  $('keytime').oninput = () => { const moved = setKeyTime(selected()!, edit.key, +$('keytime').value); edit.key = moved.index; edit.time = moved.animation.keys[moved.index]!.t; changeAnimation(moved.animation); };
  $('keyease').onchange = () => changeAnimation({ ...selected()!, keys: selected()!.keys.map((key, i) => (i === edit.key ? { ...key, ease: $('keyease').value as 'smooth' | 'linear' | 'hold' } : key)) });
  $('keycapture').onclick = () => {
    // what she is doing now, as rotations that replace the pose: only meaningful for an animation that does not add
    const pose: Record<string, [number, number, number]> = {};
    for (const bone of CLIP_BONES) { const degrees = boneDegrees(vrm!, bone); if (degrees) pose[bone] = degrees; }
    changeAnimation({ ...setPose(selected()!, edit.key, pose), additive: false });
    log('note', 'captured her pose into the key; the animation now replaces the pose instead of adding to it');
  };
  $('bone').onchange = () => showAnimations(false);
  const bone = () => { $('animedit').checked = true; edit.time = selected()!.keys[edit.key]!.t; changeAnimation(setBone(selected()!, edit.key, $('bone').value, [+$('bonex').value, +$('boney').value, +$('bonez').value])); };
  for (const id of ['bonex', 'boney', 'bonez']) $(id).oninput = bone;
  $('boneclear').onclick = () => changeAnimation(setBone(selected()!, edit.key, $('bone').value, null));
  $('shape').onchange = () => showAnimations(false);
  $('shapew').oninput = () => { $('animedit').checked = true; edit.time = selected()!.keys[edit.key]!.t; const w = +$('shapew').value; changeAnimation(setFace(selected()!, edit.key, $('shape').value, w > 0 ? w : null)); };
  showAnimations();
}

// ---------------------------------------------------------------- commands from a host (the bridge now, YuriOS later)
function hostCommand(command: CompanionCommand) {
  const p = performer!;
  if (command.type === 'context') {
    if (command.screen !== undefined) { $('screen').checked = command.screen; applyScreen(); }
    if (command.music !== undefined) {
      $('music').checked = !!command.music;
      if (command.music) { $('bpm').value = String(command.music.bpm); $('musicenergy').value = String(command.music.energy); }
      voice.applyMusic();
    }
    if (command.camera !== undefined) $('gaze').checked = command.camera;
    p.command({ type: 'context', ...(command.camera !== undefined ? { camera: command.camera } : {}), ...(command.userExpression !== undefined ? { userExpression: command.userExpression } : {}) });
    return;
  }
  if (command.type === 'say') log('yuri', command.text);
  const result = p.command(command);
  if (!result.ok) log('note', `host command refused: ${result.reason}`);
  if (command.type === 'outfit') syncOutfit();
  if (command.type === 'look') syncLook();
  if (command.type === 'personality') $('personality').value = p.companion.personality ?? 'playful';
}

// ---------------------------------------------------------------- load
async function start() {
  await refreshLibrary();
  wireLibrary();
  const wanted = params.get('character');
  const id = summaries.find((entry) => entry.id === wanted)?.id ?? summaries[0]?.id;
  if (!id) {
    $('charname').textContent = 'No characters';
    status('This project has no characters yet. Make one from a model below.');
    return;
  }
  if (wanted && wanted !== id) status(`There is no character ${wanted}; showing ${id}`);
  loaded = await api.get(id);
  animations = structuredClone(loaded.animations ?? []);
  startAffection = loaded.companion?.affection ?? 50;
  $('charname').textContent = loaded.name; $('name').value = loaded.name; $('notes').value = loaded.notes ?? '';
  document.title = `${loaded.name} · Character studio`;
  showLibrary();
  const asset = manifest!.assets.find((entry) => entry.id === loaded!.model.asset && entry.kind === 'vrm');
  if (!asset) throw new Error(`${loaded.name}'s model ${loaded.model.asset} is not a VRM asset of this project. Give it another model with: npm run yuri3d -- character <project> model ${loaded.id} <asset>`);
  const loader = new GLTFLoader();
  loader.register((parser) => new VRMLoaderPlugin(parser));
  const gltf = await loader.loadAsync(`/world/${asset.uri}?v=${asset.sha256.slice(0, 12)}`, (e) => { if (e.total) status(`Loading model… ${Math.round(100 * e.loaded / e.total)}%`); });
  vrm = gltf.userData['vrm'] as VRM | undefined ?? null;
  if (!vrm) throw new Error('The file loaded but is not a VRM.');
  VRMUtils.removeUnnecessaryVertices(gltf.scene);
  VRMUtils.rotateVRM0(vrm);
  vrm.scene.traverse((o) => {
    o.frustumCulled = false;
    const mesh = o as THREE.Mesh;
    if (!mesh.isMesh) return;
    mesh.castShadow = true;
    for (const material of [mesh.material].flat()) {
      if ((material as THREE.MeshStandardMaterial).isMeshStandardMaterial) { mesh.receiveShadow = true; if (material.alphaTest > 0) material.alphaToCoverage = true; }
    }
  });
  walker.add(vrm.scene);
  walker.updateMatrixWorld(true);
  performer = new Performer({ vrm, character: loaded, stage: { renderer, scene, lights: stage.lights } });
  rig = performer.rig as unknown as RigLike;
  const fw = rig.forward.clone().transformDirection(vrm.scene.matrixWorld);
  baseYaw = Math.atan2(fw.x, fw.z);
  eyeHeight = (asset.character?.eyeHeight ?? 1.48) || 1.48;
  performer.say = (text, emotion, after) => say(text, emotion, after);
  brain = new MockBrain(performer.companion, { say, log, setContext: (flags: { music?: unknown; screen?: unknown }) => {
    if ('music' in flags) { $('music').checked = !!flags.music; voice.applyMusic(); }
    if ('screen' in flags) { $('screen').checked = !!flags.screen; applyScreen(); }
  } });
  place();
  // the shared screen: to her left and a little in front, turned towards her
  screenPos.set(0, 0, 0).addScaledVector(rig.L, 0.50).addScaledVector(rig.F, 0.46).addScaledVector(rig.U, rig.rp['head']!.dot(rig.U) - 0.22);
  sharedScreen.position.copy(screenPos).applyMatrix4(vrm.scene.matrix);
  walker.updateMatrixWorld(true);
  sharedScreen.lookAt(rig.rp['head']!.clone().addScaledVector(rig.F, 0.55).applyMatrix4(vrm.scene.matrixWorld));
  vrm.springBoneManager?.reset();
  wire();
  savedJson = JSON.stringify(currentCharacter());
  showDirty();
  setView('talk');
  status(`Ready · ${loaded.name}${loaded.version ? ` · version ${loaded.version}` : ''}`);
  performer.on((event) => void api.report(loaded!.id, event));
  void api.report(loaded.id, { type: 'ready', character: loaded.id, version: loaded.version });
  api.listen((command, character) => { if (!character || character === loaded!.id) hostCommand(command); });
  // The character's API, for the console and for tests: yuri.speak('Hello'), yuri.react('wave'), studio.performer.command({...})
  Object.assign(window, { yuri: performer.companion, studio: { performer, vrm, stage, state, voice, setMode, simulate, hostCommand, currentCharacter, isDirty, api, animations: () => animations } });
}

// ---------------------------------------------------------------- loop
const clock = new THREE.Clock();
let time = 0;
const delta = new THREE.Vector3(), userPos = new THREE.Vector3(), side = new THREE.Vector3(), goalT = new THREE.Vector3(), goalP = new THREE.Vector3();
const perf = { fps: 60, cost: 0, shown: 0 };
function userInModel() {
  // where the user's face is: at the camera; with the camera "on", the pointer moves it about, as a tracked face would
  userPos.copy(camera.position);
  if ($('gaze').checked) {
    const half = camera.position.distanceTo(controls.target) * Math.tan(THREE.MathUtils.degToRad(camera.fov / 2)) * 0.8;
    userPos.addScaledVector(side.set(1, 0, 0).applyQuaternion(camera.quaternion), pointer.x * half * camera.aspect);
    userPos.addScaledVector(side.set(0, 1, 0).applyQuaternion(camera.quaternion), -pointer.y * half);
  }
  return vrm!.scene.worldToLocal(userPos);
}
function simulate(dt: number) {
  time += dt;
  if (!(vrm && rig && performer && brain && dt > 0)) return;
  const began = performance.now();
  const targetSpeed = state.walking ? state.speed : 0;
  const acceleration = state.walking ? 0.8 : 1.1;
  state.actualSpeed += clamp(targetSpeed - state.actualSpeed, -acceleration * dt, acceleration * dt);
  state.amount = THREE.MathUtils.smoothstep(state.actualSpeed, 0, 0.4);
  const step = state.actualSpeed * dt;
  if (state.mode === 'room') state.dist += step;
  place(dt);
  // the cycle advances with the ground covered, so planted feet do not slide; faster walking takes longer steps
  const gaitSpeed = Math.max(0.4, state.actualSpeed);
  if (state.amount > 0.001) state.phase += (step / (rig.stride(gaitSpeed) * Math.max(state.amount, 0.15))) * Math.PI * 2;
  brain.update(dt);
  voice.tick(dt);
  const locomotion = { phase: state.phase, amount: state.amount, time, speed: gaitSpeed, matrixWorld: state.mode === 'room' ? vrm.scene.matrixWorld : null, user: userInModel() };
  const held = $('animedit').checked ? selected() : null;
  if (held) {
    // editing: her usual pose, with the animation held at the chosen time on top
    performer.companion.update(dt, locomotion);
    performer.clips.preview(held, edit.time);
    performer.finish(dt, walker.position.y);
  } else performer.update(dt, locomotion, walker.position.y);
  perf.cost += (performance.now() - began - perf.cost) * 0.05;
  if (state.follow) {
    delta.copy(walker.position).sub(prev);
    camera.position.add(delta);
    controls.target.add(delta);
    if (state.mode === 'room' && VIEW[state.view]) {
      viewGoal(state.view, goalT, goalP);
      camera.position.lerp(goalP, 1 - Math.exp(-dt * 4)); controls.target.lerp(goalT, 1 - Math.exp(-dt * 6));
    }
  }
}
let accumulator = 0;
// A following camera can pass behind room furniture: hide just the pieces crossing the sight lines to her.
const occluded = new Set<THREE.Object3D>(), sightRay = new THREE.Raycaster(), sightTarget = new THREE.Vector3(), sightDirection = new THREE.Vector3(), sightRight = new THREE.Vector3();
function clearSightLines() {
  for (const object of occluded) object.visible = true;
  occluded.clear();
  if (state.mode !== 'room' || !state.follow) return;
  stage.room.updateMatrixWorld(true);
  sightRight.set(1, 0, 0).applyQuaternion(camera.quaternion);
  for (const y of [0.12, 0.45, 0.75, 1.05, 1.3, 1.55, 1.68]) for (const x of [-0.22, 0, 0.22]) {
    sightTarget.copy(walker.position).addScaledVector(sightRight, x); sightTarget.y += y;
    sightDirection.copy(sightTarget).sub(camera.position);
    sightRay.far = Math.max(0, sightDirection.length() - 0.2);
    sightRay.set(camera.position, sightDirection.normalize());
    for (const hit of sightRay.intersectObjects(stage.room.children, false)) occluded.add(hit.object);
  }
  const clusters = new Set([...occluded].map((o) => o.userData['occlusionCluster'] as string | undefined).filter(Boolean));
  for (const object of stage.room.children) if (clusters.has(object.userData['occlusionCluster'] as string | undefined)) occluded.add(object);
  for (const object of occluded) object.visible = false;
}
function readouts(elapsed: number) {
  if (!performer) return;
  const yuri = performer.companion;
  if (elapsed > 0) perf.fps += (1 / elapsed - perf.fps) * 0.05;
  // automatic quality: step down when frames stay slow, back up after a long good spell
  if (quality.mode === 'auto' && !state.paused && elapsed > 0) {
    quality.slow = elapsed > 1 / 42 ? quality.slow + elapsed : Math.max(0, quality.slow - elapsed);
    quality.good = elapsed < 1 / 55 ? quality.good + elapsed : 0;
    if (quality.slow > 1.5 && quality.level > 0) { setQuality(quality.level - 1); quality.slow = quality.good = 0; }
    else if (quality.good > 20 && quality.level < 2 && quality.raises < 2) { setQuality(quality.level + 1); quality.raises++; quality.good = 0; }
  }
  if (++perf.shown % 10) return;
  const top = Object.entries(yuri.emotion as Record<string, number>).filter(([, w]) => w > 0.08).sort((a, b) => b[1] - a[1]).slice(0, 2).map(([k, w]) => `${k} ${w.toFixed(1)}`).join(' + ') || 'neutral';
  $('mood').textContent = `${top} · affection ${Math.round(yuri.affection)}`;
  if ($('activity').textContent !== yuri.activity) showState();
  const slider = $('affection');
  if (document.activeElement !== slider && +slider.value !== Math.round(yuri.affection)) { slider.value = String(Math.round(yuri.affection)); $('affectionv').textContent = slider.value; }
  const lips = yuri.lips.mode === 'audio' ? 'following the sound' : yuri.lips.mode === 'timeline' ? (voice.speechKind() === 'clocked' ? 'phoneme timing on the audio clock' : 'phoneme timing') : 'at rest';
  const playing = performer.clips.active.map((clip) => clip.name).join(', ');
  const rows = ([['Frames', `${perf.fps.toFixed(0)} per second`], ['Animation and physics', `${perf.cost.toFixed(2)} ms per step (budget 5)`],
    ['Physics', quality.level === 2 ? 'every step' : quality.level === 1 ? 'every 2nd step' : 'every 3rd step'], ['Lips', `${lips} · open ${(yuri.face.mouthOpen || 0).toFixed(2)}`],
    ['Face shapes driven', `${yuri.face.names.length}${yuri.face.native ? '' : ' (through the face map)'}`],
    ['Skin triangles drawn', String(performer.wardrobe.skinDrawn ?? 'all')], ...(playing ? [['Animation', playing]] : [])] as [string, string][])
    .map(([k, v]) => make('div', {}, k + ': ', make('b', { textContent: v })));
  $('perf').replaceChildren(...rows);
}
renderer.setAnimationLoop(() => {
  const elapsed = Math.min(clock.getDelta(), 0.25);
  if (!state.paused) {
    accumulator += elapsed;
    while (accumulator >= 1 / 60) { simulate(1 / 60); accumulator -= 1 / 60; }
  } else accumulator = 0;
  voice.scheduleBeats();
  controls.update(); clearSightLines();
  if (performer) performer.look.render(scene, camera); else renderer.render(scene, camera);
  readouts(elapsed);
});
document.addEventListener('visibilitychange', () => { clock.getDelta(); accumulator = 0; });
window.addEventListener('beforeunload', (event) => { if (isDirty() && !sessionStorage.getItem('yuri3d-studio-quiet')) event.preventDefault(); });

start().catch((error: unknown) => {
  $('error').textContent = (error as Error).message ?? String(error);
  status('The studio could not start');
  console.error(error);
});
