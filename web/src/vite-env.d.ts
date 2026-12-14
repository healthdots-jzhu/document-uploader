/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_COGNITO_DOMAIN?: string
  readonly VITE_COGNITO_CLIENT_ID?: string
}

interface ImportMeta {
  readonly env: ImportMetaEnv
}

/** Proxy targets configured in vite.config.ts (null when the env var is missing). */
declare const __DOCSVC_PROXY__: { controlApi: string | null; uploadService: string | null }
