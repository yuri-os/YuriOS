/**
 * One character, set up from its definition: the walk rig, the companion layer (face, lips, arms,
 * states, reactions), the wardrobe, the spring settings, the look and its custom animations. A stage
 * (the studio, or later a host's room) owns the scene and the camera and calls `update` each step.
 */
import type { VRM } from '@pixiv/three-vrm';
import type * as THREE from 'three';
import { partGroups, type Character, type CharacterAnimation, type CharacterPiece, type CompanionCommand, type CompanionEvent, type SpringSetting } from '@yuri3d/schema';
import { ClipPlayer } from './clips.ts';
import { Companion, PERSONALITIES, REACTIONS } from './companion.js';
import { EMOTIONS } from './face.js';
import { GESTURES } from './gestures.js';
import { timelineFromVisemes } from './lipsync.js';
import { Look, PRESETS as LOOK_PRESETS } from './look.js';
import { PIECES, Wardrobe } from './outfit.js';
import { WalkRig } from './walk.js';

/** Spring groups by bone name, for VRoid models and for Yuri's tail and ears. A character can name its own. */
export const DEFAULT_SPRING_GROUPS: Record<string, string> = {
  bust: '_Bust',
  hair: '_Sec_Hair|HairJoint',
  skirt: 'Skirt',
  sleeves: 'Sleeve|Cuff',
  tail: '^Yuri_Tail_',
  ears: 'CatEar',
};

export interface Stage {
  renderer: THREE.WebGLRenderer;
  scene: THREE.Scene;
  lights: { sun: THREE.DirectionalLight; hemi: THREE.HemisphereLight; back: THREE.DirectionalLight };
}

export interface PerformerOptions {
  vrm: VRM;
  character?: Character | undefined;
  /** The scene, renderer and lights the look may change. Without it only the character's materials change. */
  stage?: Stage | undefined;
  /** No WebGL: skip what needs a renderer. */
  test?: boolean;
  seed?: number;
}

export interface Locomotion {
  phase: number;
  amount: number;
  time?: number;
  speed?: number;
  matrixWorld?: THREE.Matrix4 | null;
  user?: THREE.Vector3 | null;
}

/** What a stage does for `say`: start the voice and return when it has finished (true) or was cut off. */
export type SayHook = (text: string, emotion: Record<string, number> | undefined, after: string, command: Extract<CompanionCommand, { type: 'say' }>) => Promise<boolean>;

const slug = (text: string) => text.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'piece';
const firstMaterial = (mesh: THREE.Mesh) => ((Array.isArray(mesh.material) ? mesh.material[0] : mesh.material)?.name ?? '').replace(/ \(Outline\)$/, '');

/** The pieces a model can take off: the character's own list, Yuri's built-in one, or one worked out from the materials. */
export function piecesFor(vrm: VRM, character?: Character): Record<string, CharacterPiece> {
  if (character?.outfit?.pieces && Object.keys(character.outfit.pieces).length) return character.outfit.pieces;
  const meshes: THREE.Mesh[] = [];
  vrm.scene.traverse((o) => { if ((o as THREE.Mesh).isMesh) meshes.push(o as THREE.Mesh); });
  const builtIn = Object.entries(PIECES).filter(([, def]) => meshes.some((mesh) => def.meshes.some((pattern) => pattern.test(mesh.name))));
  if (builtIn.length) {
    return Object.fromEntries(builtIn.map(([id, def]) => [id, { label: def.label, meshes: def.meshes.map((pattern) => pattern.source), wipe: def.wipe as 'up' | 'down', ...('covers' in def ? { covers: def.covers } : {}), ...('floor' in def ? { floor: true } : {}) }]));
  }
  const names: string[] = [];
  for (const mesh of meshes) { const name = firstMaterial(mesh); if (name && !names.includes(name)) names.push(name); }
  const pieces: Record<string, CharacterPiece> = {};
  for (const group of partGroups(names)) {
    if (group.kind === 'body') continue;
    const id = slug(group.id);
    pieces[id] = { label: group.label, materials: group.parts, wipe: group.kind === 'hair' ? 'up' : 'down', ...(group.kind === 'clothing' ? { covers: id } : {}), ...(/shoes|boots/i.test(group.id) ? { floor: true } : {}) };
  }
  return pieces;
}

export class Performer {
  readonly vrm: VRM;
  readonly rig: WalkRig;
  readonly companion: Companion;
  readonly wardrobe: Wardrobe;
  readonly look: Look;
  readonly clips: ClipPlayer;
  readonly pieces: Record<string, CharacterPiece>;
  /** Spring groups this model has joints for. */
  readonly springGroups: string[];
  /** How often spring bones run: 1 every step, 2 every second step, 3 every third. */
  physicsEvery = 1;
  /** Starts the voice for a `say` command. Without one the mouth runs on text timing, silently. */
  say: SayHook | null = null;
  lookPreset: string;
  private tick = 0;
  private readonly listeners = new Set<(event: CompanionEvent) => void>();

  constructor(options: PerformerOptions) {
    const { vrm, character } = options;
    this.vrm = vrm;
    this.rig = new WalkRig(vrm);
    this.companion = new Companion(vrm, this.rig, {
      ...(options.seed !== undefined ? { seed: options.seed } : {}),
      personality: character?.companion?.personality && character.companion.personality in PERSONALITIES ? character.companion.personality : 'playful',
      affection: character?.companion?.affection ?? 50,
      face: { map: character?.companion?.faceMap ?? {} },
    });
    this.pieces = piecesFor(vrm, character);
    const groups = { ...DEFAULT_SPRING_GROUPS, ...(character?.companion?.springGroups ?? {}) };
    this.wardrobe = new Wardrobe(vrm, this.rig, {
      pieces: Object.fromEntries(Object.entries(this.pieces).map(([id, piece]) => [id, { ...piece, wipe: piece.wipe ?? 'down', meshes: (piece.meshes ?? []).map((pattern) => new RegExp(pattern)) }])),
      springs: Object.fromEntries(Object.entries(groups).map(([id, pattern]) => [id, new RegExp(pattern)])),
    });
    this.springGroups = Object.keys(groups).filter((id) => this.wardrobe.springInfo(id));
    // after the wardrobe, which copies some materials
    this.look = new Look({ vrm, test: options.test ?? false, ...(options.stage ?? {}) });
    this.clips = new ClipPlayer(vrm, character?.animations ?? []);
    this.companion.face.clip = this.clips.face;
    this.clips.onEnd = (name, finished) => this.emit({ type: 'animationend', name, finished });
    this.companion.on('state', ({ state }: { state: string }) => this.emit({ type: 'state', state }));
    this.companion.on('speechend', ({ interrupted }: { interrupted: boolean }) => this.emit({ type: 'speechend', interrupted: !!interrupted }));
    this.companion.on('reactionend', ({ name, finished }: { name: string; finished: boolean }) => this.emit({ type: 'reactionend', name, finished }));
    this.companion.on('milestone', ({ affection, reaction }: { affection: number; reaction: string }) => this.emit({ type: 'milestone', affection, reaction }));
    this.lookPreset = 'original';
    if (character) this.applyDefinition(character);
  }

  /** Puts the saved look, springs and outfit on. The face map and the piece list are read once, when the model loads. */
  applyDefinition(character: Character): void {
    this.look.preset('original');
    if (character.look) this.look.set(character.look.set);
    this.lookPreset = character.look?.preset ?? (character.look && Object.keys(character.look.set).length ? 'custom' : 'original');
    for (const group of this.springGroups) this.setSpring(group, { stiffness: 1, drag: 1, gravity: 0, ...(character.physics?.[group] ?? {}) });
    const off = new Set(character.outfit?.off ?? []);
    for (const piece of this.wardrobe.list()) this.wardrobe.set(piece.id, !off.has(piece.id), { animate: false });
    this.wardrobe.setHideSkin(character.outfit?.hideSkin ?? false);
    this.clips.setLibrary(character.animations ?? []);
  }

  setSpring(group: string, values: SpringSetting): void {
    this.wardrobe.setSpring(group, values);
    // the companion layer owns the tail's springs, because mood changes them
    if (group === 'tail' && values.stiffness !== undefined) this.companion.tailSet!.stiffness = values.stiffness;
    if (group === 'tail' && values.drag !== undefined) this.companion.tailSet!.drag = values.drag;
  }

  setAnimations(animations: readonly CharacterAnimation[]): void {
    this.clips.setLibrary(animations);
  }

  /** The parts of a definition this object holds, as they are now, for saving. */
  definition(): Pick<Character, 'look' | 'physics' | 'outfit' | 'companion'> {
    const physics: Record<string, SpringSetting> = {};
    for (const group of this.springGroups) {
      const { stiffness, drag, gravity } = this.wardrobe.springInfo(group)!.set;
      const changed: SpringSetting = { ...(stiffness !== 1 ? { stiffness } : {}), ...(drag !== 1 ? { drag } : {}), ...(gravity !== 0 ? { gravity } : {}) };
      if (Object.keys(changed).length) physics[group] = changed;
    }
    const worn = this.wardrobe.state();
    return {
      look: { ...(this.lookPreset in LOOK_PRESETS || this.lookPreset === 'custom' ? { preset: this.lookPreset } : {}), set: this.look.changed() as Record<string, string | number | boolean> },
      physics,
      outfit: { ...(worn.off.length ? { off: worn.off, hide: worn.hide } : {}), ...(worn.hideSkin ? { hideSkin: true } : {}) },
      companion: { personality: this.companion.personality, affection: Math.round(this.companion.affection) },
    };
  }

  /** One step: body, arms and face, custom animations over them, then the VRM's own update and the wardrobe. */
  update(dt: number, locomotion: Locomotion, worldY = 0): void {
    this.companion.update(dt, locomotion);
    this.clips.update(dt);
    this.finish(dt, worldY);
  }

  /** The second half of `update`, for an editor that poses the body itself between the two. */
  finish(dt: number, worldY = 0): void {
    const { vrm } = this;
    this.tick++;
    if (this.physicsEvery <= 1) vrm.update(dt);
    else {
      vrm.humanoid.update();
      vrm.expressionManager?.update();
      if (this.tick % this.physicsEvery === 0) vrm.springBoneManager?.update(dt * this.physicsEvery);
    }
    this.companion.post();
    this.wardrobe.update(dt, worldY);
  }

  on(listener: (event: CompanionEvent) => void): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private emit(event: CompanionEvent): void {
    for (const listener of this.listeners) listener(event);
  }

  /**
   * Carries out one host command. An unknown name is reported, not thrown, because a host and a
   * character can be at different versions.
   */
  command(command: CompanionCommand): { ok: true } | { ok: false; reason: string } {
    const refuse = (reason: string) => {
      this.emit({ type: 'rejected', command: command.type, reason });
      return { ok: false as const, reason };
    };
    const yuri = this.companion;
    switch (command.type) {
      case 'state':
        if (command.state === 'speaking') return refuse('Use say to make her speak');
        if (yuri.state === 'speaking') yuri.stopSpeaking(command.state);
        else yuri.setState(command.state);
        return { ok: true };
      case 'emotion': {
        const unknown = Object.keys(command.emotion).find((name) => !(name in EMOTIONS));
        if (unknown) return refuse(`No emotion ${unknown}. There are: ${Object.keys(EMOTIONS).join(', ')}`);
        yuri.setEmotion(command.emotion);
        return { ok: true };
      }
      case 'affection':
        yuri.setAffection(command.value, { celebrate: command.celebrate ?? false });
        return { ok: true };
      case 'personality':
        if (!(command.id in PERSONALITIES)) return refuse(`No personality ${command.id}. There are: ${Object.keys(PERSONALITIES).join(', ')}`);
        yuri.setPersonality(command.id);
        return { ok: true };
      case 'say': {
        const after = command.after ?? 'idle';
        if (this.say && !command.visemes) void this.say(command.text, command.emotion, after, command);
        else {
          const timeline = command.visemes ? timelineFromVisemes(command.visemes.map((v) => ({ time: v.t, viseme: v.v, duration: v.d, weight: v.w })), command.text) : undefined;
          void yuri.speak({ text: command.text, ...(timeline ? { timeline } : {}), ...(command.emotion ? { emotion: command.emotion } : {}), after });
        }
        return { ok: true };
      }
      case 'stop':
        if (yuri.state === 'speaking') yuri.stopSpeaking(command.next ?? 'listening');
        return { ok: true };
      case 'react':
        if (!(command.name in REACTIONS)) return refuse(`No reaction ${command.name}. There are: ${Object.keys(REACTIONS).join(', ')}`);
        void yuri.react(command.name, { intensity: command.intensity ?? 1 });
        return { ok: true };
      case 'gesture':
        if (!(command.name in GESTURES)) return refuse(`No gesture ${command.name}. There are: ${Object.keys(GESTURES).join(', ')}`);
        yuri.arms.play(command.side ?? 'right', command.name, { hold: command.hold ?? 1.6, tag: 'host' });
        return { ok: true };
      case 'animation':
        if (command.stop) { this.clips.stop(command.name); return { ok: true }; }
        return this.clips.play(command.name) ? { ok: true } : refuse(`No animation ${command.name}. There are: ${this.clips.names.join(', ') || 'none'}`);
      case 'context':
        if (command.music !== undefined) yuri.setContext({ music: command.music });
        if (command.camera !== undefined) yuri.setContext({ camera: command.camera });
        if (command.userExpression !== undefined) yuri.userExpression(command.userExpression);
        // `screen` needs a place in the stage, so the stage handles it
        return { ok: true };
      case 'outfit':
        if (!(command.piece in this.pieces)) return refuse(`No piece ${command.piece}. There are: ${Object.keys(this.pieces).join(', ') || 'none'}`);
        this.wardrobe.set(command.piece, command.on);
        return { ok: true };
      case 'look':
        this.look.set(command.set);
        this.lookPreset = 'custom';
        return { ok: true };
    }
  }
}
