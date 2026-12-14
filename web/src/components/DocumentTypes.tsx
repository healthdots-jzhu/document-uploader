import { useCallback, useEffect, useState } from 'react'
import { api, describeError } from '../api'
import { formatBytes } from '../format'
import type { DocumentTypes as Types } from '../types'

export function DocumentTypes() {
  const [types, setTypes] = useState<Types | null>(null)
  const [error, setError] = useState<string | null>(null)

  const load = useCallback(async () => {
    setError(null)
    try {
      const res = await api.documentTypes()
      if (res.ok) setTypes(res.body)
      else setError(`HTTP ${res.status}: ${describeError(res.body, res.status)}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }, [])

  useEffect(() => {
    void load()
  }, [load])

  return (
    <section className="card">
      <div className="card-head">
        <h2>Accepted types</h2>
        <button className="small" onClick={() => void load()}>Refresh</button>
      </div>
      {error && <p className="error">{error}</p>}
      {types && (
        <>
          <p className="muted">
            Up to {types.maxFilesPerRequest} files and {formatBytes(types.maxRequestSizeBytes)} per managed request.
          </p>
          <table>
            <thead>
              <tr><th>Type</th><th>Extensions</th><th>MIME types</th><th className="num">Max size</th></tr>
            </thead>
            <tbody>
              {types.types.map((t) => (
                <tr key={t.typeId}>
                  <td>{t.typeId}</td>
                  <td>{t.extensions.map((e) => `.${e}`).join(' ')}</td>
                  <td className="muted small-text">{t.mimeTypes.join(', ')}</td>
                  <td className="num">{formatBytes(t.maxSizeBytes)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </section>
  )
}
