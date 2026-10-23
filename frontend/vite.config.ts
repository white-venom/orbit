/// <reference types="vitest/config" />
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { fileURLToPath, URL } from 'node:url'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  server: {
    port: 5173,
    // Extra worktrees link node_modules to another folder; the dev server then refuses those files (fonts, pdfmake).
    // ORBIT_FS_LOOSE=1 lets a local test run read them. Never set for builds; it only affects the dev server.
    ...(process.env.ORBIT_FS_LOOSE ? { fs: { strict: false } } : {}),
    proxy: {
      '/api': { target: process.env.ORBIT_API ?? 'http://127.0.0.1:8000', changeOrigin: false },
    },
  },
  build: {
    sourcemap: false,
    chunkSizeWarningLimit: 900,
  },
  // The PDF export worker (lib/export/pdf.worker.ts) is a module worker, in dev and in the build alike.
  worker: { format: 'es' },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    css: false,
    // Playwright specs in e2e/ run with `npm run test:e2e`, not vitest.
    exclude: ['**/node_modules/**', '**/dist/**', 'e2e/**'],
  },
})
