import { httpTone } from '../format'

const STATUS_TONE: Record<string, string> = {
  STORED: 'ok',
  REJECTED: 'bad',
  INFECTED: 'bad',
  FAILED: 'bad',
  SCAN_FAILED: 'warn',
  UPLOAD_FAILED: 'bad',
}

export function StatusBadge({ status }: { status: string }) {
  const tone = STATUS_TONE[status] ?? 'busy'
  return <span className={`badge badge-${tone}`}>{status}</span>
}

export function HttpBadge({ status }: { status: number | null | undefined }) {
  return <span className={`badge badge-${httpTone(status)}`}>{status ?? 'ERR'}</span>
}
