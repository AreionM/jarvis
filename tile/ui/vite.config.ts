import { defineConfig } from 'vite';
import { resolve } from 'node:path';

// Three pages share one bundle of code. Relative base so Tauri can serve it from any root.
export default defineConfig({
  base: './',
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    target: 'es2022',
    modulePreload: { polyfill: false }, // no inline scripts: strict CSP
    cssCodeSplit: true,
    rollupOptions: {
      input: {
        index: resolve(__dirname, 'index.html'),
        console: resolve(__dirname, 'console.html'),
        notice: resolve(__dirname, 'notice.html'),
      },
    },
  },
  test: { environment: 'jsdom', include: ['tests/**/*.test.ts'] },
});
