/** Backend calls. Every request is recorded in the request log shown at the bottom of the page.
 * HTTP errors are returned, not thrown: this is a test console, the responses are the point. */
import { useSyncExternalStore } from 'react'
import { getAccessToken } from './auth'
import { config } from './config'
import type { BatchView, DocumentTypes, DocumentView, InitiateResponse, PresignedUpload, UploadResponse } from './types'

// --- request log --------------------------------------------------------------------------
export interface LogEntry {
  id: number
  time: Date
  method: string
  url: string
  status: number | null // null: network error
  ms: number
  request?: unknown
  response: unknown
  polling?: boolean
}

const MAX_LOG = 100
let log: LogEntry[] = []
let nextId = 1
const logListeners = new Set<() => void>()

function record(entry: Omit<LogEntry, 'id' | 'time'>): void {
  log = [{ ...entry, id: nextId++, time: new Date() }, ...log].slice(0, MAX_LOG)
  logListeners.forEach((listener) => listener())
}

export function clearLog(): void {
  log = []
  logListeners.forEach((listener) => listener())
}

export function useRequestLog(): LogEntry[] {
  return useSyncExternalStore(
    (listener) => {
      logListeners.add(listener)
      return () => logListeners.delete(listener)
    },
    () => log,
  )
}

// --- transport ----------------------------------------------------------------------------
export interface ApiResponse<T> {
  status: number
  ok: boolean
  body: T
  headers: Headers
}

export class NotSignedIn extends Error {
  constructor() {
    super('Your session ended. Sign in again.')
  }
}

interface SendOptions {
  headers?: Record<string, string>
  body?: BodyInit
  requestSummary?: unknown
  auth?: boolean
  polling?: boolean
}

/** Without a proxy target, Vite would answer /api calls with index.html (HTTP 200). */
function assertProxied(url: string): void {
  if (url.startsWith('/api/') && !config.controlApiTarget) {
    throw new Error('CONTROL_API_URL is not set in web/.env.local (restart npm run dev after setting it)')
  }
  if (url.startsWith('/upload-service/') && !config.uploadServiceTarget) {
    throw new Error('UPLOAD_SERVICE_URL is not set in web/.env.local (restart npm run dev after setting it)')
  }
}

async function send<T>(method: string, url: string, options: SendOptions = {}): Promise<ApiResponse<T>> {
  assertProxied(url)
  const headers: Record<string, string> = { ...options.headers }
  if (options.auth !== false) {
    const token = await getAccessToken()
    if (!token) throw new NotSignedIn()
    headers.Authorization = `Bearer ${token}`
  }
  const started = performance.now()
  let response: Response
  try {
    response = await fetch(url, { method, headers, body: options.body })
  } catch (error) {
    record({ method, url, status: null, ms: performance.now() - started, request: options.requestSummary,
             response: String(error) })
    throw new Error(`Network error calling ${url}: ${String(error)}`)
  }
  const text = await response.text()
  let body: unknown = text
  try {
    body = text ? JSON.parse(text) : null
  } catch {
    // keep text (S3 answers XML)
  }
  record({ method, url, status: response.status, ms: performance.now() - started,
           request: options.requestSummary, response: body, polling: options.polling })
  return { status: response.status, ok: response.ok, body: body as T, headers: response.headers }
}

function json(value: unknown): Pick<SendOptions, 'body' | 'headers' | 'requestSummary'> {
  return { body: JSON.stringify(value), headers: { 'Content-Type': 'application/json' }, requestSummary: value }
}

const idempotency = (key?: string): Record<string, string> => (key ? { 'Idempotency-Key': key } : {})

// --- endpoints ----------------------------------------------------------------------------
/** Control API (proxied at /api) and Upload Service (proxied at /upload-service). */
export const api = {
  documentTypes: () => send<DocumentTypes>('GET', '/api/v1/document-types'),

  batch: (batchId: string, polling = false) =>
    send<BatchView>('GET', `/api/v1/batches/${encodeURIComponent(batchId)}`, { polling }),

  document: (documentId: string) =>
    send<DocumentView>('GET', `/api/v1/documents/${encodeURIComponent(documentId)}`),

  /** Pre-signed channel, step 1: one POST policy per accepted file. */
  initiate: (files: File[], clientReference?: string, idempotencyKey?: string) => {
    const payload = {
      files: files.map((f) => ({ fileName: f.name, contentType: f.type || null, size: f.size })),
      clientReference: clientReference || undefined,
    }
    const request = json(payload)
    return send<InitiateResponse>('POST', '/api/v1/uploads', {
      ...request, headers: { ...request.headers, ...idempotency(idempotencyKey) },
    })
  },

  /** Pre-signed channel, step 2: browser → S3 directly (the policy is the credential). */
  postToS3: (upload: PresignedUpload, file: File) => {
    const form = new FormData()
    Object.entries(upload.fields).forEach(([name, value]) => form.append(name, value))
    form.append('file', file) // S3 requires the file to be the last field
    return send<string | null>('POST', upload.url, {
      body: form, auth: false, requestSummary: { file: file.name, size: file.size, fields: Object.keys(upload.fields) },
    })
  },

  /** Managed channel: one multipart request carries every file. */
  uploadManaged: (files: File[], options: { clientReference?: string; respondAsync: boolean; idempotencyKey?: string }) => {
    const form = new FormData()
    files.forEach((file) => form.append('files', file))
    if (options.clientReference) form.append('clientReference', options.clientReference)
    return send<UploadResponse | { detail?: unknown; code?: string; message?: string }>(
      'POST', '/upload-service/v1/documents', {
        body: form,
        headers: { ...(options.respondAsync ? { Prefer: 'respond-async' } : {}), ...idempotency(options.idempotencyKey) },
        requestSummary: {
          files: files.map((f) => ({ name: f.name, size: f.size, type: f.type })),
          clientReference: options.clientReference, respondAsync: options.respondAsync,
          idempotencyKey: options.idempotencyKey,
        },
      })
  },

  /** Download a STORED document. The dev proxy follows the 302 to S3 (see vite.config.ts). */
  async download(documentId: string): Promise<Blob | ApiResponse<unknown>> {
    const url = `/api/v1/documents/${encodeURIComponent(documentId)}/content`
    assertProxied(url)
    const token = await getAccessToken()
    if (!token) throw new NotSignedIn()
    const started = performance.now()
    const response = await fetch(url, { headers: { Authorization: `Bearer ${token}` } })
    if (response.ok) {
      const blob = await response.blob()
      record({ method: 'GET', url, status: response.status, ms: performance.now() - started,
               response: { bytes: blob.size, contentType: blob.type } })
      return blob
    }
    const text = await response.text()
    let body: unknown = text
    try {
      body = JSON.parse(text)
    } catch {
      // keep text
    }
    record({ method: 'GET', url, status: response.status, ms: performance.now() - started, response: body })
    return { status: response.status, ok: false, body, headers: response.headers }
  },
}

/** Best-effort human-readable message from an error response body. */
export function describeError(body: unknown, status: number): string {
  if (body && typeof body === 'object') {
    const b = body as Record<string, unknown>
    if (typeof b.message === 'string') return b.code ? `${String(b.code)}: ${b.message}` : b.message
    if (typeof b.detail === 'string') return b.detail
    if (b.detail) return JSON.stringify(b.detail)
  }
  if (typeof body === 'string' && body.trim()) return body.trim().slice(0, 300)
  return `HTTP ${status}`
}
