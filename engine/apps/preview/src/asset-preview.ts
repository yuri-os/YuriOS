import { VrmLibrary, type VrmBody } from '@yuri3d/adapter-character-vrm';
import { ThreeStage, describeMaterials, type MaterialInfo } from '@yuri3d/adapter-three';
import type { ArtProfile, AssetEntry, LocomotionMode, Vec3, Welcome } from '@yuri3d/schema';

const SPEEDS: Record<LocomotionMode, number> = { idle: 0, walk: 1.4, run: 3.2 };
/** An actor walks forward on a long ground, and returns to the start before reaching its edge. */
const WALK_LIMIT = 40;
const GROUND = { id: 'preview-ground', center: [0, -0.5, 0] as Vec3, halfExtents: [60, 0.5, 60] as Vec3, color: '#8fa77c' };

const el = <K extends keyof HTMLElementTagNameMap>(tag: K, text?: string): HTMLElementTagNameMap[K] => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  return node;
};

const materialLines = (materials: readonly MaterialInfo[]) => materials
  .map((material) => `${material.name}${material.outline ? ' (outline)' : ''}\n  ${material.type}, ${material.color ?? 'no colour'}, ${material.textures} textures${material.transparent ? ', transparent' : ''}`)
  .join('\n');

/**
 * Shows one asset on its own, with its own renderer, so looking at an asset cannot disturb the world.
 * Characters and clips can be played, and any art profile can be applied.
 */
export class AssetPreview {
  private readonly root = document.getElementById('asset-preview')!;
  private readonly welcome: () => Welcome | null;
  private readonly profile: () => ArtProfile;
  private stage: ThreeStage | null = null;
  private body: VrmBody | null = null;
  private frame = 0;
  private opening = 0;
  private mode: LocomotionMode = 'idle';
  private gestureTick = 0;
  private walked = 0;
  private orbit = 2.5;
  private tilt = 0.25;
  private distance = 3;
  private height = 1;
  private info = el('pre');
  private materials = el('pre');

  constructor(welcome: () => Welcome | null, profile: () => ArtProfile) {
    this.welcome = welcome;
    this.profile = profile;
    this.root.addEventListener('wheel', (event) => {
      event.preventDefault();
      this.distance = Math.min(40, Math.max(0.5, this.distance * (event.deltaY > 0 ? 1.1 : 0.9)));
    }, { passive: false });
  }

  async show(asset: AssetEntry): Promise<void> {
    this.close();
    const opening = ++this.opening;
    const welcome = this.welcome();
    if (!welcome) return;
    const canvas = el('canvas');
    const side = el('aside');
    const title = el('h2', asset.id);
    this.info = el('pre', 'Loading…');
    this.info.id = 'preview-info';
    this.materials = el('pre');
    this.materials.id = 'preview-materials';
    const controls = el('div');
    controls.className = 'row';
    const close = el('button', 'Close');
    close.type = 'button';
    close.id = 'preview-close';
    close.addEventListener('click', () => this.close());
    const profiles = el('select');
    profiles.id = 'preview-profile';
    profiles.setAttribute('aria-label', 'Art profile');
    for (const profile of welcome.artProfiles) profiles.append(new Option(profile.name, profile.id, false, profile.id === this.profile().id));
    controls.append(close, profiles);
    const motion = el('div');
    motion.className = 'row';
    side.append(title, controls, motion, this.info, el('h2', 'Materials'), this.materials);
    this.root.replaceChildren(canvas, side);
    this.root.hidden = false;

    let dragging = false;
    canvas.addEventListener('pointerdown', () => { dragging = true; });
    window.addEventListener('pointerup', () => { dragging = false; });
    canvas.addEventListener('pointermove', (event) => {
      if (!dragging) return;
      this.orbit -= event.movementX * 0.01;
      this.tilt = Math.min(1.3, Math.max(-0.2, this.tilt + event.movementY * 0.01));
    });

    const stage = new ThreeStage(canvas);
    this.stage = stage;
    const resize = () => stage.resize(canvas.clientWidth, canvas.clientHeight);
    resize();
    stage.setStaticBoxes([GROUND]);
    const applyProfile = () => {
      const chosen = welcome.artProfiles.find((profile) => profile.id === profiles.value);
      if (!chosen) return;
      stage.applyArtProfile(chosen);
      this.body?.applyArt(chosen.characters);
    };
    profiles.addEventListener('change', applyProfile);
    applyProfile();
    this.startLoop(stage, canvas);

    const url = (entry: AssetEntry) => `${welcome.assetBase}${entry.uri}?v=${entry.sha256.slice(0, 12)}`;
    try {
      if (asset.kind === 'glb') {
        const errors = await stage.setModels([{ id: asset.id, asset: asset.id, position: [0, 0, 0] }], () => url(asset));
        if (opening !== this.opening) return;
        if (errors.length) throw new Error(errors.join('; '));
        const bounds = asset.model!.bounds;
        this.height = (bounds.min[1] + bounds.max[1]) / 2;
        this.distance = Math.max(0.6, Math.hypot(bounds.max[0] - bounds.min[0], bounds.max[1] - bounds.min[1], bounds.max[2] - bounds.min[2]) * 2);
        this.info.textContent = JSON.stringify(asset.model, null, 1);
        this.materials.textContent = materialLines(stage.modelMaterials());
        return;
      }
      await this.showCharacter(asset, welcome, stage, url, motion, opening);
    } catch (error) {
      if (opening === this.opening) this.info.textContent = `Could not load it: ${String(error)}`;
    }
  }

  private async showCharacter(asset: AssetEntry, welcome: Welcome, stage: ThreeStage, url: (entry: AssetEntry) => string, motion: HTMLElement, opening: number): Promise<void> {
    const find = (id: string) => welcome.assets.find((entry) => entry.id === id);
    // A clip has no body of its own, so it is shown on the first character in the project.
    const model = asset.kind === 'vrm' ? asset : welcome.assets.find((entry) => entry.kind === 'vrm');
    if (!model) throw new Error('The project has no character to play this clip on');
    const [idle, walk, run, interact] = [find('clip.idle'), find('clip.walk'), find('clip.run'), find('clip.interact')];
    const body = await new VrmLibrary().load({
      url: url(model),
      actorId: `preview-${model.id}`,
      footOffset: model.character?.footOffset,
      ...(idle ? { idleClipUrl: url(idle) } : {}),
      ...(walk?.clip?.strideHipHeights ? { walkClip: { url: url(walk), strideHipHeights: walk.clip.strideHipHeights } } : {}),
      ...(run?.clip?.strideHipHeights ? { runClip: { url: url(run), strideHipHeights: run.clip.strideHipHeights } } : {}),
      ...(interact ? { interactClipUrl: url(interact) } : {}),
    });
    if (opening !== this.opening) {
      body.dispose();
      return;
    }
    this.body = body;
    stage.scene.add(body.root);
    const select = document.getElementById('preview-profile') as HTMLSelectElement;
    const chosen = welcome.artProfiles.find((profile) => profile.id === select.value);
    if (chosen) body.applyArt(chosen.characters);
    this.height = (model.character?.height ?? 1.5) * 0.55;
    this.distance = (model.character?.height ?? 1.5) * 2.1;

    const buttons: [string, () => void][] = [
      ['Idle', () => { this.mode = 'idle'; }],
      ...(walk ? [['Walk', () => { this.mode = 'walk'; }] as [string, () => void]] : []),
      ...(run ? [['Run', () => { this.mode = 'run'; }] as [string, () => void]] : []),
      ...(interact ? [['Interact', () => { this.mode = 'idle'; this.gestureTick += 1; }] as [string, () => void]] : []),
    ];
    for (const [label, run] of buttons) {
      const button = el('button', label);
      button.type = 'button';
      button.dataset['motion'] = label.toLowerCase();
      button.addEventListener('click', run);
      motion.append(button);
    }
    if (asset.id === walk?.id) this.mode = 'walk';
    if (asset.id === run?.id) this.mode = 'run';
    if (asset.id === interact?.id) this.gestureTick += 1;

    const { capabilities } = body;
    this.info.textContent = [
      asset.kind === 'vrma' ? `Shown on ${model.id}` : '',
      `VRM ${capabilities.version}`,
      model.character ? `${model.character.height} m, ${model.character.triangles} triangles` : '',
      `springs: ${capabilities.springs ? 'yes' : 'no'}`,
      `expressions: ${capabilities.expressions.join(', ') || 'none'}`,
      capabilities.missingOptionalBones.length ? `missing bones: ${capabilities.missingOptionalBones.join(', ')}` : '',
      ...capabilities.diagnostics,
    ].filter(Boolean).join('\n');
    this.materials.textContent = materialLines(describeMaterials(body.root));
  }

  private startLoop(stage: ThreeStage, canvas: HTMLCanvasElement): void {
    let previous = performance.now();
    const loop = (now: number) => {
      this.frame = requestAnimationFrame(loop);
      const dt = Math.min(0.1, (now - previous) / 1000);
      previous = now;
      if (canvas.width !== Math.floor(canvas.clientWidth * stage.renderer.getPixelRatio())) stage.resize(canvas.clientWidth, canvas.clientHeight);
      const speed = SPEEDS[this.mode];
      this.walked += speed * dt;
      if (this.walked > WALK_LIMIT) this.walked = 0;
      this.body?.update({ position: [0, 0, this.walked], yaw: 0, speed, mode: this.mode, gesture: { name: 'interact', tick: this.gestureTick } }, dt);
      const flat = Math.cos(this.tilt) * this.distance;
      const target: Vec3 = [0, this.height, this.walked];
      stage.applyPose({
        position: [Math.sin(this.orbit) * flat, this.height + Math.sin(this.tilt) * this.distance, this.walked + Math.cos(this.orbit) * flat],
        target,
        fov: 35,
      });
      stage.render();
    };
    this.frame = requestAnimationFrame(loop);
  }

  close(): void {
    this.opening += 1;
    cancelAnimationFrame(this.frame);
    this.body?.dispose();
    this.body = null;
    this.stage?.dispose();
    this.stage = null;
    this.mode = 'idle';
    this.walked = 0;
    this.gestureTick = 0;
    this.orbit = 2.5;
    this.tilt = 0.25;
    this.root.hidden = true;
    this.root.replaceChildren();
  }
}
