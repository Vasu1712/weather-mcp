import type { StyleSpecification } from 'maplibre-gl'
import type { TrustCategory } from '../api'

/** MapLibre paint needs literal colours, so the map gets the same palette steps as the CSS tokens. */
export interface MapTheme {
  category: Record<TrustCategory, string>
  ink: string
  outline: string
  masked: string
  surface: string
  basemaps: string[]
}

export const LIGHT: MapTheme = {
  category: { coastal: '#257de0', sub_grid: '#f47230', hilly: '#00b894', standard: '#8c8c8c' },
  ink: '#191919',
  outline: 'rgba(25,25,25,0.45)',
  masked: '#f18a59',
  surface: '#ffffff',
  basemaps: [
    'https://basemaps.cartocdn.com/gl/positron-gl-style/style.json',
    'https://tiles.openfreemap.org/styles/positron',
  ],
}

export const DARK: MapTheme = {
  category: { coastal: '#338ced', sub_grid: '#e76624', hilly: '#00a888', standard: '#7a7a7a' },
  ink: '#efefef',
  outline: 'rgba(239,239,239,0.40)',
  masked: '#f18a59',
  surface: '#191919',
  basemaps: [
    'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json',
    'https://tiles.openfreemap.org/styles/dark',
  ],
}

/** Used when no basemap is reachable (offline walkthrough): boundaries still render on a plain plane. */
export function offlineStyle(dark: boolean): StyleSpecification {
  return {
    version: 8,
    sources: {},
    layers: [{ id: 'background', type: 'background', paint: { 'background-color': dark ? '#111111' : '#eef0f2' } }],
  }
}

export const CATEGORY_LABEL: Record<TrustCategory, string> = {
  coastal: 'Coastal: land-sea mask',
  hilly: 'Complex terrain (Himalaya)',
  sub_grid: 'Sub-grid district (IDW)',
  standard: 'Standard grid intersection',
}
