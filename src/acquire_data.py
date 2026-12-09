"""Data acquisition script for Bronze layer (boundaries, ERA5 reanalysis, ECMWF IFS forecasts, IEX MCP).

Downloads real public data cut to the bounding boxes around Andhra Pradesh (with high-res
Visakhapatnam/Vizag), Sikkim, and Delhi, and persists immutable Bronze samples so the rest
of the platform runs 100% offline.
"""

import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
from shapely.geometry import Point

from config import (
    BOUNDARIES_DIR,
    BRONZE_DIR,
    DISTRICT_POPULATION_K,
    FOCUS_REGIONS,
    FORECAST_HORIZON_HOURS,
    FORECAST_RUN_END_DATE,
    FORECAST_RUN_START_DATE,
    MCP_TRAIN_END_DATE,
    MCP_TRAIN_START_DATE,
    STUDY_END_DATE,
    STUDY_START_DATE,
    TARGET_STATES,
    USER_AGENT,
)

HEADERS = {"User-Agent": USER_AGENT}
INTERMEDIATE_DIR = Path(__file__).resolve().parents[2]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def prepare_boundaries() -> tuple[gpd.GeoDataFrame, gpd.GeoDataFrame]:
    """Clip geoBoundaries India ADM1 & ADM2 to Andhra Pradesh, Sikkim, and Delhi."""
    BOUNDARIES_DIR.mkdir(parents=True, exist_ok=True)
    adm1_src = INTERMEDIATE_DIR / "geoBoundaries-IND-ADM1.geojson"
    adm2_src = INTERMEDIATE_DIR / "geoBoundaries-IND-ADM2.geojson"

    adm1 = gpd.read_file(adm1_src)
    adm2 = gpd.read_file(adm2_src)

    states = adm1[adm1["shapeName"].isin(TARGET_STATES)].copy()
    states["state_name"] = states["shapeName"].str.strip()
    states["region_id"] = states["state_name"].str.upper().str.replace(" ", "_", regex=False)
    states["region_level"] = "state"

    # Spatial join ADM2 representative points into target ADM1 states
    pts = adm2.copy()
    pts["geometry"] = pts.geometry.representative_point()
    joined = gpd.sjoin(
        pts[["shapeName", "shapeID", "geometry"]],
        states[["state_name", "geometry"]],
        how="inner",
        predicate="within",
    )
    districts = adm2[adm2["shapeID"].isin(joined["shapeID"])].merge(
        joined[["shapeID", "state_name"]].drop_duplicates("shapeID"),
        on="shapeID",
        how="left",
    )
    districts["district_name"] = districts["shapeName"].str.strip()
    districts["region_id"] = (
        districts["state_name"].str.upper().str.replace(" ", "_", regex=False)
        + "__"
        + districts["district_name"].str.upper().str.replace(r"[^A-Z0-9]+", "_", regex=True).str.strip("_")
    )
    districts["region_level"] = "district"
    districts["population_k"] = districts["district_name"].map(DISTRICT_POPULATION_K).fillna(500.0)
    districts["is_coastal"] = districts["district_name"].isin(
        [
            "Visakhapatnam",
            "Srikakulam",
            "Vizianagaram",
            "East Godavari",
            "West Godavari",
            "Krishna",
            "Guntur",
            "Prakasam",
            "Sri Potti Sriramulu Nellore",
            "Yanam",
        ]
    )
    districts["is_hilly"] = districts["state_name"] == "Sikkim"

    # Compute area in km^2 using equal-area projection (EPSG:6933)
    states["area_km2"] = states.to_crs("EPSG:6933").geometry.area / 1e6
    districts["area_km2"] = districts.to_crs("EPSG:6933").geometry.area / 1e6

    states_out = BOUNDARIES_DIR / "states_adm1.geojson"
    districts_out = BOUNDARIES_DIR / "districts_adm2.geojson"
    states[["region_id", "state_name", "region_level", "shapeID", "area_km2", "geometry"]].to_file(
        states_out, driver="GeoJSON"
    )
    districts[
        [
            "region_id",
            "district_name",
            "state_name",
            "region_level",
            "shapeID",
            "area_km2",
            "population_k",
            "is_coastal",
            "is_hilly",
            "geometry",
        ]
    ].to_file(districts_out, driver="GeoJSON")

    meta = {
        "source": "geoBoundaries Open (William & Mary geoLab)",
        "adm1": {
            "url": "https://www.geoboundaries.org/api/current/gbOpen/IND/ADM1/",
            "license": "Creative Commons Attribution 2.5 India (CC BY 2.5 IN)",
            "boundary_year_represented": 2011,
            "features_in_scope": int(len(states)),
            "sha256": sha256_file(states_out),
        },
        "adm2": {
            "url": "https://www.geoboundaries.org/api/current/gbOpen/IND/ADM2/",
            "license": "Open Data Commons Open Database License 1.0 (ODbL 1.0)",
            "boundary_year_represented": 2021,
            "features_in_scope": int(len(districts)),
            "note": "Reflects pre-2022 Andhra Pradesh 13+Yanam ADM2 boundaries (Visakhapatnam intact) and 4-district Sikkim vintage; boundary vintage is tracked explicitly because Indian districts bifurcate frequently.",
            "sha256": sha256_file(districts_out),
        },
        "acquired_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    with open(BOUNDARIES_DIR / "boundary_metadata.json", "w") as f:
        json.dump(meta, f, indent=2)

    print(f"[Boundaries] Saved {len(states)} states and {len(districts)} districts.")
    return states, districts


def build_grid_points(states: gpd.GeoDataFrame, districts: gpd.GeoDataFrame) -> pd.DataFrame:
    """Generate native grid coordinates covering AP (0.5°), Vizag (0.25°), Sikkim (0.25°), Delhi (0.25°)."""
    grid_records = {}

    def add_points(geom, step: float, box_name: str, land_union):
        buffered = geom.buffer(step + 0.05)
        minx, miny, maxx, maxy = buffered.bounds
        lons = np.arange(np.floor(minx / step) * step, np.ceil(maxx / step) * step + 1e-6, step)
        lats = np.arange(np.floor(miny / step) * step, np.ceil(maxy / step) * step + 1e-6, step)
        for lat in lats:
            for lon in lons:
                rlat, rlon = round(float(lat), 2), round(float(lon), 2)
                pt = Point(rlon, rlat)
                if buffered.contains(pt):
                    key = (rlat, rlon)
                    is_land = bool(land_union.contains(pt))
                    if key not in grid_records or step < grid_records[key]["grid_res_deg"]:
                        grid_records[key] = {
                            "grid_id": f"G_{rlat:.2f}_{rlon:.2f}",
                            "lat": rlat,
                            "lon": rlon,
                            "grid_res_deg": step,
                            "box_name": box_name,
                            "is_land_cell": is_land,
                        }

    land_union = states.geometry.union_all()
    for st_name, step in [("Andhra Pradesh", 0.50), ("Sikkim", 0.25), ("Delhi", 0.25)]:
        geom = states[states["state_name"] == st_name].geometry.iloc[0]
        add_points(geom, step, st_name, land_union)

    # High-resolution 0.25° refinement around Visakhapatnam (Vizag) coastal box
    vizag_geom = districts[districts["district_name"] == "Visakhapatnam"].geometry.iloc[0]
    add_points(vizag_geom, 0.25, "Visakhapatnam_025", land_union)

    grid_df = pd.DataFrame(grid_records.values()).sort_values(["box_name", "lat", "lon"]).reset_index(drop=True)
    grid_df.to_parquet(BOUNDARIES_DIR / "grid_cells.parquet", index=False)
    print(f"[Grid] Generated {len(grid_df)} unique grid cells ({grid_df['is_land_cell'].sum()} land, {(~grid_df['is_land_cell']).sum()} ocean/border buffer).")
    return grid_df


def _fetch_open_meteo_batch(url: str, params: dict, max_retries: int = 4) -> list[dict]:
    for attempt in range(max_retries):
        resp = requests.get(url, params=params, headers=HEADERS, timeout=45)
        if resp.status_code == 200:
            data = resp.json()
            return data if isinstance(data, list) else [data]
        if resp.status_code in (429, 500, 502, 503, 504):
            wait = 2.0 * (attempt + 1)
            print(f"  Retry {attempt+1} after HTTP {resp.status_code}, sleeping {wait}s...")
            time.sleep(wait)
            continue
        raise RuntimeError(f"Open-Meteo error {resp.status_code}: {resp.text[:300]}")
    raise RuntimeError(f"Failed Open-Meteo request after {max_retries} retries.")


def download_era5_reanalysis(grid_df: pd.DataFrame) -> None:
    """Download hourly ERA5 reanalysis for all grid cells over the 7-day study window + MCP training history."""
    out_dir = BRONZE_DIR / "era5_reanalysis"
    out_dir.mkdir(parents=True, exist_ok=True)
    hourly_vars = (
        "temperature_2m,dew_point_2m,relative_humidity_2m,"
        "wind_speed_10m,wind_direction_10m,wind_speed_100m,wind_direction_100m,"
        "precipitation,cloud_cover,shortwave_radiation"
    )

    rows = []
    batch_size = 45
    for i in range(0, len(grid_df), batch_size):
        batch = grid_df.iloc[i : i + batch_size]
        params = {
            "latitude": ",".join(f"{x:.2f}" for x in batch["lat"]),
            "longitude": ",".join(f"{x:.2f}" for x in batch["lon"]),
            "start_date": STUDY_START_DATE,
            "end_date": STUDY_END_DATE,
            "hourly": hourly_vars,
            "wind_speed_unit": "ms",  # SI m/s in ERA5 Bronze
            "timezone": "UTC",
        }
        payloads = _fetch_open_meteo_batch("https://archive-api.open-meteo.com/v1/archive", params)
        for (_, cell), payload in zip(batch.iterrows(), payloads):
            h = payload["hourly"]
            df_cell = pd.DataFrame(h)
            df_cell["grid_id"] = cell["grid_id"]
            df_cell["lat"] = cell["lat"]
            df_cell["lon"] = cell["lon"]
            df_cell["elevation_m"] = payload.get("elevation", np.nan)
            df_cell["source_wind_unit"] = "m/s"
            df_cell["source_system"] = "open_meteo_era5"
            df_cell["revision_status"] = "final"
            df_cell["revision_version"] = 1
            rows.append(df_cell)
        time.sleep(0.4)

    era5_df = pd.concat(rows, ignore_index=True)
    era5_path = out_dir / f"era5_grid_{STUDY_START_DATE.replace('-', '')}_{STUDY_END_DATE.replace('-', '')}.parquet"
    era5_df.to_parquet(era5_path, index=False)
    print(f"[ERA5 Study] Saved {len(era5_df):,} rows -> {era5_path.name}")

    # Also download 20-day pre-study ERA5 history for the 3 focus regions (for MCP forecasting training)
    focus_lats = [v["lat"] for v in FOCUS_REGIONS.values()]
    focus_lons = [v["lon"] for v in FOCUS_REGIONS.values()]
    focus_names = list(FOCUS_REGIONS.keys())
    params_hist = {
        "latitude": ",".join(f"{x:.4f}" for x in focus_lats),
        "longitude": ",".join(f"{x:.4f}" for x in focus_lons),
        "start_date": MCP_TRAIN_START_DATE,
        "end_date": MCP_TRAIN_END_DATE,
        "hourly": hourly_vars,
        "wind_speed_unit": "ms",
        "timezone": "UTC",
    }
    hist_payloads = _fetch_open_meteo_batch("https://archive-api.open-meteo.com/v1/archive", params_hist)
    hist_rows = []
    for name, payload in zip(focus_names, hist_payloads):
        df_h = pd.DataFrame(payload["hourly"])
        df_h["focus_region"] = name
        df_h["lat"] = FOCUS_REGIONS[name]["lat"]
        df_h["lon"] = FOCUS_REGIONS[name]["lon"]
        df_h["source_wind_unit"] = "m/s"
        hist_rows.append(df_h)
    hist_df = pd.concat(hist_rows, ignore_index=True)
    hist_path = out_dir / f"era5_mcp_train_{MCP_TRAIN_START_DATE.replace('-', '')}_{MCP_TRAIN_END_DATE.replace('-', '')}.parquet"
    hist_df.to_parquet(hist_path, index=False)
    print(f"[ERA5 MCP Train] Saved {len(hist_df):,} rows -> {hist_path.name}")


def download_ecmwf_forecasts(grid_df: pd.DataFrame) -> None:
    """Download 10 daily 00 UTC ECMWF IFS single runs (3 days before study start through study end)."""
    out_dir = BRONZE_DIR / "ecmwf_forecasts"
    out_dir.mkdir(parents=True, exist_ok=True)
    hourly_vars = (
        "temperature_2m,dew_point_2m,relative_humidity_2m,"
        "wind_speed_10m,wind_direction_10m,wind_speed_100m,wind_direction_100m,"
        "precipitation,cloud_cover,shortwave_radiation"
    )

    start_dt = datetime.strptime(FORECAST_RUN_START_DATE, "%Y-%m-%d")
    end_dt = datetime.strptime(FORECAST_RUN_END_DATE, "%Y-%m-%d")
    run_dates = [start_dt + timedelta(days=i) for i in range((end_dt - start_dt).days + 1)]

    batch_size = 45
    for run_dt in run_dates:
        run_iso = run_dt.strftime("%Y-%m-%dT00:00")
        run_tag = run_dt.strftime("%Y%m%d_00Z")
        run_rows = []
        for i in range(0, len(grid_df), batch_size):
            batch = grid_df.iloc[i : i + batch_size]
            params = {
                "latitude": ",".join(f"{x:.2f}" for x in batch["lat"]),
                "longitude": ",".join(f"{x:.2f}" for x in batch["lon"]),
                "run": run_iso,
                "hourly": hourly_vars,
                "models": "ecmwf_ifs",
                "wind_speed_unit": "kmh",  # Preserve native km/h in Bronze to demonstrate Silver unit normalization
                "timezone": "UTC",
            }
            payloads = _fetch_open_meteo_batch("https://single-runs-api.open-meteo.com/v1/forecast", params)
            for (_, cell), payload in zip(batch.iterrows(), payloads):
                h = payload["hourly"]
                df_cell = pd.DataFrame(h).iloc[:FORECAST_HORIZON_HOURS].copy()
                df_cell["grid_id"] = cell["grid_id"]
                df_cell["lat"] = cell["lat"]
                df_cell["lon"] = cell["lon"]
                df_cell["run_time_utc"] = run_iso + ":00Z"
                df_cell["source_wind_unit"] = "km/h"
                df_cell["source_system"] = "open_meteo_ecmwf_ifs"
                run_rows.append(df_cell)
            time.sleep(0.35)

        run_df = pd.concat(run_rows, ignore_index=True)
        out_path = out_dir / f"ecmwf_run_{run_tag}.parquet"
        run_df.to_parquet(out_path, index=False)
        print(f"[ECMWF Run {run_tag}] Saved {len(run_df):,} rows -> {out_path.name}")


def prepare_iex_mcp_bronze() -> None:
    """Slice real IEX India DAM 15-minute MCP/MCV data to the MCP training + study period."""
    out_dir = BRONZE_DIR / "iex_dam_mcp"
    out_dir.mkdir(parents=True, exist_ok=True)
    src_csv = INTERMEDIATE_DIR / "IEX_Market_Data.csv"
    df = pd.read_csv(src_csv, low_memory=False)
    dam = df[df["TYPE"] == "DAM"].copy()
    dam["Date"] = pd.to_datetime(dam["Date"])
    mask = (dam["Date"] >= MCP_TRAIN_START_DATE) & (dam["Date"] <= STUDY_END_DATE)
    sliced = dam.loc[
        mask,
        ["TYPE", "Date", "Time_Block", "IEX_Demand (GW)", "IEX_Supply (GW)", "MCP (Rs./kWh)", "MCV (GW)"],
    ].copy()
    sliced["Date"] = sliced["Date"].dt.strftime("%Y-%m-%d")
    for col in ["IEX_Demand (GW)", "IEX_Supply (GW)", "MCP (Rs./kWh)", "MCV (GW)"]:
        sliced[col] = pd.to_numeric(sliced[col], errors="coerce")
    sliced = sliced.sort_values(["Date", "Time_Block"]).reset_index(drop=True)
    out_path = out_dir / f"iex_dam_{MCP_TRAIN_START_DATE.replace('-', '')}_{STUDY_END_DATE.replace('-', '')}.parquet"
    sliced.to_parquet(out_path, index=False)
    print(f"[IEX DAM MCP] Saved {len(sliced):,} 15-min rows -> {out_path.name}")


def main():
    states, districts = prepare_boundaries()
    grid_df = build_grid_points(states, districts)
    download_era5_reanalysis(grid_df)
    download_ecmwf_forecasts(grid_df)
    prepare_iex_mcp_bronze()
    print("\nAll Bronze data successfully acquired and saved locally.")


if __name__ == "__main__":
    main()
