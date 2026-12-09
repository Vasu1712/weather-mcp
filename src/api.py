"""Read-only JSON API over the DuckDB warehouse, serving the web UI in web/.

Endpoints (all GET, all read-only):
  /api/boundaries       level=district|state                      GeoJSON + trust properties per region
  /api/weather/region   region_id, start, end, as_of, weighting   hourly actual vs forecast + provenance
  /api/weather/point    lat, lon, start, end, as_of               interpolated hourly series + provenance
  /api/mcp/forecast     start, end, as_of                         hourly actual / predicted / baseline MCP
  /api/health                                                     warehouse status (used by the UI header)

Time parameters
  start, end  ISO 8601 date or datetime. Naive values are IST (the market's clock); a bare `end`
              date means the end of that IST day. Default: the 2025-05-10 .. 2025-05-16 study window.
  as_of       latest        everything currently in the warehouse (default)
              gate_closure  for each IST delivery day D, only forecast runs issued by D-1 12:00 IST,
                            the IEX Day-Ahead Market bid deadline
              <timestamp>   a fixed point in time (naive = IST)

  "Actual" values are always the best reanalysis the warehouse holds now (verification truth). In an
  as-of view each hour says whether that value had been published by the cut-off, so hindsight is
  labelled rather than leaked into the forecast.

Every request opens its own short-lived read-only connection, so the pipeline and
src/revision_demo.py can take DuckDB's write lock between requests.

Run:
    python3 src/api.py                                   # http://127.0.0.1:8010 (also serves web/dist if built)
    uvicorn api:app --app-dir src --reload --port 8010   # auto-reload while editing
"""

from __future__ import annotations

import json
import math
import os
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Iterator, Literal

import duckdb
import numpy as np
import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from shapely.geometry import Point, box, shape
from shapely.prepared import prep

from config import BASE_DIR, BOUNDARIES_DIR, DB_PATH, STUDY_END_DATE, STUDY_START_DATE

UTC = timezone.utc
IST = timezone(timedelta(hours=5, minutes=30))
IST_OFFSET = timedelta(hours=5, minutes=30)

MAX_POINT_DISTANCE_KM = 60.0       # same limit as pipeline.query_point_weather
NEGLIGIBLE_WEIGHT = 0.01           # cells below 1% weight are ignored for terrain/distance summaries
DISTANT_CELL_KM = 150.0
COMPLEX_TERRAIN_SPREAD_M = 500.0

# Served metric name -> Silver column
METRICS: dict[str, str] = {
    "temp_2m_c": "temp_2m_c",
    "ghi_wm2": "ghi_wm2",
    "wind_100m_ms": "wind_speed_100m_ms",
    "precip_mm_hr": "precip_mm",
}

SOURCE_IDS = {"final": "ERA5_FINAL", "preliminary": "ERA5T_PRELIM"}
FORECAST_SOURCE_ID = "ECMWF_IFS_00Z"

REGIME_OPERATIONAL = "Operational (D-1 ECMWF Forecast)"
REGIME_ORACLE = "Oracle (ERA5 Actual Weather)"
PRIMARY_MODEL = "pred_residual_gradient_boosting"
BASELINE_MODEL = "pred_persistence_t_24h"
MODEL_NAMES = {
    "pred_residual_gradient_boosting": "Residual Gradient Boosting",
    "pred_persistence_t_24h": "Persistence (t-24h)",
    "pred_residual_ridge": "Residual Ridge",
    "pred_random_forest_level": "Random Forest (Level)",
    "pred_ensemble_res_ridge_and_res_gbr": "Ensemble (Res-Ridge + Res-GBR)",
}
FEATURE_LABELS = {
    "mcp_diff_24_168": "MCP change vs same hour last week",
    "mcp_diff_24_48": "MCP day-over-day change (t-24h vs t-48h)",
    "d_weekend_24h": "Weekday / weekend transition",
    "is_weekend": "Weekend",
    "ds_ratio_lag_24h": "Demand / supply bid ratio (t-24h)",
    "hour_sin": "Hour of day (sine)",
    "hour_cos": "Hour of day (cosine)",
    "is_evening_peak": "Evening peak hour",
    "is_solar_window": "Solar window (09-15 IST)",
    "d_temp_delhi_24h": "Delhi temperature change vs yesterday",
    "d_temp_vizag_24h": "Vizag temperature change vs yesterday",
    "d_temp_sikkim_24h": "Sikkim temperature change vs yesterday",
    "d_ghi_delhi_24h": "Delhi GHI change vs yesterday",
    "d_ghi_vizag_24h": "Vizag GHI change vs yesterday",
    "d_wind100_vizag_24h": "Vizag 100 m wind change vs yesterday",
    "cdd_delhi": "Delhi cooling degree hours",
    "cdd_vizag": "Vizag cooling degree hours",
    "cloud_vizag": "Vizag cloud cover",
    "cloud_delhi": "Delhi cloud cover",
}
WEATHER_FEATURE_PREFIXES = ("d_temp_", "d_ghi_", "d_wind", "cdd_", "cloud_", "temp_", "ghi_", "wind")


app = FastAPI(
    title="India Weather & IEX MCP Platform API",
    description="Read-only access to the curated DuckDB warehouse (see module docstring for time semantics).",
    version="1.0.0",
)
app.add_middleware(GZipMiddleware, minimum_size=2048)


# ---------------------------------------------------------------------------------------------
# Warehouse access
# ---------------------------------------------------------------------------------------------
@contextmanager
def warehouse(wait_s: float = 10.0) -> Iterator[duckdb.DuckDBPyConnection]:
    """Open a short-lived read-only connection, waiting while a writer holds the file lock."""
    deadline = time.monotonic() + wait_s
    while True:
        try:
            if not DB_PATH.exists():
                raise duckdb.IOException(f"{DB_PATH.name} does not exist")
            con = duckdb.connect(str(DB_PATH), read_only=True)
            break
        except duckdb.IOException as exc:
            if time.monotonic() >= deadline:
                raise HTTPException(
                    503,
                    f"Warehouse unavailable ({exc}). If a pipeline or demo command is running, retry in a "
                    "moment; if the warehouse was never built, run: python3 src/run_all.py",
                ) from exc
            time.sleep(0.2)
    try:
        con.execute("SET TimeZone = 'UTC'")
        yield con
    except duckdb.CatalogException as exc:
        raise HTTPException(
            503, f"Warehouse table missing ({exc}). Rebuild it with: python3 src/run_all.py"
        ) from exc
    finally:
        con.close()


# ---------------------------------------------------------------------------------------------
# Time handling
# ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Window:
    start: datetime  # UTC
    end: datetime    # UTC

    def as_json(self) -> dict:
        return {
            "start_utc": _iso_utc(self.start),
            "end_utc": _iso_utc(self.end),
            "start_ist": _iso_ist(self.start),
            "end_ist": _iso_ist(self.end),
        }


@dataclass(frozen=True)
class AsOf:
    mode: Literal["latest", "gate_closure", "timestamp"]
    ts: datetime | None = None  # UTC, only for mode == "timestamp"

    def cutoff_sql(self, col: str) -> str | None:
        """SQL for the knowledge cut-off of the valid hour in `col` (None = no cut-off)."""
        if self.mode == "latest":
            return None
        if self.mode == "gate_closure":
            # IST delivery day D of the valid hour -> D-1 12:00 IST = D-1 06:30 UTC
            return f"(date_trunc('day', {col} + INTERVAL 330 MINUTE) - INTERVAL 1 DAY + INTERVAL 390 MINUTE)"
        return "CAST($as_of AS TIMESTAMPTZ)"

    def params(self) -> dict:
        return {"as_of": self.ts} if self.mode == "timestamp" else {}

    def as_json(self) -> dict:
        if self.mode == "latest":
            label = "Latest known (everything in the warehouse now)"
        elif self.mode == "gate_closure":
            label = "D-1 12:00 IST gate closure (per delivery day)"
        else:
            label = f"Fixed as-of {_iso_ist(self.ts)} IST"
        return {"mode": self.mode, "value": _iso_utc(self.ts) if self.ts else None, "label": label}


def _iso_utc(ts: datetime | pd.Timestamp | None) -> str | None:
    if ts is None or pd.isna(ts):
        return None
    return pd.Timestamp(ts).tz_convert(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_ist(ts: datetime | pd.Timestamp | None) -> str | None:
    if ts is None or pd.isna(ts):
        return None
    return (pd.Timestamp(ts).tz_convert(UTC).tz_localize(None) + IST_OFFSET).strftime("%Y-%m-%dT%H:%M")


def _parse_ts(value: str, *, end_of_day: bool = False) -> datetime:
    v = value.strip()
    try:
        if len(v) == 10:  # bare date -> IST day bounds
            d = date.fromisoformat(v)
            start = datetime(d.year, d.month, d.day, tzinfo=IST)
            return (start + timedelta(days=1, seconds=-1)) if end_of_day else start
        ts = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(
            422, f"Invalid timestamp {value!r}: use ISO 8601, e.g. 2025-05-12 or 2025-05-12T06:30:00Z"
        ) from exc
    return ts.replace(tzinfo=IST) if ts.tzinfo is None else ts


def _window(start: str | None, end: str | None) -> Window:
    s = _parse_ts(start or STUDY_START_DATE)
    e = _parse_ts(end or STUDY_END_DATE, end_of_day=True)
    if e <= s:
        raise HTTPException(422, "end must be after start")
    if e - s > timedelta(days=31):
        raise HTTPException(422, "window is limited to 31 days")
    return Window(s.astimezone(UTC), e.astimezone(UTC))


def _as_of(value: str | None) -> AsOf:
    v = (value or "latest").strip().lower()
    if v in ("", "latest"):
        return AsOf("latest")
    if v in ("gate_closure", "gate", "d-1"):
        return AsOf("gate_closure")
    return AsOf("timestamp", _parse_ts(value).astimezone(UTC))


# ---------------------------------------------------------------------------------------------
# Static geography (grid nodes, spatial weights, boundaries) - loaded once
# ---------------------------------------------------------------------------------------------
@dataclass
class Region:
    region_id: str
    name: str
    state_name: str
    level: str
    aggregation_method: str
    is_coastal: bool
    is_hilly: bool
    area_km2: float
    spatial_trust_note: str
    weights: pd.DataFrame                  # grid_id, w, dist_km, elevation_m, grid_res_deg
    population_k: float | None = None
    masked_ocean_cells: list[str] = field(default_factory=list)
    centroid: tuple[float, float] | None = None       # (lon, lat), inside the polygon
    bbox: tuple[float, float, float, float] | None = None

    @property
    def state_region_id(self) -> str:
        return self.state_name.upper().replace(" ", "_")

    @property
    def is_sub_grid(self) -> bool:
        return self.aggregation_method == "small_district_idw_4nn"

    @property
    def terrain_flag(self) -> str:
        return "complex_terrain" if self.is_hilly else "flat"

    @property
    def trust_category(self) -> str:
        if self.is_sub_grid:
            return "sub_grid"
        if self.is_hilly:
            return "hilly"
        if self.is_coastal:
            return "coastal"
        return "standard"


@dataclass
class Geo:
    cells: pd.DataFrame                     # indexed by grid_id
    regions: dict[str, Region]
    pop_weights: dict[str, pd.DataFrame]    # state region_id -> composite grid weights
    feature_collections: dict[str, dict]
    district_shapes: list[tuple[str, Any]]  # (region_id, prepared geometry)
    state_shapes: list[tuple[str, Any]]


def _cell_box(lat: float, lon: float, res: float):
    return box(lon - res / 2.0, lat - res / 2.0, lon + res / 2.0, lat + res / 2.0)


@lru_cache(maxsize=1)
def _geo() -> Geo:
    with warehouse() as con:
        cells = con.execute("""
            SELECT g.grid_id, g.lat, g.lon, g.grid_res_deg, g.box_name, g.is_land_cell, e.elevation_m
            FROM dim_grid_cells g
            LEFT JOIN (
                SELECT grid_id, ANY_VALUE(elevation_m) AS elevation_m FROM bronze_era5_raw GROUP BY grid_id
            ) e USING (grid_id)
        """).df()
        weights = con.execute("SELECT * FROM dim_spatial_weights").df()
        pop = con.execute("SELECT * FROM dim_district_population").df()

    # Open-Meteo reports 0 m for sea points; out-of-state land cells keep their real elevation.
    cells["is_ocean"] = cells["elevation_m"].fillna(1.0) <= 0.0
    cells = cells.set_index("grid_id")

    regions: dict[str, Region] = {}
    for rid, grp in weights.groupby("region_id"):
        first = grp.iloc[0]
        w = grp[["grid_id", "weight", "mean_cell_dist_km"]].rename(columns={"weight": "w", "mean_cell_dist_km": "dist_km"})
        w = w.join(cells[["elevation_m", "grid_res_deg"]], on="grid_id")
        regions[rid] = Region(
            region_id=rid,
            name=str(first["region_name"]),
            state_name=str(first["state_name"]),
            level=str(first["region_level"]),
            aggregation_method=str(first["aggregation_method"]),
            is_coastal=bool(grp["is_coastal"].any()),
            is_hilly=bool(grp["is_hilly"].any()),
            area_km2=float(first["area_km2"]),
            spatial_trust_note=str(first["spatial_trust_note"]),
            weights=w.reset_index(drop=True),
        )

    # Population-weighted state = sum_d pop_d * (area-weighted district); linear, so fold into grid weights
    pop_weights: dict[str, pd.DataFrame] = {}
    merged = pop.merge(weights, on="region_id")
    merged["w"] = merged["pop_weight"] * merged["weight"]
    for state_id, grp in merged.groupby("state_region_id"):
        pop_weights[state_id] = grp.groupby("grid_id", as_index=False)["w"].sum()
    for row in pop.itertuples():
        if row.region_id in regions:
            regions[row.region_id].population_k = float(row.population_k)

    feature_collections: dict[str, dict] = {}
    shapes: dict[str, list[tuple[str, Any]]] = {"district": [], "state": []}
    ocean = cells[cells["is_ocean"]]
    for level, fname in (("state", "states_adm1.geojson"), ("district", "districts_adm2.geojson")):
        with open(BOUNDARIES_DIR / fname) as f:
            fc = json.load(f)
        out_features = []
        for feat in fc["features"]:
            rid = feat["properties"]["region_id"]
            region = regions.get(rid)
            if region is None:
                continue
            geom = shape(feat["geometry"])
            shapes[level].append((rid, prep(geom)))
            rp = geom.representative_point()
            region.centroid = (round(rp.x, 4), round(rp.y, 4))
            region.bbox = tuple(round(v, 4) for v in geom.bounds)

            # Ocean cells overlapping the polygon that received no weight = cells removed by the land-sea mask
            if region.is_coastal:
                cand = ocean
                if region.level == "state" and region.state_name == "Andhra Pradesh":
                    cand = ocean[ocean["grid_res_deg"] == 0.5]
                elif region.name == "Visakhapatnam":
                    cand = ocean[ocean["grid_res_deg"] == 0.25]
                used = set(region.weights["grid_id"])
                region.masked_ocean_cells = sorted(
                    gid for gid, c in cand.iterrows()
                    if gid not in used and _cell_box(c["lat"], c["lon"], c["grid_res_deg"]).intersection(geom).area > 1e-9
                )

            out_features.append({
                "type": "Feature",
                "geometry": feat["geometry"],
                "properties": {
                    "region_id": rid,
                    "name": region.name,
                    "state_name": region.state_name,
                    "state_region_id": region.state_region_id,
                    "level": region.level,
                    "is_coastal": region.is_coastal,
                    "terrain_flag": region.terrain_flag,
                    "is_sub_grid": region.is_sub_grid,
                    "trust_category": region.trust_category,
                    "aggregation_method": region.aggregation_method,
                    "grid_cells": int(len(region.weights)),
                    "masked_ocean_cells": len(region.masked_ocean_cells),
                    "area_km2": round(region.area_km2, 1),
                    "population_k": region.population_k,
                    "spatial_trust_note": region.spatial_trust_note,
                    "centroid": list(region.centroid),
                    "bbox": list(region.bbox),
                },
            })
        feature_collections[level] = {"type": "FeatureCollection", "features": out_features}

    return Geo(
        cells=cells,
        regions=regions,
        pop_weights=pop_weights,
        feature_collections=feature_collections,
        district_shapes=shapes["district"],
        state_shapes=shapes["state"],
    )


def _locate(geo: Geo, lat: float, lon: float) -> dict | None:
    pt = Point(lon, lat)
    district = next((rid for rid, g in geo.district_shapes if g.contains(pt)), None)
    state = next((rid for rid, g in geo.state_shapes if g.contains(pt)), None)
    if district is None and state is None:
        return None
    d = geo.regions.get(district) if district else None
    s = geo.regions.get(state) if state else None
    return {
        "district_id": district,
        "district_name": d.name if d else None,
        "state_id": state,
        "state_name": s.name if s else (d.state_name if d else None),
    }


# ---------------------------------------------------------------------------------------------
# Point interpolation
# ---------------------------------------------------------------------------------------------
@dataclass
class Stencil:
    weights: pd.DataFrame   # grid_id, w, dist_km, lat, lon, elevation_m, is_ocean, grid_res_deg
    method: str
    grid_res_deg: float | None
    land_mask_fallback: bool
    masked_ocean_cells: list[str]

    @property
    def nearest_grid_km(self) -> float:
        return float(self.weights["dist_km"].min())


def _grid_id(lat: float, lon: float) -> str:
    return f"G_{round(lat, 2):.2f}_{round(lon, 2):.2f}"


def _point_stencil(geo: Geo, lat: float, lon: float) -> Stencil:
    """Bilinear interpolation on the finest regular grid enclosing the point.

    Falls back to inverse-distance weighting over the 4 nearest land nodes when a bilinear corner
    is an ocean node (coastal land-sea mask) or no complete grid square encloses the point.
    """
    cells = geo.cells
    dlat = (cells["lat"] - lat) * 111.32
    dlon = (cells["lon"] - lon) * 111.32 * math.cos(math.radians(lat))
    dist = np.sqrt(dlat**2 + dlon**2)
    if float(dist.min()) > MAX_POINT_DISTANCE_KM:
        raise HTTPException(
            422,
            f"({lat:.3f}, {lon:.3f}) is {float(dist.min()):.0f} km from the nearest grid node; the curated grid "
            "covers Andhra Pradesh, Sikkim and Delhi only.",
        )
    cols = ["lat", "lon", "elevation_m", "is_ocean", "grid_res_deg"]

    def land_idw(fallback: bool, masked: list[str], res: float | None) -> Stencil:
        land = dist[~cells["is_ocean"]].nsmallest(4)
        w = 1.0 / np.maximum(land.to_numpy(), 0.5) ** 2
        st = pd.DataFrame({"grid_id": land.index, "w": w / w.sum(), "dist_km": land.to_numpy()})
        st = st.join(cells[cols], on="grid_id")
        return Stencil(st, "land_idw_4nn", res, fallback, masked)

    for res in (0.25, 0.5):
        lat0 = math.floor(lat / res + 1e-9) * res
        lon0 = math.floor(lon / res + 1e-9) * res
        ids = [_grid_id(a, b) for a, b in ((lat0, lon0), (lat0, lon0 + res), (lat0 + res, lon0), (lat0 + res, lon0 + res))]
        if not all(i in cells.index for i in ids):
            continue
        ty, tx = (lat - lat0) / res, (lon - lon0) / res
        st = pd.DataFrame({
            "grid_id": ids,
            "w": [(1 - ty) * (1 - tx), (1 - ty) * tx, ty * (1 - tx), ty * tx],
            "dist_km": dist.loc[ids].to_numpy(),
        }).join(cells[cols], on="grid_id")
        st = st[st["w"] > 1e-9].reset_index(drop=True)
        ocean = st.loc[st["is_ocean"], "grid_id"].tolist()
        if ocean:
            return land_idw(True, ocean, res)
        return Stencil(st, f"bilinear_{res:.2f}deg", res, False, [])
    return land_idw(False, [], None)


# ---------------------------------------------------------------------------------------------
# Hourly actual-vs-forecast series for any set of grid weights
# ---------------------------------------------------------------------------------------------
def _wavg(col: str) -> str:
    # Renormalise over non-null cells so a missing cell does not bias the sum toward zero
    return f"SUM(w * {col}) / NULLIF(SUM(CASE WHEN {col} IS NOT NULL THEN w END), 0)"


def _hourly_series(con: duckdb.DuckDBPyConnection, weights: pd.DataFrame, win: Window, as_of: AsOf) -> pd.DataFrame:
    con.register("tmp_w", weights[["grid_id", "w"]])
    act_cols = ",\n               ".join(f"{_wavg(src)} AS act_{out}" for out, src in METRICS.items())
    fc_cols = ",\n               ".join(f"{_wavg(src)} AS fc_{out}" for out, src in METRICS.items())
    fc_cutoff = as_of.cutoff_sql("f.valid_time_utc")
    fc_filter = f"AND f.run_time_utc <= {fc_cutoff}" if fc_cutoff else ""
    hour_cutoff = as_of.cutoff_sql("h.valid_time_utc") or "CAST(NULL AS TIMESTAMPTZ)"
    sql = f"""
    WITH act AS (
        SELECT r.*, w.w
        FROM silver_grid_reanalysis r JOIN tmp_w w USING (grid_id)
        WHERE r.is_current AND r.valid_time_utc BETWEEN $start AND $end
    ),
    act_h AS (
        SELECT valid_time_utc,
               {act_cols},
               SUM(w * trust_score) / SUM(w) AS act_trust,
               MIN(revision_status) AS act_status_lo,
               MAX(revision_status) AS act_status_hi,
               MAX(revision_version) AS revision_rank,
               MAX(published_at_utc) AS act_published_utc,
               BOOL_OR(dq_flag <> 'PASS') AS act_dq_warn,
               STRING_AGG(DISTINCT NULLIF(dq_issues, ''), ';') AS act_dq_issues
        FROM act GROUP BY valid_time_utc
    ),
    fc AS (
        SELECT f.*, w.w
        FROM silver_grid_forecasts f JOIN tmp_w w USING (grid_id)
        WHERE f.valid_time_utc BETWEEN $start AND $end {fc_filter}
        QUALIFY ROW_NUMBER() OVER (PARTITION BY f.grid_id, f.valid_time_utc ORDER BY f.run_time_utc DESC) = 1
    ),
    fc_h AS (
        SELECT valid_time_utc,
               {fc_cols},
               SUM(w * trust_score) / SUM(w) AS fc_trust,
               MAX(run_time_utc) AS run_time_utc,
               MIN(run_time_utc) AS run_time_min_utc,
               MIN(lead_time_hours) AS lead_time_hours,
               BOOL_OR(is_late_arrival) AS late_arrival,
               BOOL_OR(dq_flag <> 'PASS') AS fc_dq_warn,
               STRING_AGG(DISTINCT NULLIF(dq_issues, ''), ';') AS fc_dq_issues
        FROM fc GROUP BY valid_time_utc
    ),
    hours AS (SELECT valid_time_utc FROM act_h UNION SELECT valid_time_utc FROM fc_h)
    SELECT h.valid_time_utc,
           {hour_cutoff} AS cutoff_utc,
           a.* EXCLUDE (valid_time_utc),
           f.* EXCLUDE (valid_time_utc)
    FROM hours h
    LEFT JOIN act_h a ON a.valid_time_utc = h.valid_time_utc
    LEFT JOIN fc_h f ON f.valid_time_utc = h.valid_time_utc
    ORDER BY h.valid_time_utc
    """
    params = {"start": win.start, "end": win.end, **as_of.params()}
    df = con.execute(sql, params).df()
    con.unregister("tmp_w")
    return df


def _num(x: Any, nd: int = 3) -> float | None:
    if x is None or pd.isna(x):
        return None
    return round(float(x), nd)


def _int(x: Any) -> int | None:
    return None if x is None or pd.isna(x) else int(x)


def _bool(x: Any) -> bool | None:
    return None if x is None or pd.isna(x) else bool(x)


def _source_id(lo: Any, hi: Any) -> str | None:
    if lo is None or pd.isna(lo):
        return None
    if lo != hi:
        return "MIXED"
    return SOURCE_IDS.get(str(lo), str(lo).upper())


def _flag(code: str, severity: str, label: str, detail: str) -> dict:
    return {"code": code, "severity": severity, "label": label, "detail": detail}


def _fmt_ist(ts: Any) -> str:
    return (pd.Timestamp(ts).tz_convert(UTC).tz_localize(None) + IST_OFFSET).strftime("%d %b %H:%M IST")


def _build_series(df: pd.DataFrame, as_of: AsOf) -> tuple[list[dict], list[dict], dict]:
    """Turn the SQL frame into JSON rows, series-level DQ flags and provenance."""
    stale_after = 23 if as_of.mode == "latest" else 47
    rows: list[dict] = []
    for r in df.to_dict("records"):
        src = _source_id(r.get("act_status_lo"), r.get("act_status_hi"))
        rank = _int(r.get("revision_rank"))
        lead = _int(r.get("lead_time_hours"))
        cutoff = r.get("cutoff_utc")
        published = r.get("act_published_utc")
        known = None
        if src is not None:
            known = True if cutoff is None or pd.isna(cutoff) else bool(published <= cutoff)
        hour_flags = []
        if src == "ERA5T_PRELIM":
            hour_flags.append("preliminary")
        if rank and rank > 1:
            hour_flags.append("revised")
        if known is False:
            hour_flags.append("hindsight")
        if _bool(r.get("late_arrival")):
            hour_flags.append("late_run")
        if lead is not None and lead > stale_after:
            hour_flags.append("stale_run")
        if lead == 0 and pd.isna(r.get("fc_ghi_wm2")):
            hour_flags.append("lead0_accum_null")
        issues = {
            i
            for k in ("act_dq_issues", "fc_dq_issues")
            if isinstance(r.get(k), str)  # NULL arrives as None/NaN
            for i in r[k].split(";")
            if i
        }
        issues -= {"precip_mm_out_of_range", "ghi_wm2_out_of_range"} if lead == 0 else set()
        if issues:
            hour_flags.append("dq_warn")
        rows.append({
            "t_utc": _iso_utc(r["valid_time_utc"]),
            "t_ist": _iso_ist(r["valid_time_utc"]),
            **{f"act_{m}": _num(r.get(f"act_{m}")) for m in METRICS},
            **{f"fc_{m}": _num(r.get(f"fc_{m}")) for m in METRICS},
            "source_id": src,
            "revision_rank": rank,
            "actual_published_utc": _iso_utc(published) if src else None,
            "actual_known_at_as_of": known,
            "run_time_utc": _iso_utc(r.get("run_time_utc")),
            "lead_time_hours": lead,
            "late_arrival": _bool(r.get("late_arrival")),
            "trust_actual": _num(r.get("act_trust")),
            "trust_forecast": _num(r.get("fc_trust")),
            "dq_issues": sorted(issues),
            "flags": hour_flags,
        })

    # ---- provenance ---------------------------------------------------------------------
    act_rows = [x for x in rows if x["source_id"]]
    fc_rows = [x for x in rows if x["run_time_utc"]]
    sources: dict[tuple, dict] = {}
    for x in act_rows:
        key = (x["source_id"], x["revision_rank"])
        s = sources.setdefault(key, {"source_id": key[0], "revision_rank": key[1], "hours": 0,
                                     "published_utc": x["actual_published_utc"]})
        s["hours"] += 1
    runs: dict[str, dict] = {}
    for x in fc_rows:
        run = runs.setdefault(x["run_time_utc"], {"run_time_utc": x["run_time_utc"], "hours": 0,
                                                  "late_arrival": False, "lead_min": x["lead_time_hours"],
                                                  "lead_max": x["lead_time_hours"]})
        run["hours"] += 1
        run["late_arrival"] = run["late_arrival"] or bool(x["late_arrival"])
        run["lead_min"] = min(run["lead_min"], x["lead_time_hours"])
        run["lead_max"] = max(run["lead_max"], x["lead_time_hours"])
    distinct_sources = {s["source_id"] for s in sources.values()}
    leads = [x["lead_time_hours"] for x in fc_rows]
    trust_a = [x["trust_actual"] for x in act_rows if x["trust_actual"] is not None]
    trust_f = [x["trust_forecast"] for x in fc_rows if x["trust_forecast"] is not None]
    provenance = {
        "source_id": (distinct_sources.pop() if len(distinct_sources) == 1 else ("MIXED" if distinct_sources else None)),
        "revision_rank": max((s["revision_rank"] or 0 for s in sources.values()), default=None),
        "actual_sources": sorted(sources.values(), key=lambda s: (-s["hours"], s["source_id"])),
        "forecast_source_id": FORECAST_SOURCE_ID if fc_rows else None,
        "forecast_runs": sorted(runs.values(), key=lambda r: r["run_time_utc"]),
        "lead_time_hours": {"min": min(leads), "max": max(leads)} if leads else None,
        "trust_score": {
            "actual": round(float(np.mean(trust_a)), 3) if trust_a else None,
            "forecast": round(float(np.mean(trust_f)), 3) if trust_f else None,
        },
    }

    # ---- series-level DQ flags ----------------------------------------------------------
    flags: list[dict] = []

    def count(flag: str) -> int:
        return sum(1 for x in rows if flag in x["flags"])

    n_prelim = count("preliminary")
    if n_prelim:
        flags.append(_flag("preliminary_actuals", "warn", "ERA5T preliminary",
                           f"{n_prelim} h are served from the ERA5T preliminary release; the final ERA5 "
                           "release (~2-3 months later) may revise them."))
    revised = [x for x in rows if "revised" in x["flags"]]
    if revised:
        flags.append(_flag("revised_actuals", "info", f"Revised to v{max(x['revision_rank'] for x in revised)}",
                           f"{len(revised)} h use a corrected reanalysis release that superseded v1 "
                           "(Silver keeps the superseded rows for audit)."))
    n_hind = count("hindsight")
    if n_hind:
        flags.append(_flag("hindsight_actuals", "info", "Actuals after cut-off",
                           f"{n_hind} h of actuals were published after the as-of cut-off; they are shown "
                           "for verification only and were not available to the forecast."))
    late_runs = sorted({x["run_time_utc"] for x in rows if "late_run" in x["flags"]})
    if late_runs:
        flags.append(_flag("late_arrival", "warn", "Late forecast run",
                           "Run(s) " + ", ".join(_fmt_ist(pd.Timestamp(t)) for t in late_runs) +
                           " arrived after newer runs (out-of-order ingest); selection is by run time, "
                           "not arrival time."))
    n_stale = count("stale_run")
    if n_stale:
        if as_of.mode == "timestamp":
            why = (f"{n_stale} h are more than {stale_after} h past the last run issued by the as-of time "
                   f"(lead up to {max(leads)} h).")
        else:
            expected = "same-day 00Z run" if as_of.mode == "latest" else "D-1 00Z run"
            why = (f"{n_stale} h fall back to an older run (lead up to {max(leads)} h) because the "
                   f"{expected} is missing.")
        flags.append(_flag("stale_run", "warn", "Older run used", why))
    n_gap = sum(1 for x in rows if x["source_id"] and not x["run_time_utc"])
    if n_gap:
        flags.append(_flag("forecast_gap", "warn", "Forecast gap",
                           f"{n_gap} h have actuals but no forecast available at the as-of cut-off."))
    n_missing = sum(1 for x in rows if not x["source_id"])
    if n_missing:
        flags.append(_flag("missing_actuals", "info", "No reanalysis",
                           f"{n_missing} h have no ERA5 actuals (the reanalysis covers 10-16 May 00-23 UTC)."))
    n_lead0 = count("lead0_accum_null")
    if n_lead0:
        flags.append(_flag("lead0_accum_null", "info", "Lead-0 accumulations",
                           f"{n_lead0} h come from a run's first step (lead 0 h), where GHI and precipitation "
                           "are not yet accumulated (NULL, DQ WARN)."))
    issues = sorted({i for x in rows for i in x["dq_issues"]})
    if issues:
        n = count("dq_warn")
        flags.append(_flag("dq_warn", "warn", "DQ check warnings",
                           f"{n} h include grid cells that failed: {', '.join(issues)}."))
    return rows, flags, provenance


def _error_stats(rows: list[dict]) -> dict:
    stats = {}
    for m in METRICS:
        pairs = [(x[f"fc_{m}"], x[f"act_{m}"]) for x in rows
                 if x[f"fc_{m}"] is not None and x[f"act_{m}"] is not None]
        if not pairs:
            stats[m] = {"n": 0, "mae": None, "bias": None, "rmse": None}
            continue
        err = np.array([f - a for f, a in pairs])
        stats[m] = {
            "n": len(pairs),
            "mae": round(float(np.mean(np.abs(err))), 3),
            "bias": round(float(np.mean(err)), 3),
            "rmse": round(float(np.sqrt(np.mean(err**2))), 3),
        }
    return stats


def _weights_summary(w: pd.DataFrame) -> dict:
    sig = w[w["w"] >= NEGLIGIBLE_WEIGHT]
    elev = sig["elevation_m"].dropna()
    return {
        "elevation_min_m": _num(elev.min(), 0) if len(elev) else None,
        "elevation_max_m": _num(elev.max(), 0) if len(elev) else None,
    }


def _elevation_spread(w: pd.DataFrame) -> float:
    s = _weights_summary(w)
    if s["elevation_min_m"] is None or s["elevation_max_m"] is None:
        return 0.0
    return s["elevation_max_m"] - s["elevation_min_m"]


def _terrain_flag(w: pd.DataFrame) -> dict:
    s = _weights_summary(w)
    return _flag("complex_terrain_warning", "warn", "Complex terrain",
                 f"Contributing grid nodes span {s['elevation_min_m']:,.0f}-{s['elevation_max_m']:,.0f} m "
                 "elevation; a 0.25 deg (~27 km) cell averages valley floors and ridges, so local "
                 "temperature can differ by several deg C.")


def _distant_flag(w: pd.DataFrame) -> dict | None:
    far = w[w["dist_km"] > DISTANT_CELL_KM]
    if far.empty:
        return None
    return _flag("distant_cell", "info", "Distant grid cell",
                 f"{len(far)} contributing cell(s) ~{far['dist_km'].max():,.0f} km away carry "
                 f"{far['w'].sum():.3%} of the weight (the 4-nearest search ran out of in-scope land cells).")


# ---------------------------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------------------------
@app.get("/api/health")
def health() -> dict:
    with warehouse() as con:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        revisions = con.execute("""
            SELECT revision_status, revision_version, COUNT(DISTINCT valid_time_utc) AS hours
            FROM silver_grid_reanalysis WHERE is_current GROUP BY ALL ORDER BY ALL
        """).fetchall()
        runs = con.execute("""
            SELECT run_time_utc, BOOL_OR(is_late_arrival) FROM silver_grid_forecasts GROUP BY 1 ORDER BY 1
        """).fetchall()
    return {
        "ok": True,
        "warehouse": DB_PATH.name,
        "study_window": {"start": STUDY_START_DATE, "end": STUDY_END_DATE},
        "mcp_ready": "gold_mcp_predictions" in tables,
        "reanalysis": [
            {"source_id": SOURCE_IDS.get(s, s), "revision_rank": v, "hours": h} for s, v, h in revisions
        ],
        "forecast_runs": [{"run_time_utc": _iso_utc(t), "late_arrival": bool(late)} for t, late in runs],
    }


@app.get("/api/boundaries")
def boundaries(level: Literal["district", "state"] = "district") -> dict:
    return _geo().feature_collections[level]


@app.get("/api/weather/region")
def weather_region(
    region_id: str,
    start: str | None = None,
    end: str | None = None,
    as_of: str | None = "latest",
    weighting: Literal["area", "pop"] = "area",
) -> dict:
    geo = _geo()
    region = geo.regions.get(region_id)
    if region is None:
        raise HTTPException(404, f"Unknown region_id {region_id!r}")
    win, aso = _window(start, end), _as_of(as_of)

    flags: list[dict] = []
    if weighting == "pop" and region.level == "state":
        weights, applied = geo.pop_weights[region.region_id], "pop"
    else:
        weights, applied = region.weights, "area"
        if weighting == "pop":
            flags.append(_flag("pop_weighting_na", "info", "Area-weighted",
                               "Population weighting combines districts into a state; within a single "
                               "district the value is area-weighted."))

    with warehouse() as con:
        df = _hourly_series(con, weights, win, aso)
    rows, series_flags, provenance = _build_series(df, aso)

    w = region.weights
    if region.is_coastal:
        n_masked, n_land = len(region.masked_ocean_cells), len(w)
        detail = (
            f"{n_masked} Bay of Bengal grid cell(s) overlapping the coast were masked out; weights are "
            f"renormalised over {n_land} land cells so sea-surface temperature and marine winds do not leak in."
            if n_masked else
            f"Coastal region: only land grid nodes contribute ({n_land} cells); ocean nodes are excluded."
        )
        flags.append(_flag("coastal_fallback", "warn", "Coastal land-sea mask", detail))
    if region.is_hilly:  # the pipeline's own classification (spatial_weights.py)
        flags.append(_terrain_flag(w))
    if region.is_sub_grid:
        sig = w[w["w"] >= NEGLIGIBLE_WEIGHT]
        flags.append(_flag("sub_grid_warning", "warn", "Sub-grid district",
                           f"{region.area_km2:,.0f} km2 is smaller than one 0.25 deg grid cell (~700 km2); values "
                           f"are inverse-distance weighted from the nearest land nodes "
                           f"({sig['dist_km'].min():.0f}-{sig['dist_km'].max():.0f} km away)."))
    distant = _distant_flag(w)
    if distant:
        flags.append(distant)
    if (w["grid_res_deg"] == 0.5).all():
        flags.append(_flag("coarse_grid", "info", "0.50 deg grid",
                           "Served from the 0.50 deg (~55 km) state grid; only Vizag, Sikkim and Delhi use 0.25 deg."))

    return {
        "kind": "region",
        "region": {
            "region_id": region.region_id,
            "name": region.name,
            "state_name": region.state_name,
            "state_region_id": region.state_region_id,
            "level": region.level,
            "aggregation_method": region.aggregation_method if applied == "area" else "population_weighted_districts",
            "spatial_trust_note": region.spatial_trust_note,
            "grid_cells_used": int(len(weights)),
            "area_km2": round(region.area_km2, 1),
            "is_coastal": region.is_coastal,
            "terrain_flag": region.terrain_flag,
            "masked_ocean_cells": region.masked_ocean_cells,
            **_weights_summary(w),
            "cells": _cells_json(geo, weights, region.masked_ocean_cells),
        },
        "point": None,
        "window": win.as_json(),
        "as_of": aso.as_json(),
        "weighting": {"requested": weighting, "applied": applied},
        "provenance": {**provenance, "dq_flags": flags + series_flags},
        "stats": _error_stats(rows),
        "series": rows,
    }


@app.get("/api/weather/point")
def weather_point(
    lat: float = Query(..., ge=-90, le=90),
    lon: float = Query(..., ge=-180, le=180),
    start: str | None = None,
    end: str | None = None,
    as_of: str | None = "latest",
) -> dict:
    geo = _geo()
    win, aso = _window(start, end), _as_of(as_of)
    st = _point_stencil(geo, lat, lon)
    with warehouse() as con:
        df = _hourly_series(con, st.weights, win, aso)
    rows, series_flags, provenance = _build_series(df, aso)
    where = _locate(geo, lat, lon)

    flags: list[dict] = []
    if st.land_mask_fallback:
        flags.append(_flag("coastal_fallback", "warn", "Coastal land-sea mask",
                           f"{len(st.masked_ocean_cells)} of the 4 bilinear corners are sea nodes "
                           f"({', '.join(st.masked_ocean_cells)}); switched to inverse-distance weighting "
                           "over the 4 nearest land nodes."))
    if _elevation_spread(st.weights) > COMPLEX_TERRAIN_SPREAD_M:
        flags.append(_terrain_flag(st.weights))
    if st.method == "bilinear_0.50deg":
        flags.append(_flag("coarse_grid", "info", "0.50 deg grid",
                           "Interpolated on the 0.50 deg (~55 km) Andhra Pradesh grid; only Vizag, Sikkim "
                           "and Delhi have 0.25 deg nodes."))
    if where is None:
        flags.append(_flag("outside_scope", "warn", "Outside curated states",
                           "The point is not inside Andhra Pradesh, Sikkim or Delhi; values come from "
                           "the nearest boundary grid nodes."))
    distant = _distant_flag(st.weights)
    if distant:
        flags.append(distant)

    stencil = [
        {
            "grid_id": r.grid_id,
            "lat": float(r.lat),
            "lon": float(r.lon),
            "weight": round(float(r.w), 4),
            "dist_km": round(float(r.dist_km), 1),
            "elevation_m": _num(r.elevation_m, 0),
            "is_ocean": bool(r.is_ocean),
            "used": True,
        }
        for r in st.weights.itertuples()
    ] + [
        {
            "grid_id": gid,
            "lat": float(geo.cells.at[gid, "lat"]),
            "lon": float(geo.cells.at[gid, "lon"]),
            "weight": 0.0,
            "dist_km": None,
            "elevation_m": _num(geo.cells.at[gid, "elevation_m"], 0),
            "is_ocean": True,
            "used": False,
        }
        for gid in st.masked_ocean_cells
    ]
    return {
        "kind": "point",
        "region": None,
        "point": {
            "lat": lat,
            "lon": lon,
            "method": st.method,
            "grid_res_deg": st.grid_res_deg,
            "nearest_grid_km": round(st.nearest_grid_km, 1),
            "land_mask_fallback": st.land_mask_fallback,
            "masked_ocean_cells": st.masked_ocean_cells,
            "stencil": stencil,
            "containing_region": where,
            **_weights_summary(st.weights),
        },
        "window": win.as_json(),
        "as_of": aso.as_json(),
        "weighting": None,
        "provenance": {**provenance, "dq_flags": flags + series_flags},
        "stats": _error_stats(rows),
        "series": rows,
    }


def _cells_json(geo: Geo, weights: pd.DataFrame, masked: list[str]) -> list[dict]:
    """Grid cells behind a region (for the map overlay): weighted cells plus ocean cells the mask removed."""
    out = []
    for gid, w in zip(weights["grid_id"], weights["w"]):
        c = geo.cells.loc[gid]
        out.append({"grid_id": gid, "lat": float(c["lat"]), "lon": float(c["lon"]), "res": float(c["grid_res_deg"]),
                    "weight": round(float(w), 5), "is_ocean": bool(c["is_ocean"]), "used": True})
    for gid in masked:
        c = geo.cells.loc[gid]
        out.append({"grid_id": gid, "lat": float(c["lat"]), "lon": float(c["lon"]), "res": float(c["grid_res_deg"]),
                    "weight": 0.0, "is_ocean": True, "used": False})
    return out


def _model_metrics(y: np.ndarray, yhat: np.ndarray, peak: np.ndarray) -> dict:
    err = yhat - y
    return {
        "mae": round(float(np.mean(np.abs(err))), 1),
        "rmse": round(float(np.sqrt(np.mean(err**2))), 1),
        "mape_pct": round(float(np.mean(np.abs(err) / np.maximum(y, 100.0)) * 100.0), 2),
        "evening_peak_mae": round(float(np.mean(np.abs(err[peak]))), 1) if peak.any() else None,
        "bias": round(float(np.mean(err)), 1),
    }


@app.get("/api/mcp/forecast")
def mcp_forecast(start: str | None = None, end: str | None = None, as_of: str | None = "latest") -> dict:
    win, aso = _window(start, end), _as_of(as_of)
    regime = REGIME_ORACLE if aso.mode == "latest" else REGIME_OPERATIONAL
    with warehouse() as con:
        df = con.execute("""
            SELECT * FROM gold_mcp_predictions
            WHERE weather_regime = $regime AND valid_time_utc BETWEEN $start AND $end
            ORDER BY valid_time_utc
        """, {"regime": regime, "start": win.start, "end": win.end}).df()
        imp = con.execute("""
            SELECT feature, importance FROM gold_mcp_feature_importance
            WHERE weather_regime = $regime ORDER BY importance DESC
        """, {"regime": regime}).df()
        trained = con.execute("""
            SELECT ANY_VALUE(train_hours), ANY_VALUE(test_hours) FROM gold_mcp_model_metrics
            WHERE weather_regime = $regime
        """, {"regime": regime}).fetchone()

    series = [
        {
            "t_utc": _iso_utc(r["valid_time_utc"]),
            "t_ist": _iso_ist(r["valid_time_utc"]),
            "hour_ist": int(r["hour_ist"]),
            "is_evening_peak": bool(r["is_evening_peak"]),
            "actual_mcp": _num(r["mcp_rs_mwh"], 1),
            "predicted_mcp": _num(r[PRIMARY_MODEL], 1),
            "baseline_mcp": _num(r[BASELINE_MODEL], 1),
            "cdh_delhi": _num(r["cdd_delhi"], 2),
            "cdh_vizag": _num(r["cdd_vizag"], 2),
            "ghi_vizag": _num(r["ghi_vizag"], 1),
            "temp_delhi": _num(r["temp_delhi"], 2),
        }
        for r in df.to_dict("records")
    ]

    models: list[dict] = []
    summary = None
    if len(df):
        y = df["mcp_rs_mwh"].to_numpy(float)
        peak = df["is_evening_peak"].to_numpy(bool)
        for col, name in MODEL_NAMES.items():
            models.append({"key": col, "model": name, **_model_metrics(y, df[col].to_numpy(float), peak)})
        by_key = {m["key"]: m for m in models}
        summary = {
            "hours": int(len(df)),
            "evening_peak_hours": int(peak.sum()),
            "price_cap_hours": int((y >= 9999.5).sum()),
            "model": by_key[PRIMARY_MODEL],
            "baseline": by_key[BASELINE_MODEL],
        }

    drivers = [
        {
            "feature": r.feature,
            "label": FEATURE_LABELS.get(r.feature, r.feature),
            "importance": round(float(r.importance), 4),
            "is_weather": r.feature.startswith(WEATHER_FEATURE_PREFIXES),
        }
        for r in imp.itertuples()
    ]
    return {
        "as_of": aso.as_json(),
        "window": win.as_json(),
        "weather_regime": regime,
        "weather_input": (
            "ERA5 reanalysis: the weather that actually happened (hindsight / oracle)"
            if regime == REGIME_ORACLE else
            "ECMWF IFS D-1 00Z forecast (lead 24-47 h): what was known at bid time"
        ),
        "model": MODEL_NAMES[PRIMARY_MODEL],
        "baseline": MODEL_NAMES[BASELINE_MODEL],
        "trained": {"train_hours": _int(trained[0]) if trained else None,
                    "test_hours": _int(trained[1]) if trained else None,
                    "train_window": "2025-02-01 to 2025-05-09"},
        "summary": summary,
        "models": models,
        "drivers": drivers[:8],
        "top_weather_drivers": [d for d in drivers if d["is_weather"]][:5],
        "series": series,
    }


# Serve the production build of the web UI (npm run build -> web/dist) from the same origin.
_WEB_DIST = BASE_DIR / "web" / "dist"
if _WEB_DIST.is_dir():
    app.mount("/", StaticFiles(directory=_WEB_DIST, html=True), name="web")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "8010")))
