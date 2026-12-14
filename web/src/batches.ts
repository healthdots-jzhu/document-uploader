/** Recent batches, kept in localStorage so they survive reloads. */
import { useSyncExternalStore } from 'react'

/** A file that never reached quarantine: rejected at initiation, or its S3 POST failed. */
export interface NotUploaded {
  fileName: string
  documentId?: string // set when a record exists (it stays PENDING_UPLOAD until its TTL)
  code: string
  message: string
}

export interface BatchEntry {
  batchId: string
  channel: 'managed' | 'presigned' | 'lookup'
  createdAt: string
  fileCount?: number
  httpStatus?: number
  clientReference?: string
  notUploaded: NotUploaded[]
}

const KEY = 'docsvc.batches'
const MAX = 25
const listeners = new Set<() => void>()
let entries = read()

function read(): BatchEntry[] {
  try {
    return JSON.parse(localStorage.getItem(KEY) ?? '[]') as BatchEntry[]
  } catch {
    return []
  }
}

function write(next: BatchEntry[]): void {
  entries = next.slice(0, MAX)
  localStorage.setItem(KEY, JSON.stringify(entries))
  listeners.forEach((listener) => listener())
}

export function addBatch(entry: BatchEntry): void {
  write([entry, ...entries.filter((e) => e.batchId !== entry.batchId)])
}

export function removeBatch(batchId: string): void {
  write(entries.filter((e) => e.batchId !== batchId))
}

export function clearBatches(): void {
  write([])
}

export function useBatches(): BatchEntry[] {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    () => entries,
  )
}
