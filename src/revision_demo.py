"""Live walkthrough demos that change the real warehouse, so the running web UI shows each step on Reload.

src/demos.py proves the same behaviour in throwaway sandbox databases. This script edits
data/warehouse/weather_mcp.duckdb in place; run `reset` afterwards to rebuild it from Bronze.

Reanalysis revision for 2025-05-15 (watch Vizag in the UI: ERA5T_PRELIM -> ERA5_FINAL):
    python3 src/revision_demo.py prelim     # rewind 15 May to an ERA5T preliminary release (+1.8 C, -40 W/m2 GHI)
    python3 src/revision_demo.py final      # the final ERA5 correction lands as revision v2 and supersedes it

Late forecast run 2025-05-14 00Z (watch any region with as-of = D-1 gate closure, delivery day 15 May):
    python3 src/revision_demo.py drop-run   # remove the run, as if it has not arrived yet -> older run used
    python3 src/revision_demo.py late-run   # it arrives after newer runs -> is_late_arrival = TRUE

    python3 src/revision_demo.py status     # what the warehouse serves for both demos right now
    python3 src/revision_demo.py reset      # rebuild warehouse + MCP tables from Bronze (~15 s)
"""

import argparse
import shutil
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone

import duckdb
import pandas as pd

from config import BRONZE_DIR, DB_PATH, WAREHOUSE_DIR
from pipeline import file_sha256, ingest_ecmwf_file, ingest_era5_file, rebuild_gold_layer, run_pipeline

UTC = timezone.utc
DAY_START = datetime(2025, 5, 15, tzinfo=UTC)
DAY_END = datetime(2025, 5, 16, tzinfo=UTC)
DEMO_FILE_PREFIX = "demo_era5_20250515_"
PRELIM_PUBLISHED = datetime(2025, 5, 20, 6, 0, tzinfo=UTC)   # ERA5T: ~5 days after valid time
FINAL_PUBLISHED = datetime(2025, 6, 1, 6, 0, tzinfo=UTC)
LATE_RUN_FILE = BRONZE_DIR / "ecmwf_forecasts" / "ecmwf_run_20250514_00Z.parquet"
LATE_RUN_TIME = datetime(2025, 5, 14, tzinfo=UTC)
DEMO_DIR = WAREHOUSE_DIR / "live_demo"
VIZAG = "ANDHRA_PRADESH__VISAKHAPATNAM"


def _retry_on_lock(fn: Callable, wait_s: float = 20.0):
    """DuckDB allows one writer and no concurrent readers; the API's reads last milliseconds, so retry."""
    deadline = time.monotonic() + wait_s
    while True:
        try:
            return fn()
        except duckdb.IOException as exc:
            if "lock" not in str(exc).lower() or time.monotonic() > deadline:
                raise
            time.sleep(0.3)


def _connect() -> duckdb.DuckDBPyConnection:
    if not DB_PATH.exists():
        sys.exit(f"{DB_PATH} does not exist; build it first with: python3 src/run_all.py")
    con = _retry_on_lock(lambda: duckdb.connect(str(DB_PATH)))
    con.execute("SET TimeZone = 'UTC'")
    return con


def _demo_files():
    """Preliminary (biased) and final versions of 15 May, cut from the real ERA5 Bronze file."""
    era5_src = sorted((BRONZE_DIR / "era5_reanalysis").glob("era5_grid_*.parquet"))[0]
    df = pd.read_parquet(era5_src)
    day = df[df["time"].str.startswith("2025-05-15")].copy()
    prelim = day.copy()
    prelim["temperature_2m"] = prelim["temperature_2m"] + 1.8
    prelim["shortwave_radiation"] = (prelim["shortwave_radiation"] - 40.0).clip(lower=0.0)
    DEMO_DIR.mkdir(parents=True, exist_ok=True)
    prelim_path = DEMO_DIR / f"{DEMO_FILE_PREFIX}prelim_v1.parquet"
    final_path = DEMO_DIR / f"{DEMO_FILE_PREFIX}final_v2.parquet"
    prelim.to_parquet(prelim_path, index=False)
    day.to_parquet(final_path, index=False)
    return prelim_path, final_path


def _day_state(con) -> tuple | None:
    return con.execute(
        "SELECT revision_status, revision_version FROM silver_grid_reanalysis "
        "WHERE is_current AND valid_time_utc >= ? AND valid_time_utc < ? LIMIT 1",
        [DAY_START, DAY_END],
    ).fetchone()


def cmd_prelim(con) -> int:
    prelim_path, _ = _demo_files()
    # Rewind 15 May to "only the preliminary release has been published": drop every Silver version of the
    # day plus any earlier demo ingests. The original Bronze file stays untouched (Bronze is append-only).
    con.execute(
        "DELETE FROM bronze_era5_raw WHERE ingestion_sha256 IN "
        "(SELECT file_sha256 FROM meta_ingestion_log WHERE file_name LIKE ?)",
        [DEMO_FILE_PREFIX + "%"],
    )
    con.execute("DELETE FROM meta_ingestion_log WHERE file_name LIKE ?", [DEMO_FILE_PREFIX + "%"])
    con.execute(
        "DELETE FROM silver_grid_reanalysis WHERE valid_time_utc >= ? AND valid_time_utc < ?",
        [DAY_START, DAY_END],
    )
    rows = ingest_era5_file(
        con, prelim_path, revision_status="preliminary", revision_version=1, published_at_utc=PRELIM_PUBLISHED
    )
    rebuild_gold_layer(con)
    print(f"[prelim] 15 May rewound and re-ingested as ERA5T preliminary v1 ({rows:,} grid-hours, "
          f"published {PRELIM_PUBLISHED:%Y-%m-%d %H:%MZ}). Click Reload in the UI.")
    return 0


def cmd_final(con) -> int:
    state = _day_state(con)
    if state is None or state[0] != "preliminary":
        print(f"[final] 15 May currently serves {state[0] if state else 'nothing'} "
              f"v{state[1] if state else '-'}; run `prelim` first.")
        return 1
    _, final_path = _demo_files()
    rows = ingest_era5_file(
        con, final_path, revision_status="final", revision_version=2, published_at_utc=FINAL_PUBLISHED
    )
    rebuild_gold_layer(con)
    print(f"[final] ERA5 final v2 for 15 May ingested ({rows:,} grid-hours, published "
          f"{FINAL_PUBLISHED:%Y-%m-%d %H:%MZ}); v1 kept in Silver as superseded. Click Reload in the UI.")
    return 0


def cmd_drop_run(con) -> int:
    n = con.execute("SELECT COUNT(*) FROM silver_grid_forecasts WHERE run_time_utc = ?", [LATE_RUN_TIME]).fetchone()[0]
    if n == 0:
        print("[drop-run] The 14 May 00Z run is not in the warehouse; nothing to drop.")
        return 0
    sha = file_sha256(LATE_RUN_FILE)
    con.execute("DELETE FROM silver_grid_forecasts WHERE run_time_utc = ?", [LATE_RUN_TIME])
    con.execute("DELETE FROM bronze_ecmwf_raw WHERE ingestion_sha256 = ?", [sha])
    con.execute("DELETE FROM meta_ingestion_log WHERE file_sha256 = ?", [sha])
    rebuild_gold_layer(con)
    print(f"[drop-run] Removed the 14 May 00Z run ({n:,} grid-hours). Delivery day 15 May now falls back to the "
          "13 May run at gate closure. Click Reload in the UI.")
    return 0


def cmd_late_run(con) -> int:
    rows = ingest_ecmwf_file(con, LATE_RUN_FILE)  # ingested now, after the 15 & 16 May runs -> late
    if rows == 0:
        print("[late-run] The 14 May 00Z run is already in the warehouse; run `drop-run` first.")
        return 1
    rebuild_gold_layer(con)
    late = con.execute(
        "SELECT BOOL_OR(is_late_arrival) FROM silver_grid_forecasts WHERE run_time_utc = ?", [LATE_RUN_TIME]
    ).fetchone()[0]
    print(f"[late-run] 14 May 00Z run ingested after newer runs ({rows:,} grid-hours), is_late_arrival = {late}. "
          "Click Reload in the UI.")
    return 0


def cmd_status(con) -> int:
    print("Reanalysis for 15 May (Silver, all versions):")
    print(con.execute("""
        SELECT revision_status, revision_version, is_current,
               strftime(published_at_utc, '%Y-%m-%d %H:%MZ') AS published_utc,
               strftime(superseded_at_utc, '%Y-%m-%d %H:%MZ') AS superseded_utc,
               COUNT(*) AS grid_hours
        FROM silver_grid_reanalysis
        WHERE valid_time_utc >= ? AND valid_time_utc < ?
        GROUP BY ALL ORDER BY revision_version
    """, [DAY_START, DAY_END]).df().to_string(index=False))
    print("\nGold: Visakhapatnam on 15 May (area-weighted daily means):")
    print(con.execute("""
        SELECT revision_status, revision_version, ROUND(AVG(temp_2m_c), 2) AS temp_2m_c,
               ROUND(AVG(ghi_wm2), 1) AS ghi_wm2, ROUND(AVG(trust_score), 2) AS trust
        FROM gold_region_hourly_weather
        WHERE region_id = ? AND weighting_scheme = 'area_weighted'
          AND valid_time_utc >= ? AND valid_time_utc < ?
        GROUP BY ALL
    """, [VIZAG, DAY_START, DAY_END]).df().to_string(index=False))
    print("\nForecast runs (Silver):")
    print(con.execute("""
        SELECT strftime(run_time_utc, '%Y-%m-%d %HZ') AS run_time_utc,
               strftime(MIN(ingested_at_utc), '%Y-%m-%d %H:%M:%SZ') AS ingested_at_utc,
               BOOL_OR(is_late_arrival) AS is_late_arrival, COUNT(*) AS grid_hours
        FROM silver_grid_forecasts GROUP BY run_time_utc ORDER BY run_time_utc
    """).df().to_string(index=False))
    return 0


def cmd_reset() -> int:
    from mcp_forecasting import run_mcp_forecasting

    _retry_on_lock(lambda: run_pipeline(reset=True))
    _retry_on_lock(run_mcp_forecasting)
    shutil.rmtree(DEMO_DIR, ignore_errors=True)
    print("[reset] Warehouse rebuilt from Bronze (all 10 runs on time, ERA5 final v1 everywhere).")
    return 0


COMMANDS = {
    "prelim": cmd_prelim,
    "final": cmd_final,
    "drop-run": cmd_drop_run,
    "late-run": cmd_late_run,
    "status": cmd_status,
}


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Live revision / late-run demos against the real warehouse (see module docstring)."
    )
    parser.add_argument("command", choices=[*COMMANDS, "reset"])
    args = parser.parse_args()
    if args.command == "reset":
        return cmd_reset()
    con = _connect()
    try:
        return COMMANDS[args.command](con)
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
