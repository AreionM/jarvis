import { defineConfig } from 'vite';
import { resolve } from 'node:path';

// Strict CSP in the built pages (Tauri's own CSP setting should match). Not in dev: Vite injects <style>.
const csp = {
  name: 'csp-meta',
  apply: 'build' as const,
  transformIndexHtml: () => [{
    tag: 'meta',
    attrs: { 'http-equiv': 'Content-Security-Policy', content: "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: asset: http://asset.localhost; font-src 'self'; connect-src 'self' ipc: http://ipc.localhost" },
    injectTo: 'head-prepend' as const,
  }],
};

// Three pages share one bundle of code. Relative base so Tauri can serve it from any root.
export default defineConfig({
  base: './',
  plugins: [csp],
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
