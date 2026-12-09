import { useEffect, useState } from 'react'
import {
  api,
  errorMessage,
  type AsOfMode,
  type BoundaryCollection,
  type DateRange,
  type HealthResponse,
  type McpResponse,
  type WeatherResponse,
  type Weighting,
} from '../api'

export type Selection =
  | { kind: 'region'; regionId: string; level: 'district' | 'state'; name: string }
  | { kind: 'point'; lat: number; lon: number }

export interface WeatherState {
  primary: WeatherResponse | null
  /** For pins: the containing district's area-weighted series, to compare point vs district. */
  comparison: WeatherResponse | null
  loading: boolean
  error: string | null
}

const EMPTY_WEATHER: WeatherState = { primary: null, comparison: null, loading: false, error: null }

interface Keyed<T> {
  key: string
  value: T | null
  error: string | null
}

/**
 * Weather for the current selection. Re-fetches on [selection, dateRange, asOf, weighting, refreshTick];
 * `loading` is derived from whether the last result belongs to the current request, and the previous
 * result stays on screen (dimmed by the caller) until the new one arrives.
 */
export function useWeatherData(
  selection: Selection | null,
  dateRange: DateRange,
  asOf: AsOfMode,
  weighting: Weighting,
  refreshTick: number,
): WeatherState {
  const key = JSON.stringify([selection, dateRange.start, dateRange.end, asOf, weighting, refreshTick])
  const [result, setResult] = useState<Keyed<{ primary: WeatherResponse; comparison: WeatherResponse | null }> | null>(null)

  useEffect(() => {
    if (!selection) return
    const ctrl = new AbortController()
    const common = { start: dateRange.start, end: dateRange.end, asOf }

    const run = async () => {
      if (selection.kind === 'region') {
        const primary = await api.weatherRegion(
          { ...common, regionId: selection.regionId, weighting },
          ctrl.signal,
        )
        return { primary, comparison: null }
      }
      const primary = await api.weatherPoint({ ...common, lat: selection.lat, lon: selection.lon }, ctrl.signal)
      const districtId = primary.point?.containing_region?.district_id
      const comparison = districtId
        ? await api
            .weatherRegion({ ...common, regionId: districtId, weighting: 'area' }, ctrl.signal)
            .catch(() => null)
        : null
      return { primary, comparison }
    }

    run()
      .then((value) => {
        if (!ctrl.signal.aborted) setResult({ key, value, error: null })
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) setResult({ key, value: null, error: errorMessage(err) })
      })
    return () => ctrl.abort()
  }, [selection, dateRange.start, dateRange.end, asOf, weighting, refreshTick, key])

  if (!selection) return EMPTY_WEATHER
  const loading = result?.key !== key
  return {
    primary: result?.value?.primary ?? null,
    comparison: result?.value?.comparison ?? null,
    loading,
    error: loading ? null : (result?.error ?? null),
  }
}

export interface McpState {
  data: McpResponse | null
  loading: boolean
  error: string | null
}

/** National IEX DAM MCP forecast; independent of the map selection. */
export function useMcpData(dateRange: DateRange, asOf: AsOfMode, refreshTick: number): McpState {
  const key = JSON.stringify([dateRange.start, dateRange.end, asOf, refreshTick])
  const [result, setResult] = useState<Keyed<McpResponse> | null>(null)
  useEffect(() => {
    const ctrl = new AbortController()
    api
      .mcpForecast({ start: dateRange.start, end: dateRange.end, asOf }, ctrl.signal)
      .then((value) => {
        if (!ctrl.signal.aborted) setResult({ key, value, error: null })
      })
      .catch((err) => {
        if (!ctrl.signal.aborted) setResult({ key, value: null, error: errorMessage(err) })
      })
    return () => ctrl.abort()
  }, [dateRange.start, dateRange.end, asOf, refreshTick, key])
  const loading = result?.key !== key
  return { data: result?.value ?? null, loading, error: loading ? null : (result?.error ?? null) }
}

export function useHealth(refreshTick: number): { data: HealthResponse | null; error: string | null } {
  const [state, setState] = useState<{ data: HealthResponse | null; error: string | null }>({
    data: null,
    error: null,
  })
  useEffect(() => {
    const ctrl = new AbortController()
    api
      .health(ctrl.signal)
      .then((data) => setState({ data, error: null }))
      .catch((err) => {
        if (!ctrl.signal.aborted) setState({ data: null, error: errorMessage(err) })
      })
    return () => ctrl.abort()
  }, [refreshTick])
  return state
}

export interface Boundaries {
  district: BoundaryCollection | null
  state: BoundaryCollection | null
  error: string | null
}

/** Both boundary levels, fetched once (they do not change with revisions or runs). */
export function useBoundaries(retryTick: number): Boundaries {
  const [state, setState] = useState<Boundaries>({ district: null, state: null, error: null })
  useEffect(() => {
    const ctrl = new AbortController()
    Promise.all([api.boundaries('district', ctrl.signal), api.boundaries('state', ctrl.signal)])
      .then(([district, st]) => setState({ district, state: st, error: null }))
      .catch((err) => {
        if (!ctrl.signal.aborted) setState((s) => ({ ...s, error: errorMessage(err) }))
      })
    return () => ctrl.abort()
  }, [retryTick])
  return state
}

export type ThemePreference = 'system' | 'light' | 'dark'
const THEME_KEY = 'theme' // also read by the inline script in index.html (avoids a flash on load)

function readPreference(): ThemePreference {
  try {
    const v = localStorage.getItem(THEME_KEY)
    return v === 'light' || v === 'dark' ? v : 'system'
  } catch {
    return 'system'
  }
}

/** Theme toggle state: System follows the OS; Light/Dark are remembered across reloads. */
export function useTheme(): { preference: ThemePreference; setPreference: (p: ThemePreference) => void; dark: boolean } {
  const query = '(prefers-color-scheme: dark)'
  const [preference, setPreferenceState] = useState<ThemePreference>(readPreference)
  const [systemDark, setSystemDark] = useState(() => window.matchMedia(query).matches)

  useEffect(() => {
    const mql = window.matchMedia(query)
    const onChange = (e: MediaQueryListEvent) => setSystemDark(e.matches)
    mql.addEventListener('change', onChange)
    return () => mql.removeEventListener('change', onChange)
  }, [])

  const dark = preference === 'dark' || (preference === 'system' && systemDark)

  useEffect(() => {
    document.documentElement.dataset.theme = dark ? 'dark' : 'light'
  }, [dark])

  const setPreference = (p: ThemePreference) => {
    setPreferenceState(p)
    try {
      if (p === 'system') localStorage.removeItem(THEME_KEY)
      else localStorage.setItem(THEME_KEY, p)
    } catch {
      /* storage unavailable (private mode): the choice lasts for this session only */
    }
  }

  return { preference, setPreference, dark }
}
