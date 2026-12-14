import { useRef, useState } from 'react'
import { api, describeError } from '../api'
import { type BatchEntry, type NotUploaded } from '../batches'
import { formatBytes } from '../format'
import { expectations, makeSample, SAMPLES } from '../samples'
import type { InitiatedDocument } from '../types'

type Channel = 'managed' | 'presigned'
type Tone = 'ok' | 'warn' | 'bad' | 'info'

const CHANNELS: Record<Channel, { title: string; scope: string; description: string }> = {
  managed: {
    title: 'Managed',
    scope: 'docs/write',
    description: 'One multipart POST to the Upload Service, which stores the files in quarantine.',
  },
  presigned: {
    title: 'Pre-signed',
    scope: 'docs/presign',
    description: 'POST /v1/uploads to the Control API, then the browser posts each file straight to S3.',
  },
}

const MANAGED_OUTCOME: Record<number, { tone: Tone; text: string }> = {
  201: { tone: 'ok', text: 'HTTP 201: every document was stored.' },
  207: { tone: 'warn', text: 'HTTP 207: some documents were stored, others were not.' },
  422: { tone: 'bad', text: 'HTTP 422: no document was stored.' },
  202: { tone: 'info', text: 'HTTP 202: still processing. The batch view keeps polling.' },
}

async function mapLimit<T>(items: T[], limit: number, fn: (item: T) => Promise<void>): Promise<void> {
  let next = 0
  const worker = async () => {
    while (next < items.length) await fn(items[next++])
  }
  await Promise.all(Array.from({ length: Math.min(limit, items.length) }, worker))
}

function s3Message(body: unknown): string {
  const match = typeof body === 'string' ? /<Message>([\s\S]*?)<\/Message>/.exec(body) : null
  return match ? match[1] : 'upload rejected'
}

interface Props {
  scopes: string[]
  onUploaded: (entry: BatchEntry) => void
}

export function UploadForm({ scopes, onUploaded }: Props) {
  const [files, setFiles] = useState<File[]>([])
  const [channel, setChannel] = useState<Channel>('managed')
  const [respondAsync, setRespondAsync] = useState(false)
  const [clientReference, setClientReference] = useState('')
  const [idempotencyKey, setIdempotencyKey] = useState('')
  const [busy, setBusy] = useState<string | null>(null)
  const [outcome, setOutcome] = useState<{ tone: Tone; text: string } | null>(null)
  const [dragging, setDragging] = useState(false)
  const input = useRef<HTMLInputElement>(null)

  const addFiles = (list: FileList | File[]) => setFiles((prev) => [...prev, ...Array.from(list)])
  const requiredScope = CHANNELS[channel].scope
  const totalBytes = files.reduce((sum, f) => sum + f.size, 0)

  const entry = (batchId: string, httpStatus: number, notUploaded: NotUploaded[]): BatchEntry => ({
    batchId, channel, httpStatus, notUploaded, fileCount: files.length,
    createdAt: new Date().toISOString(), clientReference: clientReference || undefined,
  })

  async function submitManaged() {
    setBusy(respondAsync ? 'Uploading…' : 'Uploading, then waiting up to ~25 s for the pipeline…')
    const res = await api.uploadManaged(files, {
      clientReference: clientReference || undefined, respondAsync, idempotencyKey: idempotencyKey || undefined,
    })
    const body = res.body
    if (!body || typeof body !== 'object' || !('batchId' in body)) {
      setOutcome({ tone: 'bad', text: `HTTP ${res.status}: ${describeError(body, res.status)}` })
      return
    }
    onUploaded(entry(body.batchId, res.status, []))
    const known = MANAGED_OUTCOME[res.status] ?? { tone: 'warn' as Tone, text: `HTTP ${res.status}` }
    const replayed = res.headers.get('Idempotent-Replayed') ? ' (Replayed: the idempotency key was seen before.)' : ''
    setOutcome({ tone: known.tone, text: known.text + replayed })
  }

  async function submitPresigned() {
    setBusy('Requesting upload URLs…')
    const res = await api.initiate(files, clientReference || undefined, idempotencyKey || undefined)
    const body = res.body
    if (!body || typeof body !== 'object' || !('batchId' in body)) {
      setOutcome({ tone: 'bad', text: `HTTP ${res.status}: ${describeError(body, res.status)}` })
      return
    }
    const notUploaded: NotUploaded[] = body.documents
      .filter((d) => !d.upload)
      .map((d) => ({ fileName: d.fileName, code: d.error?.code ?? 'REJECTED',
                     message: d.error?.message ?? 'Rejected before upload' }))
    const accepted = body.documents.filter((d): d is InitiatedDocument & { upload: NonNullable<InitiatedDocument['upload']> } =>
      Boolean(d.upload))

    let done = 0
    setBusy(`Uploading 0/${accepted.length} file(s) directly to S3…`)
    await mapLimit(accepted, 4, async (doc) => {
      const file = files[doc.index]
      try {
        const s3 = await api.postToS3(doc.upload, file)
        if (!s3.ok) {
          notUploaded.push({ fileName: doc.fileName, documentId: doc.documentId, code: 'UPLOAD_FAILED',
                             message: `S3 answered HTTP ${s3.status}: ${s3Message(s3.body)}` })
        }
      } catch (e) {
        notUploaded.push({ fileName: doc.fileName, documentId: doc.documentId, code: 'UPLOAD_FAILED',
                           message: e instanceof Error ? e.message : String(e) })
      }
      setBusy(`Uploading ${++done}/${accepted.length} file(s) directly to S3…`)
    })

    onUploaded(entry(body.batchId, res.status, notUploaded))
    const uploaded = accepted.length - notUploaded.filter((n) => n.documentId).length
    const replayed = res.headers.get('Idempotent-Replayed') ? ' Initiation was replayed from the idempotency store.' : ''
    setOutcome({
      tone: uploaded === files.length ? 'ok' : uploaded ? 'warn' : 'bad',
      text: `HTTP ${res.status} from /v1/uploads. ${uploaded} of ${files.length} file(s) uploaded to S3; `
        + `the pipeline takes it from there.${replayed}`,
    })
  }

  async function submit() {
    setOutcome(null)
    try {
      await (channel === 'managed' ? submitManaged() : submitPresigned())
    } catch (e) {
      setOutcome({ tone: 'bad', text: e instanceof Error ? e.message : String(e) })
    } finally {
      setBusy(null)
    }
  }

  return (
    <section className="card">
      <h2>Upload</h2>

      <div className="segmented" role="radiogroup" aria-label="Upload channel">
        {(Object.keys(CHANNELS) as Channel[]).map((c) => (
          <button key={c} role="radio" aria-checked={channel === c} className={channel === c ? 'active' : ''}
                  onClick={() => setChannel(c)}>
            {CHANNELS[c].title}
          </button>
        ))}
      </div>
      <p className="hint">
        {CHANNELS[channel].description} Needs <code>{requiredScope}</code>.
      </p>
      {!scopes.includes(requiredScope) && (
        <p className="warn-text">Your token lacks {requiredScope}: expect HTTP 401 or 403.</p>
      )}

      <div className={`dropzone ${dragging ? 'dragging' : ''}`}
           onDragOver={(e) => { e.preventDefault(); setDragging(true) }}
           onDragLeave={() => setDragging(false)}
           onDrop={(e) => { e.preventDefault(); setDragging(false); addFiles(e.dataTransfer.files) }}>
        <p>Drop files here, or</p>
        <button onClick={() => input.current?.click()}>Choose files</button>
        <input ref={input} type="file" multiple hidden
               onChange={(e) => { if (e.target.files) addFiles(e.target.files); e.target.value = '' }} />
      </div>

      <div className="samples">
        <span className="muted">Add a test file:</span>
        {SAMPLES.map((s) => (
          <button key={s.label} className="small" title={`Expected: ${s.expect}`}
                  onClick={() => addFiles([makeSample(s)])}>
            {s.label}
          </button>
        ))}
      </div>

      {files.length > 0 && (
        <table className="files">
          <tbody>
            {files.map((file, i) => (
              <tr key={i}>
                <td>
                  {file.name}
                  {expectations.has(file) && <div className="hint">expect {expectations.get(file)}</div>}
                </td>
                <td className="muted">{file.type || 'no type'}</td>
                <td className="num">{formatBytes(file.size)}</td>
                <td className="num">
                  <button className="link" aria-label={`Remove ${file.name}`}
                          onClick={() => setFiles(files.filter((_, j) => j !== i))}>remove</button>
                </td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr>
              <td colSpan={2} className="muted">{files.length} file(s)</td>
              <td className="num">{formatBytes(totalBytes)}</td>
              <td className="num"><button className="link" onClick={() => setFiles([])}>clear</button></td>
            </tr>
          </tfoot>
        </table>
      )}

      <div className="options">
        <label>
          Client reference
          <input value={clientReference} maxLength={256} placeholder="optional"
                 onChange={(e) => setClientReference(e.target.value)} />
        </label>
        <label>
          Idempotency-Key
          <span className="inline">
            <input value={idempotencyKey} placeholder="not sent" spellCheck={false}
                   onChange={(e) => setIdempotencyKey(e.target.value)} />
            <button className="small" onClick={() => setIdempotencyKey(crypto.randomUUID())}>New</button>
          </span>
          <span className="hint">Send the same key and files again to see the stored response replayed.</span>
        </label>
        {channel === 'managed' && (
          <label className="check">
            <input type="checkbox" checked={respondAsync} onChange={(e) => setRespondAsync(e.target.checked)} />
            <span><code>Prefer: respond-async</code> (answer 202 at once instead of waiting)</span>
          </label>
        )}
      </div>

      <button className="primary" disabled={!files.length || busy !== null} onClick={submit}>
        Upload {files.length || ''} file{files.length === 1 ? '' : 's'}
      </button>
      {busy && <p className="busy">{busy}</p>}
      {outcome && <p className={`outcome tone-${outcome.tone}`}>{outcome.text}</p>}
    </section>
  )
}
