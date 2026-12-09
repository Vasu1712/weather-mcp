import type { Feature, FeatureCollection, LineString, Point, Polygon } from 'geojson'
import { Globe, LoaderCircle, MapPin, Mountain, Shapes, WavesHorizontal } from 'lucide-react'
import type { ExpressionSpecification, StyleSpecification } from 'maplibre-gl'
import { useEffect, useMemo, useRef, useState } from 'react'
import MapGL, {
  AttributionControl,
  Layer,
  Marker,
  NavigationControl,
  Source,
  type MapLayerMouseEvent,
  type MapRef,
} from 'react-map-gl/maplibre'
import type { GridCell, Level, StencilNode, TrustCategory, WeatherResponse } from '../api'
import type { Boundaries, Selection } from '../hooks/useInspectorData'
import { CATEGORY_LABEL, DARK, LIGHT, offlineStyle } from '../lib/theme'

export type Mode = 'district' | 'state' | 'pin'

const INDIA_VIEW = { longitude: 82.0, latitude: 22.5, zoom: 4.5 }

const PRESETS: { id: string; label: string; level: Level; regionId: string; icon: typeof MapPin }[] = [
  { id: 'vizag', label: 'Vizag (AP)', level: 'district', regionId: 'ANDHRA_PRADESH__VISAKHAPATNAM', icon: WavesHorizontal },
  { id: 'sikkim', label: 'Sikkim', level: 'state', regionId: 'SIKKIM', icon: Mountain },
  { id: 'delhi', label: 'Delhi', level: 'state', regionId: 'DELHI', icon: Shapes },
]

/** Try the online basemaps in order; fall back to a plain plane so the walkthrough works offline. */
function useBasemapStyle(dark: boolean): string | StyleSpecification | null {
  const [style, setStyle] = useState<string | StyleSpecification | null>(null)
  useEffect(() => {
    let cancelled = false
    const candidates = (dark ? DARK : LIGHT).basemaps
    ;(async () => {
      for (const url of candidates) {
        const ctrl = new AbortController()
        const timer = setTimeout(() => ctrl.abort(), 4000)
        try {
          const res = await fetch(url, { signal: ctrl.signal })
          if (res.ok) {
            if (!cancelled) setStyle(url)
            return
          }
        } catch {
          /* try the next basemap */
        } finally {
          clearTimeout(timer)
        }
      }
      if (!cancelled) setStyle(offlineStyle(dark))
    })()
    return () => {
      cancelled = true
    }
  }, [dark])
  return style
}

function cellOverlay(cells: GridCell[]): { squares: FeatureCollection<Polygon>; crosses: FeatureCollection<LineString> } {
  const maxW = Math.max(...cells.filter((c) => c.used).map((c) => c.weight), 1e-9)
  const squares: Feature<Polygon>[] = cells.map((c) => {
    const h = c.res / 2
    return {
      type: 'Feature',
      properties: { used: c.used, wnorm: c.weight / maxW },
      geometry: {
        type: 'Polygon',
        coordinates: [[[c.lon - h, c.lat - h], [c.lon + h, c.lat - h], [c.lon + h, c.lat + h], [c.lon - h, c.lat + h], [c.lon - h, c.lat - h]]],
      },
    }
  })
  const crosses: Feature<LineString>[] = cells
    .filter((c) => !c.used)
    .flatMap((c) => {
      const h = c.res / 2.6
      return [
        { type: 'Feature' as const, properties: {}, geometry: { type: 'LineString' as const, coordinates: [[c.lon - h, c.lat - h], [c.lon + h, c.lat + h]] } },
        { type: 'Feature' as const, properties: {}, geometry: { type: 'LineString' as const, coordinates: [[c.lon - h, c.lat + h], [c.lon + h, c.lat - h]] } },
      ]
    })
  return { squares: { type: 'FeatureCollection', features: squares }, crosses: { type: 'FeatureCollection', features: crosses } }
}

function stencilOverlay(lat: number, lon: number, nodes: StencilNode[]) {
  const points: FeatureCollection<Point> = {
    type: 'FeatureCollection',
    features: nodes.map((n) => ({ type: 'Feature', properties: { used: n.used, weight: n.weight }, geometry: { type: 'Point', coordinates: [n.lon, n.lat] } })),
  }
  const spokes: FeatureCollection<LineString> = {
    type: 'FeatureCollection',
    features: nodes
      .filter((n) => n.used)
      .map((n) => ({ type: 'Feature', properties: { weight: n.weight }, geometry: { type: 'LineString', coordinates: [[lon, lat], [n.lon, n.lat]] } })),
  }
  return { points, spokes }
}

interface Props {
  mode: Mode
  boundaries: Boundaries
  selection: Selection | null
  weather: WeatherResponse | null
  dark: boolean
  rightInset: number
  topInset: number
  onSelectRegion: (r: { regionId: string; level: Level; name: string }) => void
  onDropPin: (lat: number, lon: number) => void
  onPreset: (level: Level, r: { regionId: string; level: Level; name: string }) => void
}

interface Hover {
  id: string
  name: string
  state: string
  level: string
  category: TrustCategory
  cells: number
  masked: number
  x: number
  y: number
}

export function MapView({ mode, boundaries, selection, weather, dark, rightInset, topInset, onSelectRegion, onDropPin, onPreset }: Props) {
  const mapRef = useRef<MapRef>(null)
  const style = useBasemapStyle(dark)
  const theme = dark ? DARK : LIGHT
  const [hover, setHover] = useState<Hover | null>(null)

  const level: Level = mode === 'state' ? 'state' : 'district'
  const data = boundaries[level]
  const selectedId = selection?.kind === 'region' ? selection.regionId : ''
  const padding = { top: topInset + 16, bottom: 40, left: 40, right: rightInset + 32 }

  const cells = useMemo(() => (weather?.region?.cells ? cellOverlay(weather.region.cells) : null), [weather])
  const stencil = useMemo(
    () => (weather?.point ? stencilOverlay(weather.point.lat, weather.point.lon, weather.point.stencil) : null),
    [weather],
  )

  const fillColor: ExpressionSpecification = [
    'match',
    ['get', 'trust_category'],
    'coastal', theme.category.coastal,
    'hilly', theme.category.hilly,
    'sub_grid', theme.category.sub_grid,
    theme.category.standard,
  ]
  const fillOpacity: ExpressionSpecification = [
    'case',
    ['==', ['get', 'region_id'], selectedId],
    0.42,
    ['==', ['get', 'region_id'], hover?.id ?? ''],
    0.32,
    mode === 'pin' ? 0.1 : 0.2,
  ]

  const onMouseMove = (e: MapLayerMouseEvent) => {
    const f = e.features?.[0]
    if (!f || mode === 'pin') {
      if (hover) setHover(null)
      return
    }
    const p = f.properties as Record<string, unknown>
    setHover({
      id: String(p.region_id),
      name: String(p.name),
      state: String(p.state_name),
      level: String(p.level),
      category: p.trust_category as TrustCategory,
      cells: Number(p.grid_cells),
      masked: Number(p.masked_ocean_cells),
      x: e.point.x,
      y: e.point.y,
    })
  }

  const onClick = (e: MapLayerMouseEvent) => {
    const f = mode === 'pin' ? undefined : e.features?.[0]
    if (f) {
      const p = f.properties as Record<string, unknown>
      onSelectRegion({ regionId: String(p.region_id), level: p.level as Level, name: String(p.name) })
    } else {
      onDropPin(e.lngLat.lat, e.lngLat.lng)
    }
  }

  const flyToPreset = (preset: (typeof PRESETS)[number]) => {
    const fc = boundaries[preset.level]
    const feat = fc?.features.find((f) => f.properties.region_id === preset.regionId)
    if (!feat) return
    const [minx, miny, maxx, maxy] = feat.properties.bbox
    mapRef.current?.fitBounds([[minx, miny], [maxx, maxy]], { padding, duration: 1100, maxZoom: 8.5 })
    onPreset(preset.level, { regionId: preset.regionId, level: preset.level, name: feat.properties.name })
  }

  if (!style) {
    return (
      <div className="absolute inset-0 grid place-items-center bg-page text-ink-2">
        <span className="flex items-center gap-2 text-sm">
          <LoaderCircle size={16} className="animate-spin" /> Loading basemap…
        </span>
      </div>
    )
  }

  return (
    <div className="absolute inset-0">
      <MapGL
        ref={mapRef}
        initialViewState={{ ...INDIA_VIEW, padding: { top: 0, bottom: 0, left: 0, right: rightInset } }}
        mapStyle={style}
        style={{ position: 'absolute', inset: 0 }}
        interactiveLayerIds={mode === 'pin' ? [] : ['regions-fill']}
        cursor={mode === 'pin' ? 'crosshair' : hover ? 'pointer' : 'grab'}
        onMouseMove={onMouseMove}
        onMouseLeave={() => setHover(null)}
        onClick={onClick}
        onLoad={(e) => {
          // Dev-only handle for scripted UI checks (project lat/lon to pixels); stripped from production builds
          if (import.meta.env.DEV) (window as unknown as { __map?: unknown }).__map = e.target
        }}
        attributionControl={false}
        minZoom={3}
        maxZoom={12}
        dragRotate={false}
        pitchWithRotate={false}
      >
        <AttributionControl position="bottom-left" compact />
        <NavigationControl position="bottom-left" showCompass={false} />

        {data && (
          <Source id="regions" type="geojson" data={data}>
            <Layer id="regions-fill" type="fill" paint={{ 'fill-color': fillColor, 'fill-opacity': fillOpacity }} />
            <Layer id="regions-outline" type="line" paint={{ 'line-color': theme.outline, 'line-width': 0.7 }} />
            <Layer
              id="regions-hover"
              type="line"
              filter={['==', ['get', 'region_id'], hover?.id ?? '']}
              paint={{ 'line-color': theme.ink, 'line-width': 1.4 }}
            />
            <Layer
              id="regions-selected"
              type="line"
              filter={['==', ['get', 'region_id'], selectedId]}
              paint={{ 'line-color': theme.ink, 'line-width': 2.6 }}
            />
          </Source>
        )}

        {cells && (
          <>
            <Source id="cells" type="geojson" data={cells.squares}>
              <Layer
                id="cells-fill"
                type="fill"
                beforeId={data ? 'regions-hover' : undefined}
                filter={['==', ['get', 'used'], true]}
                paint={{ 'fill-color': theme.ink, 'fill-opacity': ['+', 0.03, ['*', 0.16, ['get', 'wnorm']]] }}
              />
              <Layer
                id="cells-line"
                type="line"
                beforeId={data ? 'regions-hover' : undefined}
                paint={{
                  'line-color': ['case', ['get', 'used'], theme.outline, theme.masked],
                  'line-width': ['case', ['get', 'used'], 0.6, 1.6],
                }}
              />
            </Source>
            <Source id="cells-x" type="geojson" data={cells.crosses}>
              <Layer id="cells-x-line" type="line" beforeId={data ? 'regions-hover' : undefined} paint={{ 'line-color': theme.masked, 'line-width': 1.6 }} />
            </Source>
          </>
        )}

        {stencil && (
          <>
            <Source id="stencil-spokes" type="geojson" data={stencil.spokes}>
              <Layer
                id="stencil-spokes-line"
                type="line"
                paint={{ 'line-color': theme.ink, 'line-opacity': 0.55, 'line-width': ['+', 0.75, ['*', 3, ['get', 'weight']]] }}
              />
            </Source>
            <Source id="stencil-nodes" type="geojson" data={stencil.points}>
              <Layer
                id="stencil-nodes-circle"
                type="circle"
                paint={{
                  'circle-radius': ['case', ['get', 'used'], ['+', 4, ['*', 7, ['get', 'weight']]], 6],
                  'circle-color': ['case', ['get', 'used'], theme.ink, 'rgba(0,0,0,0)'],
                  'circle-stroke-color': ['case', ['get', 'used'], theme.surface, theme.masked],
                  'circle-stroke-width': 2,
                }}
              />
            </Source>
          </>
        )}

        {selection?.kind === 'point' && (
          <Marker longitude={selection.lon} latitude={selection.lat} anchor="bottom">
            <svg width="26" height="34" viewBox="0 0 26 34" aria-label="Dropped pin" className="drop-shadow">
              <path d="M13 1.5C6.6 1.5 1.5 6.5 1.5 12.8 1.5 21 13 32 13 32s11.5-11 11.5-19.2C24.5 6.5 19.4 1.5 13 1.5Z" fill={theme.ink} stroke={theme.surface} strokeWidth="2" />
              <circle cx="13" cy="12.5" r="4" fill={theme.surface} />
            </svg>
          </Marker>
        )}
      </MapGL>

      {/* Quick-jump presets */}
      <div className="pointer-events-auto absolute left-3 flex flex-col gap-1.5" style={{ top: topInset + 12 }}>
        {PRESETS.map((p) => {
          const Icon = p.icon
          const active = selectedId === p.regionId
          return (
            <button
              key={p.id}
              type="button"
              onClick={() => flyToPreset(p)}
              className={`flex items-center gap-1.5 rounded-lg px-2.5 py-1.5 text-xs font-medium shadow-sm ring-1 ring-line backdrop-blur ${
                active ? 'bg-ink text-surface' : 'bg-surface/95 text-ink hover:bg-surface'
              }`}
            >
              <Icon size={13} aria-hidden />
              {p.label}
            </button>
          )
        })}
        <button
          type="button"
          onClick={() => mapRef.current?.flyTo({ center: [INDIA_VIEW.longitude, INDIA_VIEW.latitude], zoom: INDIA_VIEW.zoom, padding, duration: 900 })}
          className="flex items-center gap-1.5 rounded-lg bg-surface/95 px-2.5 py-1.5 text-xs text-ink-2 shadow-sm ring-1 ring-line backdrop-blur hover:text-ink"
        >
          <Globe size={13} aria-hidden /> India
        </button>
      </div>

      {/* Hover card */}
      {hover && (
        <div
          className="pointer-events-none absolute z-10 max-w-60 rounded-lg bg-surface px-2.5 py-1.5 text-xs shadow-lg ring-1 ring-line"
          style={{ left: hover.x + 14, top: hover.y + 14 }}
        >
          <div className="font-semibold text-ink">{hover.name}</div>
          <div className="text-ink-2">
            {hover.level === 'state' ? 'State' : `District · ${hover.state}`}
          </div>
          <div className="mt-1 flex items-center gap-1.5 text-ink">
            <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: theme.category[hover.category] }} />
            {CATEGORY_LABEL[hover.category]}
          </div>
          <div className="text-ink-2">
            {hover.cells} grid cells{hover.masked ? ` · ${hover.masked} ocean cells masked` : ''} · click to inspect
          </div>
        </div>
      )}

      {/* Legend */}
      <div className="pointer-events-auto absolute bottom-10 left-14 rounded-lg bg-surface/95 px-2.5 py-2 text-[11px] shadow-sm ring-1 ring-line backdrop-blur">
        <div className="mb-1 font-medium text-ink">{mode === 'pin' ? 'Click anywhere to drop a pin' : 'Spatial trust category'}</div>
        <ul className="space-y-0.5 text-ink-2">
          {(Object.keys(CATEGORY_LABEL) as TrustCategory[]).map((c) => (
            <li key={c} className="flex items-center gap-1.5">
              <span className="inline-block h-2.5 w-3.5 rounded-sm" style={{ background: theme.category[c], opacity: 0.75 }} />
              {CATEGORY_LABEL[c]}
            </li>
          ))}
          {(cells || stencil) && (
            <>
              <li className="mt-1 flex items-center gap-1.5 border-t border-line pt-1">
                <span className="inline-block h-2.5 w-3.5 rounded-sm" style={{ background: theme.ink, opacity: 0.25 }} />
                {cells ? 'Grid cell used (darker = more weight)' : 'Interpolation node (size = weight)'}
              </li>
              <li className="flex items-center gap-1.5">
                {cells ? (
                  <svg width="14" height="10" aria-hidden>
                    <rect x="1" y="1" width="12" height="8" fill="none" stroke={theme.masked} strokeWidth="1.5" />
                    <path d="M3 2.5 11 7.5M3 7.5 11 2.5" stroke={theme.masked} strokeWidth="1.5" />
                  </svg>
                ) : (
                  <svg width="14" height="10" aria-hidden>
                    <circle cx="7" cy="5" r="3.6" fill="none" stroke={theme.masked} strokeWidth="1.8" />
                  </svg>
                )}
                Ocean node masked out
              </li>
            </>
          )}
        </ul>
      </div>
    </div>
  )
}
