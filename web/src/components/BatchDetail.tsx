import { Fragment, useEffect, useState } from 'react'
import { api, describeError } from '../api'
import type { BatchEntry } from '../batches'
import { formatBytes, formatTime } from '../format'
import { type BatchView, type DocumentView, TERMINAL } from '../types'
import { StatusBadge } from './Badges'

const POLL_MS = 2000
const POLL_LIMIT_MS = 5 * 60_000

/** Done when every document is terminal, or stuck because its upload never happened. */
function finished(batch: BatchView, entry: BatchEntry): boolean {
  const neverUploaded = new Set(entry.notUploaded.map((n) => n.documentId).filter(Boolean))
  return batch.documents.every((d) => TERMINAL.has(d.status) || neverUploaded.has(d.documentId))
}

function saveBlob(blob: Blob, fileName: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = fileName
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

export function BatchDetail({ entry }: { entry: BatchEntry }) {
  const [batch, setBatch] = useState<BatchView | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [polling, setPolling] = useState(false)
  const [nonce, setNonce] = useState(0)
  const [expanded, setExpanded] = useState<Record<string, unknown>>({})
  const [rowError, setRowError] = useState<Record<string, string>>({})

  useEffect(() => {
    let cancelled = false
    let timer: ReturnType<typeof setTimeout> | undefined
    const started = Date.now()
    setError(null)
    setPolling(true)

    async function tick() {
      try {
        const res = await api.batch(entry.batchId, true)
        if (cancelled) return
        if (res.ok) {
          setBatch(res.body)
          setError(null)
          if (finished(res.body, entry)) return setPolling(false)
        } else {
          setBatch(null)
          setError(res.status === 404
            ? 'No documents exist for this batch (all files were rejected before upload, or it belongs to someone else).'
            : `HTTP ${res.status}: ${describeError(res.body, res.status)}`)
          if (res.status < 500) return setPolling(false)
        }
      } catch (e) {
        if (cancelled) return
        setError(e instanceof Error ? e.message : String(e))
      }
      if (Date.now() - started > POLL_LIMIT_MS) return setPolling(false)
      timer = setTimeout(tick, POLL_MS)
    }

    void tick()
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [entry, nonce])

  async function toggleJson(doc: DocumentView) {
    if (doc.documentId in expanded) {
      const { [doc.documentId]: _, ...rest } = expanded
      return setExpanded(rest)
    }
    const res = await api.document(doc.documentId)
    setExpanded((prev) => ({ ...prev, [doc.documentId]: res.body }))
  }

  async function download(doc: DocumentView) {
    setRowError(({ [doc.documentId]: _, ...rest }) => rest)
    try {
      const result = await api.download(doc.documentId)
      if (result instanceof Blob) saveBlob(result, doc.fileName)
      else setRowError((prev) => ({ ...prev, [doc.documentId]: `HTTP ${result.status}: ${describeError(result.body, result.status)}` }))
    } catch (e) {
      setRowError((prev) => ({ ...prev, [doc.documentId]: e instanceof Error ? e.message : String(e) }))
    }
  }

  const failedUploads = new Map(entry.notUploaded.filter((n) => n.documentId).map((n) => [n.documentId!, n]))
  const rejectedEarly = entry.notUploaded.filter((n) => !n.documentId)

  return (
    <section className="card">
      <div className="card-head">
        <h2>Batch <span className="mono small-text">{entry.batchId}</span></h2>
        <span className="inline">
          {polling ? <span className="busy">polling…</span> : <button className="small" onClick={() => setNonce(nonce + 1)}>Refresh</button>}
        </span>
      </div>

      {batch && (
        <p className="counts">
          {Object.entries(batch.counts).map(([status, count]) => (
            <span key={status}><StatusBadge status={status} /> {count}</span>
          ))}
        </p>
      )}
      {error && <p className="error">{error}</p>}

      {batch && batch.documents.length > 0 && (
        <table className="docs">
          <thead>
            <tr><th>File</th><th>Status</th><th>Type</th><th className="num">Size</th><th>Details</th><th /></tr>
          </thead>
          <tbody>
            {batch.documents.map((doc) => {
              const uploadFailure = failedUploads.get(doc.documentId)
              return (
                <Fragment key={doc.documentId}>
                  <tr>
                    <td title={doc.documentId}>{doc.fileName}</td>
                    <td><StatusBadge status={uploadFailure && !TERMINAL.has(doc.status) ? 'UPLOAD_FAILED' : doc.status} /></td>
                    <td>{doc.typeId ?? '—'}</td>
                    <td className="num">{formatBytes(doc.sizeBytes)}</td>
                    <td className="details">
                      {doc.error && <div><code>{doc.error.code}</code> {doc.error.message}</div>}
                      {uploadFailure && !TERMINAL.has(doc.status) && <div>{uploadFailure.message}</div>}
                      {doc.scan?.verdict && (
                        <div className="muted">
                          scan {doc.scan.verdict}{doc.scan.scannedAt ? ` at ${formatTime(doc.scan.scannedAt)}` : ''}
                        </div>
                      )}
                      {doc.sha256 && <div className="muted mono" title={doc.sha256}>sha256 {doc.sha256.slice(0, 16)}…</div>}
                      {rowError[doc.documentId] && <div className="error">{rowError[doc.documentId]}</div>}
                    </td>
                    <td className="actions">
                      {doc.status === 'STORED' && <button className="small" onClick={() => download(doc)}>Download</button>}
                      <button className="small" onClick={() => toggleJson(doc)}>
                        {doc.documentId in expanded ? 'Hide' : 'JSON'}
                      </button>
                    </td>
                  </tr>
                  {doc.documentId in expanded && (
                    <tr className="json-row">
                      <td colSpan={6}><pre>{JSON.stringify(expanded[doc.documentId], null, 2)}</pre></td>
                    </tr>
                  )}
                </Fragment>
              )
            })}
          </tbody>
        </table>
      )}

      {rejectedEarly.length > 0 && (
        <>
          <h3>Rejected before upload</h3>
          <p className="hint">The Control API refused these at initiation, so no document record exists for them.</p>
          <ul className="plain">
            {rejectedEarly.map((n, i) => (
              <li key={i}>{n.fileName}: <code>{n.code}</code> {n.message}</li>
            ))}
          </ul>
        </>
      )}
    </section>
  )
}
