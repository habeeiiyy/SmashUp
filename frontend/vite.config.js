import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const apiProxyTarget = (env.VITE_DEV_API_PROXY || 'http://127.0.0.1:8000').trim()
  const basePath = (env.VITE_BASE_PATH || '/').trim() || '/'

  return {
    base: basePath,
    plugins: [react()],
    build: {
      outDir: 'build',
      emptyOutDir: true,
    },
    server: {
      proxy: {
        '/api': {
          target: apiProxyTarget,
          changeOrigin: true,
        },
        '/media': {
          target: apiProxyTarget,
          changeOrigin: true,
        },
      },
    },
  }
})
