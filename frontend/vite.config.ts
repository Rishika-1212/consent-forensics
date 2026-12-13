import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

/**
 * Vite configuration for the Consent-Forensics workbench.
 *
 * API resolution strategy:
 *  - If `VITE_API_BASE_URL` is set (e.g. https://api.consent-forensics.in), the browser calls it directly.
 *  - If it is empty/unset, the client uses same-origin `/api/v1/*`. In `vite dev` those requests are proxied
 *    to `API_PROXY_TARGET` (default http://localhost:8000, the FastAPI backend).
 *  - If neither is reachable, the client falls back to the embedded golden presets (see src/api/client.ts).
 */
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '');
  const proxyTarget = env.API_PROXY_TARGET || 'http://localhost:8000';

  return {
    plugins: [react()],
    server: {
      port: 5173,
      strictPort: false,
      proxy: {
        '/api': {
          target: proxyTarget,
          changeOrigin: true,
          secure: false,
        },
      },
    },
    preview: {
      port: 4173,
    },
    build: {
      target: 'es2022',
      sourcemap: true,
      chunkSizeWarningLimit: 900,
    },
  };
});
