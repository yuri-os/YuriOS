import { defineConfig, type Plugin } from 'vite';

/**
 * A packaged game's page leaves out the development tools' buttons and panels, each marked
 * `data-development` and with no element inside it, so not even their markup ships.
 */
const leaveOutDevelopment = (): Plugin => ({
  name: 'yuri3d-leave-out-development',
  apply: 'build',
  transformIndexHtml(html) {
    if (process.env['VITE_YURI3D_RELEASE'] !== '1') return html;
    const stripped = html.replace(/[ \t]*<(button|aside|div|section)\b[^>]*\bdata-development\b[^>]*>[^<]*<\/\1>\n?/g, '');
    if (stripped.includes('data-development')) throw new Error('A data-development element in index.html holds other elements, so it could not be left out');
    return stripped;
  },
});

export default defineConfig({
  root: import.meta.dirname,
  // Relative, so a packaged game runs from whatever folder or path it is served at.
  base: './',
  resolve: { dedupe: ['three'] },
  build: { outDir: 'dist', emptyOutDir: true, chunkSizeWarningLimit: 4000 },
  plugins: [leaveOutDevelopment()],
});
