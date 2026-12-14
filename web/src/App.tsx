import { useEffect, useMemo, useState } from 'react'
import { completeSignIn, decodeJwt, useSession } from './auth'
import { addBatch, type BatchEntry, useBatches } from './batches'
import { config, missingSettings } from './config'
import { SessionBar, SignInPanel } from './components/Auth'
import { BatchDetail } from './components/BatchDetail'
import { BatchList } from './components/BatchList'
import { DocumentTypes } from './components/DocumentTypes'
import { RequestLog } from './components/RequestLog'
import { UploadForm } from './components/UploadForm'

function SetupNotice({ missing }: { missing: string[] }) {
  return (
    <section className="card notice">
      <h2>Setup incomplete</h2>
      <p>
        Missing in <code>web/.env.local</code>: {missing.map((m) => <code key={m}>{m}</code>)}.
        Run <code>npm run env:from-stack</code> to fill it from the deployed stack, then restart <code>npm run dev</code>.
      </p>
    </section>
  )
}

export function App() {
  const session = useSession()
  const batches = useBatches()
  const [selected, setSelected] = useState<string | null>(() => batches[0]?.batchId ?? null)
  const [callbackError, setCallbackError] = useState<string | null>(null)
  const onCallback = window.location.pathname === '/callback'

  useEffect(() => {
    if (!onCallback) return
    completeSignIn(window.location.search)
      .catch((e: Error) => setCallbackError(e.message))
      .finally(() => window.history.replaceState(null, '', '/'))
  }, [onCallback])

  const claims = useMemo(() => {
    try {
      return session ? decodeJwt(session.accessToken) : {}
    } catch {
      return {}
    }
  }, [session])
  const scopes = String(claims.scope ?? '').split(' ').filter(Boolean)
  const missing = missingSettings()
  const selectedEntry = batches.find((b) => b.batchId === selected) ?? null

  function onUploaded(entry: BatchEntry) {
    addBatch(entry)
    setSelected(entry.batchId)
  }

  return (
    <>
      <header>
        <h1>docsvc <span>test console</span></h1>
        <span className="targets muted">
          API → {config.controlApiTarget ?? 'not set'} · Upload → {config.uploadServiceTarget ?? 'not set'}
        </span>
        {session && <SessionBar session={session} claims={claims} scopes={scopes} />}
      </header>

      <main>
        {missing.length > 0 && <SetupNotice missing={missing} />}
        {callbackError && <p className="error banner">Sign-in failed: {callbackError}</p>}

        {onCallback && !callbackError && !session ? (
          <p className="busy">Signing in…</p>
        ) : !session ? (
          <SignInPanel />
        ) : (
          <>
            <div className="grid">
              <div className="column">
                <UploadForm scopes={scopes} onUploaded={onUploaded} />
                <DocumentTypes />
              </div>
              <div className="column">
                <BatchList batches={batches} selected={selected} onSelect={setSelected} />
                {selectedEntry && <BatchDetail entry={selectedEntry} />}
              </div>
            </div>
            <RequestLog />
          </>
        )}
      </main>
    </>
  )
}
