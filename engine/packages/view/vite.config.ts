import { resolve } from 'node:path';
import { defineConfig } from 'vite';

/**
 * Pre-bundled ESM library build for `@yuri3d/view` (SPEC §40.3).
 *
 * Bundles internal `@yuri3d/*` workspace packages while externalizing `three`,
 * `@pixiv/three-vrm`, and `@pixiv/three-vrm-animation` so `web/` consumes a single
 * deduped `three@0.185.1` with its own `package-lock.json`.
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
        id.startsWith('@pixiv/three-vrm-animation/'),
    },
  },
  worker: {
    format: 'es',
  },
});
