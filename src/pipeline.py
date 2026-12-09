"""Medallion ETL Pipeline (Bronze -> Silver -> Gold) in DuckDB.

Supports:
- Idempotent reruns via content-hash ingestion registry and deterministic upserts.
- Bitemporal reanalysis revisions (preliminary -> final) with full audit history.
- Out-of-order / late-arriving forecast runs keyed by (grid_id, run_time_utc, valid_time_utc).
- Vector wind averaging (u, v components), unit normalization (km/h -> m/s, Rs/kWh -> Rs/MWh),
  and automated Data Quality (DQ) checks with trust scores.
- Arbitrary point-in-time (as-of) queries and bilinear point weather interpolation.
"""

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from config import (
    BOUNDARIES_DIR,
    BRONZE_DIR,
    DB_PATH,
    PHYSICAL_BOUNDS,
    SOURCE_PRIORITY,
    WAREHOUSE_DIR,
)
from spatial_weights import build_spatial_crosswalk


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def init_warehouse(con: duckdb.DuckDBPyConnection) -> None:
    """Create Bronze, Silver, Gold, and Metadata schemas if not present."""
    con.execute("""
    CREATE TABLE IF NOT EXISTS meta_ingestion_log (
        file_sha256 VARCHAR PRIMARY KEY,
        file_name VARCHAR,
        dataset_type VARCHAR,
        row_count BIGINT,
        ingested_at_utc TIMESTAMPTZ
    );

    CREATE TABLE IF NOT EXISTS dim_grid_cells (
        grid_id VARCHAR PRIMARY KEY,
        lat DOUBLE,
        lon DOUBLE,
        grid_res_deg DOUBLE,
        box_name VARCHAR,
        is_land_cell BOOLEAN
    );

    CREATE TABLE IF NOT EXISTS dim_spatial_weights (
        region_id VARCHAR,
        region_name VARCHAR,
        state_name VARCHAR,
        region_level VARCHAR,
        grid_id VARCHAR,
        weight DOUBLE,
        aggregation_method VARCHAR,
        is_coastal BOOLEAN,
        is_hilly BOOLEAN,
        area_km2 DOUBLE,
        mean_cell_dist_km DOUBLE,
        spatial_trust_note VARCHAR,
        PRIMARY KEY (region_id, grid_id)
    );

    CREATE TABLE IF NOT EXISTS dim_district_population (
        region_id VARCHAR PRIMARY KEY,
        district_name VARCHAR,
        state_name VARCHAR,
        state_region_id VARCHAR,
        population_k DOUBLE,
        area_km2 DOUBLE,
        pop_weight DOUBLE
    );

    -- BRONZE: Immutable raw tables preserving native source units
    CREATE TABLE IF NOT EXISTS bronze_era5_raw (
        ingestion_sha256 VARCHAR,
        ingested_at_utc TIMESTAMPTZ,
        grid_id VARCHAR,
        lat DOUBLE,
        lon DOUBLE,
        elevation_m DOUBLE,
        time VARCHAR,
        temperature_2m DOUBLE,
        dew_point_2m DOUBLE,
        relative_humidity_2m DOUBLE,
        wind_speed_10m DOUBLE,
        wind_direction_10m DOUBLE,
        wind_speed_100m DOUBLE,
        wind_direction_100m DOUBLE,
        precipitation DOUBLE,
        cloud_cover DOUBLE,
        shortwave_radiation DOUBLE,
        source_wind_unit VARCHAR,
        source_system VARCHAR,
        revision_status VARCHAR,
        revision_version INTEGER,
        published_at_utc TIMESTAMPTZ
    );

    CREATE TABLE IF NOT EXISTS bronze_ecmwf_raw (
        ingestion_sha256 VARCHAR,
        ingested_at_utc TIMESTAMPTZ,
        grid_id VARCHAR,
        lat DOUBLE,
        lon DOUBLE,
        run_time_utc VARCHAR,
        time VARCHAR,
        temperature_2m DOUBLE,
        dew_point_2m DOUBLE,
        relative_humidity_2m DOUBLE,
        wind_speed_10m DOUBLE,
        wind_direction_10m DOUBLE,
        wind_speed_100m DOUBLE,
        wind_direction_100m DOUBLE,
        precipitation DOUBLE,
        cloud_cover DOUBLE,
        shortwave_radiation DOUBLE,
        source_wind_unit VARCHAR,
        source_system VARCHAR
    );

    CREATE TABLE IF NOT EXISTS bronze_iex_dam_raw (
        ingestion_sha256 VARCHAR,
        ingested_at_utc TIMESTAMPTZ,
        market_type VARCHAR,
        trade_date VARCHAR,
        time_block VARCHAR,
        iex_demand_gw DOUBLE,
        iex_supply_gw DOUBLE,
        mcp_rs_kwh DOUBLE,
        mcv_gw DOUBLE
    );

    -- SILVER: Canonical SI units, dual UTC/IST timestamps, vector wind, DQ flags, bitemporal lineage
    CREATE TABLE IF NOT EXISTS silver_grid_reanalysis (
        grid_id VARCHAR,
        valid_time_utc TIMESTAMPTZ,
        valid_time_ist TIMESTAMP,
        revision_version INTEGER,
        revision_status VARCHAR,
        is_current BOOLEAN,
        published_at_utc TIMESTAMPTZ,
        superseded_at_utc TIMESTAMPTZ,
        source_system VARCHAR,
        source_priority INTEGER,
        temp_2m_c DOUBLE,
        dewpoint_2m_c DOUBLE,
        rh_2m_pct DOUBLE,
        wind_speed_10m_ms DOUBLE,
        wind_dir_10m_deg DOUBLE,
        wind_u_10m_ms DOUBLE,
        wind_v_10m_ms DOUBLE,
        wind_speed_100m_ms DOUBLE,
        wind_dir_100m_deg DOUBLE,
        wind_u_100m_ms DOUBLE,
        wind_v_100m_ms DOUBLE,
        precip_mm DOUBLE,
        cloud_cover_pct DOUBLE,
        ghi_wm2 DOUBLE,
        dq_flag VARCHAR,
        dq_issues VARCHAR,
        trust_score DOUBLE,
        PRIMARY KEY (grid_id, valid_time_utc, revision_version)
    );

    CREATE TABLE IF NOT EXISTS silver_grid_forecasts (
        grid_id VARCHAR,
        run_time_utc TIMESTAMPTZ,
        valid_time_utc TIMESTAMPTZ,
        valid_time_ist TIMESTAMP,
        lead_time_hours INTEGER,
        ingested_at_utc TIMESTAMPTZ,
        is_late_arrival BOOLEAN,
        source_system VARCHAR,
        source_priority INTEGER,
        temp_2m_c DOUBLE,
        dewpoint_2m_c DOUBLE,
        rh_2m_pct DOUBLE,
        wind_speed_10m_ms DOUBLE,
        wind_dir_10m_deg DOUBLE,
        wind_u_10m_ms DOUBLE,
        wind_v_10m_ms DOUBLE,
        wind_speed_100m_ms DOUBLE,
        wind_dir_100m_deg DOUBLE,
        wind_u_100m_ms DOUBLE,
        wind_v_100m_ms DOUBLE,
        precip_mm DOUBLE,
        cloud_cover_pct DOUBLE,
        ghi_wm2 DOUBLE,
        dq_flag VARCHAR,
        dq_issues VARCHAR,
        trust_score DOUBLE,
        PRIMARY KEY (grid_id, run_time_utc, valid_time_utc)
    );

    CREATE TABLE IF NOT EXISTS silver_iex_hourly_mcp (
        valid_time_utc TIMESTAMPTZ PRIMARY KEY,
        valid_time_ist TIMESTAMP,
        mcp_rs_mwh DOUBLE,
        mcv_gw DOUBLE,
        iex_demand_gw DOUBLE,
        iex_supply_gw DOUBLE,
        demand_supply_ratio DOUBLE,
        blocks_count INTEGER
    );

    CREATE TABLE IF NOT EXISTS silver_dq_audit (
        checked_at_utc TIMESTAMPTZ,
        dataset_name VARCHAR,
        check_name VARCHAR,
        total_rows BIGINT,
        failed_rows BIGINT,
        status VARCHAR,
        details VARCHAR
    );
    """)


def load_dimensions(con: duckdb.DuckDBPyConnection) -> None:
    """Load grid cells, spatial weights, and population weights idempotently."""
    if not (BOUNDARIES_DIR / "spatial_weights.parquet").exists():
        build_spatial_crosswalk()

    grid_df = pd.read_parquet(BOUNDARIES_DIR / "grid_cells.parquet")
    weights_df = pd.read_parquet(BOUNDARIES_DIR / "spatial_weights.parquet")
    pop_df = pd.read_parquet(BOUNDARIES_DIR / "district_population_weights.parquet")

    con.execute("DELETE FROM dim_grid_cells")
    con.register("tmp_grid", grid_df)
    con.execute("INSERT INTO dim_grid_cells SELECT * FROM tmp_grid")

    con.execute("DELETE FROM dim_spatial_weights")
    con.register("tmp_w", weights_df)
    con.execute("INSERT INTO dim_spatial_weights SELECT * FROM tmp_w")

    con.execute("DELETE FROM dim_district_population")
    con.register("tmp_p", pop_df)
    con.execute("INSERT INTO dim_district_population SELECT region_id, district_name, state_name, state_region_id, population_k, area_km2, pop_weight FROM tmp_p")


def _wind_to_uv(speed_ms: pd.Series, dir_deg: pd.Series) -> tuple[pd.Series, pd.Series]:
    """Meteorological wind speed & direction (blowing FROM dir_deg) -> (u, v) vector components."""
    rad = np.deg2rad(dir_deg)
    u = -speed_ms * np.sin(rad)
    v = -speed_ms * np.cos(rad)
    return u, v


def _apply_dq_checks(df: pd.DataFrame, is_forecast: bool = False) -> tuple[pd.DataFrame, list[dict]]:
    """Run physical range, cross-variable consistency, and completeness checks."""
    issues = pd.Series([""] * len(df), index=df.index)
    audit_rows = []
    now_utc = datetime.now(timezone.utc)
    ds_name = "silver_grid_forecasts" if is_forecast else "silver_grid_reanalysis"

    # 1. Range bounds checks
    for col, (lo, hi) in PHYSICAL_BOUNDS.items():
        bad = df[col].isna() | (df[col] < lo) | (df[col] > hi)
        n_bad = int(bad.sum())
        if n_bad > 0:
            issues = np.where(bad, issues + f"{col}_out_of_range;", issues)
        audit_rows.append(
            {
                "checked_at_utc": now_utc,
                "dataset_name": ds_name,
                "check_name": f"range_{col}",
                "total_rows": len(df),
                "failed_rows": n_bad,
                "status": "PASS" if n_bad == 0 else "WARN",
                "details": f"Bounds [{lo}, {hi}]",
            }
        )

    # 2. Cross-variable physical consistency: dewpoint <= temp + 0.5°C tolerance
    bad_dp = df["dewpoint_2m_c"] > (df["temp_2m_c"] + 0.5)
    n_dp = int(bad_dp.sum())
    if n_dp > 0:
        issues = np.where(bad_dp, issues + "dewpoint_exceeds_temp;", issues)
    audit_rows.append(
        {
            "checked_at_utc": now_utc,
            "dataset_name": ds_name,
            "check_name": "physical_dewpoint_le_temp",
            "total_rows": len(df),
            "failed_rows": n_dp,
            "status": "PASS" if n_dp == 0 else "WARN",
            "details": "Dewpoint must not exceed 2m air temperature by >0.5°C",
        }
    )

    # 3. Wind vertical shear sanity check (100m wind should rarely be < 10m wind by > 5 m/s)
    bad_shear = (df["wind_speed_100m_ms"] + 5.0) < df["wind_speed_10m_ms"]
    n_shear = int(bad_shear.sum())
    audit_rows.append(
        {
            "checked_at_utc": now_utc,
            "dataset_name": ds_name,
            "check_name": "physical_wind_shear_10m_100m",
            "total_rows": len(df),
            "failed_rows": n_shear,
            "status": "PASS" if n_shear == 0 else "WARN",
            "details": "Checks for extreme inverted boundary-layer wind shear",
        }
    )

    issues_s = pd.Series(issues, index=df.index).str.rstrip(";")
    df["dq_issues"] = issues_s
    df["dq_flag"] = np.where(issues_s == "", "PASS", "WARN")

    # Compute numeric trust_score in [0.0, 1.0]
    if is_forecast:
        # Forecast trust starts at 0.90 at lead=0h and decays smoothly with lead time
        base_trust = (0.90 - 0.003 * df["lead_time_hours"].clip(lower=0)).clip(lower=0.55)
    else:
        base_trust = np.where(df["revision_status"] == "final", 0.98, 0.85)
    df["trust_score"] = np.where(df["dq_flag"] == "PASS", base_trust, np.maximum(0.30, base_trust - 0.25))
    return df, audit_rows


def ingest_era5_file(
    con: duckdb.DuckDBPyConnection,
    parquet_path: Path,
    revision_status: str | None = None,
    revision_version: int | None = None,
    published_at_utc: datetime | None = None,
) -> int:
    """Ingest an ERA5 Bronze parquet file idempotently into Bronze + Silver (handling revisions)."""
    sha = file_sha256(parquet_path)
    exists = con.execute("SELECT 1 FROM meta_ingestion_log WHERE file_sha256 = ?", [sha]).fetchall()
    if exists:
        return 0

    df = pd.read_parquet(parquet_path)
    now_utc = datetime.now(timezone.utc)
    pub_ts = published_at_utc or now_utc
    if revision_status is not None:
        df["revision_status"] = revision_status
    if revision_version is not None:
        df["revision_version"] = int(revision_version)
    df["ingestion_sha256"] = sha
    df["ingested_at_utc"] = now_utc
    df["published_at_utc"] = pub_ts

    # Bronze append
    bronze_cols = [
        "ingestion_sha256", "ingested_at_utc", "grid_id", "lat", "lon", "elevation_m", "time",
        "temperature_2m", "dew_point_2m", "relative_humidity_2m",
        "wind_speed_10m", "wind_direction_10m", "wind_speed_100m", "wind_direction_100m",
        "precipitation", "cloud_cover", "shortwave_radiation",
        "source_wind_unit", "source_system", "revision_status", "revision_version", "published_at_utc",
    ]
    con.register("tmp_bronze_era5", df[bronze_cols])
    con.execute("INSERT INTO bronze_era5_raw SELECT * FROM tmp_bronze_era5")

    # Silver normalization
    sil = pd.DataFrame()
    sil["grid_id"] = df["grid_id"]
    valid_utc = pd.to_datetime(df["time"], utc=True)
    sil["valid_time_utc"] = valid_utc
    sil["valid_time_ist"] = (valid_utc + pd.Timedelta(hours=5, minutes=30)).dt.tz_localize(None)
    sil["revision_version"] = df["revision_version"].astype(int)
    sil["revision_status"] = df["revision_status"].astype(str)
    sil["is_current"] = True
    sil["published_at_utc"] = pub_ts
    sil["superseded_at_utc"] = pd.NaT
    sil["source_system"] = df["source_system"]
    sil["source_priority"] = np.where(
        sil["revision_status"] == "final", SOURCE_PRIORITY["era5_final"], SOURCE_PRIORITY["era5_preliminary"]
    )

    wind_factor = np.where(df["source_wind_unit"] == "km/h", 1.0 / 3.6, 1.0)
    sil["temp_2m_c"] = df["temperature_2m"].astype(float)
    sil["dewpoint_2m_c"] = df["dew_point_2m"].astype(float)
    sil["rh_2m_pct"] = df["relative_humidity_2m"].astype(float)
    sil["wind_speed_10m_ms"] = df["wind_speed_10m"].astype(float) * wind_factor
    sil["wind_dir_10m_deg"] = df["wind_direction_10m"].astype(float)
    sil["wind_u_10m_ms"], sil["wind_v_10m_ms"] = _wind_to_uv(sil["wind_speed_10m_ms"], sil["wind_dir_10m_deg"])
    sil["wind_speed_100m_ms"] = df["wind_speed_100m"].astype(float) * wind_factor
    sil["wind_dir_100m_deg"] = df["wind_direction_100m"].astype(float)
    sil["wind_u_100m_ms"], sil["wind_v_100m_ms"] = _wind_to_uv(sil["wind_speed_100m_ms"], sil["wind_dir_100m_deg"])
    sil["precip_mm"] = df["precipitation"].astype(float).clip(lower=0.0)
    sil["cloud_cover_pct"] = df["cloud_cover"].astype(float).clip(0.0, 100.0)
    sil["ghi_wm2"] = df["shortwave_radiation"].astype(float).clip(lower=0.0)

    sil, audit_rows = _apply_dq_checks(sil, is_forecast=False)

    # Supersede older versions for any overlapping (grid_id, valid_time_utc)
    con.register("tmp_sil_era5", sil)
    con.execute("""
        UPDATE silver_grid_reanalysis AS tgt
        SET is_current = FALSE,
            superseded_at_utc = ?
        FROM tmp_sil_era5 AS src
        WHERE tgt.grid_id = src.grid_id
          AND tgt.valid_time_utc = src.valid_time_utc
          AND tgt.revision_version < src.revision_version
          AND tgt.is_current = TRUE
    """, [pub_ts])

    # Insert new version rows (idempotent on PK). BY NAME: the DataFrame's column order
    # (dq_issues before dq_flag) differs from the table's, so a positional insert swaps them.
    con.execute("""
        INSERT OR REPLACE INTO silver_grid_reanalysis BY NAME
        SELECT * FROM tmp_sil_era5
    """)

    # If an older revision arrived late after a newer revision already exists, keep is_current accurate
    con.execute("""
        UPDATE silver_grid_reanalysis AS tgt
        SET is_current = (
            tgt.revision_version = (
                SELECT MAX(r2.revision_version)
                FROM silver_grid_reanalysis r2
                WHERE r2.grid_id = tgt.grid_id AND r2.valid_time_utc = tgt.valid_time_utc
            )
        )
    """)

    con.register("tmp_audit", pd.DataFrame(audit_rows))
    con.execute("INSERT INTO silver_dq_audit SELECT * FROM tmp_audit")
    con.execute(
        "INSERT INTO meta_ingestion_log VALUES (?, ?, 'era5_reanalysis', ?, ?)",
        [sha, parquet_path.name, len(df), now_utc],
    )
    return len(df)


def ingest_ecmwf_file(
    con: duckdb.DuckDBPyConnection,
    parquet_path: Path,
    ingested_at_utc: datetime | None = None,
) -> int:
    """Ingest a single ECMWF IFS forecast run parquet idempotently (detecting late arrivals)."""
    sha = file_sha256(parquet_path)
    exists = con.execute("SELECT 1 FROM meta_ingestion_log WHERE file_sha256 = ?", [sha]).fetchall()
    if exists:
        return 0

    df = pd.read_parquet(parquet_path)
    now_utc = ingested_at_utc or datetime.now(timezone.utc)
    df["ingestion_sha256"] = sha
    df["ingested_at_utc"] = now_utc

    bronze_cols = [
        "ingestion_sha256", "ingested_at_utc", "grid_id", "lat", "lon", "run_time_utc", "time",
        "temperature_2m", "dew_point_2m", "relative_humidity_2m",
        "wind_speed_10m", "wind_direction_10m", "wind_speed_100m", "wind_direction_100m",
        "precipitation", "cloud_cover", "shortwave_radiation",
        "source_wind_unit", "source_system",
    ]
    con.register("tmp_bronze_fc", df[bronze_cols])
    con.execute("INSERT INTO bronze_ecmwf_raw SELECT * FROM tmp_bronze_fc")

    # Detect late arrival: does Silver already have a NEWER run_time_utc?
    run_ts = pd.to_datetime(df["run_time_utc"].iloc[0], utc=True)
    max_existing_run = con.execute("SELECT MAX(run_time_utc) FROM silver_grid_forecasts").fetchall()[0][0]
    is_late = bool(max_existing_run is not None and pd.Timestamp(max_existing_run).tz_convert("UTC") > run_ts)

    sil = pd.DataFrame()
    sil["grid_id"] = df["grid_id"]
    sil["run_time_utc"] = pd.to_datetime(df["run_time_utc"], utc=True)
    valid_utc = pd.to_datetime(df["time"], utc=True)
    sil["valid_time_utc"] = valid_utc
    sil["valid_time_ist"] = (valid_utc + pd.Timedelta(hours=5, minutes=30)).dt.tz_localize(None)
    sil["lead_time_hours"] = ((valid_utc - sil["run_time_utc"]).dt.total_seconds() // 3600).astype(int)
    sil["ingested_at_utc"] = now_utc
    sil["is_late_arrival"] = is_late
    sil["source_system"] = df["source_system"]
    sil["source_priority"] = SOURCE_PRIORITY["ecmwf_ifs_forecast"]

    # Unit normalization: km/h -> m/s
    wind_factor = np.where(df["source_wind_unit"] == "km/h", 1.0 / 3.6, 1.0)
    sil["temp_2m_c"] = df["temperature_2m"].astype(float)
    sil["dewpoint_2m_c"] = df["dew_point_2m"].astype(float)
    sil["rh_2m_pct"] = df["relative_humidity_2m"].astype(float)
    sil["wind_speed_10m_ms"] = df["wind_speed_10m"].astype(float) * wind_factor
    sil["wind_dir_10m_deg"] = df["wind_direction_10m"].astype(float)
    sil["wind_u_10m_ms"], sil["wind_v_10m_ms"] = _wind_to_uv(sil["wind_speed_10m_ms"], sil["wind_dir_10m_deg"])
    sil["wind_speed_100m_ms"] = df["wind_speed_100m"].astype(float) * wind_factor
    sil["wind_dir_100m_deg"] = df["wind_direction_100m"].astype(float)
    sil["wind_u_100m_ms"], sil["wind_v_100m_ms"] = _wind_to_uv(sil["wind_speed_100m_ms"], sil["wind_dir_100m_deg"])
    sil["precip_mm"] = df["precipitation"].astype(float).clip(lower=0.0)
    sil["cloud_cover_pct"] = df["cloud_cover"].astype(float).clip(0.0, 100.0)
    sil["ghi_wm2"] = df["shortwave_radiation"].astype(float).clip(lower=0.0)

    sil, audit_rows = _apply_dq_checks(sil, is_forecast=True)

    con.register("tmp_sil_fc", sil)
    con.execute("INSERT OR REPLACE INTO silver_grid_forecasts BY NAME SELECT * FROM tmp_sil_fc")
    con.register("tmp_audit_fc", pd.DataFrame(audit_rows))
    con.execute("INSERT INTO silver_dq_audit SELECT * FROM tmp_audit_fc")
    con.execute(
        "INSERT INTO meta_ingestion_log VALUES (?, ?, 'ecmwf_forecast', ?, ?)",
        [sha, parquet_path.name, len(df), now_utc],
    )
    return len(df)


def ingest_iex_mcp(con: duckdb.DuckDBPyConnection, parquet_path: Path) -> int:
    """Ingest real IEX DAM 15-min MCP/MCV into Bronze and aggregate to hourly IST/UTC Silver."""
    sha = file_sha256(parquet_path)
    exists = con.execute("SELECT 1 FROM meta_ingestion_log WHERE file_sha256 = ?", [sha]).fetchall()
    if exists:
        return 0

    df = pd.read_parquet(parquet_path)
    now_utc = datetime.now(timezone.utc)
    bronze = pd.DataFrame(
        {
            "ingestion_sha256": sha,
            "ingested_at_utc": now_utc,
            "market_type": df["TYPE"],
            "trade_date": df["Date"],
            "time_block": df["Time_Block"],
            "iex_demand_gw": df["IEX_Demand (GW)"],
            "iex_supply_gw": df["IEX_Supply (GW)"],
            "mcp_rs_kwh": df["MCP (Rs./kWh)"],
            "mcv_gw": df["MCV (GW)"],
        }
    )
    con.register("tmp_iex_b", bronze)
    con.execute("INSERT INTO bronze_iex_dam_raw SELECT * FROM tmp_iex_b")

    # Parse IST timestamp and aggregate 4 x 15-min blocks -> hourly mean
    ts_ist = pd.to_datetime(df["Date"] + " " + df["Time_Block"]).dt.floor("h")
    df["valid_time_ist"] = ts_ist
    df["mcp_rs_mwh"] = df["MCP (Rs./kWh)"] * 1000.0  # Canonical power-market unit: Rs/MWh
    hourly = (
        df.groupby("valid_time_ist", as_index=False)
        .agg(
            mcp_rs_mwh=("mcp_rs_mwh", "mean"),
            mcv_gw=("MCV (GW)", "mean"),
            iex_demand_gw=("IEX_Demand (GW)", "mean"),
            iex_supply_gw=("IEX_Supply (GW)", "mean"),
            blocks_count=("MCP (Rs./kWh)", "count"),
        )
    )
    hourly["demand_supply_ratio"] = hourly["iex_demand_gw"] / hourly["iex_supply_gw"].replace(0, np.nan)
    hourly["valid_time_utc"] = (hourly["valid_time_ist"] - pd.Timedelta(hours=5, minutes=30)).dt.tz_localize("UTC")

    con.register("tmp_iex_s", hourly[
        ["valid_time_utc", "valid_time_ist", "mcp_rs_mwh", "mcv_gw", "iex_demand_gw", "iex_supply_gw", "demand_supply_ratio", "blocks_count"]
    ])
    con.execute("INSERT OR REPLACE INTO silver_iex_hourly_mcp SELECT * FROM tmp_iex_s")
    con.execute(
        "INSERT INTO meta_ingestion_log VALUES (?, ?, 'iex_dam_mcp', ?, ?)",
        [sha, parquet_path.name, len(df), now_utc],
    )
    return len(df)


def rebuild_gold_layer(con: duckdb.DuckDBPyConnection) -> None:
    """Materialize Gold curated tables from Silver + Spatial Weights."""
    # 1. Gold Best-Available Hourly Weather (Districts & States, area-weighted + population-weighted for states)
    con.execute("""
    CREATE OR REPLACE TABLE gold_region_hourly_weather AS
    WITH current_reanalysis AS (
        SELECT
            grid_id, valid_time_utc, valid_time_ist,
            source_system, source_priority, revision_status, revision_version,
            CAST(NULL AS TIMESTAMPTZ) AS run_time_utc,
            CAST(NULL AS INTEGER) AS lead_time_hours,
            temp_2m_c, dewpoint_2m_c, rh_2m_pct,
            wind_speed_10m_ms, wind_u_10m_ms, wind_v_10m_ms,
            wind_speed_100m_ms, wind_u_100m_ms, wind_v_100m_ms,
            precip_mm, cloud_cover_pct, ghi_wm2, dq_flag, trust_score
        FROM silver_grid_reanalysis
        WHERE is_current = TRUE
    ),
    latest_forecast AS (
        SELECT
            grid_id, valid_time_utc, valid_time_ist,
            source_system, source_priority, 'forecast' AS revision_status, 1 AS revision_version,
            run_time_utc, lead_time_hours,
            temp_2m_c, dewpoint_2m_c, rh_2m_pct,
            wind_speed_10m_ms, wind_u_10m_ms, wind_v_10m_ms,
            wind_speed_100m_ms, wind_u_100m_ms, wind_v_100m_ms,
            precip_mm, cloud_cover_pct, ghi_wm2, dq_flag, trust_score
        FROM silver_grid_forecasts
        QUALIFY ROW_NUMBER() OVER (
            PARTITION BY grid_id, valid_time_utc
            ORDER BY run_time_utc DESC
        ) = 1
    ),
    best_grid AS (
        SELECT * FROM (
            SELECT * FROM current_reanalysis
            UNION ALL
            SELECT * FROM latest_forecast
        )
        QUALIFY ROW_NUMBER() OVER (
            PARTITION BY grid_id, valid_time_utc
            ORDER BY source_priority ASC, run_time_utc DESC NULLS FIRST
        ) = 1
    ),
    area_agg AS (
        SELECT
            w.region_id,
            w.region_name,
            w.state_name,
            w.region_level,
            'area_weighted' AS weighting_scheme,
            g.valid_time_utc,
            g.valid_time_ist,
            ANY_VALUE(g.source_system) AS source_system,
            MIN(g.source_priority) AS source_priority,
            ANY_VALUE(g.revision_status) AS revision_status,
            MAX(g.revision_version) AS revision_version,
            MAX(g.run_time_utc) AS run_time_utc,
            MIN(g.lead_time_hours) AS lead_time_hours,
            SUM(w.weight * g.temp_2m_c) AS temp_2m_c,
            SUM(w.weight * g.dewpoint_2m_c) AS dewpoint_2m_c,
            SUM(w.weight * g.rh_2m_pct) AS rh_2m_pct,
            SQRT(POWER(SUM(w.weight * g.wind_u_10m_ms), 2) + POWER(SUM(w.weight * g.wind_v_10m_ms), 2)) AS wind_vec_speed_10m_ms,
            SUM(w.weight * g.wind_speed_10m_ms) AS wind_speed_10m_ms,
            (DEGREES(ATAN2(-SUM(w.weight * g.wind_u_10m_ms), -SUM(w.weight * g.wind_v_10m_ms))) + 360.0) % 360.0 AS wind_dir_10m_deg,
            SUM(w.weight * g.wind_speed_100m_ms) AS wind_speed_100m_ms,
            (DEGREES(ATAN2(-SUM(w.weight * g.wind_u_100m_ms), -SUM(w.weight * g.wind_v_100m_ms))) + 360.0) % 360.0 AS wind_dir_100m_deg,
            SUM(w.weight * g.precip_mm) AS precip_mm,
            SUM(w.weight * g.cloud_cover_pct) AS cloud_cover_pct,
            SUM(w.weight * g.ghi_wm2) AS ghi_wm2,
            COUNT(*) AS grid_cells_used,
            ANY_VALUE(w.aggregation_method) AS aggregation_method,
            ANY_VALUE(w.spatial_trust_note) AS spatial_trust_note,
            CASE WHEN MIN(CASE WHEN g.dq_flag = 'PASS' THEN 1 ELSE 0 END) = 1 THEN 'PASS' ELSE 'WARN' END AS dq_flag,
            SUM(w.weight * g.trust_score) AS trust_score
        FROM dim_spatial_weights w
        JOIN best_grid g ON w.grid_id = g.grid_id
        GROUP BY w.region_id, w.region_name, w.state_name, w.region_level, g.valid_time_utc, g.valid_time_ist
    ),
    pop_state_agg AS (
        SELECT
            p.state_region_id AS region_id,
            p.state_name AS region_name,
            p.state_name,
            'state' AS region_level,
            'population_weighted' AS weighting_scheme,
            d.valid_time_utc,
            d.valid_time_ist,
            ANY_VALUE(d.source_system) AS source_system,
            MIN(d.source_priority) AS source_priority,
            ANY_VALUE(d.revision_status) AS revision_status,
            MAX(d.revision_version) AS revision_version,
            MAX(d.run_time_utc) AS run_time_utc,
            MIN(d.lead_time_hours) AS lead_time_hours,
            SUM(p.pop_weight * d.temp_2m_c) AS temp_2m_c,
            SUM(p.pop_weight * d.dewpoint_2m_c) AS dewpoint_2m_c,
            SUM(p.pop_weight * d.rh_2m_pct) AS rh_2m_pct,
            SUM(p.pop_weight * d.wind_vec_speed_10m_ms) AS wind_vec_speed_10m_ms,
            SUM(p.pop_weight * d.wind_speed_10m_ms) AS wind_speed_10m_ms,
            AVG(d.wind_dir_10m_deg) AS wind_dir_10m_deg,
            SUM(p.pop_weight * d.wind_speed_100m_ms) AS wind_speed_100m_ms,
            AVG(d.wind_dir_100m_deg) AS wind_dir_100m_deg,
            SUM(p.pop_weight * d.precip_mm) AS precip_mm,
            SUM(p.pop_weight * d.cloud_cover_pct) AS cloud_cover_pct,
            SUM(p.pop_weight * d.ghi_wm2) AS ghi_wm2,
            SUM(d.grid_cells_used) AS grid_cells_used,
            'population_weighted_districts' AS aggregation_method,
            'Population-weighted across ADM2 districts (Census 2011 -> 2025 proj.) for cooling/heating demand.' AS spatial_trust_note,
            CASE WHEN MIN(CASE WHEN d.dq_flag = 'PASS' THEN 1 ELSE 0 END) = 1 THEN 'PASS' ELSE 'WARN' END AS dq_flag,
            SUM(p.pop_weight * d.trust_score) AS trust_score
        FROM area_agg d
        JOIN dim_district_population p ON d.region_id = p.region_id
        WHERE d.region_level = 'district'
        GROUP BY p.state_region_id, p.state_name, d.valid_time_utc, d.valid_time_ist
    )
    SELECT * FROM area_agg
    UNION ALL
    SELECT * FROM pop_state_agg
    """)

    # 2. Gold Forecast vs Actual Verification Table (every forecast run & lead time vs ERA5 actuals)
    con.execute("""
    CREATE OR REPLACE TABLE gold_forecast_vs_actual AS
    WITH reg_fc AS (
        SELECT
            w.region_id,
            w.region_name,
            w.state_name,
            w.region_level,
            f.run_time_utc,
            f.valid_time_utc,
            f.valid_time_ist,
            f.lead_time_hours,
            CASE
                WHEN f.lead_time_hours BETWEEN 0 AND 23 THEN 'Day 0 (0-23h)'
                WHEN f.lead_time_hours BETWEEN 24 AND 47 THEN 'Day 1 (24-47h)'
                WHEN f.lead_time_hours BETWEEN 48 AND 71 THEN 'Day 2 (48-71h)'
                ELSE 'Day 3 (72-95h)'
            END AS lead_bucket,
            SUM(w.weight * f.temp_2m_c) AS fc_temp_2m_c,
            SUM(w.weight * f.wind_speed_100m_ms) AS fc_wind_100m_ms,
            SUM(w.weight * f.ghi_wm2) AS fc_ghi_wm2,
            SUM(w.weight * f.precip_mm) AS fc_precip_mm,
            SUM(w.weight * f.cloud_cover_pct) AS fc_cloud_cover_pct,
            BOOL_OR(f.is_late_arrival) AS has_late_arrival
        FROM dim_spatial_weights w
        JOIN silver_grid_forecasts f ON w.grid_id = f.grid_id
        GROUP BY 1,2,3,4,5,6,7,8,9
    ),
    reg_act AS (
        SELECT
            region_id, valid_time_utc,
            temp_2m_c AS act_temp_2m_c,
            wind_speed_100m_ms AS act_wind_100m_ms,
            ghi_wm2 AS act_ghi_wm2,
            precip_mm AS act_precip_mm,
            cloud_cover_pct AS act_cloud_cover_pct
        FROM gold_region_hourly_weather
        WHERE weighting_scheme = 'area_weighted' AND source_system = 'open_meteo_era5'
    )
    SELECT
        f.*,
        a.act_temp_2m_c,
        a.act_wind_100m_ms,
        a.act_ghi_wm2,
        a.act_precip_mm,
        a.act_cloud_cover_pct,
        (f.fc_temp_2m_c - a.act_temp_2m_c) AS err_temp_2m_c,
        ABS(f.fc_temp_2m_c - a.act_temp_2m_c) AS abs_err_temp_2m_c,
        (f.fc_wind_100m_ms - a.act_wind_100m_ms) AS err_wind_100m_ms,
        ABS(f.fc_wind_100m_ms - a.act_wind_100m_ms) AS abs_err_wind_100m_ms,
        (f.fc_ghi_wm2 - a.act_ghi_wm2) AS err_ghi_wm2,
        ABS(f.fc_ghi_wm2 - a.act_ghi_wm2) AS abs_err_ghi_wm2,
        (f.fc_precip_mm - a.act_precip_mm) AS err_precip_mm
    FROM reg_fc f
    JOIN reg_act a
      ON f.region_id = a.region_id AND f.valid_time_utc = a.valid_time_utc
    """)


def query_as_of_region_weather(
    con: duckdb.DuckDBPyConnection,
    region_id: str,
    start_utc: str,
    end_utc: str,
    as_of_utc: str,
) -> pd.DataFrame:
    """Point-in-time (as-of) query returning strictly what was known at `as_of_utc` (zero leakage)."""
    sql = """
    WITH known_reanalysis AS (
        SELECT
            grid_id, valid_time_utc, valid_time_ist,
            source_system, source_priority, revision_status, revision_version,
            CAST(NULL AS TIMESTAMPTZ) AS run_time_utc,
            CAST(NULL AS INTEGER) AS lead_time_hours,
            temp_2m_c, dewpoint_2m_c, rh_2m_pct,
            wind_speed_10m_ms, wind_speed_100m_ms, precip_mm, cloud_cover_pct, ghi_wm2, trust_score
        FROM silver_grid_reanalysis
        WHERE valid_time_utc BETWEEN CAST(? AS TIMESTAMPTZ) AND CAST(? AS TIMESTAMPTZ)
          AND published_at_utc <= CAST(? AS TIMESTAMPTZ)
        QUALIFY ROW_NUMBER() OVER (PARTITION BY grid_id, valid_time_utc ORDER BY revision_version DESC) = 1
    ),
    known_forecasts AS (
        SELECT
            grid_id, valid_time_utc, valid_time_ist,
            source_system, source_priority, 'forecast' AS revision_status, 1 AS revision_version,
            run_time_utc, lead_time_hours,
            temp_2m_c, dewpoint_2m_c, rh_2m_pct,
            wind_speed_10m_ms, wind_speed_100m_ms, precip_mm, cloud_cover_pct, ghi_wm2, trust_score
        FROM silver_grid_forecasts
        WHERE valid_time_utc BETWEEN CAST(? AS TIMESTAMPTZ) AND CAST(? AS TIMESTAMPTZ)
          AND run_time_utc <= CAST(? AS TIMESTAMPTZ)
        QUALIFY ROW_NUMBER() OVER (PARTITION BY grid_id, valid_time_utc ORDER BY run_time_utc DESC) = 1
    ),
    known_best AS (
        SELECT * FROM (
            SELECT * FROM known_reanalysis
            UNION ALL
            SELECT * FROM known_forecasts
        )
        QUALIFY ROW_NUMBER() OVER (
            PARTITION BY grid_id, valid_time_utc
            ORDER BY source_priority ASC, run_time_utc DESC NULLS FIRST
        ) = 1
    )
    SELECT
        w.region_id, w.region_name, g.valid_time_utc, g.valid_time_ist,
        ANY_VALUE(g.source_system) AS source_system,
        ANY_VALUE(g.revision_status) AS revision_status,
        MAX(g.run_time_utc) AS run_time_utc,
        MIN(g.lead_time_hours) AS lead_time_hours,
        SUM(w.weight * g.temp_2m_c) AS temp_2m_c,
        SUM(w.weight * g.rh_2m_pct) AS rh_2m_pct,
        SUM(w.weight * g.wind_speed_10m_ms) AS wind_speed_10m_ms,
        SUM(w.weight * g.wind_speed_100m_ms) AS wind_speed_100m_ms,
        SUM(w.weight * g.precip_mm) AS precip_mm,
        SUM(w.weight * g.cloud_cover_pct) AS cloud_cover_pct,
        SUM(w.weight * g.ghi_wm2) AS ghi_wm2,
        SUM(w.weight * g.trust_score) AS trust_score
    FROM dim_spatial_weights w
    JOIN known_best g ON w.grid_id = g.grid_id
    WHERE w.region_id = ?
    GROUP BY 1, 2, 3, 4
    ORDER BY g.valid_time_utc
    """
    return con.execute(sql, [start_utc, end_utc, as_of_utc, start_utc, end_utc, as_of_utc, region_id]).df()


def query_point_weather(
    con: duckdb.DuckDBPyConnection,
    lat: float,
    lon: float,
    start_utc: str,
    end_utc: str,
    as_of_utc: str | None = None,
    prefer_land: bool = True,
) -> pd.DataFrame:
    """Interpolate hourly weather for ANY arbitrary lat/lon (e.g. a solar park or city).

    Uses inverse-distance-squared weighting over the 4 nearest grid cells (preferring land cells
    to protect coastal sites from ocean grid contamination) and returns provenance + distance trust.
    """
    cells = con.execute("SELECT grid_id, lat, lon, grid_res_deg, is_land_cell FROM dim_grid_cells").df()
    # Haversine-approximate distance in km
    dlat = (cells["lat"] - lat) * 111.32
    dlon = (cells["lon"] - lon) * 111.32 * np.cos(np.deg2rad(lat))
    cells["dist_km"] = np.sqrt(dlat ** 2 + dlon ** 2)

    pool = cells[cells["is_land_cell"]].copy() if prefer_land else cells.copy()
    nearest = pool.nsmallest(4, "dist_km").copy()
    min_dist_km = float(nearest["dist_km"].min())
    if min_dist_km > 60.0:
        raise ValueError(f"Point ({lat}, {lon}) is {min_dist_km:.1f} km outside the curated regional bounding boxes.")

    nearest["w"] = 1.0 / np.maximum(nearest["dist_km"], 0.5) ** 2
    nearest["w"] = nearest["w"] / nearest["w"].sum()
    con.register("tmp_pt_weights", nearest[["grid_id", "w", "dist_km"]])

    if as_of_utc is None:
        sql = """
        SELECT
            r.valid_time_utc, r.valid_time_ist,
            ANY_VALUE(r.source_system) AS source_system,
            ANY_VALUE(r.revision_status) AS revision_status,
            CAST(NULL AS TIMESTAMPTZ) AS run_time_utc,
            SUM(p.w * r.temp_2m_c) AS temp_2m_c,
            SUM(p.w * r.dewpoint_2m_c) AS dewpoint_2m_c,
            SUM(p.w * r.rh_2m_pct) AS rh_2m_pct,
            SUM(p.w * r.wind_speed_10m_ms) AS wind_speed_10m_ms,
            SUM(p.w * r.wind_speed_100m_ms) AS wind_speed_100m_ms,
            SUM(p.w * r.precip_mm) AS precip_mm,
            SUM(p.w * r.cloud_cover_pct) AS cloud_cover_pct,
            SUM(p.w * r.ghi_wm2) AS ghi_wm2,
            MIN(p.dist_km) AS nearest_grid_km,
            SUM(p.w * r.trust_score) AS trust_score
        FROM tmp_pt_weights p
        JOIN silver_grid_reanalysis r ON p.grid_id = r.grid_id
        WHERE r.is_current = TRUE
          AND r.valid_time_utc BETWEEN CAST(? AS TIMESTAMPTZ) AND CAST(? AS TIMESTAMPTZ)
        GROUP BY 1, 2
        ORDER BY 1
        """
        df = con.execute(sql, [start_utc, end_utc]).df()
    else:
        sql = """
        WITH fc AS (
            SELECT * FROM silver_grid_forecasts
            WHERE valid_time_utc BETWEEN CAST(? AS TIMESTAMPTZ) AND CAST(? AS TIMESTAMPTZ)
              AND run_time_utc <= CAST(? AS TIMESTAMPTZ)
            QUALIFY ROW_NUMBER() OVER (PARTITION BY grid_id, valid_time_utc ORDER BY run_time_utc DESC) = 1
        )
        SELECT
            f.valid_time_utc, f.valid_time_ist,
            ANY_VALUE(f.source_system) AS source_system,
            'forecast' AS revision_status,
            MAX(f.run_time_utc) AS run_time_utc,
            SUM(p.w * f.temp_2m_c) AS temp_2m_c,
            SUM(p.w * f.dewpoint_2m_c) AS dewpoint_2m_c,
            SUM(p.w * f.rh_2m_pct) AS rh_2m_pct,
            SUM(p.w * f.wind_speed_10m_ms) AS wind_speed_10m_ms,
            SUM(p.w * f.wind_speed_100m_ms) AS wind_speed_100m_ms,
            SUM(p.w * f.precip_mm) AS precip_mm,
            SUM(p.w * f.cloud_cover_pct) AS cloud_cover_pct,
            SUM(p.w * f.ghi_wm2) AS ghi_wm2,
            MIN(p.dist_km) AS nearest_grid_km,
            SUM(p.w * f.trust_score) AS trust_score
        FROM tmp_pt_weights p
        JOIN fc f ON p.grid_id = f.grid_id
        GROUP BY 1, 2
        ORDER BY 1
        """
        df = con.execute(sql, [start_utc, end_utc, as_of_utc]).df()

    df["query_lat"] = lat
    df["query_lon"] = lon
    df["interpolation_method"] = "4nn_land_idw"
    return df


def run_pipeline(reset: bool = False) -> dict:
    """Execute the full Bronze -> Silver -> Gold pipeline offline from local Bronze files."""
    WAREHOUSE_DIR.mkdir(parents=True, exist_ok=True)
    if reset and DB_PATH.exists():
        DB_PATH.unlink()

    con = duckdb.connect(str(DB_PATH))
    init_warehouse(con)
    load_dimensions(con)

    # Ingest ERA5 reanalysis study file (published_at_utc = 2025-05-22T00:00Z, reflecting 5-day ERA5T lag)
    era5_files = sorted((BRONZE_DIR / "era5_reanalysis").glob("era5_grid_*.parquet"))
    era5_added = 0
    for f in era5_files:
        era5_added += ingest_era5_file(
            con, f, revision_status="final", revision_version=1,
            published_at_utc=datetime(2025, 5, 22, 0, 0, tzinfo=timezone.utc),
        )

    # Ingest all 10 ECMWF forecast runs chronologically
    fc_files = sorted((BRONZE_DIR / "ecmwf_forecasts").glob("ecmwf_run_*.parquet"))
    fc_added = 0
    for f in fc_files:
        fc_added += ingest_ecmwf_file(con, f)

    # Ingest IEX DAM MCP
    iex_files = sorted((BRONZE_DIR / "iex_dam_mcp").glob("iex_dam_*.parquet"))
    iex_added = 0
    for f in iex_files:
        iex_added += ingest_iex_mcp(con, f)

    rebuild_gold_layer(con)

    stats = {
        "era5_rows_added": era5_added,
        "ecmwf_rows_added": fc_added,
        "iex_rows_added": iex_added,
        "silver_reanalysis_total": con.execute("SELECT COUNT(*) FROM silver_grid_reanalysis").fetchall()[0][0],
        "silver_forecasts_total": con.execute("SELECT COUNT(*) FROM silver_grid_forecasts").fetchall()[0][0],
        "gold_region_hourly_total": con.execute("SELECT COUNT(*) FROM gold_region_hourly_weather").fetchall()[0][0],
        "gold_forecast_vs_actual_total": con.execute("SELECT COUNT(*) FROM gold_forecast_vs_actual").fetchall()[0][0],
        "silver_iex_hourly_total": con.execute("SELECT COUNT(*) FROM silver_iex_hourly_mcp").fetchall()[0][0],
    }
    con.close()
    print("[Pipeline Summary]", json.dumps(stats, indent=2))
    return stats


if __name__ == "__main__":
    run_pipeline(reset=True)
