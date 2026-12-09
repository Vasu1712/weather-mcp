# Web UI

Vite + React + TypeScript + Tailwind CSS v4, MapLibre GL (via react-map-gl) and Recharts.
Setup, API contract and the walkthrough script are in the [project README](../README.md#web-ui-map--trust-inspector).

```bash
npm install
npm run dev     # http://localhost:5173, proxies /api to the FastAPI service on 127.0.0.1:8010
npm run build   # type-check + production bundle in dist/ (served by `python3 src/api.py` when present)
npm run lint    # oxlint
```

Layout: `src/components/MapView.tsx` (map, presets, overlays), `ControlBar.tsx` (mode, dates, as-of,
weighting, reload), `InspectorDrawer.tsx` (Weather & Trust tab), `ProvenanceBanner.tsx`, `McpPanel.tsx`
(MCP tab) and the reusable `TimeSeriesChart.tsx`; typed fetch wrappers in `src/api.ts`.
