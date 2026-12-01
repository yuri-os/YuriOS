import { Type, type Static } from '@sinclair/typebox';

/**
 * Which parts of a character's model it wears. A part is one material of the model, named as in
 * the file, so it is exact for any VRM. `hide` leaves parts of its own model off, and `wear` puts on
 * parts of other characters' models, fitted to this one's skeleton by bone names.
 */
export const Outfit = Type.Object({
  hide: Type.Optional(Type.Array(Type.String({ minLength: 1, maxLength: 128 }), { maxItems: 64 })),
  wear: Type.Optional(Type.Array(Type.Object({
    asset: Type.String({ minLength: 1, maxLength: 128 }),
    part: Type.String({ minLength: 1, maxLength: 128 }),
  }, { additionalProperties: false }), { maxItems: 64 })),
}, { additionalProperties: false });
export type Outfit = Static<typeof Outfit>;

export type PartKind = 'clothing' | 'hair' | 'body';

/** Parts that belong together, such as the five materials of one VRoid top. */
export interface PartGroup {
  id: string;
  label: string;
  kind: PartKind;
  /** Material names, in the order the file has them. */
  parts: string[];
}

/** The material names a VRM or GLB file draws with, in file order, once each. */
export function modelMaterials(glb: Uint8Array): string[] {
  const view = new DataView(glb.buffer, glb.byteOffset, glb.byteLength);
  if (glb.byteLength < 20 || view.getUint32(0, true) !== 0x46546c67 || view.getUint32(16, true) !== 0x4e4f534a) throw new Error('Not a GLB file');
  const length = view.getUint32(12, true);
  const json = JSON.parse(new TextDecoder().decode(glb.subarray(20, 20 + length))) as { meshes?: { primitives: { material?: number }[] }[]; materials?: { name?: string }[] };
  const names: string[] = [];
  for (const mesh of json.meshes ?? []) {
    for (const primitive of mesh.primitives) {
      const name = primitive.material === undefined ? undefined : json.materials?.[primitive.material]?.name;
      if (name && !names.includes(name)) names.push(name);
    }
  }
  return names;
}

/** VRoid's names: `N00_002_03_Tops_01_CLOTH_01 (Instance)` is the third material of top 002_03. */
const VROID = /^[A-Z]\d\d_(\d{3}(?:_\d{2})?)_(?:\d{2}_)?([A-Za-z]+)_\d{2}_([A-Z]+)/;
const VROID_ACCESSORY = /^Accessory_([A-Za-z]+)/;
const isBody = (name: string) => /SKIN|FACE|EYE/.test(name) || /^(body|head|eyes?|face|mouth|teeth|tongue)(_|\b)/i.test(name);
const HAIR = /HAIR|^hair/i;
const CLOTHING_NAMES: Record<string, string> = { Tops: 'Top', Bottoms: 'Bottoms', Shoes: 'Shoes', Onepiece: 'Dress', Socks: 'Socks', Gloves: 'Gloves', Accessory: 'Accessory', HairBack: 'Back hair' };

const humanize = (name: string) => name
  .replace(/\s*\((?:Instance|Outline)\)$/g, '')
  .replace(/[_.]+/g, ' ')
  .replace(/\s+/g, ' ')
  .trim()
  .replace(/^\w/, (letter) => letter.toUpperCase());

/**
 * Groups a model's materials into parts a person would name: each VRoid garment, hair, and the body.
 * Other models' materials are grouped by their first word. The body cannot be taken off.
 */
export function partGroups(materials: readonly string[]): PartGroup[] {
  const groups = new Map<string, PartGroup>();
  const counts = new Map<string, number>();
  const add = (id: string, label: string, kind: PartKind, material: string) => {
    const group = groups.get(id);
    if (group) group.parts.push(material);
    else groups.set(id, { id, label, kind, parts: [material] });
  };
  for (const material of materials) {
    const vroid = VROID.exec(material);
    const accessory = VROID_ACCESSORY.exec(material);
    if (vroid && vroid[3] === 'CLOTH') {
      const [, number, category] = vroid as unknown as [string, string, string];
      const seen = counts.get(category) ?? 0;
      const id = `${category}-${number}`;
      if (!groups.has(id)) counts.set(category, seen + 1);
      const name = CLOTHING_NAMES[category] ?? humanize(category);
      add(id, seen === 0 ? name : `${name} ${seen + 1}`, 'clothing', material);
    } else if (accessory) {
      add(`Accessory-${accessory[1]}`, humanize(accessory[1]!.replace(/([a-z])([A-Z])/g, '$1 $2')), 'clothing', material);
    } else if (HAIR.test(material)) {
      const back = /HairBack/i.test(material);
      add(back ? 'hair-back' : 'hair', back ? 'Back hair' : 'Hair', 'hair', material);
    } else if (isBody(material)) {
      add('body', 'Body and face', 'body', material);
    } else {
      // Elsewhere, `backpack_metal` and `backpack_plastic` are one backpack.
      const stem = material.replace(/\s*\((?:Instance|Outline)\)$/, '').split(/[_ .]/)[0]!.toLowerCase() || material;
      add(stem, humanize(stem), 'clothing', material);
    }
  }
  return [...groups.values()];
}

/**
 * The edit that dresses an actor of the running scene. The editor page and agents both make it here,
 * so the same outfit always writes the same file. Repeats are dropped, and an empty outfit is left out.
 */
export function outfitEdit(actor: string, asset: string, outfit: Outfit): { target: 'scene'; ops: [{ op: 'set'; path: string; value: unknown }] } {
  const hide = [...new Set(outfit.hide ?? [])];
  const seen = new Set<string>();
  const wear = (outfit.wear ?? []).filter((worn) => {
    const key = `${worn.asset}\n${worn.part}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  }).map((worn) => ({ asset: worn.asset, part: worn.part }));
  const kept = { ...(hide.length ? { hide } : {}), ...(wear.length ? { wear } : {}) };
  return { target: 'scene', ops: [{ op: 'set', path: `entities/#${actor}/components/avatar`, value: { asset, ...(Object.keys(kept).length ? { outfit: kept } : {}) } }] };
}
