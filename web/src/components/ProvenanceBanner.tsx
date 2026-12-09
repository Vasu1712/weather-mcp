import { CircleCheck, Hourglass, MapPin, RotateCcwClock, Shapes, TriangleExclamationPoint, X } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import type { ActualSource, DqFlag, WeatherResponse } from '../api'
import { FLAG_ICON, SEVERITY_STYLE, sortFlags } from '../lib/flags'
import { formatDateUTC, formatRun } from '../lib/format'

const METHOD_LABEL: Record<string, string> = {
  land_area_weighted_intersection: 'Equal-area land intersection',
  small_district_idw_4nn: '4-nearest land-node IDW',
  population_weighted_districts: 'Population-weighted districts',
  'bilinear_0.25deg': 'Bilinear, 0.25° grid',
  'bilinear_0.50deg': 'Bilinear, 0.50° grid',
  land_idw_4nn: 'Land-only IDW, 4 nodes',
}

function Chip({ tone, icon, children, title }: { tone: 'good' | 'warn' | 'neutral'; icon?: ReactNode; children: ReactNode; title?: string }) {
  const ring = tone === 'good' ? 'ring-good/45 bg-good/8' : tone === 'warn' ? 'ring-warning/60 bg-warning/12' : 'ring-line bg-ink/[0.03]'
  return (
    <span title={title} className={`inline-flex items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] font-medium text-ink ring-1 ${ring}`}>
      {icon}
      {children}
    </span>
  )
}

function SourceChip({ s }: { s: ActualSource }) {
  const prelim = s.source_id === 'ERA5T_PRELIM'
  const revised = (s.revision_rank ?? 1) > 1
  return (
    <Chip
      tone={prelim ? 'warn' : 'good'}
      title={`Published ${formatDateUTC(s.published_utc)}`}
      icon={
        prelim ? (
          <Hourglass size={12} className="text-warning" aria-hidden />
        ) : revised ? (
          <RotateCcwClock size={12} className="text-good" aria-hidden />
        ) : (
          <CircleCheck size={12} className="text-good" aria-hidden />
        )
      }
    >
      <span className="font-mono">{s.source_id}</span>
      <span className="text-ink-2">· v{s.revision_rank ?? 1}{revised ? ' (supersedes v1)' : ''} · {s.hours} h</span>
    </Chip>
  )
}

function TrustMeter({ label, value }: { label: string; value: number | null }) {
  if (value === null) return null
  const pct = Math.round(value * 100)
  const fill = value >= 0.9 ? 'bg-good' : value >= 0.7 ? 'bg-warning' : 'bg-critical'
  const track = value >= 0.9 ? 'bg-good/20' : value >= 0.7 ? 'bg-warning/25' : 'bg-critical/20'
  return (
    <span className="inline-flex items-center gap-1.5 text-[11px] text-ink-2">
      {label}
      <span className={`relative inline-block h-1.5 w-12 overflow-hidden rounded-full ${track}`} aria-hidden>
        <span className={`absolute inset-y-0 left-0 rounded-full ${fill}`} style={{ width: `${pct}%` }} />
      </span>
      <span className="font-semibold text-ink">{value.toFixed(2)}</span>
    </span>
  )
}

function FlagPill({ flag, active, onClick }: { flag: DqFlag; active: boolean; onClick: () => void }) {
  const sev = SEVERITY_STYLE[flag.severity]
  const SevIcon = sev.icon
  const Topic = FLAG_ICON[flag.code]
  return (
    <button
      type="button"
      onClick={onClick}
      aria-expanded={active}
      title={`${sev.word}: ${flag.detail}`}
      className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium text-ink ring-1 transition ${sev.pill} ${
        active ? 'outline-2 outline-offset-1 outline-ink/60' : 'hover:brightness-95'
      }`}
    >
      <SevIcon size={12} className={sev.iconClass} aria-hidden />
      {Topic && flag.severity !== 'info' && <Topic size={12} className="text-ink-2" aria-hidden />}
      <span className="font-mono text-[10.5px]">{flag.code}</span>
    </button>
  )
}

interface Props {
  data: WeatherResponse
  dimmed: boolean
  onClear: () => void
}

export function ProvenanceBanner({ data, dimmed, onClear }: Props) {
  const p = data.provenance
  const flags = sortFlags(p.dq_flags)
  const [openCode, setOpenCode] = useState<string | null>(null)
  const open = flags.find((f) => f.code === openCode) ?? flags.find((f) => f.severity === 'critical' || f.severity === 'warn') ?? null

  const region = data.region
  const point = data.point
  const title = region
    ? `${region.name}${region.name === 'Visakhapatnam' ? ' (Vizag)' : ''}`
    : point
      ? `${point.lat.toFixed(3)}°N, ${point.lon.toFixed(3)}°E`
      : ''
  const where = point?.containing_region
  const subtitle = region
    ? `${region.level === 'state' ? 'State' : 'District'} · ${region.state_name} · ${
        data.weighting?.applied === 'pop' ? 'population-weighted (demand)' : 'area-weighted (supply)'
      }`
    : where
      ? `Pin in ${where.district_name ?? '?'} district, ${where.state_name ?? ''}`
      : 'Pin outside the curated states'

  const runs = p.forecast_runs
  const lateRuns = runs.filter((r) => r.late_arrival)
  const spatialMethod = region ? region.aggregation_method : point?.method ?? ''
  const spatialDetail = region
    ? `${region.grid_cells_used} cells${region.masked_ocean_cells.length ? ` · ${region.masked_ocean_cells.length} ocean masked` : ''}`
    : point
      ? `nearest node ${point.nearest_grid_km.toFixed(1)} km`
      : ''

  return (
    <section
      className={`rounded-xl bg-surface p-3 shadow-sm ring-1 ring-line transition-opacity ${dimmed ? 'opacity-60' : ''}`}
      aria-label="Provenance and trust"
    >
      <header className="flex items-start gap-2">
        <span className="mt-0.5 rounded-md bg-ink/5 p-1 text-ink-2">
          {point ? <MapPin size={15} aria-hidden /> : <Shapes size={15} aria-hidden />}
        </span>
        <div className="min-w-0 flex-1">
          <h2 className="truncate text-[15px] font-semibold leading-tight text-ink">{title}</h2>
          <p className="truncate text-xs text-ink-2">{subtitle}</p>
        </div>
        <button type="button" onClick={onClear} className="rounded-md p-1 text-ink-2 hover:bg-ink/5" title="Clear selection">
          <X size={15} />
        </button>
      </header>

      <dl className="mt-2.5 grid grid-cols-[64px_1fr] items-start gap-x-2 gap-y-1.5 text-xs">
        <dt className="pt-0.5 text-ink-2">Actuals</dt>
        <dd className="flex flex-wrap gap-1">
          {p.actual_sources.length ? (
            p.actual_sources.map((s) => <SourceChip key={`${s.source_id}-${s.revision_rank}`} s={s} />)
          ) : (
            <Chip tone="warn" icon={<TriangleExclamationPoint size={12} className="text-warning" />}>
              No reanalysis in window
            </Chip>
          )}
        </dd>

        <dt className="pt-0.5 text-ink-2">Forecast</dt>
        <dd className="flex flex-wrap gap-1">
          {runs.length ? (
            <Chip tone="neutral">
              <span className="font-mono">{p.forecast_source_id}</span>
              <span className="text-ink-2">
                · {runs.length} run{runs.length > 1 ? 's' : ''} {formatRun(runs[0].run_time_utc)}
                {runs.length > 1 ? ` – ${formatRun(runs[runs.length - 1].run_time_utc)}` : ''} · lead {p.lead_time_hours?.min}–
                {p.lead_time_hours?.max} h
              </span>
            </Chip>
          ) : (
            <Chip tone="warn" icon={<TriangleExclamationPoint size={12} className="text-warning" />}>
              No forecast run known at as-of
            </Chip>
          )}
          {lateRuns.map((r) => (
            <Chip key={r.run_time_utc} tone="warn" icon={<TriangleExclamationPoint size={12} className="text-warning" />}>
              late arrival: {formatRun(r.run_time_utc)}
            </Chip>
          ))}
        </dd>

        <dt className="pt-0.5 text-ink-2">Spatial</dt>
        <dd className="text-ink">
          {METHOD_LABEL[spatialMethod] ?? spatialMethod}
          <span className="text-ink-2"> · {spatialDetail}</span>
        </dd>

        <dt className="pt-0.5 text-ink-2">Trust</dt>
        <dd className="flex flex-wrap gap-x-3 gap-y-1">
          <TrustMeter label="actual" value={p.trust_score.actual} />
          <TrustMeter label="forecast" value={p.trust_score.forecast} />
        </dd>
      </dl>

      {flags.length > 0 && (
        <div className="mt-2.5 border-t border-line pt-2">
          <div className="flex flex-wrap gap-1">
            {flags.map((f) => (
              <FlagPill key={f.code} flag={f} active={open?.code === f.code} onClick={() => setOpenCode(f.code)} />
            ))}
          </div>
          {open && (
            <p className="mt-1.5 text-xs leading-snug text-ink">
              <span className="font-semibold">{open.label}.</span> <span className="text-ink-2">{open.detail}</span>
            </p>
          )}
        </div>
      )}
    </section>
  )
}
