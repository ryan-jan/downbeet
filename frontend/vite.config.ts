import { fileURLToPath, URL } from 'node:url'

import tailwindcss from '@tailwindcss/vite'
import { tanstackRouter } from '@tanstack/router-plugin/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// In development, Vite serves the UI and passes API calls to a Downbeet running on 8338.
const backend = process.env.DOWNBEET_URL ?? 'http://127.0.0.1:8338'

export default defineConfig({
  plugins: [
    tanstackRouter({ target: 'react', autoCodeSplitting: true }),
    react(),
    tailwindcss(),
  ],
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  build: {
    // FastAPI serves the UI from the Python package (see src/downbeet/web.py).
    outDir: '../src/downbeet/web/dist',
    emptyOutDir: true,
  },
  server: {
    proxy: Object.fromEntries(
      ['/api', '/healthz', '/docs', '/openapi.json'].map((path) => [path, backend]),
    ),
  },
})
