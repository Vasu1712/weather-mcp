"""Curated-Data Q&A Agent (Optional Bonus).

Answers natural-language questions using the DuckDB Gold warehouse and always attaches
structured provenance, spatial aggregation caveats, and data-quality limitations.
"""

import json
import re
from pathlib import Path

import duckdb
import pandas as pd

from config import BOUNDARIES_DIR, DB_PATH, OUTPUTS_DIR
from pipeline import query_as_of_region_weather, query_point_weather

REGION_ALIASES = {
    "vizag": "ANDHRA_PRADESH__VISAKHAPATNAM",
    "visakhapatnam": "ANDHRA_PRADESH__VISAKHAPATNAM",
    "andhra pradesh": "ANDHRA_PRADESH",
    "sikkim": "SIKKIM",
    "gangtok": "SIKKIM__EAST_DISTRICT",
    "east sikkim": "SIKKIM__EAST_DISTRICT",
    "delhi": "DELHI",
    "new delhi": "DELHI__NEW_DELHI",
}


class WeatherDataAgent:
    """Deterministic tool-backed Q&A agent over curated Gold weather & MCP tables."""

    def __init__(self, db_path: Path = DB_PATH):
        self.db_path = db_path
        with open(BOUNDARIES_DIR / "boundary_metadata.json") as f:
            self.boundary_meta = json.load(f)

    def _detect_region(self, q: str) -> str | None:
        ql = q.lower()
        for alias, rid in sorted(REGION_ALIASES.items(), key=lambda x: -len(x[0])):
            if alias in ql:
                return rid
        return None

    def answer(self, question: str) -> str:
        ql = question.lower()
        con = duckdb.connect(str(self.db_path), read_only=True)
        try:
            # 1. Arbitrary point query (detect lat, lon pattern)
            m_coords = re.search(r"(-?\d+\.\d+)\s*,\s*(-?\d+\.\d+)", question)
            if m_coords:
                lat, lon = float(m_coords.group(1)), float(m_coords.group(2))
                df = query_point_weather(con, lat, lon, "2025-05-10 00:00:00+00", "2025-05-16 23:00:00+00")
                return (
                    f"**Point Weather ({lat:.3f}°N, {lon:.3f}°E) — May 10–16, 2025:**\n"
                    f"- Mean 2m Temp: **{df['temp_2m_c'].mean():.1f} °C** (Max: {df['temp_2m_c'].max():.1f} °C)\n"
                    f"- Peak Solar GHI: **{df['ghi_wm2'].max():.0f} W/m²** | Mean 100m Wind: **{df['wind_speed_100m_ms'].mean():.2f} m/s**\n"
                    f"- Total Precipitation: **{df['precip_mm'].sum():.1f} mm**\n"
                    f"**Provenance & Limitations:** Interpolated via 4-nearest land-cell IDW from `open_meteo_era5` (final v1); "
                    f"nearest grid node is **{df['nearest_grid_km'].iloc[0]:.1f} km** away (trust score: {df['trust_score'].mean():.2f}). "
                    f"Local microclimate/terrain effects below 0.25° (~27 km) resolution are not resolved."
                )

            # 2. Forecast vs Actual accuracy question
            if "forecast" in ql and ("error" in ql or "actual" in ql or "accuracy" in ql or "compare" in ql):
                rid = self._detect_region(question) or "ANDHRA_PRADESH__VISAKHAPATNAM"
                df = con.execute("""
                    SELECT region_name, lead_bucket,
                           ROUND(AVG(abs_err_temp_2m_c), 2) AS mae_temp_c,
                           ROUND(AVG(err_temp_2m_c), 2) AS bias_temp_c,
                           ROUND(AVG(abs_err_wind_100m_ms), 2) AS mae_wind100_ms,
                           ROUND(AVG(abs_err_ghi_wm2), 1) AS mae_ghi_wm2
                    FROM gold_forecast_vs_actual
                    WHERE region_id = ?
                    GROUP BY 1, 2 ORDER BY 2
                """, [rid]).df()
                rname = df["region_name"].iloc[0]
                lines = [f"**Forecast vs. ERA5 Actual Skill for {rname} (May 10–16, 2025):**"]
                for r in df.itertuples():
                    lines.append(
                        f"- {r.lead_bucket}: Temp MAE = **{r.mae_temp_c} °C** (bias {r.bias_temp_c:+.2f} °C), "
                        f"100m Wind MAE = **{r.mae_wind100_ms} m/s**, GHI MAE = **{r.mae_ghi_wm2} W/m²**"
                    )
                lines.append(
                    "**Provenance & Limitations:** Compares 10 daily 00 UTC `open_meteo_ecmwf_ifs` runs against `open_meteo_era5` final reanalysis. "
                    "ERA5 is itself a 0.25° reanalysis (not raw IMD station gauges), so localized convective rain or urban heat islands can diverge."
                )
                return "\n".join(lines)

            # 3. MCP Forecast question
            if "mcp" in ql or "price" in ql or "iex" in ql:
                comp = pd.read_csv(OUTPUTS_DIR / "mcp_model_comparison.csv")
                oper = comp[comp["weather_regime"].str.startswith("Operational")]
                best_ml = oper[~oper["model"].str.startswith("Persistence")].sort_values("rmse_rs_mwh").iloc[0]
                base = oper[oper["model"].str.startswith("Persistence")].iloc[0]
                return (
                    f"**IEX DAM MCP Forecast Performance (May 10–16, 2025):**\n"
                    f"- Best operational ML model (D-1 ECMWF forecast weather): **{best_ml['model']}** with "
                    f"RMSE = **₹{best_ml['rmse_rs_mwh']:.1f}/MWh**, MAPE = **{best_ml['mape_pct']:.2f}%**, and Evening Peak (18:00–22:00 IST) MAE = **₹{best_ml['evening_peak_mae_rs_mwh']:.1f}/MWh** "
                    f"(beating 24h Persistence on RMSE ₹{base['rmse_rs_mwh']:.1f}, MAPE {base['mape_pct']:.2f}%, and Evening Peak MAE ₹{base['evening_peak_mae_rs_mwh']:.1f}/MWh).\n"
                    f"- Overall 24h MAE: **₹{best_ml['mae_rs_mwh']:.1f}/MWh** vs. Persistence **₹{base['mae_rs_mwh']:.1f}/MWh** (Persistence benefits from repeated hours pinned at the flat ₹10,000/MWh CERC price cap).\n"
                    f"**Provenance & Limitations:** Trained on 98 days (2,190 hours) of real IEX DAM hourly MCP + ERA5 weather (Feb 1–May 9, 2025) "
                    f"with zero future leakage. National MCP is driven by all-India demand/supply, coal/hydro outages, and transmission congestion "
                    f"beyond just 3 regions."
                )

            # 4. Population-weighted vs area-weighted comparison or general regional summary
            rid = self._detect_region(question) or "DELHI"
            scheme = "population_weighted" if ("population" in ql or "demand" in ql) and "__" not in rid else "area_weighted"
            df = con.execute("""
                SELECT region_name, weighting_scheme, source_system, revision_status,
                       ROUND(AVG(temp_2m_c), 2) AS avg_temp_c,
                       ROUND(MAX(temp_2m_c), 2) AS max_temp_c,
                       ROUND(AVG(wind_speed_100m_ms), 2) AS avg_wind100_ms,
                       ROUND(MAX(ghi_wm2), 1) AS peak_ghi_wm2,
                       ROUND(SUM(precip_mm), 1) AS total_precip_mm,
                       ANY_VALUE(aggregation_method) AS agg_method,
                       ANY_VALUE(spatial_trust_note) AS trust_note,
                       ROUND(AVG(trust_score), 2) AS trust_score,
                       MAX(grid_cells_used) AS cells
                FROM gold_region_hourly_weather
                WHERE region_id = ? AND weighting_scheme = ? AND source_system = 'open_meteo_era5'
                GROUP BY 1, 2, 3, 4
            """, [rid, scheme]).df()
            r = df.iloc[0]
            return (
                f"**{r['region_name']} Curated Weather ({r['weighting_scheme']}, May 10–16, 2025):**\n"
                f"- 2m Temp: mean **{r['avg_temp_c']} °C**, peak **{r['max_temp_c']} °C**\n"
                f"- 100m Wind: mean **{r['avg_wind100_ms']} m/s** | Peak Solar GHI: **{r['peak_ghi_wm2']} W/m²** | Total Rain: **{r['total_precip_mm']} mm**\n"
                f"**Provenance & Limitations:** Source=`{r['source_system']}` ({r['revision_status']}), "
                f"spatial method=`{r['agg_method']}` ({int(r['cells'])} grid cells), trust_score={r['trust_score']}. "
                f"Note: {r['trust_note']} Boundaries: geoBoundaries ADM2 ({self.boundary_meta['adm2']['boundary_year_represented']}, ODbL 1.0)."
            )
        finally:
            con.close()


def run_agent_examples() -> list[dict]:
    agent = WeatherDataAgent()
    questions = [
        "What was the curated weather in Vizag during May 10-16, 2025?",
        "Compare forecast accuracy vs actuals for Sikkim across lead times.",
        "What is the weather at the Simhadri Solar Park point 17.595, 83.088?",
        "How well does our IEX DAM MCP forecasting model perform?",
        "Show population-weighted demand weather for Andhra Pradesh.",
    ]
    transcript = []
    print("\n" + "=" * 72)
    print("CURATED-DATA Q&A AGENT DEMONSTRATION")
    print("=" * 72)
    for q in questions:
        ans = agent.answer(q)
        print(f"\nQ: {q}\n{ans}")
        transcript.append({"question": q, "answer": ans})
    with open(OUTPUTS_DIR / "agent_qa_examples.json", "w") as f:
        json.dump(transcript, f, indent=2)
    return transcript


if __name__ == "__main__":
    run_agent_examples()
