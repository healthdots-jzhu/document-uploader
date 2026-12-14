export const config = {
  cognitoDomain: import.meta.env.VITE_COGNITO_DOMAIN?.trim().replace(/\/+$/, '') || null,
  clientId: import.meta.env.VITE_COGNITO_CLIENT_ID?.trim() || null,
  // Must match a callback URL of the Cognito web client (webCallbackUrls in cdk.json).
  redirectUri: `${window.location.origin}/callback`,
  scopes: 'openid email docs/read docs/write docs/presign',
  controlApiTarget: __DOCSVC_PROXY__.controlApi,
  uploadServiceTarget: __DOCSVC_PROXY__.uploadService,
}

/** Names of the settings in web/.env.local that are still missing. */
export function missingSettings(): string[] {
  const missing: string[] = []
  if (!config.cognitoDomain) missing.push('VITE_COGNITO_DOMAIN')
  if (!config.clientId) missing.push('VITE_COGNITO_CLIENT_ID')
  if (!config.controlApiTarget) missing.push('CONTROL_API_URL')
  if (!config.uploadServiceTarget) missing.push('UPLOAD_SERVICE_URL')
  return missing
}
