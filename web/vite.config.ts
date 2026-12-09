import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// FastAPI service (src/api.py). Override with API_URL=http://host:port npm run dev
const apiTarget = process.env.API_URL ?? 'http://127.0.0.1:8010'

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  // Pre-bundle the map stack up front: a mid-session re-optimisation would load a second MapLibre
  // instance, and the worker URL set in main.tsx would land on the wrong copy.
  optimizeDeps: {
    include: ['maplibre-gl', 'react-map-gl/maplibre', 'recharts', 'lucide-react'],
  },
  server: {
    proxy: { '/api': { target: apiTarget, changeOrigin: true } },
  },
  preview: {
    proxy: { '/api': { target: apiTarget, changeOrigin: true } },
  },
  build: {
    // maplibre-gl alone is ~800 kB minified; one vendor chunk is fine for a local tool
    chunkSizeWarningLimit: 2000,
  },
})
