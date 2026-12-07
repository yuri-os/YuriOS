import type { SurfaceMaterial } from '@yuri3d/schema';
import { contentAssets } from './game-content.ts';
import type { WorldData } from './index.ts';

/** The motion clips every scene in space plays its characters with. */
export const SCENE_CLIPS = ['clip.idle', 'clip.walk', 'clip.run', 'clip.interact'];

/** The project materials this scene's structures and boxes are painted with. */
export function sceneMaterials(data: WorldData): Record<string, SurfaceMaterial> {
  const structures = data.scene.structures;
  const used = new Set<string>([
    ...(structures?.walls ?? []).flatMap((wall) => [wall.materials?.left, wall.materials?.right]),
    ...[...(structures?.floors ?? []), ...(structures?.ceilings ?? [])].map((surface) => surface.material),
    ...data.scene.staticBoxes.map((box) => box.material),
  ].filter((id): id is string => id !== undefined));
  return Object.fromEntries(Object.entries(data.project.materials ?? {}).filter(([id]) => used.has(id)));
}

/** Every asset ID this scene can reach: its characters, the parts they borrow, models, pickups, content and textures. */
export function sceneAssets(data: WorldData): Set<string> {
  const used = new Set<string>(data.scene.presentation === 'story' ? [] : SCENE_CLIPS);
  for (const entity of data.scene.entities) {
    const avatar = entity.components['avatar'] as { asset: string; outfit?: { wear?: { asset: string }[] } } | undefined;
    if (avatar) used.add(avatar.asset);
    // A part borrowed from another model needs that model's file.
    for (const worn of avatar?.outfit?.wear ?? []) used.add(worn.asset);
    const pickup = entity.components['pickup'] as { model: string } | undefined;
    if (pickup) used.add(pickup.model);
  }
  for (const model of data.scene.models ?? []) used.add(model.asset);
  for (const asset of data.content ? contentAssets(data.content) : []) used.add(asset);
  for (const material of Object.values(sceneMaterials(data))) if (material.texture) used.add(material.texture);
  return used;
}
