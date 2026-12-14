/** Cognito hosted-UI sign-in (authorization code + PKCE), or a pasted access token. */
import { useSyncExternalStore } from 'react'
import { config } from './config'

export interface Session {
  accessToken: string
  refreshToken?: string
  expiresAt: number // epoch ms
  source: 'cognito' | 'pasted'
}

interface TokenResponse {
  access_token: string
  refresh_token?: string
  expires_in: number
}

const SESSION_KEY = 'docsvc.session'
const PKCE_KEY = 'docsvc.pkce'

// --- session store ------------------------------------------------------------------------
const listeners = new Set<() => void>()
let snapshot = readSession()

function readSession(): Session | null {
  try {
    const raw = sessionStorage.getItem(SESSION_KEY)
    return raw ? (JSON.parse(raw) as Session) : null
  } catch {
    return null
  }
}

function writeSession(session: Session | null): void {
  if (session) sessionStorage.setItem(SESSION_KEY, JSON.stringify(session))
  else sessionStorage.removeItem(SESSION_KEY)
  snapshot = session
  listeners.forEach((listener) => listener())
}

export function useSession(): Session | null {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    () => snapshot,
  )
}

// --- helpers ------------------------------------------------------------------------------
function base64Url(bytes: Uint8Array): string {
  let binary = ''
  bytes.forEach((b) => (binary += String.fromCharCode(b)))
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

function randomString(byteLength: number): string {
  return base64Url(crypto.getRandomValues(new Uint8Array(byteLength)))
}

export function decodeJwt(token: string): Record<string, unknown> {
  const payload = token.split('.')[1]
  if (!payload) throw new Error('This is not a JWT')
  const base64 = payload.replace(/-/g, '+').replace(/_/g, '/').padEnd(Math.ceil(payload.length / 4) * 4, '=')
  const bytes = Uint8Array.from(atob(base64), (c) => c.charCodeAt(0))
  return JSON.parse(new TextDecoder().decode(bytes)) as Record<string, unknown>
}

async function tokenRequest(body: Record<string, string>): Promise<TokenResponse> {
  const response = await fetch(`${config.cognitoDomain}/oauth2/token`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body: new URLSearchParams(body),
  })
  const json = (await response.json().catch(() => ({}))) as Record<string, string>
  if (!response.ok) {
    throw new Error(json.error_description || json.error || `Token endpoint answered HTTP ${response.status}`)
  }
  return json as unknown as TokenResponse
}

// --- sign-in flow -------------------------------------------------------------------------
export async function startSignIn(): Promise<void> {
  if (!config.cognitoDomain || !config.clientId) throw new Error('Cognito is not configured')
  const verifier = randomString(48)
  const state = randomString(16)
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(verifier))
  sessionStorage.setItem(PKCE_KEY, JSON.stringify({ verifier, state }))
  const params = new URLSearchParams({
    response_type: 'code',
    client_id: config.clientId,
    redirect_uri: config.redirectUri,
    scope: config.scopes,
    state,
    code_challenge: base64Url(new Uint8Array(digest)),
    code_challenge_method: 'S256',
  })
  window.location.assign(`${config.cognitoDomain}/oauth2/authorize?${params}`)
}

let pendingCallback: Promise<void> | null = null

/** Handles /callback. Memoized: React StrictMode runs effects twice, and a code is single-use. */
export function completeSignIn(search: string): Promise<void> {
  pendingCallback ??= exchangeCode(search)
  return pendingCallback
}

async function exchangeCode(search: string): Promise<void> {
  const params = new URLSearchParams(search)
  const error = params.get('error')
  if (error) throw new Error(params.get('error_description') || error)
  const stored = JSON.parse(sessionStorage.getItem(PKCE_KEY) ?? 'null') as { verifier: string; state: string } | null
  sessionStorage.removeItem(PKCE_KEY)
  if (!stored || params.get('state') !== stored.state) throw new Error('Sign-in state did not match. Sign in again.')
  const code = params.get('code')
  if (!code) throw new Error('The callback carried no authorization code')
  const tokens = await tokenRequest({
    grant_type: 'authorization_code',
    client_id: config.clientId!,
    code,
    redirect_uri: config.redirectUri,
    code_verifier: stored.verifier,
  })
  writeSession({
    accessToken: tokens.access_token,
    refreshToken: tokens.refresh_token,
    expiresAt: Date.now() + tokens.expires_in * 1000,
    source: 'cognito',
  })
}

export function signInWithToken(token: string): void {
  const trimmed = token.trim().replace(/^Bearer\s+/i, '')
  const claims = decodeJwt(trimmed)
  if (claims.token_use && claims.token_use !== 'access') throw new Error('Paste an access token, not an ID token')
  const exp = typeof claims.exp === 'number' ? claims.exp * 1000 : Date.now() + 3_600_000
  writeSession({ accessToken: trimmed, expiresAt: exp, source: 'pasted' })
}

export function signOut(): void {
  writeSession(null)
}

// --- tokens for API calls -----------------------------------------------------------------
let refreshing: Promise<string | null> | null = null

export async function getAccessToken(): Promise<string | null> {
  const session = snapshot
  if (!session) return null
  if (Date.now() < session.expiresAt - 60_000) return session.accessToken
  // Pasted tokens cannot be refreshed: send them anyway so the backend reports the expiry.
  if (!session.refreshToken) return session.accessToken
  refreshing ??= refresh(session).finally(() => (refreshing = null))
  return refreshing
}

async function refresh(session: Session): Promise<string | null> {
  try {
    const tokens = await tokenRequest({
      grant_type: 'refresh_token',
      client_id: config.clientId!,
      refresh_token: session.refreshToken!,
    })
    writeSession({ ...session, accessToken: tokens.access_token, expiresAt: Date.now() + tokens.expires_in * 1000 })
    return tokens.access_token
  } catch {
    writeSession(null)
    return null
  }
}
