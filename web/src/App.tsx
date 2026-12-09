import { useCallback, useEffect, useRef, useState } from 'react'
import { api, errorMessage, type AgentUIContext, type AsOfMode, type DateRange, type Level, type MetricKey, type Weighting } from './api'
import type { ChatMessage } from './components/AgentPanel'
import { ControlBar, STUDY_END, STUDY_START } from './components/ControlBar'
import { InspectorDrawer, type Tab } from './components/InspectorDrawer'
import { MapView, type Mode } from './components/MapView'
import {
  useBoundaries,
  useHealth,
  useMcpData,
  useTheme,
  useWeatherData,
  type Selection,
} from './hooks/useInspectorData'

const DRAWER_WIDTH = 480
const EDGE = 12 // px gap between floating panels and the viewport edge

export default function App() {
  const [mode, setModeState] = useState<Mode>('district')
  const [selection, setSelection] = useState<Selection | null>(null)
  const [dateRange, setDateRange] = useState<DateRange>({ start: STUDY_START, end: STUDY_END })
  const [asOf, setAsOf] = useState<AsOfMode>('latest')
  const [weighting, setWeighting] = useState<Weighting>('area')
  const [refreshTick, setRefreshTick] = useState(0)
  const [tab, setTab] = useState<Tab>('weather')
  const [metric, setMetric] = useState<MetricKey>('temp_2m_c')
  const [drawerOpen, setDrawerOpen] = useState(true)
  const [boundaryRetry, setBoundaryRetry] = useState(0)
  const [viewportWidth, setViewportWidth] = useState(() => window.innerWidth)

  useEffect(() => {
    const onResize = () => setViewportWidth(window.innerWidth)
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  // The control bar wraps on narrow screens; measure it so presets and map padding sit below it.
  const barRef = useRef<HTMLDivElement>(null)
  const [barHeight, setBarHeight] = useState(64)
  useEffect(() => {
    const el = barRef.current
    if (!el) return
    const ro = new ResizeObserver(([entry]) => setBarHeight(Math.round(entry.contentRect.height)))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const theme = useTheme()
  const dark = theme.dark
  const boundaries = useBoundaries(boundaryRetry)
  const weather = useWeatherData(selection, dateRange, asOf, weighting, refreshTick)
  const mcp = useMcpData(dateRange, asOf, refreshTick)
  const health = useHealth(refreshTick)

  // ---- Ask Agent: conversation lives here so it survives tab switches
  const [chat, setChat] = useState<ChatMessage[]>([])
  const [chatSending, setChatSending] = useState(false)
  const chatId = useRef(0)

  const agentContext = (): AgentUIContext => ({
    start: dateRange.start,
    end: dateRange.end,
    as_of: asOf,
    weighting,
    ...(selection?.kind === 'region' ? { region_id: selection.regionId } : {}),
    ...(selection?.kind === 'point' ? { lat: selection.lat, lon: selection.lon } : {}),
  })

  const contextLabel = [
    selection?.kind === 'region'
      ? selection.name
      : selection?.kind === 'point'
        ? `pin ${selection.lat.toFixed(3)}, ${selection.lon.toFixed(3)}`
        : 'no selection',
    dateRange.start === dateRange.end ? dateRange.start : `${dateRange.start} to ${dateRange.end}`,
    asOf === 'latest' ? 'Latest Known' : 'As-Of D-1 12:00 IST',
    weighting === 'pop' ? 'pop-weighted' : 'area-weighted',
  ].join(' · ')

  const sendChat = async (text: string) => {
    const message = text.trim()
    if (!message || chatSending) return
    const history = chat
      .filter((m) => !m.error && m.text)
      .slice(-6)
      .map((m) => ({ role: m.role, content: m.text }))
    setChat((c) => [...c, { id: ++chatId.current, role: 'user', text: message }])
    setChatSending(true)
    try {
      const response = await api.agentChat({ message, ui_context: agentContext(), history })
      setChat((c) => [...c, { id: ++chatId.current, role: 'assistant', text: response.answer, response }])
    } catch (err) {
      setChat((c) => [...c, { id: ++chatId.current, role: 'assistant', text: '', error: errorMessage(err) }])
    } finally {
      setChatSending(false)
    }
  }

  const drawerWidth = Math.min(DRAWER_WIDTH, viewportWidth - 2 * EDGE)
  const rightInset = drawerOpen ? drawerWidth + EDGE : 0

  const setMode = useCallback((m: Mode) => {
    setModeState(m)
    // A region selection only survives if it matches the new level; pins persist across modes.
    setSelection((s) => (s?.kind === 'region' && m !== 'pin' && s.level !== m ? null : s))
  }, [])

  const reload = () => {
    setRefreshTick((t) => t + 1)
    if (!boundaries.district || !boundaries.state) setBoundaryRetry((t) => t + 1)
  }

  const selectRegion = (r: { regionId: string; level: Level; name: string }) => {
    setSelection({ kind: 'region', regionId: r.regionId, level: r.level, name: r.name })
    setTab('weather')
    setDrawerOpen(true)
  }

  return (
    <div className="relative h-full w-full overflow-hidden bg-page text-ink">
      <MapView
        mode={mode}
        boundaries={boundaries}
        selection={selection}
        weather={weather.primary}
        dark={dark}
        rightInset={rightInset}
        topInset={EDGE + barHeight}
        onSelectRegion={selectRegion}
        onDropPin={(lat, lon) => {
          setSelection({ kind: 'point', lat, lon })
          setTab('weather')
          setDrawerOpen(true)
        }}
        onPreset={(level, r) => {
          setModeState(level)
          selectRegion(r)
        }}
      />

      <div ref={barRef} className="pointer-events-none absolute left-3 top-3" style={{ right: rightInset + EDGE }}>
        <ControlBar
          mode={mode}
          setMode={setMode}
          dateRange={dateRange}
          setDateRange={setDateRange}
          asOf={asOf}
          setAsOf={setAsOf}
          weighting={weighting}
          setWeighting={setWeighting}
          onReload={reload}
          loading={weather.loading || mcp.loading}
          health={health.data}
          healthError={health.error ?? boundaries.error}
          theme={theme.preference}
          setTheme={theme.setPreference}
        />
      </div>

      <InspectorDrawer
        open={drawerOpen}
        setOpen={setDrawerOpen}
        width={drawerWidth}
        tab={tab}
        setTab={setTab}
        selection={selection}
        weather={weather}
        mcp={mcp}
        metric={metric}
        setMetric={setMetric}
        start={dateRange.start}
        end={dateRange.end}
        onClear={() => setSelection(null)}
        chat={{
          messages: chat,
          sending: chatSending,
          onSend: sendChat,
          onClear: () => setChat([]),
          status: health.data?.agent ?? null,
          contextLabel,
          hasPin: selection?.kind === 'point',
        }}
      />
    </div>
  )
}
