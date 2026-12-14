import { useEffect, useState } from 'react'
import { type Session, signInWithToken, signOut, startSignIn } from '../auth'
import { config } from '../config'

export function SignInPanel() {
  const [token, setToken] = useState('')
  const [error, setError] = useState<string | null>(null)
  const cognitoReady = Boolean(config.cognitoDomain && config.clientId)

  return (
    <section className="card signin">
      <h2>Sign in</h2>
      <p>
        Sign in as a user of the stack's Cognito user pool. Self sign-up is turned off, so create users
        with <code>aws cognito-idp admin-create-user</code> (see the README).
      </p>
      <button className="primary" disabled={!cognitoReady}
              onClick={() => startSignIn().catch((e: Error) => setError(e.message))}>
        Sign in with Cognito
      </button>
      {!cognitoReady && (
        <p className="hint">Set VITE_COGNITO_DOMAIN and VITE_COGNITO_CLIENT_ID in web/.env.local to enable this.</p>
      )}
      <div className="divider"><span>or</span></div>
      <label htmlFor="token">Paste an access token</label>
      <p className="hint">
        For example a client-credentials token for the partner client, to test what happens without
        the <code>docs/presign</code> scope.
      </p>
      <textarea id="token" rows={4} value={token} spellCheck={false} placeholder="eyJraWQiOi…"
                onChange={(e) => setToken(e.target.value)} />
      <button disabled={!token.trim()} onClick={() => {
        try {
          signInWithToken(token)
        } catch (e) {
          setError(e instanceof Error ? e.message : String(e))
        }
      }}>
        Use this token
      </button>
      {error && <p className="error">{error}</p>}
    </section>
  )
}

interface SessionBarProps {
  session: Session
  claims: Record<string, unknown>
  scopes: string[]
}

export function SessionBar({ session, claims, scopes }: SessionBarProps) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 15_000)
    return () => clearInterval(timer)
  }, [])
  const minutes = Math.round((session.expiresAt - now) / 60_000)
  const who = String(claims.username ?? claims.client_id ?? claims.sub ?? 'unknown')

  return (
    <div className="session">
      <span className="who" title={`sub: ${String(claims.sub)}`}>{who}</span>
      <span className="scopes">
        {scopes.map((s) => <code key={s}>{s}</code>)}
      </span>
      <span className={minutes <= 0 ? 'error' : 'muted'}>
        {minutes > 0 ? `token expires in ${minutes} min` : 'token expired'}
        {session.source === 'pasted' ? ' · pasted' : session.refreshToken ? ' · auto-refresh' : ''}
      </span>
      <button onClick={signOut}>Sign out</button>
    </div>
  )
}
