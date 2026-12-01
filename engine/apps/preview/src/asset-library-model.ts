import { DEFAULT_CATEGORIES, categoryOf, labelOf, type AssetEntry, type AssetUse } from '@yuri3d/schema';

/** One level of the category tree, with how many assets it and everything under it hold. */
export interface CategoryNode {
  name: string;
  path: string;
  count: number;
  children: CategoryNode[];
}

/** What the library is showing: a category path, or one of the lists that cut across categories. */
export type Shelf = { kind: 'all' } | { kind: 'category'; path: string } | { kind: 'generated' } | { kind: 'imported' } | { kind: 'unused' } | { kind: 'deleted' };

export type KindFilter = 'all' | AssetEntry['kind'];

export const KIND_NAMES: Record<AssetEntry['kind'], string> = { vrm: 'Character', vrma: 'Animation', glb: 'Model', image: 'Picture' };

const rank = (name: string) => {
  const index = (DEFAULT_CATEGORIES as readonly string[]).indexOf(name);
  return index < 0 ? DEFAULT_CATEGORIES.length : index;
};

/** The usual shelves first, in their own order, then the rest alphabetically. Children are alphabetical. */
export function categoryTree(assets: readonly AssetEntry[]): CategoryNode[] {
  const roots: CategoryNode[] = [];
  for (const asset of assets) {
    let level = roots;
    let path = '';
    for (const name of categoryOf(asset).split('/')) {
      path = path ? `${path}/${name}` : name;
      let node = level.find((candidate) => candidate.name === name);
      if (!node) {
        node = { name, path, count: 0, children: [] };
        level.push(node);
      }
      node.count += 1;
      level = node.children;
    }
  }
  const sort = (nodes: CategoryNode[], top: boolean) => {
    nodes.sort((a, b) => (top ? rank(a.name) - rank(b.name) : 0) || a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }));
    for (const node of nodes) sort(node.children, false);
    return nodes;
  };
  return sort(roots, true);
}

/** Every category in use, and the usual ones, for the category field to offer. */
export function knownCategories(assets: readonly AssetEntry[]): string[] {
  const all = new Set<string>(DEFAULT_CATEGORIES);
  for (const asset of assets) {
    const parts = categoryOf(asset).split('/');
    for (let depth = 1; depth <= parts.length; depth++) all.add(parts.slice(0, depth).join('/'));
  }
  return [...all].sort((a, b) => a.localeCompare(b, undefined, { sensitivity: 'base' }));
}

export const isGenerated = (asset: AssetEntry) => asset.provenance !== undefined;
export const isImported = (asset: AssetEntry) => asset.source.startsWith('Imported from ');

/** True if the asset is in the shelf. `uses` decides what is unused. */
export function onShelf(asset: AssetEntry, shelf: Shelf, uses: Readonly<Record<string, readonly AssetUse[]>> | null): boolean {
  switch (shelf.kind) {
    case 'all': return true;
    case 'category': {
      const category = categoryOf(asset);
      return category === shelf.path || category.startsWith(`${shelf.path}/`);
    }
    case 'generated': return isGenerated(asset);
    case 'imported': return isImported(asset);
    case 'unused': return uses !== null && !uses[asset.id]?.length;
    case 'deleted': return false;
  }
}

/** Every word must appear in the name, ID, category, tags or kind. */
export function matchesText(asset: AssetEntry, text: string): boolean {
  const words = text.toLowerCase().split(/\s+/).filter(Boolean);
  if (words.length === 0) return true;
  const haystack = [labelOf(asset), asset.id, categoryOf(asset), ...(asset.tags ?? []), KIND_NAMES[asset.kind], asset.kind].join(' ').toLowerCase();
  return words.every((word) => haystack.includes(word));
}

export function visibleAssets(assets: readonly AssetEntry[], shelf: Shelf, text: string, kind: KindFilter, uses: Readonly<Record<string, readonly AssetUse[]>> | null): AssetEntry[] {
  return assets
    .filter((asset) => (kind === 'all' || asset.kind === kind) && onShelf(asset, shelf, uses) && matchesText(asset, text))
    .sort((a, b) => categoryOf(a).localeCompare(categoryOf(b), undefined, { sensitivity: 'base' }) || labelOf(a).localeCompare(labelOf(b), undefined, { sensitivity: 'base', numeric: true }) || a.id.localeCompare(b.id));
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(bytes < 10 * 1024 ? 1 : 0)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

/** A use, as a person reads it: `Scene plot: models/#couch-1/asset` reads as `Scene plot, model couch-1`. */
export function describeUse(use: AssetUse, materialNames: Readonly<Record<string, string>> = {}): string {
  if (use.file === 'engine') return 'The engine: every character moves with it';
  const scene = /^scenes\/(.+)\.scene\.json$/.exec(use.file)?.[1];
  const material = /^materials\/([^/]+)\/texture$/.exec(use.path)?.[1];
  if (use.file === 'project.json' && material) return `Material ${materialNames[material] ?? material}`;
  const parts = use.path.split('/');
  const named = parts.find((part) => part.startsWith('#'))?.slice(1);
  const list = parts[parts.indexOf(`#${named}`) - 1];
  const what = named ? `${(list ?? '').replace(/ies$/, 'y').replace(/s$/, '')} ${named}`.trim() : use.path;
  const where = scene ? `Scene ${scene}` : use.file.replace(/^templates\/([^/]+)\/.*$/, 'Template $1');
  return `${where}: ${what}`;
}

/**
 * The materials that are an asset's only uses, so deleting it can take them too. Null if anything else
 * uses the asset, or if any of those materials is painted somewhere.
 */
export function materialsOnlyUse(uses: readonly AssetUse[] | undefined, materialUses: Readonly<Record<string, readonly AssetUse[]>>): string[] | null {
  if (!uses?.length) return [];
  const materials: string[] = [];
  for (const use of uses) {
    const id = use.file === 'project.json' ? /^materials\/([^/]+)\/texture$/.exec(use.path)?.[1] : undefined;
    if (!id || materialUses[id]?.length) return null;
    materials.push(id);
  }
  return materials;
}
