import {
  CircleCheck,
  Clock,
  CloudRain,
  Crosshair,
  Database,
  FileClock,
  Grid3x3,
  Hourglass,
  Info,
  MapPin,
  Mountain,
  OctagonExclamationPoint,
  RotateCcwClock,
  ShieldExclamationPoint,
  TriangleExclamationPoint,
  Unplug,
  WavesHorizontal,
  type LucideIcon,
} from 'lucide-react'
import type { DqFlag, Severity } from '../api'

export const SEVERITY_RANK: Record<Severity, number> = { critical: 0, warn: 1, info: 2, ok: 3 }

/** Status colours always travel with an icon and a word, never alone. */
export const SEVERITY_STYLE: Record<Severity, { icon: LucideIcon; iconClass: string; pill: string; word: string }> = {
  critical: {
    icon: OctagonExclamationPoint,
    iconClass: 'text-critical',
    pill: 'bg-critical/10 ring-critical/45',
    word: 'Critical',
  },
  warn: {
    icon: TriangleExclamationPoint,
    iconClass: 'text-warning',
    pill: 'bg-warning/12 ring-warning/55',
    word: 'Warning',
  },
  info: { icon: Info, iconClass: 'text-ink-2', pill: 'bg-ink/[0.04] ring-line', word: 'Note' },
  ok: { icon: CircleCheck, iconClass: 'text-good', pill: 'bg-good/10 ring-good/40', word: 'OK' },
}

/** Topic icon per flag code (the severity icon sits beside it). */
export const FLAG_ICON: Record<string, LucideIcon> = {
  coastal_fallback: WavesHorizontal,
  complex_terrain_warning: Mountain,
  sub_grid_warning: Grid3x3,
  coarse_grid: Grid3x3,
  distant_cell: Crosshair,
  preliminary_actuals: Hourglass,
  revised_actuals: RotateCcwClock,
  hindsight_actuals: Clock,
  late_arrival: FileClock,
  stale_run: Hourglass,
  forecast_gap: Unplug,
  missing_actuals: Database,
  lead0_accum_null: CloudRain,
  dq_warn: ShieldExclamationPoint,
  outside_scope: MapPin,
  pop_weighting_na: Info,
}

/** Within a severity, events in the data's timeline (revisions, late/missing runs) lead static spatial caveats. */
const FLAG_PRIORITY = [
  'preliminary_actuals',
  'late_arrival',
  'stale_run',
  'forecast_gap',
  'revised_actuals',
  'hindsight_actuals',
  'dq_warn',
  'outside_scope',
]

export function sortFlags(flags: DqFlag[]): DqFlag[] {
  const prio = (code: string) => {
    const i = FLAG_PRIORITY.indexOf(code)
    return i === -1 ? FLAG_PRIORITY.length : i
  }
  return [...flags].sort(
    (a, b) => SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity] || prio(a.code) - prio(b.code),
  )
}

/** Short words for per-hour flags (shown in the chart tooltip). */
export const HOUR_FLAG_LABEL: Record<string, string> = {
  preliminary: 'ERA5T preliminary',
  revised: 'revised release',
  hindsight: 'actual published after cut-off',
  late_run: 'late-arriving run',
  stale_run: 'older run (D-1 missing)',
  lead0_accum_null: 'lead 0 h: no GHI/precip',
  dq_warn: 'DQ warning',
}
