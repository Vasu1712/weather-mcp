import { Bot, ChartLine, ChevronLeft, ChevronRight, CloudSun, Info, MapPin, TriangleExclamationPoint, Zap } from 'lucide-react'
import { useMemo } from 'react'
import type { AgentStatus, MetricKey, WeatherResponse } from '../api'
import type { McpState, Selection, WeatherState } from '../hooks/useInspectorData'
import { HOUR_FLAG_LABEL } from '../lib/flags'
import { formatNumber, formatRun, formatSigned, windowMs } from '../lib/format'
import { METRIC_ORDER, METRICS } from '../lib/metrics'
import { AgentPanel, type ChatMessage } from './AgentPanel'
import { McpPanel } from './McpPanel'
import { ProvenanceBanner } from './ProvenanceBanner'
import { TimeSeriesChart, type ChartRow, type SeriesSpec } from './TimeSeriesChart'

export type Tab = 'weather' | 'mcp' | 'agent'

interface Props {
  open: boolean
  setOpen: (v: boolean) => void
  width: number
  tab: Tab
  setTab: (t: Tab) => void
  selection: Selection | null
  weather: WeatherState
  mcp: McpState
  metric: MetricKey
  setMetric: (m: MetricKey) => void
  start: string
  end: string
  onClear: () => void
  chat: {
    messages: ChatMessage[]
    sending: boolean
    onSend: (text: string) => void
    onClear: () => void
    status: AgentStatus | null
    contextLabel: string
    hasPin: boolean
  }
}

export function InspectorDrawer(p: Props) {
  if (!p.open) {
    return (
      <button
        type="button"
        onClick={() => p.setOpen(true)}
        className="pointer-events-auto absolute right-3 top-1/2 flex -translate-y-1/2 items-center gap-1 rounded-l-lg rounded-r-md bg-surface px-1.5 py-3 text-xs text-ink-2 shadow-lg ring-1 ring-line hover:text-ink"
        title="Open inspector"
      >
        <ChevronLeft size={14} />
      </button>
    )
  }
  return (
    <aside
      className="pointer-events-auto absolute bottom-3 right-3 top-3 flex flex-col overflow-hidden rounded-xl bg-page shadow-xl ring-1 ring-line"
      style={{ width: p.width }}
      aria-label="Inspector"
    >
      <div className="flex items-center border-b border-line bg-surface px-1.5">
        {(
          [
            ['weather', 'Weather & Trust', CloudSun],
            ['mcp', 'MCP Forecast', Zap],
            ['agent', 'Ask Agent', Bot],
          ] as const
        ).map(([id, label, Icon]) => (
          <button
            key={id}
            type="button"
            onClick={() => p.setTab(id)}
            aria-selected={p.tab === id}
            role="tab"
            className={`-mb-px flex items-center gap-1.5 border-b-2 px-2.5 py-2.5 text-[13px] font-medium ${
              p.tab === id ? 'border-ink text-ink' : 'border-transparent text-ink-2 hover:text-ink'
            }`}
          >
            <Icon size={14} aria-hidden />
            {label}
          </button>
        ))}
        <button type="button" onClick={() => p.setOpen(false)} className="ml-auto rounded-md p-1.5 text-ink-2 hover:bg-ink/5" title="Collapse inspector">
          <ChevronRight size={15} />
        </button>
      </div>

      {p.tab === 'agent' ? (
        <AgentPanel {...p.chat} />
      ) : (
        <div className="scrollbar-thin flex-1 overflow-y-auto">
          {p.tab === 'weather' ? (
            <WeatherTab {...p} />
          ) : (
            <div className="p-3">
              <McpPanel state={p.mcp} start={p.start} end={p.end} />
            </div>
          )}
        </div>
      )}
    </aside>
  )
}

function EmptyState() {
  return (
    <div className="space-y-3 p-4 text-sm text-ink-2">
      <p className="text-ink">Select something on the map to see its curated hourly weather and how far to trust it.</p>
      <ul className="space-y-2 text-xs">
        <li className="flex gap-2">
          <ChartLine size={14} className="mt-0.5 shrink-0" />
          <span>
            <b className="text-ink">District / State mode:</b> click a polygon. Colours show the spatial trust category (legend, bottom left).
          </span>
        </li>
        <li className="flex gap-2">
          <MapPin size={14} className="mt-0.5 shrink-0" />
          <span>
            <b className="text-ink">Drop pin:</b> click anywhere (or outside the polygons) for a point interpolated from the grid, compared with its district average.
          </span>
        </li>
      </ul>
      <div className="rounded-lg bg-surface p-3 text-xs ring-1 ring-line">
        <div className="mb-1 font-medium text-ink">Walkthrough</div>
        <ol className="list-decimal space-y-1 pl-4">
          <li>Vizag (AP): coastal land-sea mask, 3 Bay of Bengal cells removed.</li>
          <li>Sikkim: complex terrain, grid nodes from ~950 to ~5,900 m.</li>
          <li>Drop a pin on a solar park (e.g. NP Kunta, Anantapur): point vs district average.</li>
          <li>
            Run <code className="rounded bg-ink/5 px-1">python3 src/revision_demo.py prelim</code>, then Reload: ERA5_FINAL turns into
            ERA5T_PRELIM; <code className="rounded bg-ink/5 px-1">final</code> flips it back as v2.
          </li>
        </ol>
      </div>
    </div>
  )
}

function WeatherTab({ selection, weather, metric, setMetric, start, end, onClear }: Props) {
  if (!selection) return <EmptyState />
  if (weather.error) {
    return (
      <div className="p-3">
        <div className="rounded-lg bg-critical/10 p-3 text-xs text-ink ring-1 ring-critical/40">
          <div className="mb-1 flex items-center gap-1.5 font-semibold">
            <TriangleExclamationPoint size={14} className="text-critical" /> No data for this selection
          </div>
          <p className="text-ink-2">{weather.error}</p>
          <button type="button" onClick={onClear} className="mt-2 rounded-md bg-ink px-2 py-1 text-surface">
            Clear selection
          </button>
        </div>
      </div>
    )
  }
  if (!weather.primary) return <div className="p-4 text-xs text-ink-2">Loading…</div>
  return (
    <WeatherBody
      data={weather.primary}
      comparison={weather.comparison}
      loading={weather.loading}
      metric={metric}
      setMetric={setMetric}
      start={start}
      end={end}
      onClear={onClear}
    />
  )
}

function WeatherBody({
  data,
  comparison,
  loading,
  metric,
  setMetric,
  start,
  end,
  onClear,
}: {
  data: WeatherResponse
  comparison: WeatherResponse | null
  loading: boolean
  metric: MetricKey
  setMetric: (m: MetricKey) => void
  start: string
  end: string
  onClear: () => void
}) {
  const spec = METRICS[metric]
  const domainX = useMemo(() => windowMs(start, end), [start, end])
  const byX = useMemo(() => new Map(data.series.map((r) => [Date.parse(r.t_utc), r])), [data])
  const districtName = data.point?.containing_region?.district_name

  const rows: ChartRow[] = useMemo(() => {
    const comp = new Map((comparison?.series ?? []).map((r) => [r.t_utc, r[`act_${metric}`]]))
    return data.series.map((r) => ({
      x: Date.parse(r.t_utc),
      actual: r[`act_${metric}`],
      forecast: r[`fc_${metric}`],
      district: comparison ? (comp.get(r.t_utc) ?? null) : null,
    }))
  }, [data, comparison, metric])

  const gate = data.as_of.mode !== 'latest'
  const series: SeriesSpec[] = [
    { key: 'actual', label: 'Actual (reanalysis)', color: 'var(--series-1)' },
    { key: 'forecast', label: gate ? 'Forecast (D-1 gate run)' : 'Forecast (latest run)', color: 'var(--series-2)', dash: '6 4' },
  ]
  if (comparison) series.push({ key: 'district', label: `${districtName} district avg (actual)`, color: 'var(--series-3)' })

  const st = data.stats[metric]
  // Point vs district: mean difference of actuals over the window
  const pointVsDistrict = useMemo(() => {
    if (!comparison) return null
    const diffs = rows.filter((r) => r.actual !== null && r.district !== null).map((r) => (r.actual as number) - (r.district as number))
    return diffs.length ? diffs.reduce((a, b) => a + b, 0) / diffs.length : null
  }, [rows, comparison])

  return (
    <div className="space-y-3 p-3">
      <div className="sticky top-0 z-10 -mx-3 -mt-3 bg-page px-3 pb-1 pt-3">
        <ProvenanceBanner data={data} dimmed={loading} onClear={onClear} />
      </div>

      <div role="radiogroup" aria-label="Metric" className="flex rounded-lg bg-ink/[0.05] p-0.5">
        {METRIC_ORDER.map((m) => {
          const Icon = METRICS[m].icon
          return (
            <button
              key={m}
              type="button"
              role="radio"
              aria-checked={metric === m}
              onClick={() => setMetric(m)}
              className={`flex flex-1 items-center justify-center gap-1 rounded-md px-1.5 py-1.5 text-xs font-medium ${
                metric === m ? 'bg-surface text-ink shadow-sm ring-1 ring-line' : 'text-ink-2 hover:text-ink'
              }`}
            >
              <Icon size={13} aria-hidden />
              {METRICS[m].short}
            </button>
          )
        })}
      </div>

      <section className="rounded-xl bg-surface p-3 ring-1 ring-line">
        <div className="mb-1 flex items-baseline justify-between gap-2">
          <h3 className="text-[13px] font-semibold text-ink">
            {spec.label} · {spec.unit}
          </h3>
          <span className="text-[11px] text-ink-2">{gate ? 'As-of D-1 12:00 IST' : 'Latest known'}</span>
        </div>
        <TimeSeriesChart
          title={`${spec.label}: actual vs forecast`}
          rows={rows}
          series={series}
          unit={spec.unit}
          digits={spec.digits}
          height={230}
          yMin={spec.yMin}
          domainX={domainX}
          dimmed={loading}
          delta={{ a: 'forecast', b: 'actual', label: 'forecast − actual' }}
          tooltipMeta={(x) => {
            const r = byX.get(x)
            if (!r) return null
            const words = r.flags.map((f) => HOUR_FLAG_LABEL[f] ?? f)
            return (
              <div className="space-y-0.5">
                <div>
                  Actual: <span className="font-mono">{r.source_id ?? '–'}</span>
                  {r.revision_rank ? ` v${r.revision_rank}` : ''}
                </div>
                <div>
                  Forecast: {r.run_time_utc ? `${formatRun(r.run_time_utc)} run · lead ${r.lead_time_hours} h` : 'no run at as-of'}
                </div>
                {words.length > 0 && <div className="text-ink">Flags: {words.join(', ')}</div>}
              </div>
            )
          }}
        />
        <dl className="mt-2 grid grid-cols-4 gap-2 border-t border-line pt-2 text-[11px]">
          <div>
            <dt className="text-ink-2">Forecast MAE</dt>
            <dd className="font-semibold text-ink">
              {formatNumber(st.mae, spec.digits + 1)} {spec.unit}
            </dd>
          </div>
          <div>
            <dt className="text-ink-2">Bias</dt>
            <dd className="font-semibold text-ink">
              {formatSigned(st.bias, spec.digits + 1)} {spec.unit}
            </dd>
          </div>
          <div>
            <dt className="text-ink-2">RMSE</dt>
            <dd className="font-semibold text-ink">
              {formatNumber(st.rmse, spec.digits + 1)} {spec.unit}
            </dd>
          </div>
          <div>
            <dt className="text-ink-2">Paired hours</dt>
            <dd className="font-semibold text-ink">{st.n}</dd>
          </div>
        </dl>
        {pointVsDistrict !== null && (
          <p className="mt-2 text-[11px] text-ink-2">
            Pin vs {districtName} district average: <b className="text-ink">{formatSigned(pointVsDistrict, spec.digits + 1)} {spec.unit}</b> mean
            difference in actuals.
          </p>
        )}
      </section>

      <p className="flex gap-1.5 text-[11px] leading-snug text-ink-2">
        <Info size={13} className="mt-px shrink-0" aria-hidden />
        {gate
          ? 'Forecast = newest ECMWF 00Z run issued by 12:00 IST the day before each delivery day (what a bidder knew). Actuals are the best reanalysis known today and are shown for verification only.'
          : 'Forecast = newest run covering each hour (shortest lead). Switch As-of to D-1 gate closure to see what was known at bid time.'}
      </p>
    </div>
  )
}
