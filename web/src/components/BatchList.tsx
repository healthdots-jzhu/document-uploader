import { useState } from 'react'
import { addBatch, type BatchEntry, clearBatches, removeBatch } from '../batches'
import { formatTime, shortId } from '../format'
import { HttpBadge } from './Badges'

interface Props {
  batches: BatchEntry[]
  selected: string | null
  onSelect: (batchId: string) => void
}

export function BatchList({ batches, selected, onSelect }: Props) {
  const [lookup, setLookup] = useState('')

  function open() {
    const batchId = lookup.trim().toUpperCase()
    if (!batchId) return
    addBatch({ batchId, channel: 'lookup', createdAt: new Date().toISOString(), notUploaded: [] })
    onSelect(batchId)
    setLookup('')
  }

  return (
    <section className="card">
      <div className="card-head">
        <h2>Batches</h2>
        {batches.length > 0 && <button className="link" onClick={clearBatches}>clear list</button>}
      </div>
      <form className="inline" onSubmit={(e) => { e.preventDefault(); open() }}>
        <input value={lookup} placeholder="Open a batch by ID" spellCheck={false}
               onChange={(e) => setLookup(e.target.value)} />
        <button type="submit" disabled={!lookup.trim()}>Open</button>
      </form>
      {batches.length === 0 ? (
        <p className="muted">Batches you upload appear here.</p>
      ) : (
        <ul className="batches">
          {batches.map((b) => (
            <li key={b.batchId} className={b.batchId === selected ? 'selected' : ''}>
              <button className="batch" onClick={() => onSelect(b.batchId)}>
                <span className="mono" title={b.batchId}>{shortId(b.batchId)}</span>
                <span className="muted">
                  {b.channel}{b.fileCount ? ` · ${b.fileCount} file(s)` : ''} · {formatTime(b.createdAt)}
                </span>
                {b.httpStatus !== undefined && <HttpBadge status={b.httpStatus} />}
              </button>
              <button className="link" aria-label={`Remove batch ${b.batchId}`}
                      onClick={() => removeBatch(b.batchId)}>×</button>
            </li>
          ))}
        </ul>
      )}
    </section>
  )
}
