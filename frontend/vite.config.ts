import react from '@vitejs/plugin-react';
import { fileURLToPath } from 'node:url';
import { defineConfig, loadEnv, searchForWorkspaceRoot } from 'vite';

// Shared synthetic contract fixtures live outside frontend/ (used in VITE_API_MODE=fixtures).
const sharedFixturesDir = fileURLToPath(new URL('../data/fixtures/contracts/v0.2', import.meta.url));

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), 'VITE_');
  // Backend has no CORS: in dev the browser talks to Vite and Vite forwards /api.
  const proxyTarget = env.VITE_DEV_PROXY_TARGET || 'http://127.0.0.1:8000';

  return {
    plugins: [react()],
    server: {
      port: 5173,
      fs: { allow: [searchForWorkspaceRoot(process.cwd()), sharedFixturesDir] },
      proxy: {
        '/api': { target: proxyTarget, changeOrigin: false },
      },
    },
    test: {
      environment: 'jsdom',
      testTimeout: 15000,
      globals: true,
      setupFiles: ['./src/test/setup.ts'],
    },
  };
});

