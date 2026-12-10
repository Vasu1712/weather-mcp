# India Weather & IEX MCP Data Platform

A reproducible, local-first weather data product and electricity Market Clearing Price (MCP) forecasting platform covering **Andhra Pradesh (featuring coastal Visakhapatnam / Vizag)**, **Sikkim (small & hilly Himalayan state)**, and **NCT of Delhi (dense urban demand center)** over **May 10–16, 2025** (with 10 daily `00 UTC` forecast runs from **May 7–16, 2025** and 105 days of real IEX DAM market data from **Feb 1–May 16, 2025**).

All real Bronze datasets are bundled in `data/bronze/` and `data/boundaries/` so the entire pipeline, operational demonstrations, MCP forecasting module, and Q&A agent execute **100% offline without accessing live websites**.

## Architecture

```mermaid
flowchart TB
    subgraph SRC["1 · Upstream sources (snapshots bundled in data/, so everything runs offline)"]
        direction LR
        ERA5["ERA5 reanalysis<br/>Open-Meteo"]
        IFS["ECMWF IFS<br/>00 UTC forecast runs"]
        IEX["IEX Day-Ahead<br/>Market MCP"]
        GEO["geoBoundaries<br/>ADM1 / ADM2"]
        ERA5 ~~~ IFS ~~~ IEX ~~~ GEO
    end

    subgraph BUILD["2 · Offline build: python3 src/run_all.py"]
        direction LR
        SW["spatial_weights.py<br/>grid → district/state weights"]
        PIPE["pipeline.py<br/>Bronze → Silver → Gold"]
        MCPF["mcp_forecasting.py<br/>MCP price models"]
        SW --> PIPE --> MCPF
    end

    subgraph STORE["3 · Storage"]
        direction LR
        DB[("DuckDB warehouse<br/>bronze_* · silver_* · gold_*")]
        OUT["outputs/<br/>CSVs · charts"]
        DEMO["revision_demo.py<br/>live revision demos"]
        DEMO -- "writes revisions" --> DB ~~~ OUT
    end

    subgraph SERVE["4 · Serving: python3 src/api.py on port 8010"]
        direction LR
        SVC["weather_service.py<br/>shared query layer"]
        TOOLS["agent_tools.py<br/>4 read-only tools"]
        AGENT["agent.py<br/>LLM loop / offline fallback"]
        API["api.py (FastAPI)<br/>/api/* endpoints"]
        SVC --> TOOLS --> AGENT --> API
        SVC --> API
    end

    subgraph UI["5 · Web UI: web/ (Vite + React)"]
        direction LR
        MAP["MapView<br/>MapLibre map"]
        CTRL["ControlBar<br/>dates · as-of · weighting"]
        DRAWER["InspectorDrawer<br/>Weather · MCP · Ask Agent"]
        MAP ~~~ CTRL ~~~ DRAWER
    end

    LLM["LLM, optional<br/>Ollama · Gemini · OpenAI"]
    TILES["Basemap tiles<br/>Carto · OpenFreeMap"]

    SRC -. "acquire_data.py (optional re-download)" .-> BUILD
    BUILD -- "Bronze · Silver · Gold + gold_mcp_*" --> STORE
    STORE -- "read-only connection per request" --> SERVE
    SERVE -- "JSON over /api" --> UI
    SERVE -. "agent tool calls" .-> LLM
    TILES -.-> UI

    classDef optional stroke-dasharray: 5 4
    class LLM,TILES optional
```

- **Build (batch, offline):** `run_all.py` turns the bundled raw files into the DuckDB warehouse
  (Bronze → Silver → Gold) and stores the MCP model results in `gold_mcp_*`. `acquire_data.py` is only needed
  to re-download fresh data.
- **Serve (per request):** the API opens a short read-only connection for each request and queries through one
  layer, `weather_service.py`. The map endpoints and the agent tools share it, so they always report the same
  numbers.
- **Live demos:** `revision_demo.py` writes to the warehouse while the API runs; **Reload** in the UI shows the
  change.
- **Dashed = optional, online:** an LLM for the Ask Agent tab, and basemap tiles for the map. Without them the
  agent answers in offline-fallback mode and the map shows a plain background.

## Repository Layout

```text
india_weather_mcp_platform/
├── README.md                          # Setup instructions & quickstart
├── DESIGN.md                          # Full architecture, schema, trade-offs & analytical report
├── requirements.txt                   # Python dependencies
├── data/
│   ├── boundaries/                    # Clipped geoBoundaries ADM1/ADM2 + spatial crosswalk + metadata
│   ├── bronze/
│   │   ├── era5_reanalysis/           # Real Open-Meteo ERA5 hourly reanalysis (SI m/s)
│   │   ├── ecmwf_forecasts/           # 10 real daily 00 UTC ECMWF IFS runs (native km/h)
│   │   └── iex_dam_mcp/               # Real IEX India DAM 15-min MCP, MCV, Demand, Supply
│   └── warehouse/
│       └── weather_mcp.duckdb         # Populated Medallion DuckDB warehouse
├── outputs/                           # Analytical CSVs, demo JSON, agent transcript, 3 PNG charts
├── src/
│   ├── config.py                      # Scope, bounds, source priority, population weights
│   ├── acquire_data.py                # Live downloader (optional; Bronze samples are pre-bundled)
│   ├── spatial_weights.py             # Equal-area intersection, coastal mask, small-district IDW
│   ├── pipeline.py                    # Bronze -> Silver -> Gold DuckDB ETL + point & as-of APIs
│   ├── demos.py                       # Reproducible tests: idempotency, revisions, late runs, point/as-of
│   ├── mcp_forecasting.py             # IEX DAM MCP forecasting (5 models, Operational vs Oracle weather)
│   ├── weather_agent.py               # Curated-data Q&A agent with provenance & quality caveats
│   ├── run_all.py                     # One-command offline runner
│   ├── weather_service.py             # Query layer shared by the API and the agent (as-of, flags, provenance)
│   ├── api.py                         # FastAPI routes over weather_service + POST /api/agent/chat
│   ├── agent_tools.py                 # 4 typed read-only agent tools + region resolver + plain-language flags
│   ├── agent.py                       # Dual-mode Q&A agent: tool-calling LLM or deterministic offline fallback
│   └── revision_demo.py               # Live revision / late-run demos against the real warehouse
└── web/                               # Vite + React + TypeScript + Tailwind + MapLibre + Recharts UI
```

## Setup & Reproduction (Offline)

```bash
# 1. Create and activate a Python 3.11+ virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 2. Install dependencies
pip install -r requirements.txt

# 3. Run the entire platform offline (ETL -> 4 Demos -> MCP Forecasting -> Charts -> Q&A Agent)
python3 src/run_all.py
```

### Running Individual Modules

```bash
python3 src/pipeline.py          # Rebuild Bronze -> Silver -> Gold DuckDB warehouse
python3 src/demos.py             # Run idempotency, preliminary->final revision, late forecast, and point/as-of demos
python3 src/mcp_forecasting.py   # Train/evaluate MCP forecasting models and regenerate diagnostic charts
python3 src/weather_agent.py     # Run curated-data Q&A agent examples
python3 src/acquire_data.py      # (Optional, requires internet) Re-download live Bronze data from Open-Meteo
```

## Web UI (Map + Trust Inspector)

A single-screen explorer over the warehouse: a MapLibre map of the three states, a floating control bar,
and an inspector drawer with provenance badges, data-quality pills, and actual-vs-forecast charts.
The browser only talks to the FastAPI service; nothing reads the CSV outputs.

```bash
# Once: build the warehouse (incl. the gold_mcp_* tables the MCP tab reads) and install the UI
python3 src/run_all.py
cd web && npm install && cd ..

# Terminal 1: API on http://127.0.0.1:8010 (read-only; one short DuckDB connection per request)
python3 src/api.py

# Terminal 2: UI on http://localhost:5173 (proxies /api to port 8010)
cd web && npm run dev
```

Single-process alternative: `cd web && npm run build`, then `python3 src/api.py` serves the built UI at
http://127.0.0.1:8010. Set `PORT=...` to move the API, and `API_URL=http://host:port npm run dev` to point the
dev server at it. The map uses Carto/OpenFreeMap basemaps (no API key); offline, it falls back to a plain
background and the boundaries, charts, and data still work.

| Endpoint | Parameters | Returns |
| :--- | :--- | :--- |
| `GET /api/boundaries` | `level=district\|state` | GeoJSON with `region_id`, `name`, `is_coastal`, `terrain_flag`, trust category, masked ocean cells |
| `GET /api/weather/region` | `region_id, start, end, as_of, weighting=area\|pop` | Hourly actual vs forecast, `lead_time_hours`, `revision_rank`, `source_id`, DQ flags, error stats, grid cells |
| `GET /api/weather/point` | `lat, lon, start, end, as_of` | Bilinear (or coastal land-only IDW) series + `source_id`, `nearest_grid_km`, `land_mask_fallback`, DQ flags |
| `GET /api/mcp/forecast` | `start, end, as_of` | Hourly `actual_mcp`, `predicted_mcp`, `baseline_mcp`, window MAE/RMSE, top drivers |
| `POST /api/agent/chat` | `{message, ui_context?, history?}` | `answer` (markdown), `mode` (`llm` / `offline_fallback`), `tools_used`, `dq_flags` |

- `start`/`end` are IST dates or ISO timestamps (naive = IST). Default window: 10–16 May 2025.
- `as_of=latest` serves everything known now. `as_of=gate_closure` limits each IST delivery day D to forecast runs
  issued by **D-1 12:00 IST** (the IEX DAM bid deadline). An ISO timestamp gives a fixed point in time.
- Actuals are always the best reanalysis known now; in as-of views each hour says whether it had been
  published by the cut-off (`hindsight_actuals`). The MCP tab uses ERA5 weather for `latest` (oracle) and the
  D-1 ECMWF forecast for `gate_closure` (operational).
- Interactive docs: http://127.0.0.1:8010/docs

### Walkthrough script

1. **Vizag (AP)** preset: `coastal_fallback`. The 3 Bay of Bengal cells removed by the land-sea mask are drawn
   crossed out on the map.
2. **Sikkim** preset: `complex_terrain_warning` (grid nodes span ~950 to ~5,900 m). Toggle **Pop · demand**
   to see the +6.7 °C population-weighted shift.
3. **Drop pin** on a solar park (e.g. NP Kunta, Anantapur, 14.03 N 78.43 E): bilinear point series against the
   Anantapur district average. A pin on the Vizag coast shows the land-only fallback.
4. Switch **As-of** to *D-1 12:00 IST gate*: forecast lead times jump to 19–42 h and the error grows.
5. Live revision: run `python3 src/revision_demo.py prelim`, click **Reload** (Vizag shows `ERA5T_PRELIM` for
   15 May), then `python3 src/revision_demo.py final`, then **Reload** (`ERA5_FINAL` v2 supersedes v1).
6. Late run (keep As-of on gate closure): `python3 src/revision_demo.py drop-run`, then **Reload** (15 May falls
   back to the 13 May run, `stale_run`). Then `python3 src/revision_demo.py late-run`, then **Reload**
   (`late_arrival`).
7. `python3 src/revision_demo.py reset` rebuilds the warehouse from Bronze (~10 s).
   `python3 src/revision_demo.py status` shows the current state.

## Ask Agent (curated-data Q&A)

The **Ask Agent** tab in the inspector answers questions from the warehouse only, through four read-only
tools in `src/agent_tools.py`: `get_region_weather`, `get_point_weather`, `compare_forecast_vs_actual` and
`get_mcp_forecast`. They call the same `weather_service.py` functions as the map, so the agent and the map
always agree. Each tool returns a compact `{metrics, provenance, dq_flags}` envelope, and informal names
resolve deterministically (Vizag → Visakhapatnam, AP → Andhra Pradesh, Gangtok → East District, Sikkim).

| Mode | When | How |
| :--- | :--- | :--- |
| `llm` | A local Ollama server is running, or `GEMINI_API_KEY` / `OPENAI_API_KEY` is set | Tool-calling loop, max 3 tool calls per question; the map state (region / pin, dates, as-of, weighting) is passed as hidden context |
| `offline_fallback` | No LLM configured, or a call fails mid-question | Keyword/regex intent extraction calls the same tools and answers from templates |

```bash
ollama serve & ollama pull qwen2.5:7b    # or qwen3.5:9b / llama3.1: any installed model is auto-detected
# or: export GEMINI_API_KEY=...  /  export OPENAI_API_KEY=...   (restart python3 src/api.py after setting)
```

Optional settings: `AGENT_PROVIDER=auto|ollama|gemini|openai|offline`, `OLLAMA_HOST`, `OLLAMA_MODEL`,
`GEMINI_MODEL` (default `gemini-2.5-flash`), `OPENAI_MODEL` (default `gpt-4.1-mini`), `OPENAI_BASE_URL`.
The backend is re-detected every 15 s, so stopping Ollama switches the UI to the offline fallback on the next
question.

Guardrails in both modes, enforced in code as well as in the system prompt:
- **Zero invented numbers:** every figure in an LLM answer must appear in a tool result. Otherwise the model
  gets one rewrite, then its text is replaced by the template answer.
- **Scope:** places outside AP / Sikkim / Delhi are refused before any model call. Dates outside 10–16 May
  2025 get an explicit boundary note, and dates written in the question override the model's choice of window.
- **Provenance & limitations:** the "Provenance & trust" list (source_id, Latest Known vs As-Of, spatial method,
  each DQ flag in plain words) is generated from the tool results, so it is always present.
- **Format:** 2–4 sentences of prose; lists the model writes are folded back into sentences.

The platform stores **ECMWF IFS 00 UTC** forecasts (`ECMWF_IFS_00Z`), not GFS; questions that say "GFS" get
that correction.

Checklist commands (with the API running):
1. Terrain and coastline: ask about Sikkim and Vizag; expect `complex_terrain_warning` and `coastal_fallback`.
2. Revision: `python3 src/revision_demo.py prelim`, then ask "What was the temperature in Vizag on 15 May?"
   (`ERA5T_PRELIM`). Then `python3 src/revision_demo.py final` and ask again (`ERA5_FINAL` v2). Finish with
   `python3 src/revision_demo.py reset`.
3. Out of scope: "What was the temperature in Mumbai yesterday?" is refused by the scope guardrail.
4. Offline: stop Ollama (or start the API with `AGENT_PROVIDER=offline`); answers switch to `offline_fallback`.

## Key Outputs Generated

- `data/warehouse/weather_mcp.duckdb`: Queryable SQL warehouse (`bronze_*`, `silver_*`, `gold_*`, `dim_*`, `meta_ingestion_log`), including `gold_mcp_predictions`, `gold_mcp_model_metrics` and `gold_mcp_feature_importance` for the web UI.
- `outputs/demo_results.json`: Verified pass/fail assertions for idempotent reruns, reanalysis revision (`v1 preliminary` → `v2 final`), and out-of-order late forecast arrival.
- `outputs/mcp_model_comparison.csv` & `outputs/mcp_test_predictions.csv`: Hourly IEX DAM MCP forecast evaluation under Operational (D-1 ECMWF forecast) vs. Oracle (ERA5 actual) weather.
- `outputs/fig1_forecast_skill_by_lead.png`, `outputs/fig2_regional_weather_profiles.png`, `outputs/fig3_mcp_forecast_vs_actual.png`: Publication-ready diagnostic plots.
- `outputs/agent_qa_examples.json`: Curated-data Q&A agent responses with provenance and quality limitations.
