"""IEX Day-Ahead Market (DAM) MCP Forecasting Module + Analytical Visualizations.

Forecasts hourly Indian Energy Exchange (IEX) DAM Market Clearing Price (MCP in Rs/MWh)
using curated weather features from Vizag (Visakhapatnam), Sikkim, and Delhi + calendar
and D-1 market lag features (strictly respecting D-1 10:00 IST bidding gate closure).

Evaluates 5 techniques on the 7-day study window (2025-05-10 to 2025-05-16):
1. Persistence Baseline: MCP(t - 24h)
2. Residual Ridge Regression: predicts delta_MCP = MCP(t) - MCP(t-24h) from day-over-day
   weather & calendar deltas (prevents level-extrapolation bias during heatwave ramps)
3. Direct Random Forest Regressor (level model)
4. Residual Gradient Boosting Regressor (delta model with L2 regularization)
5. Ensemble Blend (50% Residual Ridge + 50% Residual GBR)

Compares Operational As-Of Forecast Weather (D-1 00Z ECMWF IFS) vs Oracle ERA5 Actuals
to quantify the exact Rs/MWh impact of weather forecast error on electricity price forecasting.
"""

import duckdb
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from sklearn.ensemble import GradientBoostingRegressor, RandomForestRegressor
from sklearn.linear_model import RidgeCV
from sklearn.metrics import mean_absolute_error, root_mean_squared_error
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from config import BRONZE_DIR, DB_PATH, OUTPUTS_DIR, STUDY_END_DATE, STUDY_START_DATE


def _build_weather_features(con: duckdb.DuckDBPyConnection, use_forecast_for_test: bool = True) -> pd.DataFrame:
    """Assemble hourly weather features for Vizag, Sikkim, and Delhi from 2025-04-20 to 2025-05-16."""
    hist_path = sorted((BRONZE_DIR / "era5_reanalysis").glob("era5_mcp_train_*.parquet"))[0]
    hist = pd.read_parquet(hist_path)
    hist["valid_time_utc"] = pd.to_datetime(hist["time"], utc=True)
    hist_wide = hist.pivot_table(
        index="valid_time_utc",
        columns="focus_region",
        values=["temperature_2m", "relative_humidity_2m", "wind_speed_100m", "shortwave_radiation", "cloud_cover"],
    )
    hist_wide.columns = [f"{v}_{r.lower()}" for v, r in hist_wide.columns]
    hist_wide = hist_wide.reset_index()
    hist_wide = hist_wide.rename(
        columns={
            c: c.replace("temperature_2m", "temp")
            .replace("relative_humidity_2m", "rh")
            .replace("wind_speed_100m", "wind100")
            .replace("shortwave_radiation", "ghi")
            .replace("cloud_cover", "cloud")
            .replace("visakhapatnam", "vizag")
            for c in hist_wide.columns
        }
    )

    region_map = {
        "ANDHRA_PRADESH__VISAKHAPATNAM": "vizag",
        "SIKKIM": "sikkim",
        "DELHI": "delhi",
    }
    if use_forecast_for_test:
        study_df = con.execute("""
            SELECT region_id, valid_time_utc,
                   fc_temp_2m_c AS temp,
                   fc_wind_100m_ms AS wind100,
                   fc_ghi_wm2 AS ghi,
                   fc_cloud_cover_pct AS cloud
            FROM gold_forecast_vs_actual
            WHERE region_id IN ('ANDHRA_PRADESH__VISAKHAPATNAM', 'SIKKIM', 'DELHI')
              AND lead_time_hours BETWEEN 24 AND 47
        """).df()
        rh_df = con.execute("""
            SELECT w.region_id, f.valid_time_utc, SUM(w.weight * f.rh_2m_pct) AS rh
            FROM dim_spatial_weights w
            JOIN silver_grid_forecasts f ON w.grid_id = f.grid_id
            WHERE w.region_id IN ('ANDHRA_PRADESH__VISAKHAPATNAM', 'SIKKIM', 'DELHI')
              AND f.lead_time_hours BETWEEN 24 AND 47
            GROUP BY 1, 2
        """).df()
        study_df = study_df.merge(rh_df, on=["region_id", "valid_time_utc"], how="left")
    else:
        study_df = con.execute("""
            SELECT region_id, valid_time_utc,
                   temp_2m_c AS temp,
                   rh_2m_pct AS rh,
                   wind_speed_100m_ms AS wind100,
                   ghi_wm2 AS ghi,
                   cloud_cover_pct AS cloud
            FROM gold_region_hourly_weather
            WHERE region_id IN ('ANDHRA_PRADESH__VISAKHAPATNAM', 'SIKKIM', 'DELHI')
              AND weighting_scheme = 'area_weighted'
              AND source_system = 'open_meteo_era5'
        """).df()

    study_df["valid_time_utc"] = pd.to_datetime(study_df["valid_time_utc"], utc=True)
    study_df["rshort"] = study_df["region_id"].map(region_map)
    study_wide = study_df.pivot_table(
        index="valid_time_utc", columns="rshort", values=["temp", "rh", "wind100", "ghi", "cloud"]
    )
    study_wide.columns = [f"{v}_{r}" for v, r in study_wide.columns]
    study_wide = study_wide.reset_index()

    full_wx = pd.concat([hist_wide, study_wide], ignore_index=True).drop_duplicates("valid_time_utc").sort_values("valid_time_utc")
    # Align hourly UTC (:00Z) weather to IST hourly blocks (:30Z, since IST = UTC+05:30)
    full_wx = (
        full_wx.set_index("valid_time_utc")
        .resample("30min")
        .interpolate(method="time")
        .reset_index()
    )

    for r in ["vizag", "sikkim", "delhi"]:
        full_wx[f"cdd_{r}"] = np.maximum(0.0, full_wx[f"temp_{r}"] - 24.0)
        full_wx[f"wind_pow_{r}"] = np.clip(full_wx[f"wind100_{r}"], 0.0, 25.0) ** 3
        # Day-over-day weather deltas (48 half-hour steps = 24h)
        full_wx[f"d_temp_{r}_24h"] = full_wx[f"temp_{r}"] - full_wx[f"temp_{r}"].shift(48)
        full_wx[f"d_ghi_{r}_24h"] = full_wx[f"ghi_{r}"] - full_wx[f"ghi_{r}"].shift(48)
        full_wx[f"d_wind100_{r}_24h"] = full_wx[f"wind100_{r}"] - full_wx[f"wind100_{r}"].shift(48)

    full_wx["mean_cdd_3reg"] = full_wx[["cdd_vizag", "cdd_sikkim", "cdd_delhi"]].mean(axis=1)
    full_wx["mean_ghi_3reg"] = full_wx[["ghi_vizag", "ghi_sikkim", "ghi_delhi"]].mean(axis=1)
    return full_wx


def _pred_col(model_name: str) -> str:
    """'Persistence (t-24h)' -> 'pred_persistence_t_24h' (column naming used in the CSV outputs)."""
    return "pred_" + (
        model_name.lower()
        .replace(" ", "_")
        .replace("(", "")
        .replace(")", "")
        .replace("+", "and")
        .replace("-", "_")
    )


def _persist_to_warehouse(preds: pd.DataFrame, metrics: pd.DataFrame, importances: pd.DataFrame) -> None:
    """Store test-window predictions (both weather regimes), metrics and GBR importances as Gold tables.

    The web API (src/api.py) serves the MCP tab from these tables instead of the CSV outputs.
    """
    con = duckdb.connect(str(DB_PATH))
    try:
        for table, df in (
            ("gold_mcp_predictions", preds),
            ("gold_mcp_model_metrics", metrics),
            ("gold_mcp_feature_importance", importances),
        ):
            con.register("tmp_mcp_df", df)
            con.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT * FROM tmp_mcp_df")
            con.unregister("tmp_mcp_df")
    finally:
        con.close()
    print("[Warehouse] Stored MCP predictions, metrics and feature importances in gold_mcp_* tables.")


def run_mcp_forecasting() -> dict:
    """Train, evaluate, and save MCP forecasting results under Operational vs Oracle weather."""
    OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(DB_PATH), read_only=True)
    iex = con.execute("SELECT * FROM silver_iex_hourly_mcp ORDER BY valid_time_utc").df()
    iex["valid_time_utc"] = pd.to_datetime(iex["valid_time_utc"], utc=True)
    iex["valid_time_ist"] = pd.to_datetime(iex["valid_time_ist"])

    iex["hour_ist"] = iex["valid_time_ist"].dt.hour
    iex["dow"] = iex["valid_time_ist"].dt.dayofweek
    iex["is_weekend"] = (iex["dow"] >= 5).astype(int)
    iex["d_weekend_24h"] = iex["is_weekend"] - iex["is_weekend"].shift(24)
    iex["hour_sin"] = np.sin(2 * np.pi * iex["hour_ist"] / 24.0)
    iex["hour_cos"] = np.cos(2 * np.pi * iex["hour_ist"] / 24.0)
    iex["is_evening_peak"] = iex["hour_ist"].between(18, 22).astype(int)
    iex["is_solar_window"] = iex["hour_ist"].between(9, 15).astype(int)

    iex["mcp_lag_24h"] = iex["mcp_rs_mwh"].shift(24)
    iex["mcp_lag_48h"] = iex["mcp_rs_mwh"].shift(48)
    iex["mcp_lag_168h"] = iex["mcp_rs_mwh"].shift(168)
    iex["mcp_diff_24_48"] = iex["mcp_lag_24h"] - iex["mcp_lag_48h"]
    iex["mcp_diff_24_168"] = iex["mcp_lag_24h"] - iex["mcp_lag_168h"]
    iex["mcv_lag_24h"] = iex["mcv_gw"].shift(24)
    iex["ds_ratio_lag_24h"] = iex["demand_supply_ratio"].shift(24)

    wx_oper = _build_weather_features(con, use_forecast_for_test=True)
    wx_oracle = _build_weather_features(con, use_forecast_for_test=False)

    level_features = [
        "hour_sin", "hour_cos", "is_weekend", "is_evening_peak", "is_solar_window",
        "mcp_lag_24h", "mcp_lag_48h", "mcp_lag_168h", "mcv_lag_24h", "ds_ratio_lag_24h",
        "temp_delhi", "temp_vizag", "temp_sikkim", "cdd_delhi", "cdd_vizag",
        "ghi_delhi", "ghi_vizag", "wind_pow_vizag", "cloud_vizag", "cloud_delhi",
    ]
    resid_features = [
        "hour_sin", "hour_cos", "is_weekend", "d_weekend_24h", "is_evening_peak", "is_solar_window",
        "mcp_diff_24_48", "mcp_diff_24_168", "ds_ratio_lag_24h",
        "d_temp_delhi_24h", "d_temp_vizag_24h", "d_temp_sikkim_24h",
        "d_ghi_delhi_24h", "d_ghi_vizag_24h", "d_wind100_vizag_24h",
        "cdd_delhi", "cdd_vizag", "cloud_vizag", "cloud_delhi",
    ]

    all_metrics = []
    oper_preds_df = None
    feat_imp_df = None
    regime_preds = []        # per-regime test predictions, persisted to the warehouse for the API
    regime_importances = []

    for regime_name, wx_df in [
        ("Operational (D-1 ECMWF Forecast)", wx_oper),
        ("Oracle (ERA5 Actual Weather)", wx_oracle),
    ]:
        all_req = list(set(level_features + resid_features + ["mcp_rs_mwh", "mcp_lag_24h"]))
        data = iex.merge(wx_df, on="valid_time_utc", how="inner").dropna(subset=all_req).copy()
        test_start = pd.Timestamp(f"{STUDY_START_DATE} 00:00:00", tz="UTC")
        test_end = pd.Timestamp(f"{STUDY_END_DATE} 23:00:00", tz="UTC")
        train = data[data["valid_time_utc"] < test_start].copy()
        test = data[(data["valid_time_utc"] >= test_start) & (data["valid_time_utc"] <= test_end)].copy()

        y_tr = train["mcp_rs_mwh"].values
        y_te = test["mcp_rs_mwh"].values
        y_tr_delta = y_tr - train["mcp_lag_24h"].values
        base_te = test["mcp_lag_24h"].values

        preds = {}
        # 1. Persistence Baseline
        preds["Persistence (t-24h)"] = base_te

        # 2. Residual Ridge Regression (strong regularization on delta over t-24h)
        ridge = make_pipeline(StandardScaler(), RidgeCV(alphas=np.logspace(1, 4, 30)))
        ridge.fit(train[resid_features], y_tr_delta)
        preds["Residual Ridge"] = np.clip(base_te + ridge.predict(test[resid_features]), 0.0, 10000.0)

        # 3. Direct Random Forest (level model)
        rf = RandomForestRegressor(n_estimators=250, max_depth=8, min_samples_leaf=4, random_state=42)
        rf.fit(train[level_features], y_tr)
        preds["Random Forest (Level)"] = np.clip(rf.predict(test[level_features]), 0.0, 10000.0)

        # 4. Residual Gradient Boosting (delta model)
        gbr = GradientBoostingRegressor(
            n_estimators=100, max_depth=2, learning_rate=0.04, subsample=0.8, min_samples_leaf=8, random_state=42
        )
        gbr.fit(train[resid_features], y_tr_delta)
        preds["Residual Gradient Boosting"] = np.clip(base_te + gbr.predict(test[resid_features]), 0.0, 10000.0)

        # 5. Ensemble (50% Residual Ridge + 50% Residual GBR)
        preds["Ensemble (Res-Ridge + Res-GBR)"] = 0.5 * preds["Residual Ridge"] + 0.5 * preds["Residual Gradient Boosting"]

        for mname, yhat in preds.items():
            mae = float(mean_absolute_error(y_te, yhat))
            rmse = float(root_mean_squared_error(y_te, yhat))
            mape = float(np.mean(np.abs((y_te - yhat) / np.maximum(y_te, 100.0))) * 100.0)
            peak_mask = test["is_evening_peak"].values == 1
            peak_mae = float(mean_absolute_error(y_te[peak_mask], yhat[peak_mask]))
            all_metrics.append(
                {
                    "weather_regime": regime_name,
                    "model": mname,
                    "train_hours": len(train),
                    "test_hours": len(test),
                    "mae_rs_mwh": round(mae, 1),
                    "rmse_rs_mwh": round(rmse, 1),
                    "mape_pct": round(mape, 2),
                    "evening_peak_mae_rs_mwh": round(peak_mae, 1),
                }
            )

        regime_df = test[
            ["valid_time_utc", "valid_time_ist", "hour_ist", "is_evening_peak", "mcp_rs_mwh",
             "temp_delhi", "temp_vizag", "cdd_delhi", "cdd_vizag", "ghi_vizag"]
        ].copy()
        for mname, yhat in preds.items():
            regime_df[_pred_col(mname)] = np.round(yhat, 2)
        regime_df.insert(0, "weather_regime", regime_name)
        regime_preds.append(regime_df)
        regime_importances.append(
            pd.DataFrame({"weather_regime": regime_name, "feature": resid_features, "importance": gbr.feature_importances_})
        )

        if regime_name.startswith("Operational"):
            oper_preds_df = test[["valid_time_utc", "valid_time_ist", "hour_ist", "mcp_rs_mwh", "temp_delhi", "ghi_vizag"]].copy()
            for mname, yhat in preds.items():
                oper_preds_df[_pred_col(mname)] = np.round(yhat, 2)
            feat_imp_df = (
                pd.DataFrame({"feature": resid_features, "importance": gbr.feature_importances_})
                .sort_values("importance", ascending=False)
                .reset_index(drop=True)
            )

    metrics_df = pd.DataFrame(all_metrics)
    metrics_df.to_csv(OUTPUTS_DIR / "mcp_model_comparison.csv", index=False)
    feat_imp_df.to_csv(OUTPUTS_DIR / "mcp_feature_importance.csv", index=False)
    oper_preds_df.to_csv(OUTPUTS_DIR / "mcp_test_predictions.csv", index=False)

    print("\n=== IEX DAM MCP Forecasting Results (2025-05-10 to 2025-05-16, Rs/MWh) ===")
    print(metrics_df.to_string(index=False))
    print("\nTop 8 Drivers of Day-over-Day MCP Change (Residual Gradient Boosting):")
    print(feat_imp_df.head(8).to_string(index=False))

    _generate_charts(con, oper_preds_df, feat_imp_df)
    con.close()
    _persist_to_warehouse(
        pd.concat(regime_preds, ignore_index=True),
        metrics_df,
        pd.concat(regime_importances, ignore_index=True),
    )
    return {
        "metrics": all_metrics,
        "top_features": feat_imp_df.head(10).to_dict(orient="records"),
    }


def _generate_charts(con: duckdb.DuckDBPyConnection, oper_preds: pd.DataFrame, feat_imp: pd.DataFrame) -> None:
    plt.rcParams.update({"font.size": 10, "axes.spines.top": False, "axes.spines.right": False})

    fc_err = con.execute("""
        SELECT region_name, lead_bucket,
               AVG(abs_err_temp_2m_c) AS mae_temp,
               AVG(abs_err_wind_100m_ms) AS mae_wind100,
               AVG(abs_err_ghi_wm2) AS mae_ghi
        FROM gold_forecast_vs_actual
        WHERE region_id IN ('ANDHRA_PRADESH__VISAKHAPATNAM', 'SIKKIM', 'DELHI')
        GROUP BY 1, 2
        ORDER BY 1, 2
    """).df()
    buckets = ["Day 0 (0-23h)", "Day 1 (24-47h)", "Day 2 (48-71h)", "Day 3 (72-95h)"]
    colors = {"Visakhapatnam": "#0B6E4F", "Sikkim": "#2A6F97", "Delhi": "#D95D39"}

    fig, axes = plt.subplots(1, 3, figsize=(13.5, 4.2), dpi=160)
    for ax, (col, title, ylabel) in zip(
        axes,
        [
            ("mae_temp", "2m Temperature MAE", "MAE (°C)"),
            ("mae_wind100", "100m Wind Speed MAE", "MAE (m/s)"),
            ("mae_ghi", "Solar GHI MAE", "MAE (W/m²)"),
        ],
    ):
        for reg in ["Visakhapatnam", "Sikkim", "Delhi"]:
            sub = fc_err[fc_err["region_name"] == reg].set_index("lead_bucket").reindex(buckets)
            ax.plot(range(len(buckets)), sub[col], marker="o", linewidth=2.2, label=reg, color=colors[reg])
        ax.set_xticks(range(len(buckets)))
        ax.set_xticklabels(["Day 0", "Day 1", "Day 2", "Day 3"])
        ax.set_title(title, fontweight="bold")
        ax.set_ylabel(ylabel)
        ax.grid(alpha=0.25, linestyle="--")
    axes[0].legend(frameon=False)
    fig.suptitle("ECMWF IFS Forecast Skill vs. ERA5 Actuals (May 10–16, 2025)", fontweight="bold", y=1.02)
    plt.tight_layout()
    plt.savefig(OUTPUTS_DIR / "fig1_forecast_skill_by_lead.png", bbox_inches="tight")
    plt.close()

    wx_prof = con.execute("""
        SELECT region_name, EXTRACT(HOUR FROM valid_time_ist) AS hour_ist,
               AVG(temp_2m_c) AS avg_temp, AVG(ghi_wm2) AS avg_ghi, AVG(wind_speed_100m_ms) AS avg_wind100
        FROM gold_region_hourly_weather
        WHERE region_id IN ('ANDHRA_PRADESH__VISAKHAPATNAM', 'SIKKIM', 'DELHI')
          AND weighting_scheme = 'area_weighted' AND source_system = 'open_meteo_era5'
        GROUP BY 1, 2 ORDER BY 1, 2
    """).df()
    fig, axes = plt.subplots(1, 3, figsize=(13.5, 4.2), dpi=160)
    for ax, (col, title, ylabel) in zip(
        axes,
        [
            ("avg_temp", "Mean Diurnal 2m Temperature", "Temperature (°C)"),
            ("avg_ghi", "Mean Diurnal Solar GHI", "GHI (W/m²)"),
            ("avg_wind100", "Mean Diurnal 100m Wind Speed", "Wind Speed (m/s)"),
        ],
    ):
        for reg in ["Visakhapatnam", "Sikkim", "Delhi"]:
            sub = wx_prof[wx_prof["region_name"] == reg]
            ax.plot(sub["hour_ist"], sub[col], linewidth=2.2, label=reg, color=colors[reg])
        ax.set_xlabel("Hour of Day (IST)")
        ax.set_title(title, fontweight="bold")
        ax.set_ylabel(ylabel)
        ax.set_xticks([0, 6, 12, 18, 23])
        ax.grid(alpha=0.25, linestyle="--")
    axes[0].legend(frameon=False)
    fig.suptitle("Curated Gold Hourly Weather Profiles: Coastal Vizag vs. Hilly Sikkim vs. Urban Delhi", fontweight="bold", y=1.02)
    plt.tight_layout()
    plt.savefig(OUTPUTS_DIR / "fig2_regional_weather_profiles.png", bbox_inches="tight")
    plt.close()

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 4.5), gridspec_kw={"width_ratios": [1.8, 1.0]}, dpi=160)
    t_ist = pd.to_datetime(oper_preds["valid_time_ist"])
    ax1.plot(t_ist, oper_preds["mcp_rs_mwh"], label="Actual IEX DAM MCP", color="#1D3557", linewidth=2.0)
    ax1.plot(t_ist, oper_preds["pred_ensemble_res_ridge_and_res_gbr"], label="Ensemble (Res-Ridge + Res-GBR)", color="#E63946", linewidth=1.8, linestyle="--")
    ax1.plot(t_ist, oper_preds["pred_persistence_t_24h"], label="Persistence (t-24h)", color="#8D99AE", linewidth=1.2, alpha=0.8)
    ax1.set_title("IEX DAM Hourly MCP: Actual vs. Operational Forecast (May 10–16, 2025)", fontweight="bold")
    ax1.set_ylabel("MCP (Rs / MWh)")
    ax1.tick_params(axis="x", rotation=25)
    ax1.legend(frameon=False, loc="upper left")
    ax1.grid(alpha=0.25, linestyle="--")

    top8 = feat_imp.head(8).iloc[::-1]
    ax2.barh(top8["feature"], top8["importance"], color="#2A6F97")
    ax2.set_title("Top 8 Drivers of ΔMCP (Residual GBR)", fontweight="bold")
    ax2.set_xlabel("Relative Feature Importance")
    ax2.grid(axis="x", alpha=0.25, linestyle="--")

    plt.tight_layout()
    plt.savefig(OUTPUTS_DIR / "fig3_mcp_forecast_vs_actual.png", bbox_inches="tight")
    plt.close()
    print("[Charts] Saved 3 diagnostic charts to outputs/.")


if __name__ == "__main__":
    run_mcp_forecasting()
