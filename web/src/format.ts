export function formatBytes(bytes: number | undefined | null): string {
  if (bytes == null) return '—'
  if (bytes < 1024) return `${bytes} B`
  const units = ['KB', 'MB', 'GB']
  let value = bytes / 1024
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit++
  }
  return `${value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`
}

export function formatTime(value: string | Date): string {
  return new Date(value).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

/** ULIDs are long; the last characters are the random (distinguishing) part. */
export function shortId(id: string): string {
  return id.length > 12 ? `…${id.slice(-8)}` : id
}

export function httpTone(status: number | null | undefined): string {
  if (status == null) return 'bad'
  if (status < 300) return 'ok'
  if (status < 400) return 'info'
  if (status < 500) return 'warn'
  return 'bad'
}
