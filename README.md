# India Weather & IEX MCP Data Platform (Assignment 2)

A reproducible, local-first weather data product and electricity Market Clearing Price (MCP) forecasting platform covering **Andhra Pradesh (featuring coastal Visakhapatnam / Vizag)**, **Sikkim (small & hilly Himalayan state)**, and **NCT of Delhi (dense urban demand center)** over **May 10–16, 2025** (with 10 daily `00 UTC` forecast runs from **May 7–16, 2025** and 105 days of real IEX DAM market data from **Feb 1–May 16, 2025**).

All real Bronze datasets are bundled in `data/bronze/` and `data/boundaries/` so the entire pipeline, operational demonstrations, MCP forecasting module, and Q&A agent execute **100% offline without accessing live websites**.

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
└── src/
    ├── config.py                      # Scope, bounds, source priority, population weights
    ├── acquire_data.py                # Live downloader (optional; Bronze samples are pre-bundled)
    ├── spatial_weights.py             # Equal-area intersection, coastal mask, small-district IDW
    ├── pipeline.py                    # Bronze -> Silver -> Gold DuckDB ETL + point & as-of APIs
    ├── demos.py                       # Reproducible tests: idempotency, revisions, late runs, point/as-of
    ├── mcp_forecasting.py             # IEX DAM MCP forecasting (5 models, Operational vs Oracle weather)
    ├── weather_agent.py               # Curated-data Q&A agent with provenance & quality caveats
    └── run_all.py                     # One-command offline runner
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

## Key Outputs Generated

- `data/warehouse/weather_mcp.duckdb`: Queryable SQL warehouse (`bronze_*`, `silver_*`, `gold_*`, `dim_*`, `meta_ingestion_log`).
- `outputs/demo_results.json`: Verified pass/fail assertions for idempotent reruns, reanalysis revision (`v1 preliminary` → `v2 final`), and out-of-order late forecast arrival.
- `outputs/mcp_model_comparison.csv` & `outputs/mcp_test_predictions.csv`: Hourly IEX DAM MCP forecast evaluation under Operational (D-1 ECMWF forecast) vs. Oracle (ERA5 actual) weather.
- `outputs/fig1_forecast_skill_by_lead.png`, `outputs/fig2_regional_weather_profiles.png`, `outputs/fig3_mcp_forecast_vs_actual.png`: Publication-ready diagnostic plots.
- `outputs/agent_qa_examples.json`: Curated-data Q&A agent responses with provenance and quality limitations.
