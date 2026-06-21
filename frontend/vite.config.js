import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// Slim-App fuer VoltVoice. Proxy auf das FastAPI-Backend (Port 8400).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5310,
    strictPort: true,
    host: true,
    // Tunnel-Hosts (cloudflared/Tailscale-Funnel) erlauben — sonst blockt Vite die HTTPS-URL.
    allowedHosts: true,
    proxy: {
      '/api': 'http://127.0.0.1:8400',
      '/voice': 'http://127.0.0.1:8400',
    },
  },
})
