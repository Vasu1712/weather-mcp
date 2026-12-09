import { CloudRain, Sun, Thermometer, Wind, type LucideIcon } from 'lucide-react'
import type { MetricKey } from '../api'

export interface MetricSpec {
  key: MetricKey
  label: string
  short: string
  unit: string
  digits: number
  yMin?: number
  icon: LucideIcon
}

export const METRICS: Record<MetricKey, MetricSpec> = {
  temp_2m_c: { key: 'temp_2m_c', label: 'Temperature (2 m)', short: 'Temp (2m)', unit: '°C', digits: 1, icon: Thermometer },
  ghi_wm2: { key: 'ghi_wm2', label: 'Solar GHI', short: 'GHI (Solar)', unit: 'W/m²', digits: 0, yMin: 0, icon: Sun },
  wind_100m_ms: { key: 'wind_100m_ms', label: 'Wind speed (100 m)', short: 'Wind (100m)', unit: 'm/s', digits: 1, yMin: 0, icon: Wind },
  precip_mm_hr: { key: 'precip_mm_hr', label: 'Precipitation', short: 'Precip', unit: 'mm/h', digits: 2, yMin: 0, icon: CloudRain },
}

export const METRIC_ORDER: MetricKey[] = ['temp_2m_c', 'ghi_wm2', 'wind_100m_ms', 'precip_mm_hr']
