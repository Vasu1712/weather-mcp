import { ArrowDown, ArrowUp, CloudSun, Info } from 'lucide-react'
import { useMemo } from 'react'
import type { McpResponse, McpRow } from '../api'
import { formatNumber, HOUR_MS, windowMs } from '../lib/format'
import type { McpState } from '../hooks/useInspectorData'
import { TimeSeriesChart, type ChartRow, type SeriesSpec } from './TimeSeriesChart'

const rupees = (v: number | null | undefined) => (v === null || v === undefined ? '–' : `₹${formatNumber(v, 0)}`)

function StatTile({ label, value, sub, delta }: { label: string; value: string; sub: string; delta?: number | null }) {
  // Lower MAE is better: a negative delta vs the baseline is an improvement
  const hasDelta = delta !== undefined && delta !== null
  const better = hasDelta && delta < 0
  const worse = hasDelta && delta > 0
  const verdict = better ? 'better' : worse ? 'worse' : 'same'
  return (
    <div className="min-w-0 rounded-lg bg-surface p-2.5 ring-1 ring-line">
      <div className="truncate text-[11px] text-ink-2">{label}</div>
      <div className="mt-0.5 text-lg font-semibold leading-tight text-ink">
        {value}
        <span className="ml-0.5 text-[11px] font-normal text-ink-2">/MWh</span>
      </div>
      {hasDelta && (
        <div
          className={`mt-0.5 flex items-center gap-0.5 whitespace-nowrap text-[11px] ${
            better ? 'text-success-text' : worse ? 'text-danger-text' : 'text-ink-2'
          }`}
          title={`${rupees(Math.abs(delta))} ${verdict} than the persistence baseline`}
        >
          {better ? <ArrowDown size={11} aria-hidden /> : worse ? <ArrowUp size={11} aria-hidden /> : null}
          <span className="font-semibold">
            {delta > 0 ? '+' : delta < 0 ? '−' : '±'}
            {rupees(Math.abs(delta))}
          </span>
          <span className="text-ink-2">vs baseline</span>
          <span className="sr-only">({verdict})</span>
        </div>
      )}
      <div className="mt-0.5 truncate text-[11px] text-ink-2" title={sub}>
        {sub}
      </div>
    </div>
  )
}

function peakBands(rows: McpRow[]): { x1: number; x2: number }[] {
  const bands: { x1: number; x2: number }[] = []
  for (const r of rows) {
    if (!r.is_evening_peak) continue
    const t = Date.parse(r.t_utc)
    const last = bands[bands.length - 1]
    if (last && t - last.x2 <= 1000) last.x2 = t + HOUR_MS
    else bands.push({ x1: t, x2: t + HOUR_MS })
  }
  return bands
}

interface Props {
  state: McpState
  start: string
  end: string
}

export function McpPanel({ state, start, end }: Props) {
  const { data, loading, error } = state
  if (error) {
    return <div className="rounded-lg bg-critical/10 p-3 text-xs text-ink ring-1 ring-critical/40">MCP forecast unavailable: {error}</div>
  }
  if (!data) return <div className="p-3 text-xs text-ink-2">Loading MCP forecast…</div>
  return <McpBody data={data} dimmed={loading} start={start} end={end} />
}

function McpBody({ data, dimmed, start, end }: { data: McpResponse; dimmed: boolean; start: string; end: string }) {
  const operational = data.as_of.mode !== 'latest'
  const domainX = useMemo(() => windowMs(start, end), [start, end])

  const rows: ChartRow[] = useMemo(
    () =>
      data.series.map((r) => ({
        x: Date.parse(r.t_utc),
        actual: r.actual_mcp,
        predicted: r.predicted_mcp,
        baseline: r.baseline_mcp,
        cdh_delhi: r.cdh_delhi,
        cdh_vizag: r.cdh_vizag,
        ghi_vizag: r.ghi_vizag,
      })),
    [data],
  )
  const bands = useMemo(() => peakBands(data.series), [data])
  const byX = useMemo(() => new Map(data.series.map((r) => [Date.parse(r.t_utc), r])), [data])

  const series: SeriesSpec[] = [
    { key: 'actual', label: 'Actual MCP', color: 'var(--series-1)' },
    { key: 'predicted', label: `Predicted (${data.model})`, color: 'var(--series-2)', dash: '6 4' },
    { key: 'baseline', label: 'Baseline: persistence t−24h', color: 'var(--series-3)', dash: '2 3' },
  ]
  // Weather inputs take the weather tab's convention: blue solid = actual, orange dashed = forecast
  const wxColor = operational ? 'var(--series-2)' : 'var(--series-1)'
  const wxDash = operational ? '6 4' : undefined
  const s = data.summary
  const maxImp = Math.max(...data.drivers.map((d) => d.importance), 0.0001)

  if (!s) {
    return <div className="p-3 text-xs text-ink-2">No MCP test hours in this window (the evaluation covers 10 May 06:00 – 16 May 23:00 IST).</div>
  }

  return (
    <div className={`space-y-3 transition-opacity ${dimmed ? 'opacity-50' : ''}`}>
      <div className="rounded-lg bg-ink/[0.03] p-2.5 text-xs ring-1 ring-line">
        <div className="flex items-center gap-1.5 font-medium text-ink">
          <CloudSun size={14} className="text-ink-2" aria-hidden />
          Weather input: {operational ? 'ECMWF D-1 00Z forecast (operational)' : 'ERA5 actual weather (oracle)'}
        </div>
        <p className="mt-0.5 text-ink-2">
          {data.weather_input}. All-India IEX DAM price, so the map selection does not change this tab; switch
          <span className="font-medium text-ink"> As-of</span> to compare oracle and operational weather.
        </p>
      </div>

      <div className="grid grid-cols-3 gap-2">
        <StatTile
          label="Model MAE"
          value={rupees(s.model.mae)}
          sub={data.model.replace('Residual Gradient Boosting', 'Residual GBR')}
          delta={s.model.mae - s.baseline.mae}
        />
        <StatTile
          label="Evening peak MAE"
          value={rupees(s.model.evening_peak_mae)}
          sub={`18:00–22:59 IST · ${s.evening_peak_hours} h`}
          delta={
            s.model.evening_peak_mae !== null && s.baseline.evening_peak_mae !== null
              ? s.model.evening_peak_mae - s.baseline.evening_peak_mae
              : null
          }
        />
        <StatTile label="Baseline MAE" value={rupees(s.baseline.mae)} sub="Persistence (t−24h)" />
      </div>

      <div className="rounded-lg bg-surface p-2.5 ring-1 ring-line">
        <div className="mb-1 flex items-baseline justify-between gap-2">
          <h3 className="text-[13px] font-semibold text-ink">Hourly MCP, Rs/MWh</h3>
          <span className="text-[11px] text-ink-2">
            {s.hours} h · {s.price_cap_hours} h at the ₹10,000 CERC cap (top line)
          </span>
        </div>
        <TimeSeriesChart
          title="Hourly IEX DAM MCP: actual vs predicted vs baseline"
          rows={rows}
          series={series}
          unit="Rs/MWh"
          digits={0}
          height={210}
          yMin={0}
          domainX={domainX}
          bands={bands}
          bandLabel="Evening peak 18:00–22:59 IST"
          refLine={{ y: 10000 }}
          delta={{ a: 'predicted', b: 'actual', label: 'predicted − actual' }}
          tooltipMeta={(x) => {
            const r = byX.get(x)
            return r ? `IST hour ${String(r.hour_ist).padStart(2, '0')}:00${r.is_evening_peak ? ' · evening peak' : ''}` : null
          }}
        />
      </div>

      <div className="rounded-lg bg-surface p-2.5 ring-1 ring-line">
        <div className="mb-1 flex items-baseline justify-between gap-2">
          <h3 className="text-[13px] font-semibold text-ink">Weather the model saw</h3>
          <span className="flex items-center gap-1 text-[11px] text-ink-2">
            <svg width="18" height="8" aria-hidden>
              <line x1="1" y1="4" x2="17" y2="4" stroke={wxColor} strokeWidth="2" strokeDasharray={wxDash} strokeLinecap="round" />
            </svg>
            {operational ? 'D-1 forecast' : 'ERA5 actual'}
          </span>
        </div>
        <div className="space-y-2">
          {(
            [
              ['cdh_delhi', 'Delhi cooling degree hours', '°C above 24', 1],
              ['cdh_vizag', 'Vizag cooling degree hours', '°C above 24', 1],
              ['ghi_vizag', 'Vizag (AP) solar GHI', 'W/m²', 0],
            ] as const
          ).map(([key, label, unit, digits]) => (
            <div key={key}>
              <div className="text-[11px] text-ink-2">
                {label} <span className="text-ink-2/80">({unit})</span>
              </div>
              <TimeSeriesChart
                title={label}
                rows={rows}
                series={[{ key, label, color: wxColor, dash: wxDash }]}
                unit={unit}
                digits={digits}
                height={64}
                yMin={0}
                domainX={domainX}
                bands={bands}
                compact
                showLegend={false}
                allowTable={false}
              />
            </div>
          ))}
        </div>
      </div>

      <div className="rounded-lg bg-surface p-2.5 ring-1 ring-line">
        <h3 className="text-[13px] font-semibold text-ink">Top drivers of ΔMCP</h3>
        <p className="mb-2 text-[11px] text-ink-2">
          {data.model} feature importance (trained on {data.trained.train_hours?.toLocaleString('en-IN')} h,{' '}
          {data.trained.train_window}). Weather features highlighted.
        </p>
        <ul className="space-y-1">
          {data.drivers.map((d) => (
            <li key={d.feature} className="grid grid-cols-[1fr_92px_40px] items-center gap-2 text-[11px]">
              <span className={`truncate ${d.is_weather ? 'font-medium text-ink' : 'text-ink-2'}`} title={d.feature}>
                {d.label}
              </span>
              <span className="h-2 rounded-r-sm" style={{ width: `${(d.importance / maxImp) * 100}%`, background: d.is_weather ? 'var(--series-1)' : 'var(--muted-mark)' }} />
              <span className="text-right tabular-nums text-ink">{(d.importance * 100).toFixed(1)}%</span>
            </li>
          ))}
        </ul>
        {data.top_weather_drivers.length > 0 && (
          <p className="mt-2 flex gap-1 text-[11px] text-ink-2">
            <Info size={12} className="mt-0.5 shrink-0" aria-hidden />
            Weather adds{' '}
            {(data.top_weather_drivers.reduce((a, d) => a + d.importance, 0) * 100).toFixed(1)}% of the importance across its top{' '}
            {data.top_weather_drivers.length} features; market lags and the calendar dominate.
          </p>
        )}
      </div>

      <div className="rounded-lg bg-surface p-2.5 ring-1 ring-line">
        <h3 className="mb-1.5 text-[13px] font-semibold text-ink">All models over this window</h3>
        <table className="w-full text-[11px] tabular-nums">
          <thead className="text-ink-2">
            <tr>
              <th className="py-0.5 text-left font-medium">Model</th>
              <th className="py-0.5 text-right font-medium">MAE</th>
              <th className="py-0.5 text-right font-medium">RMSE</th>
              <th className="py-0.5 text-right font-medium">Peak MAE</th>
              <th className="py-0.5 text-right font-medium">MAPE</th>
            </tr>
          </thead>
          <tbody>
            {data.models.map((m) => {
              const best = (k: 'mae' | 'rmse' | 'evening_peak_mae' | 'mape_pct') =>
                m[k] === Math.min(...data.models.map((o) => o[k] ?? Infinity)) ? 'font-semibold text-ink' : 'text-ink-2'
              return (
                <tr key={m.key} className="border-t border-line">
                  <td className={`py-0.5 ${m.model === data.model ? 'font-medium text-ink' : 'text-ink-2'}`}>{m.model}</td>
                  <td className={`py-0.5 text-right ${best('mae')}`}>{formatNumber(m.mae, 0)}</td>
                  <td className={`py-0.5 text-right ${best('rmse')}`}>{formatNumber(m.rmse, 0)}</td>
                  <td className={`py-0.5 text-right ${best('evening_peak_mae')}`}>{formatNumber(m.evening_peak_mae, 0)}</td>
                  <td className={`py-0.5 text-right ${best('mape_pct')}`}>{formatNumber(m.mape_pct, 1)}%</td>
                </tr>
              )
            })}
          </tbody>
        </table>
        <p className="mt-1 text-[11px] text-ink-2">Bold = best in column. Rs/MWh except MAPE.</p>
      </div>
    </div>
  )
}
