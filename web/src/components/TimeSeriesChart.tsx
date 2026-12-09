import { ChartLine, Table2 } from 'lucide-react'
import { useMemo, useState, type ReactNode } from 'react'
import {
  CartesianGrid,
  Line,
  LineChart,
  ReferenceArea,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
  type TooltipContentProps,
} from 'recharts'
import { axisFormatter, DAY_MS, formatDateTimeIST, formatNumber, formatSigned, istTicks, tickLabel } from '../lib/format'

export interface SeriesSpec {
  key: string
  label: string
  /** CSS colour, e.g. var(--series-1) */
  color: string
  dash?: string
}

export type ChartRow = { x: number } & Record<string, number | null>

interface Props {
  title: string
  rows: ChartRow[]
  series: SeriesSpec[]
  unit: string
  digits: number
  height?: number
  yMin?: number
  domainX?: [number, number]
  /** Tooltip shows a − b, e.g. forecast − actual */
  delta?: { a: string; b: string; label: string }
  bands?: { x1: number; x2: number }[]
  bandLabel?: string
  refLine?: { y: number; label?: string }
  /** Extra tooltip lines for the hovered x (run, lead, source…) */
  tooltipMeta?: (x: number) => ReactNode
  compact?: boolean
  showLegend?: boolean
  allowTable?: boolean
  dimmed?: boolean
}

export function LineKey({ color, dash }: { color: string; dash?: string }) {
  return (
    <svg width="18" height="8" aria-hidden className="shrink-0">
      <line x1="1" y1="4" x2="17" y2="4" stroke={color} strokeWidth="2" strokeDasharray={dash} strokeLinecap="round" />
    </svg>
  )
}

export function TimeSeriesChart({
  title,
  rows,
  series,
  unit,
  digits,
  height = 220,
  yMin,
  domainX,
  delta,
  bands,
  bandLabel,
  refLine,
  tooltipMeta,
  compact = false,
  showLegend = true,
  allowTable = true,
  dimmed = false,
}: Props) {
  const [view, setView] = useState<'chart' | 'table'>('chart')

  const [x0, x1] = useMemo<[number, number]>(() => {
    if (domainX) return domainX
    if (!rows.length) return [0, 1]
    return [rows[0].x, rows[rows.length - 1].x]
  }, [domainX, rows])
  const ticks = useMemo(() => istTicks(x0, x1), [x0, x1])
  const step = ticks.length > 1 ? ticks[1] - ticks[0] : DAY_MS

  const maxAbs = useMemo(() => {
    let m = 0
    for (const r of rows) for (const s of series) m = Math.max(m, Math.abs(r[s.key] ?? 0))
    return Math.max(m, refLine ? Math.abs(refLine.y) : 0)
  }, [rows, series, refLine])
  const yFmt = useMemo(() => axisFormatter(maxAbs, digits > 1 ? 1 : 0), [maxAbs, digits])

  const renderTooltip = (props: TooltipContentProps) => {
    const { active, payload } = props
    if (!active || !payload?.length) return null
    const row = payload[0].payload as ChartRow
    const d = delta && row[delta.a] !== null && row[delta.b] !== null ? (row[delta.a] as number) - (row[delta.b] as number) : null
    return (
      <div className="pointer-events-none min-w-48 rounded-lg bg-surface px-3 py-2 text-xs shadow-lg ring-1 ring-line">
        <div className="mb-1.5 text-ink-2">{formatDateTimeIST(row.x)}</div>
        <div className="space-y-1">
          {series.map((s) => (
            <div key={s.key} className="flex items-center gap-2">
              <LineKey color={s.color} dash={s.dash} />
              <span className="font-semibold tabular-nums text-ink">
                {formatNumber(row[s.key], digits)} {unit}
              </span>
              <span className="text-ink-2">{s.label}</span>
            </div>
          ))}
          {delta && (
            <div className="flex items-center gap-2 border-t border-line pt-1">
              <span className="w-[18px] text-center text-ink-2">Δ</span>
              <span className="font-semibold tabular-nums text-ink">
                {d === null ? '–' : `${formatSigned(d, digits)} ${unit}`}
              </span>
              <span className="text-ink-2">{delta.label}</span>
            </div>
          )}
        </div>
        {tooltipMeta && <div className="mt-1.5 border-t border-line pt-1.5 text-ink-2">{tooltipMeta(row.x)}</div>}
      </div>
    )
  }

  return (
    <figure className={`m-0 transition-opacity ${dimmed ? 'opacity-50' : ''}`} aria-label={title}>
      {(showLegend || allowTable) && (
        <div className="mb-1.5 flex items-start justify-between gap-2">
          {showLegend ? (
            <ul className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-2">
              {series.map((s) => (
                <li key={s.key} className="flex items-center gap-1.5">
                  <LineKey color={s.color} dash={s.dash} />
                  {s.label}
                </li>
              ))}
              {bands?.length && bandLabel ? (
                <li className="flex items-center gap-1.5">
                  <span className="inline-block h-2.5 w-3.5 rounded-sm" style={{ background: 'var(--peak-wash)', boxShadow: 'inset 0 0 0 1px var(--border)' }} />
                  {bandLabel}
                </li>
              ) : null}
            </ul>
          ) : (
            <span />
          )}
          {allowTable && (
            <div className="flex shrink-0 rounded-md ring-1 ring-line" role="group" aria-label="View">
              {(['chart', 'table'] as const).map((v) => (
                <button
                  key={v}
                  type="button"
                  onClick={() => setView(v)}
                  aria-pressed={view === v}
                  title={v === 'chart' ? 'Chart view' : 'Table view'}
                  className={`flex items-center gap-1 px-1.5 py-0.5 text-[11px] first:rounded-l-md last:rounded-r-md ${
                    view === v ? 'bg-ink text-surface' : 'text-ink-2 hover:bg-ink/5'
                  }`}
                >
                  {v === 'chart' ? <ChartLine size={12} /> : <Table2 size={12} />}
                  {v === 'chart' ? 'Chart' : 'Table'}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {view === 'chart' ? (
        <div style={{ height }}>
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={rows} margin={{ top: 6, right: 8, bottom: 0, left: 0 }}>
              <CartesianGrid vertical={false} stroke="var(--grid)" />
              {bands?.map((b) => (
                <ReferenceArea key={b.x1} x1={b.x1} x2={b.x2} fill="var(--peak-wash)" fillOpacity={1} stroke="none" ifOverflow="hidden" />
              ))}
              {refLine && (
                <ReferenceLine
                  y={refLine.y}
                  stroke="var(--axis)"
                  label={
                    refLine.label
                      ? { value: refLine.label, position: 'insideTopLeft', fill: 'var(--text-secondary)', fontSize: 10 }
                      : undefined
                  }
                />
              )}
              <XAxis
                dataKey="x"
                type="number"
                scale="time"
                domain={[x0, x1]}
                ticks={ticks}
                tickFormatter={(v: number) => tickLabel(v, step)}
                stroke="var(--axis)"
                tick={{ fill: 'var(--text-secondary)', fontSize: compact ? 10 : 11 }}
                tickLine={false}
                minTickGap={8}
                height={compact ? 18 : 22}
              />
              <YAxis
                width={compact ? 38 : 44}
                domain={[yMin ?? 'auto', 'auto']}
                tickFormatter={yFmt}
                tick={{ fill: 'var(--text-secondary)', fontSize: compact ? 10 : 11 }}
                axisLine={false}
                tickLine={false}
                tickCount={compact ? 3 : 5}
                allowDecimals={digits > 0}
              />
              <Tooltip
                content={renderTooltip}
                cursor={{ stroke: 'var(--axis)', strokeWidth: 1 }}
                isAnimationActive={false}
                wrapperStyle={{ zIndex: 20, outline: 'none' }}
              />
              {series.map((s) => (
                <Line
                  key={s.key}
                  type="linear"
                  dataKey={s.key}
                  name={s.label}
                  stroke={s.color}
                  strokeWidth={2}
                  strokeDasharray={s.dash}
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  dot={false}
                  activeDot={{ r: 4, stroke: 'var(--surface-1)', strokeWidth: 2, fill: s.color }}
                  connectNulls={false}
                  isAnimationActive={false}
                />
              ))}
            </LineChart>
          </ResponsiveContainer>
        </div>
      ) : (
        <div className="scrollbar-thin overflow-auto rounded-md ring-1 ring-line" style={{ height }}>
          <table className="w-full text-xs tabular-nums">
            <caption className="sr-only">{title}</caption>
            <thead className="sticky top-0 bg-surface text-ink-2">
              <tr>
                <th className="px-2 py-1 text-left font-medium">Time (IST)</th>
                {series.map((s) => (
                  <th key={s.key} className="px-2 py-1 text-right font-medium">
                    {s.label}
                  </th>
                ))}
                {delta && <th className="px-2 py-1 text-right font-medium">Δ {delta.label}</th>}
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => {
                const d = delta && r[delta.a] !== null && r[delta.b] !== null ? (r[delta.a] as number) - (r[delta.b] as number) : null
                return (
                  <tr key={r.x} className="border-t border-line">
                    <td className="px-2 py-0.5 text-left text-ink-2">{formatDateTimeIST(r.x).replace(' IST', '')}</td>
                    {series.map((s) => (
                      <td key={s.key} className="px-2 py-0.5 text-right text-ink">
                        {formatNumber(r[s.key], digits)}
                      </td>
                    ))}
                    {delta && <td className="px-2 py-0.5 text-right text-ink">{formatSigned(d, digits)}</td>}
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
    </figure>
  )
}
