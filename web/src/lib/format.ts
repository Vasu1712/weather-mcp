// All user-facing times are IST (the market's clock); the API also returns UTC instants.
export const IST_TZ = 'Asia/Kolkata'
export const HOUR_MS = 3_600_000
export const DAY_MS = 24 * HOUR_MS
const IST_OFFSET_MS = 330 * 60_000

const dayFmt = new Intl.DateTimeFormat('en-GB', { timeZone: IST_TZ, day: 'numeric', month: 'short' })
const hourFmt = new Intl.DateTimeFormat('en-GB', { timeZone: IST_TZ, hour: '2-digit', minute: '2-digit', hour12: false })
const dayTimeFmt = new Intl.DateTimeFormat('en-GB', {
  timeZone: IST_TZ,
  weekday: 'short',
  day: 'numeric',
  month: 'short',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
})

export const formatDayIST = (ms: number) => dayFmt.format(ms)
export const formatHourIST = (ms: number) => hourFmt.format(ms)
export const formatDateTimeIST = (ms: number) => `${dayTimeFmt.format(ms)} IST`

/** "2025-05-14T00:00:00Z" -> "14 May 00Z" (model runs are named in UTC) */
export function formatRun(iso: string | null): string {
  if (!iso) return '–'
  const d = new Date(iso)
  const mon = d.toLocaleString('en-GB', { month: 'short', timeZone: 'UTC' })
  return `${d.getUTCDate()} ${mon} ${String(d.getUTCHours()).padStart(2, '0')}Z`
}

/** "2025-05-20T06:00:00Z" -> "20 May 2025" */
export function formatDateUTC(iso: string | null): string {
  if (!iso) return '–'
  return new Date(iso).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })
}

export function formatNumber(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '–'
  return v.toLocaleString('en-IN', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

export function formatSigned(v: number | null | undefined, digits = 1): string {
  if (v === null || v === undefined || Number.isNaN(v)) return '–'
  const sign = v > 0 ? '+' : v < 0 ? '−' : '±'
  return `${sign}${formatNumber(Math.abs(v), digits)}`
}

/** Axis ticks: full numbers under 10,000, compact (2.5K, 10K) on an axis that reaches it. */
export function axisFormatter(maxAbs: number, digits = 0): (v: number) => string {
  if (maxAbs >= 10_000) {
    return (v) => (v === 0 ? '0' : `${(v / 1000).toLocaleString('en-IN', { maximumFractionDigits: 1 })}K`)
  }
  return (v) => v.toLocaleString('en-IN', { maximumFractionDigits: digits })
}

/** IST midnights (as UTC epoch ms) inside [startMs, endMs]; every 6 h for windows up to ~1.5 days. */
export function istTicks(startMs: number, endMs: number): number[] {
  const span = endMs - startMs
  const step = span <= 1.6 * DAY_MS ? 6 * HOUR_MS : span <= 4 * DAY_MS ? 12 * HOUR_MS : DAY_MS
  const first = Math.ceil((startMs + IST_OFFSET_MS) / step) * step - IST_OFFSET_MS
  const ticks: number[] = []
  for (let t = first; t <= endMs; t += step) ticks.push(t)
  return ticks
}

export function tickLabel(ms: number, stepHint: number): string {
  const ist = new Date(ms + IST_OFFSET_MS)
  const isMidnight = ist.getUTCHours() === 0 && ist.getUTCMinutes() === 0
  if (stepHint >= DAY_MS || isMidnight) return formatDayIST(ms)
  return formatHourIST(ms)
}

/** "2025-05-10" + days */
export function addDays(isoDate: string, days: number): string {
  const d = new Date(`${isoDate}T00:00:00Z`)
  d.setUTCDate(d.getUTCDate() + days)
  return d.toISOString().slice(0, 10)
}

/** Window bounds as UTC epoch ms for IST calendar days [start, end]. */
export function windowMs(start: string, end: string): [number, number] {
  return [Date.parse(`${start}T00:00:00+05:30`), Date.parse(`${end}T23:59:59+05:30`)]
}
