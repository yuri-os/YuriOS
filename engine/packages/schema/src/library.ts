/**
 * How the editor's asset library names and files an asset that does not say for itself, so a project
 * from before labels and categories existed still reads tidily.
 */

interface Describable {
  id: string;
  kind: 'vrm' | 'vrma' | 'glb' | 'image';
  label?: string;
  category?: string;
}

/** The top-level shelves, in the order the library lists them. */
export const DEFAULT_CATEGORIES = ['Characters', 'Animations', 'Props', 'Textures', 'Images', 'References'] as const;

/** `texture.marble-floor` is a texture and `reference.pink-couch` a reference, by the prefix the editor gives them. */
export function defaultCategory(asset: Pick<Describable, 'id' | 'kind'>): string {
  switch (asset.kind) {
    case 'vrm': return 'Characters';
    case 'vrma': return 'Animations';
    case 'glb': return 'Props';
    case 'image':
      if (asset.id.startsWith('texture.')) return 'Textures';
      if (asset.id.startsWith('reference.')) return 'References';
      return 'Images';
  }
}

export const categoryOf = (asset: Describable): string => asset.category ?? defaultCategory(asset);

/**
 * `prop.pink-couch-d315b5` reads as `Pink couch`: the kind prefix goes, as does the hash the editor
 * adds to a generated model's ID to keep it apart from others made from the same words.
 */
export function defaultLabel(id: string): string {
  const words = id
    .replace(/^(vrm|clip|prop|texture|reference|image)\./, '')
    .replace(/-[0-9a-f]{6}$/, '')
    .replace(/[-_.]+/g, ' ')
    .trim();
  return words ? words[0]!.toUpperCase() + words.slice(1) : id;
}

export const labelOf = (asset: Describable): string => asset.label ?? defaultLabel(asset.id);

/** Tidies what a person typed: no doubled or edge slashes, and no blank levels. */
export function cleanCategory(text: string): string {
  return text.split('/').map((part) => part.trim().replace(/\s+/g, ' ')).filter(Boolean).join('/');
}

/** Lower case, no repeats, and no blanks, in the order given. */
export function cleanTags(tags: readonly string[]): string[] {
  const out: string[] = [];
  for (const tag of tags) {
    const clean = tag.trim().replace(/\s+/g, ' ').toLowerCase();
    if (clean && !out.includes(clean)) out.push(clean);
  }
  return out;
}

/** An ID part made from a file name or a label: `My Couch (v2).glb` gives `my-couch-v2`. */
export function slugForId(text: string): string {
  const slug = text
    .replace(/\.[A-Za-z0-9]+$/, '')
    .normalize('NFKD')
    .replace(/[̀-ͯ]/g, '')
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 60)
    .replace(/-+$/, '');
  return slug || 'asset';
}
