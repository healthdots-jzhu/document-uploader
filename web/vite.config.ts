import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv, type ProxyOptions } from 'vite'

const strip = (prefix: string) => (path: string) => path.slice(prefix.length)
const trimUrl = (value: string | undefined) => value?.trim().replace(/\/+$/, '') || null

// The browser only talks to this dev server. API calls are forwarded server-side, so the
// backend needs no CORS changes (the Upload Service has none, the documents bucket has none).
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const controlApi = trimUrl(env.CONTROL_API_URL)
  const uploadService = trimUrl(env.UPLOAD_SERVICE_URL)

  const proxy: Record<string, ProxyOptions> = {}
  if (controlApi) {
    // GET /content answers 302 to a pre-signed S3 URL. Following it here hands the browser the
    // bytes directly. Must come before '/api': the first matching entry wins.
    proxy['^/api/v1/documents/[^/]+/content$'] = {
      target: controlApi, changeOrigin: true, followRedirects: true, rewrite: strip('/api'),
    }
    proxy['/api'] = { target: controlApi, changeOrigin: true, rewrite: strip('/api') }
  }
  if (uploadService) {
    proxy['/upload-service'] = {
      target: uploadService, changeOrigin: true, rewrite: strip('/upload-service'),
      timeout: 180_000, proxyTimeout: 180_000, // sync uploads wait up to ~25 s for the pipeline
    }
  }

  // Port 3000 matches the Cognito callback URL and corsOrigins in cdk.json.
  const server = { port: 3000, strictPort: true, proxy }
  return {
    plugins: [react()],
    define: { __DOCSVC_PROXY__: JSON.stringify({ controlApi, uploadService }) },
    server,
    preview: server,
  }
})
