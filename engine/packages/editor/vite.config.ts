import { resolve } from 'node:path';
import { defineConfig } from 'vite';

/**
 * Pre-bundled ESM library build for `@yuri3d/editor` (SPEC §40.3, §40.10).
 *
 * Mounted lazily only when the user opens edit mode in `web/world/`. Externalizes
 * `three`, `@pixiv/three-vrm`, `@pixiv/three-vrm-animation`, and `@yuri3d/view`
 * so `web/` shares one deduped copy of the renderer and view bridge.
 */
export default defineConfig({
  root: import.meta.dirname,
  build: {
    outDir: resolve(import.meta.dirname, 'dist'),
    emptyOutDir: true,
    target: 'es2022',
    sourcemap: true,
    lib: {
      entry: resolve(import.meta.dirname, 'src/index.ts'),
      formats: ['es'],
      fileName: () => 'index.js',
    },
    rollupOptions: {
      external: (id) =>
        id === 'three' ||
        id.startsWith('three/') ||
        id === '@pixiv/three-vrm' ||
        id.startsWith('@pixiv/three-vrm/') ||
        id === '@pixiv/three-vrm-animation' ||
        id.startsWith('@pixiv/three-vrm-animation/') ||
        id === '@yuri3d/view',
    },
  },
});
