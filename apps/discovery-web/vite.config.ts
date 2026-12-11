import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';

// Dev-only: mirrors nginx's same-origin /api proxy, so the browser needs no CORS.
const apiProxyTarget = process.env.DISCOVERY_API_PROXY;

export default defineConfig({
  plugins: [react()],
  ...(apiProxyTarget ? { server: { proxy: { '/api': { target: apiProxyTarget, changeOrigin: true } } } } : {}),
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: './src/test-setup.ts',
  },
});
