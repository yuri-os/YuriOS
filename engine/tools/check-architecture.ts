/**
 * Enforces the package boundaries in SPEC section 2. Reads import statements in every source
 * file and fails on any import a package is not allowed to make.
 */
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { dirname, join, relative, resolve } from 'node:path';

export interface Rule {
  path: string;
  /** Exact bare specifiers or `prefix*` patterns this package may import. */
  allow: string[];
}

const BROWSER_FREE = ['node:*'];

export const RULES: Rule[] = [
  { path: 'packages/schema', allow: ['@sinclair/typebox', '@sinclair/typebox/value'] },
  { path: 'packages/core', allow: ['@yuri3d/schema'] },
  { path: 'packages/gameplay', allow: ['@yuri3d/core', '@yuri3d/schema', '@yuri3d/gameplay-*', '@yuri3d/world'] },
  { path: 'packages/camera', allow: ['@yuri3d/schema'] },
  { path: 'packages/structures', allow: ['@yuri3d/schema'] },
  { path: 'packages/adapters/nav-grid', allow: ['@yuri3d/core', '@yuri3d/schema'] },
  { path: 'packages/adapters/rapier', allow: ['@yuri3d/core', '@yuri3d/schema', '@dimforge/rapier3d-compat'] },
  { path: 'packages/adapters/three', allow: ['@yuri3d/schema', '@yuri3d/schema/land', '@yuri3d/structures', '@yuri3d/world', 'three', 'three/*'] },
  { path: 'packages/adapters/character-vrm', allow: ['@yuri3d/core', '@yuri3d/schema', 'three', 'three/*', '@pixiv/three-vrm', '@pixiv/three-vrm-animation'] },
  { path: 'packages/adapters/companion', allow: ['@yuri3d/schema', 'three', 'three/*', '@pixiv/three-vrm'] },
  { path: 'packages/adapters/browser-input', allow: ['@yuri3d/schema'] },
  { path: 'packages/world', allow: ['@yuri3d/schema', '@yuri3d/schema/land', '@yuri3d/core'] },
  { path: 'packages/world-import', allow: ['@yuri3d/schema', '@yuri3d/world', '@yuri3d/asset-pipeline/png', ...BROWSER_FREE] },
  { path: 'packages/runtime', allow: ['@yuri3d/core', '@yuri3d/schema', '@yuri3d/gameplay-*', '@yuri3d/adapter-rapier', '@yuri3d/adapter-nav-grid', '@yuri3d/structures', '@yuri3d/world', ...BROWSER_FREE] },
  { path: 'packages/adapters/host-yurios', allow: ['@yuri3d/runtime', '@yuri3d/schema'] },
  { path: 'packages/view/src', allow: ['@yuri3d/adapter-browser-input', '@yuri3d/adapter-character-vrm', '@yuri3d/adapter-companion', '@yuri3d/adapter-three', '@yuri3d/adapter-three/world', '@yuri3d/adapter-three/world/worker', '@yuri3d/camera', '@yuri3d/core', '@yuri3d/runtime/view', '@yuri3d/schema', 'three', 'three/*'] },
  { path: 'packages/editor/src', allow: ['@yuri3d/schema', '@yuri3d/structures', '@yuri3d/view'] },
  { path: 'packages/world-host', allow: ['@yuri3d/adapter-three/world/cook', '@yuri3d/adapter-host-yurios', '@yuri3d/authoring', '@yuri3d/runtime', '@yuri3d/runtime/node', '@yuri3d/schema', 'ws', ...BROWSER_FREE] },
  { path: 'packages/agent-bridge', allow: ['@yuri3d/runtime', '@yuri3d/world-host', '@yuri3d/schema', ...BROWSER_FREE] },
  { path: 'packages/asset-pipeline', allow: ['@yuri3d/schema', ...BROWSER_FREE] },
  { path: 'packages/adapters/generator-comfyui', allow: ['@yuri3d/asset-pipeline', '@yuri3d/asset-pipeline/png', '@yuri3d/schema', ...BROWSER_FREE] },
  { path: 'packages/adapters/generator-trellis', allow: ['@yuri3d/asset-pipeline', '@yuri3d/schema', ...BROWSER_FREE] },
  { path: 'packages/adapters/generator-procedural', allow: ['@yuri3d/asset-pipeline', '@yuri3d/schema', 'three', 'three/*'] },
  { path: 'packages/authoring', allow: ['@yuri3d/runtime', '@yuri3d/runtime/node', '@yuri3d/schema', '@yuri3d/structures', ...BROWSER_FREE] },
];

/** A view must be able to load without simulation, physics or bridge code. */
export const VIEW_ENTRY_FILES = ['packages/runtime/src/view.ts'];
const VIEW_ALLOWED = ['@yuri3d/schema'];

const IMPORT = /(?:^|\n)\s*(?:import|export)\s+(?:type\s+)?(?:[^'"\n]*?\s+from\s+)?['"]([^'"]+)['"]|import\(\s*['"]([^'"]+)['"]\s*\)/g;

export function importsOf(source: string): string[] {
  const found: string[] = [];
  for (const match of source.matchAll(IMPORT)) found.push((match[1] ?? match[2])!);
  return found;
}

export function allowed(specifier: string, patterns: string[]): boolean {
  return patterns.some((pattern) => (pattern.endsWith('*') ? specifier.startsWith(pattern.slice(0, -1)) : specifier === pattern));
}

function sourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    if (name === 'node_modules' || name === 'dist') continue;
    const full = join(dir, name);
    if (statSync(full).isDirectory()) out.push(...sourceFiles(full));
    else if ((full.endsWith('.ts') || full.endsWith('.js')) && !full.endsWith('.test.ts')) out.push(full);
  }
  return out;
}

export function checkFile(root: string, file: string, source: string, allow: string[]): string[] {
  const violations: string[] = [];
  const packageRoot = resolve(root);
  for (const specifier of importsOf(source)) {
    if (specifier.startsWith('.')) {
      const target = resolve(dirname(file), specifier);
      if (!target.startsWith(packageRoot)) violations.push(`${relative(process.cwd(), file)}: relative import leaves its package: ${specifier}`);
      continue;
    }
    if (!allowed(specifier, allow)) violations.push(`${relative(process.cwd(), file)}: may not import ${specifier}`);
  }
  return violations;
}

function main(): void {
  const repo = resolve(import.meta.dirname, '..');
  const violations: string[] = [];
  for (const rule of RULES) {
    const root = join(repo, rule.path);
    for (const file of sourceFiles(root)) {
      const allow = VIEW_ENTRY_FILES.includes(relative(repo, file)) ? VIEW_ALLOWED : rule.allow;
      violations.push(...checkFile(root, file, readFileSync(file, 'utf8'), allow));
    }
  }
  if (violations.length) {
    console.error(violations.join('\n'));
    console.error(`\n${violations.length} architecture violation(s)`);
    process.exit(1);
  }
  console.log(`Architecture OK (${RULES.length} package rules)`);
}

if (process.argv[1] === import.meta.filename) main();
