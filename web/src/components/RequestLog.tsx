import { useState } from 'react'
import { clearLog, useRequestLog } from '../api'
import { formatTime } from '../format'
import { HttpBadge } from './Badges'

function displayUrl(url: string): string {
  if (!url.startsWith('http')) return url
  const parsed = new URL(url)
  return `${parsed.host}${parsed.pathname === '/' ? '' : parsed.pathname}`
}

export function RequestLog() {
  const entries = useRequestLog()
  const [hidePolling, setHidePolling] = useState(true)
  const [open, setOpen] = useState<number | null>(null)
  const shown = hidePolling ? entries.filter((e) => !e.polling) : entries

  return (
    <section className="card log">
      <div className="card-head">
        <h2>Requests</h2>
        <span className="inline">
          <label className="check">
            <input type="checkbox" checked={hidePolling} onChange={(e) => setHidePolling(e.target.checked)} />
            hide batch polling
          </label>
          <button className="link" onClick={clearLog}>clear</button>
        </span>
      </div>
      {shown.length === 0 ? (
        <p className="muted">Every call to the backend shows up here, with its full response.</p>
      ) : (
        <ul className="log-list">
          {shown.map((e) => (
            <li key={e.id}>
              <button className="log-row" aria-expanded={open === e.id} onClick={() => setOpen(open === e.id ? null : e.id)}>
                <span className="muted mono">{formatTime(e.time)}</span>
                <span className="mono method">{e.method}</span>
                <span className="mono url" title={e.url}>{displayUrl(e.url)}</span>
                <HttpBadge status={e.status} />
                <span className="muted num">{Math.round(e.ms)} ms</span>
              </button>
              {open === e.id && (
                <div className="log-body">
                  {e.request !== undefined && (
                    <>
                      <h4>Request</h4>
                      <pre>{JSON.stringify(e.request, null, 2)}</pre>
                    </>
                  )}
                  <h4>Response</h4>
                  <pre>{typeof e.response === 'string' ? e.response || '(empty)' : JSON.stringify(e.response, null, 2)}</pre>
                </div>
              )}
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
