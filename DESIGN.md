# India Weather & IEX MCP Data Platform — Design Explanation & Analytical Results

```mermaid
flowchart TB
    subgraph SRC["1. Public Data Sources"]
        S1["Open-Meteo ERA5 Reanalysis<br/>(Hourly Actuals, m/s)"]
        S2["Open-Meteo ECMWF IFS Runs<br/>(10 Daily 00Z Forecasts, km/h)"]
        S3["geoBoundaries India ADM1/ADM2<br/>(AP, Sikkim, Delhi Polygons)"]
        S4["IEXInsiderMCP Dataset<br/>(15-min IEX DAM MCP & MCV)"]
    end

    subgraph BRZ["2. Bronze Layer — Raw & Immutable (Parquet + DuckDB)"]
        B1["bronze_era5_raw<br/>bronze_ecmwf_raw<br/>bronze_iex_dam_raw"]
        B2["meta_ingestion_log<br/>(SHA-256 Idempotency Registry)"]
        B3["boundary_metadata.json<br/>(Source, License, 2011/2021 Vintage)"]
    end

    subgraph SLV["3. Silver Layer — Normalized, Bitemporal & Audited (DuckDB)"]
        V1["silver_grid_reanalysis<br/>(SI Units, UTC+IST, Prelim -> Final Revisions)"]
        V2["silver_grid_forecasts<br/>(km/h -> m/s, Lead Time, Late-Run Flag)"]
        V3["silver_iex_hourly_mcp<br/>(Hourly IST/UTC, Rs/MWh)"]
        V4["silver_dq_audit<br/>(Range, Dewpoint, Shear Checks & Trust Score)"]
        V5["dim_spatial_weights & dim_district_population<br/>(EPSG:6933 Land-Area Mask + Small-District IDW)"]
    end

    subgraph GLD["4. Gold Layer — Curated Serving & Point-in-Time APIs"]
        G1["gold_region_hourly_weather<br/>(29 Districts + 3 States: Area & Pop-Weighted)"]
        G2["gold_forecast_vs_actual<br/>(Lead-Time Skill: Day 0 to Day 3)"]
        G3["Python Query APIs<br/>(Point Interpolation & Zero-Leakage As-Of)"]
    end

    subgraph APP["5. Downstream Analytics & Consumers"]
        A1["IEX DAM MCP Forecasting<br/>(Residual GBR, Ridge, RF, Persistence)"]
        A2["WeatherDataAgent Q&A<br/>(Answers + Provenance & DQ Caveats)"]
        A3["Operational Demos & Charts<br/>(Rerun, Revision, Late Run, Skill Plots)"]
    end

    S1 & S2 & S4 --> B1
    B1 -.-> B2
    S3 --> B3
    B3 --> V5

    B1 --> V1 & V2 & V3
    V1 & V2 --> V4

    V1 & V2 & V5 --> G1 & G2 & G3
    G1 & G2 & V3 --> A1
    G1 & G2 & G3 & A1 --> A2
    G1 & G2 & G3 --> A3
```

## 1. Executive Scope & Study Design

This platform delivers a trustworthy, bitemporal hourly weather data product and Day-Ahead Market Clearing Price (MCP) forecasting module for Indian electricity demand and supply analysis.

- **Geographic Scope (3 States / 29 Districts, spotlighting Vizag, Sikkim, and Delhi)**:
  - **Andhra Pradesh** (14 ADM2 districts, featuring **Visakhapatnam / Vizag** as the coastal industrial & port focus district — refined on a `0.25°` coastal grid nested inside a `0.50°` state grid).
  - **Sikkim** (4 ADM2 districts: East, North, South, West — small, steep Himalayan terrain on a `0.25°` grid).
  - **NCT of Delhi** (11 ADM2 districts, including sub-grid urban districts such as New Delhi, Central, and Shahdara — dense cooling-demand hub on a `0.25°` grid).
- **Study Period**: **May 10–16, 2025** (7 full days = 168 hourly UTC intervals during peak Indian pre-monsoon summer heat and evening peak power scarcity).
- **Forecast Runs**: **10 daily `00:00 UTC` ECMWF IFS HRES operational runs** from **May 7, 2025** (3 days before period start) through **May 16, 2025** (last day), each extending **96 hours** (4 days) ahead so every hour in the 7-day study window is covered by 4 overlapping forecast horizons (`Day 0` through `Day 3`).
- **Market Data for MCP Forecasting**: **105 days** (`Feb 1–May 16, 2025`, 10,080 fifteen-minute blocks → 2,520 hourly IST/UTC records) of real Indian Energy Exchange (IEX) Day-Ahead Market (DAM) MCP, Market Cleared Volume (MCV), Purchase Bids (Demand), and Sell Bids (Supply), paired with 98 days of pre-study ERA5 history (`Feb 1–May 9, 2025`) for leakage-free model training.

---

## 2. Data Sources, Access Routes, Boundaries & Limitations

| Dataset | Source & Access Route | Native Resolution & Units | License & Vintage | Key Limitations |
| :--- | :--- | :--- | :--- | :--- |
| **Hourly Reanalysis (Actuals)** | [Open-Meteo Historical Weather API](https://open-meteo.com/en/docs/historical-weather-api) backed by Copernicus C3S **ERA5** | `0.25°` (~27 km), hourly UTC, SI (`°C`, `m/s`, `mm`, `W/m²`, `%`) | CC BY 4.0 (Copernicus / Open-Meteo) | ~5-day publication lag (`ERA5T` preliminary before final validation); smooths steep Himalayan valleys in Sikkim and localized convective rainfall. |
| **Archived Operational Forecasts** | [Open-Meteo Single Runs API](https://open-meteo.com/en/docs/historical-forecast-api) (`models=ecmwf_ifs`, `run=YYYY-MM-DDT00:00`) | `0.25°` (~27 km), hourly UTC, native `km/h` wind speed preserved in Bronze | CC BY 4.0 (ECMWF Open Data / Open-Meteo) | Accumulated fields (`precipitation`, `shortwave_radiation`) are `NULL` at `lead_time = 0h` (`00:00 UTC` initialization); 100 m wind and cloud cover errors grow with lead time. |
| **State & District Boundaries** | [geoBoundaries Open (William & Mary geoLab)](https://www.geoboundaries.org/) India `ADM1` & `ADM2` simplified GeoJSON | Vector polygons (WGS84 `EPSG:4326`) | ADM1: CC BY 2.5 IN (2011); ADM2: ODbL 1.0 (2021) | ADM2 vintage is 2021 (pre-2022 Andhra Pradesh 26-district reorganization and 6-district Sikkim update); vintage, URL, license, and SHA-256 are explicitly tracked in `data/boundaries/boundary_metadata.json`. |
| **IEX DAM Market Prices (MCP)** | Public [IEXInsiderMCP dataset](https://github.com/divyeshBhartiya/IEXInsiderMCP) (sourced from IEX India DAM snapshots) | 15-min IST blocks, `Rs./kWh`, `GW` | MIT / Public GitHub archive (`Jan 2023–Sep 2025`) | National unconstrained DAM MCP (not state-level area clearing price); lacks plant-level outage and transmission corridor congestion schedules. |

### Why These Sources & Automation Blueprint
- **Why Open-Meteo ERA5 + ECMWF IFS Single Runs**: Both are open-access without paid credentials, cover all required variables including **100 m hub-height wind** and **GHI** (`shortwave_radiation`), and expose authentic individual `00 UTC` forecast runs (`run=` parameter) rather than stitched analysis series.
- **Handling Unit, Step & Accumulation Differences**:
  - **Units**: Bronze intentionally preserves native upstream units (`m/s` for ERA5, `km/h` for ECMWF IFS forecasts, `Rs./kWh` for IEX DAM). Silver normalizes deterministically to canonical SI (`m/s`, `°C`, `mm`, `W/m²`, `%`) and `Rs./MWh` (`× 1000`).
  - **Time Zone Alignment (`UTC` vs `IST = UTC+05:30`)**: All weather tables store `valid_time_utc` (`TIMESTAMPTZ`) as the primary time key alongside explicit `valid_time_ist` (`TIMESTAMP`). Because IST has a **half-hour offset**, an IST clock hour (e.g., `10:00–11:00 IST`) spans `04:30–05:30 UTC`. In `mcp_forecasting.py`, hourly `:00Z` weather is resampled to 30-minute intervals via time-linear interpolation so every IST market hour receives the exact `0.5 × wx(t-30m) + 0.5 × wx(t+30m)` alignment.
  - **Accumulation Conventions**: ERA5 and ECMWF hourly `precipitation` (`mm`) and `shortwave_radiation` (`W/m²`) represent preceding-hour sums/means; at forecast initialization (`lead_time_hours = 0`), accumulated fields have no preceding forecast step and arrive as `NULL`, which our Silver DQ engine detects and flags automatically.
- **Production Automation**: In production, `src/acquire_data.py` would be scheduled via Airflow/Prefect with three independent DAGs: (1) a daily `05:30 UTC` sensor polling `00 UTC` ECMWF IFS runs (with exponential backoff and dead-letter alerts if a run arrives late), (2) a daily `07:00 UTC` job fetching rolling `T-6` day ERA5T preliminary files plus a monthly `T-45` day backfill job ingesting final validated ERA5 revisions, and (3) a daily `13:30 IST` job fetching cleared IEX DAM blocks post-auction.

---

## 3. Target Data Model & Medallion Architecture (Bronze → Silver → Gold)

Implemented in local **DuckDB** (`data/warehouse/weather_mcp.duckdb`) for fast columnar SQL analytics, ACID upserts, and zero-server portability.

| Layer | Tables | Grain / Primary Key | Purpose & Guarantees |
| :--- | :--- | :--- | :--- |
| **Metadata & Dimensions** | `meta_ingestion_log`, `dim_grid_cells`, `dim_spatial_weights`, `dim_district_population` | `file_sha256` / `(region_id, grid_id)` | Content-hash idempotency registry, 196 native grid nodes, 320 spatial weight links, and district population weights. |
| **Bronze (Raw Immutable)** | `bronze_era5_raw`, `bronze_ecmwf_raw`, `bronze_iex_dam_raw` | Append-only per `ingestion_sha256` | Exact raw upstream values & units (`km/h`, `m/s`, `Rs./kWh`) preserved for auditability and full replay without hitting external APIs. |
| **Silver (Normalized & Bitemporal)** | `silver_grid_reanalysis`, `silver_grid_forecasts`, `silver_iex_hourly_mcp`, `silver_dq_audit` | Reanalysis: `(grid_id, valid_time_utc, revision_version)`<br>Forecasts: `(grid_id, run_time_utc, valid_time_utc)` | Canonical SI units, dual UTC/IST timestamps, meteorological vector wind components `(u, v)`, bitemporal revision flags (`is_current`, `published_at_utc`, `superseded_at_utc`), late-arrival flag (`is_late_arrival`), DQ flags, and numeric `trust_score`. |
| **Gold (Curated Serving)** | `gold_region_hourly_weather`, `gold_forecast_vs_actual` + Python APIs `query_point_weather()` & `query_as_of_region_weather()` | `(region_id, weighting_scheme, valid_time_utc)`<br>`(region_id, run_time_utc, valid_time_utc)` | Best-available hourly weather for all 29 districts and 3 states (`area_weighted` + `population_weighted`), lead-time forecast verification, arbitrary lat/lon point interpolation, and zero-leakage point-in-time (`as-of`) queries. |

### Source-Priority Rules
1. `era5_final` (priority `1`, base trust `0.98`)
2. `era5_preliminary` (priority `2`, base trust `0.85`)
3. `ecmwf_ifs_forecast` (priority `3`, base trust `0.90 - 0.003 × lead_time_hours`, floor `0.55`), tie-broken strictly by newest `run_time_utc` (never ingestion timestamp).

---

## 4. Spatial Aggregation: Grid Squares → Districts & States

Turning `0.25°` / `0.50°` grid cells into trustworthy district and state values requires handling three real-world Indian geography challenges (implemented in `src/spatial_weights.py`):

1. **Equal-Area Intersection & Vector Wind Averaging**: Grid squares and geoBoundaries polygons are projected to World Cylindrical Equal Area (`EPSG:6933`) to compute exact $\text{km}^2$ overlap weights ($\sum w_i = 1.0$). Wind direction is never averaged as a raw scalar angle (which breaks across the $359^\circ / 1^\circ$ North seam); instead, Silver decomposes wind into $(u, v)$ vectors, Gold takes the weighted vector sum, and reconstructs direction via $\text{atan2}(-u, -v)$.
2. **Coastline Protection (Visakhapatnam / Coastal AP)**: Pure ocean grid centers over the Bay of Bengal are masked (`is_land_cell = False`). Where land cells cover $\ge 50\%$ of a coastal district's area, pure ocean grid centers receive zero weight so sea-surface temperatures and marine boundary-layer winds do not bias inland urban cooling demand.
3. **Small & Hilly Districts (Delhi & Sikkim)**:
   - Districts smaller than a single `0.25°` (~700 $\text{km}^2$) cell — such as **New Delhi**, **Central Delhi**, **Shahdara**, and **Yanam** — fall back to **4-nearest land-cell inverse-distance weighting (`small_district_idw_4nn`)** and carry an explicit `spatial_trust_note`.
   - For hilly **Sikkim**, all rows carry an orographic caveat noting that a `0.25°` cell averages across steep Himalayan elevation gradients.
4. **Demand-Oriented Population Weighting (Optional Bonus)**: State-level Gold rows are materialized under both `area_weighted` (for solar/wind generation potential) and `population_weighted` (weighting each ADM2 district by Census-projected population for electricity cooling/heating demand).

### Impact of Population vs. Area Weighting (May 10–16, 2025, ERA5 Final)

| Region | Weighting Scheme | Mean 2m Temp (°C) | Peak 2m Temp (°C) | Mean RH (%) | Mean 100m Wind (m/s) | Peak GHI (W/m²) | Total Rain (mm) | Spatial Method |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| **Visakhapatnam (Vizag)** | `area_weighted` | 28.21 | 34.97 | 72.9 | 2.54 | 919.1 | 25.1 | `land_area_weighted_intersection` (23 cells) |
| **Andhra Pradesh** | `area_weighted` | 31.55 | 38.24 | 58.8 | 3.45 | 899.3 | 15.1 | `land_area_weighted_intersection` (54 cells) |
| **Andhra Pradesh** | `population_weighted` | 31.04 | 37.83 | 63.3 | 3.22 | 889.3 | 19.3 | `population_weighted_districts` (160 cells) |
| **Sikkim** | `area_weighted` | **7.55** | 11.62 | 85.1 | 2.17 | 940.6 | 98.2 | `land_area_weighted_intersection` (24 cells) |
| **Sikkim** | `population_weighted` | **14.27** | 19.15 | 82.9 | 1.90 | 907.7 | 130.2 | `population_weighted_districts` (32 cells) |
| **Delhi** | `area_weighted` | 32.93 | 41.73 | 34.6 | 4.24 | 875.1 | 3.2 | `land_area_weighted_intersection` (6 cells) |
| **Delhi** | `population_weighted` | 33.11 | 41.70 | 34.1 | 4.23 | 874.3 | 4.1 | `population_weighted_districts` (44 cells) |
| **New Delhi (District)** | `area_weighted` | 33.37 | 41.90 | 33.2 | 4.26 | 874.6 | 2.2 | `small_district_idw_4nn` (4 cells) |

> **Key Takeaway**: In **Sikkim**, population-weighted temperature (**14.27 °C**) is **+6.72 °C warmer** than area-weighted temperature (**7.55 °C**) because sparsely populated high-altitude North Sikkim dominates land area while >90% of electricity consumers live in lower-elevation East (Gangtok), South, and West districts. In **Andhra Pradesh**, population weighting shifts humidity up by **+4.5 percentage points** (58.8% → 63.3%) by emphasizing the humid coastal belt (Vizag, East Godavari, Krishna) over drier interior Rayalaseema.

---

## 5. Data Quality, Operational Resilience & Verified Demonstrations

### Automated Data Quality Audit (`silver_dq_audit`)
Every ingestion batch executes physical range checks (`PHYSICAL_BOUNDS`), dewpoint-vs-temperature consistency (`dewpoint_2m_c <= temp_2m_c + 0.5°C`), and vertical wind-shear checks (`wind_speed_100m_ms + 5.0 >= wind_speed_10m_ms`):
- **ERA5 Reanalysis (32,928 rows)**: **100% PASS** across all 10 automated checks (0 failures).
- **ECMWF IFS Forecasts (188,160 rows)**: Automatically flagged **1,960 `WARN` rows** on `ghi_wm2` and `precip_mm` (`196 cells × 10 runs = exactly lead_time 0h`, where accumulated variables are `NULL` at `00:00 UTC` initialization) plus **7 minor dewpoint overshoot rows** (`0.004%`). Affected rows receive downgraded `trust_score` rather than silent dropping.

### Reproducible Operational Demonstrations (`src/demos.py` — All 4 Passed)
1. **Demo 1 — Idempotent Rerun (Zero Duplicates)**: Rerunning `run_pipeline(reset=False)` checked `meta_ingestion_log` SHA-256 hashes, ingested **0 new rows**, left `silver_grid_reanalysis` (32,928), `silver_grid_forecasts` (188,160), and `gold_region_hourly_weather` (10,920) unchanged, and verified **0 duplicate primary keys**.
2. **Demo 2 — Reanalysis Correction (`preliminary v1` → `final v2`)**: Ingesting a perturbed preliminary release for `2025-05-15` served Vizag mean temperature **28.65 °C** (`trust_score = 0.85`). Ingesting the final v2 revision atomically updated Gold to **26.85 °C** (`trust_score = 0.98`) while Silver preserved both versions (`4,704` v1 rows marked `is_current = FALSE` with `superseded_at_utc` populated; `4,704` v2 rows marked `is_current = TRUE`).
3. **Demo 3 — Late Forecast Run Arriving Out-of-Order**: Ingesting `2025-05-15 00Z` at `06:00Z` followed by the older `2025-05-14 00Z` run at `09:00Z` flagged `is_late_arrival = TRUE` on the May 14 run, kept Gold's latest forecast anchored to `2025-05-15 00Z` (Delhi `2025-05-16 06Z` = **39.89 °C**), and returned the May 14 run (**39.57 °C**) when queried point-in-time at `as_of_utc = 2025-05-14T12:00:00Z`.
4. **Demo 4 — Arbitrary Point Queries & Zero-Leakage As-Of Backtesting**: `query_point_weather()` interpolated midday (`06:00–09:00 UTC` on `2025-05-14`) weather via 4-nearest land-cell IDW for non-district sites:
   - **Simhadri Solar/Thermal Park (near Vizag, `17.595°N, 83.088°E`)**: nearest grid `14.1 km`; Actual **32.93 °C / 590.5 W/m²** vs. 48h forecast **35.87 °C / 771.7 W/m²**.
   - **Gangtok City Center (Sikkim, `27.339°N, 88.607°E`)**: nearest grid `14.5 km`; Actual **19.98 °C / 720.0 W/m²** vs. 48h forecast **21.07 °C / 733.4 W/m²**.
   - **IGI Airport T3 (Delhi, `28.556°N, 77.100°E`)**: nearest grid `15.9 km`; Actual **39.66 °C / 819.0 W/m²** vs. 48h forecast **40.52 °C / 800.6 W/m²**.

---

## 6. Forecast Verification: ECMWF IFS vs. ERA5 Actuals (May 10–16, 2025)

| Region | Lead Bucket | Temp MAE (°C) | Temp Bias (°C) | 100m Wind MAE (m/s) | Solar GHI MAE (W/m²) |
| :--- | :--- | ---: | ---: | ---: | ---: |
| **Visakhapatnam (Vizag)** | Day 0 (0–23h) | 0.14 | +0.12 | 0.16 | 0.1 |
| **Visakhapatnam (Vizag)** | Day 1 (24–47h) | 0.57 | +0.22 | 0.52 | 18.1 |
| **Visakhapatnam (Vizag)** | Day 2 (48–71h) | 0.67 | +0.23 | 0.50 | 23.7 |
| **Visakhapatnam (Vizag)** | Day 3 (72–95h) | 0.89 | +0.50 | 0.52 | 25.6 |
| **Sikkim** | Day 0 (0–23h) | 0.14 | +0.01 | 0.07 | 0.1 |
| **Sikkim** | Day 1 (24–47h) | 0.31 | +0.08 | 0.22 | 16.5 |
| **Sikkim** | Day 2 (48–71h) | 0.38 | +0.02 | 0.21 | 20.2 |
| **Sikkim** | Day 3 (72–95h) | 0.40 | +0.21 | 0.24 | 19.7 |
| **Delhi** | Day 0 (0–23h) | 0.24 | +0.08 | 0.77 | 0.3 |
| **Delhi** | Day 1 (24–47h) | 0.96 | +0.48 | 1.21 | 11.0 |
| **Delhi** | Day 2 (48–71h) | 1.17 | +0.45 | 1.20 | 11.0 |
| **Delhi** | Day 3 (72–95h) | 1.49 | +0.98 | 1.26 | 12.7 |

**Analytical Insights**:
- **Delhi** exhibits the largest temperature error growth (**0.24 °C → 1.49 °C MAE** by Day 3 with a **+0.98 °C warm bias**) and highest 100 m wind error (**1.26 m/s**), directly impacting northern-grid cooling load forecasts.
- **Visakhapatnam** exhibits the highest solar GHI uncertainty (**25.6 W/m²** at Day 3) due to pre-monsoon coastal cloudiness off the Bay of Bengal, whereas **Delhi**'s dry skies yield lower GHI MAE (**12.7 W/m²**).

---

## 7. IEX Day-Ahead Market (DAM) MCP Forecasting Module

### Modeling Approach & Zero-Leakage Discipline
To respect IEX DAM's **10:00–12:00 IST D-1 bidding gate closure**, all operational features are strictly point-in-time:
- **Market Lags**: `mcp_lag_24h`, `mcp_lag_48h`, `mcp_lag_168h` (same hour last week), `mcp_diff_24_48`, `mcp_diff_24_168`, `mcv_lag_24h`, and `demand_supply_ratio_lag_24h`.
- **Weather Features**: D-1 `00 UTC` ECMWF IFS forecasts (`lead_time 24–47h`) for Vizag, Sikkim, and Delhi, engineered into Cooling Degree Hours ($\max(0, T - 24^\circ\text{C})$), wind power proxy ($v_{100\text{m}}^3$), day-over-day weather deltas ($\Delta T_{24h}, \Delta \text{GHI}_{24h}, \Delta v_{24h}$), and cloud cover.
- **Techniques Compared** (trained on **2,190 hours** from `Feb 1–May 9, 2025`; evaluated out-of-sample on **162 hours** across `May 10–16, 2025`):
  1. **Persistence (`t - 24h`)**: Strong naïve benchmark for diurnal electricity prices.
  2. **Residual Ridge Regression**: L2-regularized linear model predicting $\Delta \text{MCP}_t = \text{MCP}_t - \text{MCP}_{t-24h}$.
  3. **Direct Random Forest (Level)**: Non-linear tree ensemble predicting raw MCP level.
  4. **Residual Gradient Boosting (Res-GBR)**: Shallow regularized boosting predicting $\Delta \text{MCP}_t$, preventing tree extrapolation failure during May heatwave spikes.
  5. **Ensemble (50% Res-Ridge + 50% Res-GBR)**.

### Out-of-Sample Evaluation (May 10–16, 2025, Rs/MWh)

| Weather Regime | Model | MAE (₹/MWh) | RMSE (₹/MWh) | MAPE (%) | Evening Peak (18–22h IST) MAE (₹/MWh) |
| :--- | :--- | ---: | ---: | ---: | ---: |
| **Operational (D-1 ECMWF Forecast)** | Persistence (`t-24h`) | **454.8** | 1,022.3 | 9.89 | 720.3 |
| **Operational (D-1 ECMWF Forecast)** | Residual Ridge | 665.6 | 1,048.9 | 13.19 | 860.7 |
| **Operational (D-1 ECMWF Forecast)** | Random Forest (Level) | 807.9 | 1,128.5 | 15.97 | 1,103.9 |
| **Operational (D-1 ECMWF Forecast)** | **Residual Gradient Boosting** | 577.2 | **1,010.5** | **9.85** | **665.7** |
| **Operational (D-1 ECMWF Forecast)** | Ensemble (Res-Ridge + Res-GBR) | 615.0 | 1,014.2 | 11.28 | 761.1 |
| **Oracle (ERA5 Actual Weather)** | Residual Gradient Boosting | 584.9 | 1,007.9 | 10.01 | 700.4 |

**Interpretation of Results**:
- **Residual Gradient Boosting** achieves the best **RMSE (₹1,010.5/MWh)**, best **MAPE (9.85%)**, and cuts **Evening Peak (18:00–22:00 IST) MAE by ₹54.6/MWh (-7.6%)** relative to Persistence (**₹665.7 vs. ₹720.3/MWh**) by capturing weekend-to-weekday transitions (`d_weekend_24h`, 21.0% importance), demand/supply tightness (`ds_ratio_lag_24h`, 7.1%), and Delhi/Vizag temperature ramps (`d_temp_delhi_24h`, `cdd_vizag`).
- Persistence retains a lower 24-hour L1 MAE (**₹454.8/MWh**) because May 10–16 experienced repeated evening/night hours pinned flat against the **₹10,000/MWh CERC regulatory price cap**, where zero day-over-day change favors pure lag-24h persistence.
- Operational D-1 ECMWF forecast accuracy is virtually identical to Oracle ERA5 weather (`RMSE ₹1,010.5 vs. ₹1,007.9/MWh`), confirming that **national grid supply/demand fundamentals**, not 24h NWP weather error, are the primary bottleneck to further MCP accuracy gains.

### Additional Data That Would Materially Improve MCP Accuracy
1. **All-India Load & Weather Coverage**: Weather across major industrial/agricultural demand states (Maharashtra, Gujarat, Tamil Nadu, Uttar Pradesh, Rajasthan) and Rajasthan/Gujarat/Tamil Nadu utility-scale solar & wind parks.
2. **Grid-India (POSOCO) & CEA Supply Data**: Planned/forced thermal (coal/gas) generator outage schedules, coal stock days at pithead/non-pithead stations, and hydro reservoir levels (Bhakra, Tehri, Koyna, Srisailam).
3. **Market Microstructure**: IEX Real-Time Market (RTM) & Green-DAM clearing prices, state-level bilateral/DISCOM drawal schedules, and regional transmission corridor congestion (ATC/TTC margins).
4. **Calendar & Policy Signals**: Indian national/regional public holidays, agricultural feeder scheduling shifts, and CERC price-cap or Section 11 emergency directives.

---

## 8. Walkthrough & Handling a Small Requirement Change

During a live walkthrough, the platform can be demonstrated end-to-end in under 15 seconds via `python3 src/run_all.py`.

**Example Small Requirement Change** (*"Add a new 150 MW solar park in Anantapur, Andhra Pradesh, and expose wet-bulb temperature / heat-index for cooling demand"*):
- **Solar park point**: Zero schema or pipeline changes required — `query_point_weather(con, lat=14.68, lon=77.60, ...)` already covers all of Andhra Pradesh (`0.50°` grid) and returns interpolated GHI, temperature, and distance-based trust metadata immediately.
- **Wet-bulb temperature / Heat Index**: Add a deterministic derived column in Silver (`temp_2m_c`, `rh_2m_pct` are already present and DQ-verified) and re-run `rebuild_gold_layer(con)` without re-downloading Bronze files.
