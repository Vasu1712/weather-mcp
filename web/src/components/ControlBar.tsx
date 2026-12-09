import { CalendarRange, Clock, Database, Layers, MapPin, Monitor, Moon, RefreshCw, Satellite, Scale, Shapes, Sun } from 'lucide-react'
import type { ReactNode } from 'react'
import type { AsOfMode, DateRange, HealthResponse, Weighting } from '../api'
import type { ThemePreference } from '../hooks/useInspectorData'
import type { Mode } from './MapView'

export const STUDY_START = '2025-05-10'
export const STUDY_END = '2025-05-16'

interface Option<T extends string> {
  value: T
  label: string
  icon?: ReactNode
  title?: string
}

function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
  disabled,
}: {
  label: string
  value: T
  options: Option<T>[]
  onChange: (v: T) => void
  disabled?: boolean
}) {
  return (
    <div className={`flex items-center gap-1.5 ${disabled ? 'opacity-45' : ''}`}>
      <span className="text-[11px] text-ink-2">{label}</span>
      <div role="radiogroup" aria-label={label} className="flex rounded-lg bg-ink/[0.05] p-0.5">
        {options.map((o) => (
          <button
            key={o.value}
            type="button"
            role="radio"
            aria-checked={value === o.value}
            title={o.title}
            disabled={disabled}
            onClick={() => onChange(o.value)}
            className={`flex items-center gap-1 rounded-md px-2 py-1 text-xs font-medium transition ${
              value === o.value ? 'bg-surface text-ink shadow-sm ring-1 ring-line' : 'text-ink-2 hover:text-ink'
            } disabled:cursor-not-allowed`}
          >
            {o.icon}
            {o.label}
          </button>
        ))}
      </div>
    </div>
  )
}

function HealthChip({ health, error }: { health: HealthResponse | null; error: string | null }) {
  if (error) {
    return (
      <span className="flex items-center gap-1.5 rounded-md bg-critical/10 px-2 py-1 text-[11px] text-ink ring-1 ring-critical/40" title={error}>
        <span className="h-2 w-2 rounded-full bg-critical" /> API offline
      </span>
    )
  }
  if (!health) return null
  const prelim = health.reanalysis.filter((r) => r.source_id === 'ERA5T_PRELIM').reduce((a, r) => a + r.hours, 0)
  const revised = health.reanalysis.filter((r) => r.revision_rank > 1).reduce((a, r) => a + r.hours, 0)
  const late = health.forecast_runs.filter((r) => r.late_arrival).length
  const notes = [
    `${health.forecast_runs.length} ECMWF runs`,
    prelim ? `${prelim} h ERA5T prelim` : revised ? `${revised} h revised v2` : 'ERA5 final',
    late ? `${late} late run` : null,
  ].filter(Boolean)
  return (
    <span
      className="flex items-center gap-1.5 rounded-md bg-ink/[0.04] px-2 py-1 text-[11px] text-ink-2 ring-1 ring-line"
      title={`Warehouse ${health.warehouse} · ${notes.join(' · ')}`}
    >
      <span className="h-2 w-2 rounded-full bg-good" />
      <Database size={12} aria-hidden />
      {notes.join(' · ')}
    </span>
  )
}

const THEME_OPTIONS: { value: ThemePreference; label: string; icon: typeof Sun }[] = [
  { value: 'system', label: 'System theme', icon: Monitor },
  { value: 'light', label: 'Light theme', icon: Sun },
  { value: 'dark', label: 'Dark theme', icon: Moon },
]

function ThemeToggle({ value, onChange }: { value: ThemePreference; onChange: (t: ThemePreference) => void }) {
  return (
    <div role="radiogroup" aria-label="Theme" className="flex rounded-lg bg-ink/[0.05] p-0.5">
      {THEME_OPTIONS.map(({ value: v, label, icon: Icon }) => (
        <button
          key={v}
          type="button"
          role="radio"
          aria-checked={value === v}
          aria-label={label}
          title={label}
          onClick={() => onChange(v)}
          className={`rounded-md p-1.5 transition ${
            value === v ? 'bg-surface text-ink shadow-sm ring-1 ring-line' : 'text-ink-2 hover:text-ink'
          }`}
        >
          <Icon size={13} aria-hidden />
        </button>
      ))}
    </div>
  )
}

interface Props {
  mode: Mode
  setMode: (m: Mode) => void
  dateRange: DateRange
  setDateRange: (r: DateRange) => void
  asOf: AsOfMode
  setAsOf: (a: AsOfMode) => void
  weighting: Weighting
  setWeighting: (w: Weighting) => void
  onReload: () => void
  loading: boolean
  health: HealthResponse | null
  healthError: string | null
  theme: ThemePreference
  setTheme: (t: ThemePreference) => void
}

export function ControlBar(p: Props) {
  const setStart = (start: string) => {
    if (!start) return
    p.setDateRange({ start, end: start > p.dateRange.end ? start : p.dateRange.end })
  }
  const setEnd = (end: string) => {
    if (!end) return
    p.setDateRange({ start: end < p.dateRange.start ? end : p.dateRange.start, end })
  }
  const fullWeek = p.dateRange.start === STUDY_START && p.dateRange.end === STUDY_END

  return (
    <div className="pointer-events-auto flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl bg-surface/95 px-3 py-2 shadow-lg ring-1 ring-line backdrop-blur">
      <div className="flex items-center gap-2 pr-1">
        <span className="grid h-7 w-7 place-items-center rounded-lg bg-ink text-surface">
          <Satellite size={15} aria-hidden />
        </span>
        <div className="leading-tight">
          <div className="text-[13px] font-semibold text-ink">India Weather × IEX MCP</div>
          <div className="text-[11px] text-ink-2">Trust explorer · AP · Sikkim · Delhi</div>
        </div>
      </div>

      <Segmented<Mode>
        label="Mode"
        value={p.mode}
        onChange={p.setMode}
        options={[
          { value: 'district', label: 'District', icon: <Shapes size={13} aria-hidden /> },
          { value: 'state', label: 'State', icon: <Layers size={13} aria-hidden /> },
          { value: 'pin', label: 'Drop pin', icon: <MapPin size={13} aria-hidden /> },
        ]}
      />

      <div className="flex items-center gap-1.5">
        <span className="flex items-center gap-1 text-[11px] text-ink-2">
          <CalendarRange size={13} aria-hidden /> IST
        </span>
        <input
          type="date"
          aria-label="Start date (IST)"
          value={p.dateRange.start}
          min={STUDY_START}
          max={STUDY_END}
          onChange={(e) => setStart(e.target.value)}
          className="rounded-md bg-ink/[0.05] px-1.5 py-1 text-xs text-ink ring-1 ring-line"
        />
        <span className="text-ink-2">–</span>
        <input
          type="date"
          aria-label="End date (IST)"
          value={p.dateRange.end}
          min={STUDY_START}
          max={STUDY_END}
          onChange={(e) => setEnd(e.target.value)}
          className="rounded-md bg-ink/[0.05] px-1.5 py-1 text-xs text-ink ring-1 ring-line"
        />
        {!fullWeek && (
          <button
            type="button"
            onClick={() => p.setDateRange({ start: STUDY_START, end: STUDY_END })}
            className="rounded-md px-1.5 py-1 text-[11px] text-ink-2 hover:bg-ink/5 hover:text-ink"
          >
            Full week
          </button>
        )}
      </div>

      <Segmented<AsOfMode>
        label="As-of"
        value={p.asOf}
        onChange={p.setAsOf}
        options={[
          { value: 'latest', label: 'Latest known', title: 'Everything the warehouse holds now (latest run per hour)' },
          {
            value: 'gate_closure',
            label: 'D-1 12:00 IST gate',
            icon: <Clock size={12} aria-hidden />,
            title: 'For each delivery day D, only forecast runs issued by D-1 12:00 IST (IEX DAM bid deadline)',
          },
        ]}
      />

      <Segmented<Weighting>
        label="Weighting"
        value={p.weighting}
        onChange={p.setWeighting}
        disabled={p.mode === 'pin'}
        options={[
          { value: 'area', label: 'Area · supply', icon: <Scale size={12} aria-hidden />, title: 'Area-weighted: generation potential (solar, wind)' },
          { value: 'pop', label: 'Pop · demand', title: 'Population-weighted across districts: cooling demand (states only)' },
        ]}
      />

      <div className="ml-auto flex items-center gap-2">
        <HealthChip health={p.health} error={p.healthError} />
        <ThemeToggle value={p.theme} onChange={p.setTheme} />
        <button
          type="button"
          onClick={p.onReload}
          className="flex items-center gap-1.5 rounded-lg bg-ink px-2.5 py-1.5 text-xs font-medium text-surface hover:opacity-90"
          title="Re-fetch everything from the warehouse (use after a pipeline or demo command)"
        >
          <RefreshCw size={13} className={p.loading ? 'animate-spin' : ''} aria-hidden />
          Reload
        </button>
      </div>
    </div>
  )
}
