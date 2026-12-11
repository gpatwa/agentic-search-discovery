import { defineConfig } from 'vitest/config';
import react from '@vitejs/plugin-react';
import type { Plugin } from 'vite';

// Dev-only: mirrors nginx's same-origin /api proxy, so the browser needs no CORS.
const apiProxyTarget = process.env.DISCOVERY_API_PROXY;

// Dev-only: nginx redirects /welcome to /welcome/ (the static landing page in public/welcome); do the same here, and serve its index.html.
const welcomeSlash = (): Plugin => ({
  name: 'welcome-trailing-slash',
  configureServer(server) {
    server.middlewares.use((req, res, next) => {
      if (req.url === '/welcome') { res.statusCode = 301; res.setHeader('Location', '/welcome/'); res.end(); return; }
      if (req.url === '/welcome/') req.url = '/welcome/index.html'; // Vite would otherwise answer with the app's index.html
      next();
    });
  },
});

export default defineConfig({
  plugins: [react(), welcomeSlash()],
  ...(apiProxyTarget ? { server: { proxy: { '/api': { target: apiProxyTarget, changeOrigin: true } } } } : {}),
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: './src/test-setup.ts',
  },
});
