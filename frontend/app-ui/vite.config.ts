import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'

// Proxy /api → the BFF (UI API) so the browser stays same-origin (no CORS).
// Shared by the dev server AND `vite preview` (the production static serve the
// alis-frontend systemd unit runs on boot).
const apiProxy = {
  '/api': {
    target: process.env.ALIS_UI_API || 'http://localhost:8250',
    changeOrigin: true,
    // Pass on who's really asking, or every request reaches the BFF from this proxy's own address.
    xfwd: true,
  },
}

// Node's HTTP server drops any request still arriving after 300 seconds, which would cut a large
// document upload off partway on a slower link. The BFF and orchestrator enforce the size cap.
function noRequestTimeout(server: { httpServer: unknown }) {
  const http = server.httpServer as { requestTimeout?: number } | null
  if (http) http.requestTimeout = 0
}
const allowLongUploads: Plugin = {
  name: 'allow-long-uploads',
  configureServer: noRequestTimeout,
  configurePreviewServer: noRequestTimeout,
}

// Dev server (`vite`): HMR dev runtime. Preview (`vite preview`): serves the
// built `dist/` — the robust office/boot runtime. Both bind 0.0.0.0:5174 so the
// app is reachable on the LAN, and both proxy /api to the BFF.
export default defineConfig({
  plugins: [react(), allowLongUploads],
  server: {
    host: '0.0.0.0',   // bind ALL interfaces (explicit; `true` is equivalent)
    port: 5174,
    strictPort: true,
    // HMR: leave host/clientPort UNSET so the websocket is inferred from the
    // page's own origin. Pinning hmr.host to one IP would break access from the
    // other IPs (LAN / WSL eth0 / localhost). Default is the robust choice.
    proxy: apiProxy,
  },
  preview: {
    host: '0.0.0.0',
    port: 5174,
    strictPort: true,
    proxy: apiProxy,
  },
})
