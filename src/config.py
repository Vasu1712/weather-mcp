"""Configuration and canonical constants for the India Weather & MCP Data Platform."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
BOUNDARIES_DIR = DATA_DIR / "boundaries"
BRONZE_DIR = DATA_DIR / "bronze"
WAREHOUSE_DIR = DATA_DIR / "warehouse"
OUTPUTS_DIR = BASE_DIR / "outputs"

DB_PATH = WAREHOUSE_DIR / "weather_mcp.duckdb"

# Study period: 7 full days (168 hours) during peak Indian summer / pre-monsoon demand
STUDY_START_DATE = "2025-05-10"
STUDY_END_DATE = "2025-05-16"

# Forecast runs: 10 daily 00 UTC runs from 3 days before period start to period end
FORECAST_RUN_START_DATE = "2025-05-07"
FORECAST_RUN_END_DATE = "2025-05-16"
FORECAST_HORIZON_HOURS = 96  # 4 days ahead (>= 3 days required)

# Extended 98-day training window for IEX DAM MCP forecasting (ends day before study period)
MCP_TRAIN_START_DATE = "2025-02-01"
MCP_TRAIN_END_DATE = "2025-05-09"

# Target states/UTs in scope (covering Visakhapatnam/Vizag, Sikkim, and Delhi)
TARGET_STATES = ["Andhra Pradesh", "Sikkim", "Delhi"]
FOCUS_REGIONS = {
    "Visakhapatnam": {"level": "district", "state": "Andhra Pradesh", "alias": "Vizag", "lat": 17.6868, "lon": 83.2185},
    "Sikkim": {"level": "state", "state": "Sikkim", "alias": "Sikkim", "lat": 27.3389, "lon": 88.6065},
    "Delhi": {"level": "state", "state": "Delhi", "alias": "Delhi", "lat": 28.6139, "lon": 77.2090},
}

# Source priority rules (lower integer = higher authority for "best available" Gold view)
SOURCE_PRIORITY = {
    "era5_final": 1,
    "era5_preliminary": 2,
    "ecmwf_ifs_forecast": 3,
}

# Physical validity bounds for automated Data Quality (DQ) checks
PHYSICAL_BOUNDS = {
    "temp_2m_c": (-35.0, 55.0),
    "dewpoint_2m_c": (-45.0, 40.0),
    "rh_2m_pct": (0.0, 100.0),
    "wind_speed_10m_ms": (0.0, 60.0),
    "wind_speed_100m_ms": (0.0, 75.0),
    "precip_mm": (0.0, 250.0),
    "cloud_cover_pct": (0.0, 100.0),
    "ghi_wm2": (0.0, 1361.0),
}

# District population estimates (in thousands, based on Census 2011 scaled to 2025 projections)
DISTRICT_POPULATION_K = {
    "Visakhapatnam": 4850,
    "East Godavari": 5750,
    "Guntur": 5450,
    "Krishna": 5050,
    "Chittoor": 4650,
    "Anantapur": 4550,
    "Kurnool": 4500,
    "West Godavari": 4380,
    "Prakasam": 3780,
    "Sri Potti Sriramulu Nellore": 3300,
    "Kadapa(YSR)": 3200,
    "Srikakulam": 3000,
    "Vizianagaram": 2600,
    "Yanam": 62,
    "East District": 325,
    "South District": 168,
    "West District": 156,
    "North District": 50,
    "North West": 4200,
    "South": 3150,
    "West": 2950,
    "South West": 2650,
    "North East": 2600,
    "East": 2000,
    "South East": 1850,
    "Shahdara": 1250,
    "North": 1020,
    "Central": 680,
    "New Delhi": 165,
}

USER_AGENT = "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
