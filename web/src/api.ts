// Typed client for the FastAPI service in src/api.py (proxied at /api by Vite).
import type { FeatureCollection, MultiPolygon, Polygon } from 'geojson'

export type MetricKey = 'temp_2m_c' | 'ghi_wm2' | 'wind_100m_ms' | 'precip_mm_hr'
export type AsOfMode = 'latest' | 'gate_closure'
export type Weighting = 'area' | 'pop'
export type Level = 'district' | 'state'
export type Severity = 'critical' | 'warn' | 'info' | 'ok'
export type TrustCategory = 'coastal' | 'hilly' | 'sub_grid' | 'standard'

export interface DateRange {
  start: string // YYYY-MM-DD, IST calendar day
  end: string
}

// ---------------------------------------------------------------- boundaries
export interface RegionProps {
  region_id: string
  name: string
  state_name: string
  state_region_id: string
  level: Level
  is_coastal: boolean
  terrain_flag: 'complex_terrain' | 'flat'
  is_sub_grid: boolean
  trust_category: TrustCategory
  aggregation_method: string
  grid_cells: number
  masked_ocean_cells: number
  area_km2: number
  population_k: number | null
  spatial_trust_note: string
  centroid: [number, number]
  bbox: [number, number, number, number]
}
export type BoundaryCollection = FeatureCollection<Polygon | MultiPolygon, RegionProps>

// ---------------------------------------------------------------- weather
export interface DqFlag {
  code: string
  severity: Severity
  label: string
  detail: string
}

type ActKey = `act_${MetricKey}`
type FcKey = `fc_${MetricKey}`

export type SeriesRow = Record<ActKey | FcKey, number | null> & {
  t_utc: string
  t_ist: string
  source_id: string | null
  revision_rank: number | null
  actual_published_utc: string | null
  actual_known_at_as_of: boolean | null
  run_time_utc: string | null
  lead_time_hours: number | null
  late_arrival: boolean | null
  trust_actual: number | null
  trust_forecast: number | null
  dq_issues: string[]
  flags: string[]
}

export interface GridCell {
  grid_id: string
  lat: number
  lon: number
  res: number
  weight: number
  is_ocean: boolean
  used: boolean
}

export interface StencilNode {
  grid_id: string
  lat: number
  lon: number
  weight: number
  dist_km: number | null
  elevation_m: number | null
  is_ocean: boolean
  used: boolean
}

export interface RegionInfo {
  region_id: string
  name: string
  state_name: string
  state_region_id: string
  level: Level
  aggregation_method: string
  spatial_trust_note: string
  grid_cells_used: number
  area_km2: number
  is_coastal: boolean
  terrain_flag: string
  masked_ocean_cells: string[]
  elevation_min_m: number | null
  elevation_max_m: number | null
  cells: GridCell[]
}

export interface PointInfo {
  lat: number
  lon: number
  method: string
  grid_res_deg: number | null
  nearest_grid_km: number
  land_mask_fallback: boolean
  masked_ocean_cells: string[]
  stencil: StencilNode[]
  containing_region: {
    district_id: string | null
    district_name: string | null
    state_id: string | null
    state_name: string | null
  } | null
  elevation_min_m: number | null
  elevation_max_m: number | null
}

export interface ActualSource {
  source_id: string
  revision_rank: number | null
  hours: number
  published_utc: string | null
}

export interface ForecastRun {
  run_time_utc: string
  hours: number
  late_arrival: boolean
  lead_min: number
  lead_max: number
}

export interface Provenance {
  source_id: string | null
  revision_rank: number | null
  actual_sources: ActualSource[]
  forecast_source_id: string | null
  forecast_runs: ForecastRun[]
  lead_time_hours: { min: number; max: number } | null
  trust_score: { actual: number | null; forecast: number | null }
  dq_flags: DqFlag[]
}

export interface ErrorStats {
  n: number
  mae: number | null
  bias: number | null
  rmse: number | null
}

export interface AsOfInfo {
  mode: 'latest' | 'gate_closure' | 'timestamp'
  value: string | null
  label: string
}

export interface WindowInfo {
  start_utc: string
  end_utc: string
  start_ist: string
  end_ist: string
}

export interface WeatherResponse {
  kind: 'region' | 'point'
  region: RegionInfo | null
  point: PointInfo | null
  window: WindowInfo
  as_of: AsOfInfo
  weighting: { requested: Weighting; applied: Weighting } | null
  provenance: Provenance
  stats: Record<MetricKey, ErrorStats>
  series: SeriesRow[]
}

// ---------------------------------------------------------------- MCP
export interface McpRow {
  t_utc: string
  t_ist: string
  hour_ist: number
  is_evening_peak: boolean
  actual_mcp: number | null
  predicted_mcp: number | null
  baseline_mcp: number | null
  cdh_delhi: number | null
  cdh_vizag: number | null
  ghi_vizag: number | null
  temp_delhi: number | null
}

export interface ModelMetrics {
  key: string
  model: string
  mae: number
  rmse: number
  mape_pct: number
  evening_peak_mae: number | null
  bias: number
}

export interface Driver {
  feature: string
  label: string
  importance: number
  is_weather: boolean
}

export interface McpResponse {
  as_of: AsOfInfo
  window: WindowInfo
  weather_regime: string
  weather_input: string
  model: string
  baseline: string
  trained: { train_hours: number | null; test_hours: number | null; train_window: string }
  summary: {
    hours: number
    evening_peak_hours: number
    price_cap_hours: number
    model: ModelMetrics
    baseline: ModelMetrics
  } | null
  models: ModelMetrics[]
  drivers: Driver[]
  top_weather_drivers: Driver[]
  series: McpRow[]
}

export interface AgentStatus {
  mode: 'llm' | 'offline_fallback'
  provider: string | null
  model: string | null
  reason: string | null
}

export interface HealthResponse {
  ok: boolean
  warehouse: string
  study_window: { start: string; end: string }
  mcp_ready: boolean
  reanalysis: { source_id: string; revision_rank: number; hours: number }[]
  forecast_runs: { run_time_utc: string; late_arrival: boolean }[]
  agent?: AgentStatus
}

// ---------------------------------------------------------------- agent
export interface AgentUIContext {
  region_id?: string
  lat?: number
  lon?: number
  start: string
  end: string
  as_of: AsOfMode
  weighting: Weighting
}

export interface AgentToolCall {
  name: string
  arguments: Record<string, unknown>
  ok: boolean
  source_id: string | null
  as_of: string | null
  error: string | null
}

export interface AgentResponse {
  answer: string
  mode: 'llm' | 'offline_fallback'
  answered_by: 'llm' | 'offline_template' | 'guardrail'
  provider: string | null
  model: string | null
  tools_used: AgentToolCall[]
  dq_flags: { code: string; severity: Severity; label: string }[]
  grounding: { checked: number; unverified: string[]; action: string }
  notes: string[]
  elapsed_ms: number
}

// ---------------------------------------------------------------- fetch layer
export class ApiError extends Error {
  status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

type Params = Record<string, string | number | undefined>

async function getJson<T>(path: string, params: Params, signal?: AbortSignal, body?: unknown): Promise<T> {
  const qs = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v !== undefined) qs.set(k, String(v))
  let res: Response
  try {
    res = await fetch(
      `/api/${path}${qs.size ? `?${qs}` : ''}`,
      body === undefined
        ? { signal }
        : { signal, method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) },
    )
  } catch (err) {
    if (signal?.aborted) throw err
    throw new ApiError(0, 'API unreachable. Start it with: python3 src/api.py (port 8010)')
  }
  if (!res.ok) {
    let detail: unknown = res.statusText
    try {
      detail = (await res.json()).detail ?? detail
    } catch {
      /* non-JSON error body */
    }
    const message =
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail)
          ? detail.map((d) => (d as { msg?: string }).msg ?? JSON.stringify(d)).join('; ')
          : JSON.stringify(detail)
    throw new ApiError(res.status, message)
  }
  return (await res.json()) as T
}

interface WindowParams {
  start: string
  end: string
  asOf: AsOfMode
}

export const api = {
  health: (signal?: AbortSignal) => getJson<HealthResponse>('health', {}, signal),

  boundaries: (level: Level, signal?: AbortSignal) =>
    getJson<BoundaryCollection>('boundaries', { level }, signal),

  weatherRegion: (
    p: WindowParams & { regionId: string; weighting: Weighting },
    signal?: AbortSignal,
  ) =>
    getJson<WeatherResponse>(
      'weather/region',
      { region_id: p.regionId, start: p.start, end: p.end, as_of: p.asOf, weighting: p.weighting },
      signal,
    ),

  weatherPoint: (p: WindowParams & { lat: number; lon: number }, signal?: AbortSignal) =>
    getJson<WeatherResponse>(
      'weather/point',
      { lat: p.lat.toFixed(4), lon: p.lon.toFixed(4), start: p.start, end: p.end, as_of: p.asOf },
      signal,
    ),

  mcpForecast: (p: WindowParams, signal?: AbortSignal) =>
    getJson<McpResponse>('mcp/forecast', { start: p.start, end: p.end, as_of: p.asOf }, signal),

  agentChat: (
    body: { message: string; ui_context: AgentUIContext; history: { role: 'user' | 'assistant'; content: string }[] },
    signal?: AbortSignal,
  ) => getJson<AgentResponse>('agent/chat', {}, signal, body),
}

export function errorMessage(err: unknown): string {
  if (err instanceof ApiError) return err.message
  if (err instanceof Error) return err.message
  return String(err)
}
