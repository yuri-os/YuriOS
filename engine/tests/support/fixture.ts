import { cp, mkdtemp, symlink } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

export const FIXTURE = resolve(import.meta.dirname, '../../examples/m0-fixture');

/** Leaves out the large binaries, which tests that change files do not read. */
export const withoutBinaries = (source: string) => !/\.(vrm|vrma|glb|png)$/.test(source);

/**
 * A throwaway copy of the example project, for a test that changes its files, in a new folder whose
 * name starts with `prefix`. Machine-local state is left out. Imported worlds are linked, not copied:
 * nothing here writes to them, and Hong Kong alone is 1,579 files. Removing the copy removes the link,
 * not the worlds.
 */
export async function copyFixture(prefix: string, filter: (source: string) => boolean = withoutBinaries, from = FIXTURE): Promise<string> {
  const dir = await mkdtemp(join(tmpdir(), prefix));
  const worlds = join(from, 'worlds');
  await cp(from, dir, { recursive: true, filter: (source) => source !== worlds && !source.includes('.yuri3d') && filter(source) });
  await symlink(worlds, join(dir, 'worlds'), 'junction');
  return dir;
}
