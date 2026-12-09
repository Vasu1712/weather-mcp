"""Typed, read-only tools for the Q&A agent (src/agent.py).

Each tool calls the same weather_service functions that power the map endpoints (the LLM never writes
SQL) and returns one compact envelope:

    {"metrics": {...}, "provenance": {...}, "dq_flags": [{"code", "severity", "label", "detail"}]}

or {"error": {"type", "message"}} when a request is outside the warehouse (region, dates, coordinates).
Metrics are summaries (mean / min / max, daily rows, error stats), never full hourly series, so tool
results stay small enough for a local model's context window.
"""

from __future__ import annotations

import inspect
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

import weather_service as svc

STUDY_START = date(2025, 5, 10)
STUDY_END = date(2025, 5, 16)
SCOPE_TEXT = "Andhra Pradesh (including Visakhapatnam/Vizag), Sikkim and NCT of Delhi, 10-16 May 2025 (IST)"

VARIABLES: dict[str, dict] = {
    "temp_2m_c": {"label": "2 m temperature", "unit": "°C", "nd": 2},
    "ghi_wm2": {"label": "solar GHI", "unit": "W/m²", "nd": 1},
    "wind_100m_ms": {"label": "100 m wind speed", "unit": "m/s", "nd": 2},
    "precip_mm_hr": {"label": "precipitation", "unit": "mm/h", "nd": 2},
}
_VARIABLE_ALIASES = {
    "temp": "temp_2m_c", "temperature": "temp_2m_c", "t2m": "temp_2m_c", "heat": "temp_2m_c",
    "ghi": "ghi_wm2", "solar": "ghi_wm2", "irradiance": "ghi_wm2", "radiation": "ghi_wm2", "sun": "ghi_wm2",
    "wind": "wind_100m_ms", "wind100": "wind_100m_ms", "wind speed": "wind_100m_ms",
    "rain": "precip_mm_hr", "rainfall": "precip_mm_hr", "precip": "precip_mm_hr", "precipitation": "precip_mm_hr",
}
_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


# ---------------------------------------------------------------------------------------------
# Region resolver (deterministic: informal names -> warehouse region_id)
# ---------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ResolvedRegion:
    region_id: str
    name: str
    level: str
    state_name: str
    matched: str
    note: str | None = None


# informal name -> (region_id, note). Cities map to the ADM2 district that contains them (2021 boundaries).
_ALIASES: dict[str, tuple[str, str | None]] = {
    "vizag": ("ANDHRA_PRADESH__VISAKHAPATNAM", None),
    "visakhapatnam": ("ANDHRA_PRADESH__VISAKHAPATNAM", None),
    "vishakhapatnam": ("ANDHRA_PRADESH__VISAKHAPATNAM", None),
    "visakha": ("ANDHRA_PRADESH__VISAKHAPATNAM", None),
    "waltair": ("ANDHRA_PRADESH__VISAKHAPATNAM", None),
    "ap": ("ANDHRA_PRADESH", None),
    "andhra": ("ANDHRA_PRADESH", None),
    "andhra pradesh": ("ANDHRA_PRADESH", None),
    "delhi": ("DELHI", "NCT of Delhi (state level)"),
    "nct": ("DELHI", "NCT of Delhi (state level)"),
    "nct of delhi": ("DELHI", "NCT of Delhi (state level)"),
    "new delhi": ("DELHI__NEW_DELHI", None),
    "central delhi": ("DELHI__CENTRAL", None),
    "east delhi": ("DELHI__EAST", None),
    "north delhi": ("DELHI__NORTH", None),
    "north east delhi": ("DELHI__NORTH_EAST", None),
    "north west delhi": ("DELHI__NORTH_WEST", None),
    "south delhi": ("DELHI__SOUTH", None),
    "south east delhi": ("DELHI__SOUTH_EAST", None),
    "south west delhi": ("DELHI__SOUTH_WEST", None),
    "west delhi": ("DELHI__WEST", None),
    "shahdara": ("DELHI__SHAHDARA", None),
    "connaught place": ("DELHI__NEW_DELHI", "Connaught Place lies in New Delhi district"),
    "sikkim": ("SIKKIM", None),
    "gangtok": ("SIKKIM__EAST_DISTRICT", "Gangtok lies in East District, Sikkim"),
    "east sikkim": ("SIKKIM__EAST_DISTRICT", None),
    "namchi": ("SIKKIM__SOUTH_DISTRICT", "Namchi lies in South District, Sikkim"),
    "south sikkim": ("SIKKIM__SOUTH_DISTRICT", None),
    "gyalshing": ("SIKKIM__WEST_DISTRICT", "Gyalshing lies in West District, Sikkim"),
    "geyzing": ("SIKKIM__WEST_DISTRICT", "Geyzing lies in West District, Sikkim"),
    "pelling": ("SIKKIM__WEST_DISTRICT", "Pelling lies in West District, Sikkim"),
    "west sikkim": ("SIKKIM__WEST_DISTRICT", None),
    "mangan": ("SIKKIM__NORTH_DISTRICT", "Mangan lies in North District, Sikkim"),
    "lachung": ("SIKKIM__NORTH_DISTRICT", "Lachung lies in North District, Sikkim"),
    "north sikkim": ("SIKKIM__NORTH_DISTRICT", None),
    "vijayawada": ("ANDHRA_PRADESH__KRISHNA", "Vijayawada lies in Krishna district"),
    "machilipatnam": ("ANDHRA_PRADESH__KRISHNA", "Machilipatnam lies in Krishna district"),
    "tirupati": ("ANDHRA_PRADESH__CHITTOOR", "Tirupati lies in Chittoor district"),
    "nellore": ("ANDHRA_PRADESH__SRI_POTTI_SRIRAMULU_NELLORE", None),
    "kakinada": ("ANDHRA_PRADESH__EAST_GODAVARI", "Kakinada lies in East Godavari district"),
    "rajahmundry": ("ANDHRA_PRADESH__EAST_GODAVARI", "Rajahmundry lies in East Godavari district"),
    "rajamahendravaram": ("ANDHRA_PRADESH__EAST_GODAVARI", "Rajamahendravaram lies in East Godavari district"),
    "eluru": ("ANDHRA_PRADESH__WEST_GODAVARI", "Eluru lies in West Godavari district"),
    "ongole": ("ANDHRA_PRADESH__PRAKASAM", "Ongole lies in Prakasam district"),
    "kadapa": ("ANDHRA_PRADESH__KADAPA_YSR", None),
    "cuddapah": ("ANDHRA_PRADESH__KADAPA_YSR", None),
    "anantapuram": ("ANDHRA_PRADESH__ANANTAPUR", None),
    "np kunta": ("ANDHRA_PRADESH__ANANTAPUR", "NP Kunta solar park lies in Anantapur district"),
    "simhadri": ("ANDHRA_PRADESH__VISAKHAPATNAM", "Simhadri lies in Visakhapatnam district"),
}

# Places a user might ask about that the warehouse does not cover (answered with a clean refusal).
OUT_OF_SCOPE_PLACES = [
    "mumbai", "bombay", "chennai", "madras", "kolkata", "calcutta", "bengaluru", "bangalore", "hyderabad",
    "pune", "ahmedabad", "surat", "jaipur", "lucknow", "kanpur", "nagpur", "indore", "bhopal", "patna",
    "bhubaneswar", "kochi", "cochin", "thiruvananthapuram", "goa", "shimla", "srinagar", "chandigarh",
    "guwahati", "ranchi", "raipur", "dehradun", "darjeeling", "kathmandu", "dhaka", "colombo",
    "gurugram", "gurgaon", "noida", "ghaziabad", "faridabad",
    "maharashtra", "tamil nadu", "karnataka", "kerala", "gujarat", "rajasthan", "telangana", "odisha",
    "orissa", "west bengal", "bihar", "uttar pradesh", "madhya pradesh", "punjab", "haryana", "assam",
    "jharkhand", "chhattisgarh", "uttarakhand", "himachal", "kashmir", "meghalaya", "nepal", "bhutan",
    "bangladesh", "london", "new york", "dubai", "singapore", "tokyo",
]


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text.lower())).strip()


def _alias_table() -> dict[str, tuple[str, str | None]]:
    """Aliases plus every warehouse district/state name (normalised)."""
    table = dict(_ALIASES)
    for rid, region in svc._geo().regions.items():
        name = _norm(region.name)
        if region.state_name == "Delhi" and region.level == "district":
            name = f"{name} delhi" if name != "new delhi" else name  # "North" alone is ambiguous
        elif region.state_name == "Sikkim" and region.level == "district":
            table.setdefault(_norm(region.name), (rid, None))  # "east district"
            name = f"{name.replace(' district', '')} sikkim"
        table.setdefault(name, (rid, None))
        table.setdefault(_norm(rid), (rid, None))
    return table


def _to_resolved(rid: str, matched: str, note: str | None) -> ResolvedRegion:
    r = svc._geo().regions[rid]
    return ResolvedRegion(rid, r.name, r.level, r.state_name, matched, note)


def find_regions_in_text(text: str) -> list[ResolvedRegion]:
    """All in-scope regions named in free text, longest match first; a state named only as the qualifier
    of one of its districts ("Gangtok, Sikkim") is dropped."""
    t = f" {_norm(text)} "
    hits: list[tuple[int, int, str, str, str | None]] = []
    for alias, (rid, note) in _alias_table().items():
        for m in re.finditer(rf"(?<= ){re.escape(alias)}(?= )", t):
            hits.append((m.start(), m.end(), alias, rid, note))
    hits.sort(key=lambda h: (-(h[1] - h[0]), h[0]))
    taken: list[tuple[int, int]] = []
    found: dict[str, ResolvedRegion] = {}
    for s, e, alias, rid, note in hits:
        if any(s < te and e > ts for ts, te in taken):
            continue
        taken.append((s, e))
        found.setdefault(rid, _to_resolved(rid, alias, note))
    regions = list(found.values())
    district_states = {r.state_name for r in regions if r.level == "district"}
    return [r for r in regions if not (r.level == "state" and r.name in district_states)]


def resolve_region(name: str | None) -> ResolvedRegion | None:
    """Resolve one region from an informal name or a region_id ("Vizag", "AP", "SIKKIM__EAST_DISTRICT")."""
    if not name:
        return None
    rid = name.strip().upper().replace(" ", "_")
    if rid in svc._geo().regions:
        return _to_resolved(rid, name, None)
    hits = find_regions_in_text(name)
    return hits[0] if hits else None


def out_of_scope_places(text: str) -> list[str]:
    t = f" {_norm(text)} "
    return [p for p in OUT_OF_SCOPE_PLACES if f" {p} " in t]


def resolve_variable(value: str | None) -> str:
    if not value:
        return "temp_2m_c"
    v = value.strip().lower()
    if v in VARIABLES:
        return v
    for alias, key in sorted(_VARIABLE_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if alias in v:
            return key
    return "temp_2m_c"


# ---------------------------------------------------------------------------------------------
# Window handling: the agent works in IST calendar days inside the 7-day sample
# ---------------------------------------------------------------------------------------------
def parse_day(value: Any) -> date | None:
    if value is None:
        return None
    s = str(value).strip().lower()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return date(int(m[1]), int(m[2]), int(m[3]))
    m = re.search(r"(\d{1,2})(?:st|nd|rd|th)?\s+([a-z]{3})[a-z]*\.?(?:\s+(\d{4}))?", s) or None
    if m and m[2] in _MONTHS:
        return date(int(m[3] or 2025), _MONTHS[m[2]], int(m[1]))
    m = re.search(r"([a-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?", s)
    if m and m[1] in _MONTHS:
        return date(int(m[3] or 2025), _MONTHS[m[1]], int(m[2]))
    return None


def _window(start: Any, end: Any) -> tuple[tuple[str, str] | None, dict | None, str | None]:
    """-> ((start, end) ISO IST days, error envelope, clamp note)."""
    s = parse_day(start) or STUDY_START
    e = parse_day(end) or (parse_day(start) if start and not end else None) or STUDY_END
    if e < s:
        s, e = e, s
    if e < STUDY_START or s > STUDY_END:
        return None, _error(
            "out_of_window",
            f"Requested {s.isoformat()} to {e.isoformat()}, but the warehouse only holds {SCOPE_TEXT}.",
        ), None
    note = None
    if s < STUDY_START or e > STUDY_END:
        note = (f"Requested {s.isoformat()} to {e.isoformat()}; data exists only for 2025-05-10 to 2025-05-16, "
                "so the window was clamped.")
        s, e = max(s, STUDY_START), min(e, STUDY_END)
    return (s.isoformat(), e.isoformat()), None, note


def _window_label(win: tuple[str, str]) -> str:
    s, e = date.fromisoformat(win[0]), date.fromisoformat(win[1])
    if s == e:
        return f"{s.day} May 2025 (IST)"
    return f"{s.day}-{e.day} May 2025 (IST)"


def _as_of_arg(value: Any) -> str:
    v = str(value or "latest").strip().lower()
    if v in ("latest", "latest_known", "latest known"):
        return "latest"
    if v in ("gate_closure", "gate", "d-1", "as-of", "as_of"):
        return "gate_closure"
    try:
        svc._as_of(str(value))
        return str(value)
    except svc.ServiceError:
        return "latest"


def _error(kind: str, message: str) -> dict:
    return {"error": {"type": kind, "message": message, "scope": SCOPE_TEXT}}


# ---------------------------------------------------------------------------------------------
# Envelope builders
# ---------------------------------------------------------------------------------------------
def _r(x: float | None, nd: int) -> float | None:
    return None if x is None else round(float(x), nd)


def _stats(values: list[float], nd: int) -> dict | None:
    if not values:
        return None
    return {"mean": _r(sum(values) / len(values), nd), "min": _r(min(values), nd), "max": _r(max(values), nd)}


# Flags about the hour grid itself (5 IST-window hours before the first 00Z reanalysis hour; NULL GHI/precip at a
# run's first step). True, but irrelevant to almost every question, and they distract small models.
_AGENT_NOISE_FLAGS = {"missing_actuals", "lead0_accum_null"}


def _flags(data: dict, drop: set[str] = frozenset()) -> list[dict]:
    return [
        {"code": f["code"], "severity": f["severity"], "label": f["label"], "detail": f["detail"]}
        for f in data["provenance"]["dq_flags"]
        if f["code"] not in drop and f["code"] not in _AGENT_NOISE_FLAGS
    ]


def _weather_metrics(data: dict) -> dict:
    series = data["series"]
    out: dict[str, Any] = {"hours": len(series)}
    for key, spec in VARIABLES.items():
        nd = spec["nd"]
        act_rows = [r for r in series if r[f"act_{key}"] is not None]
        act = [r[f"act_{key}"] for r in act_rows]
        fc = [r[f"fc_{key}"] for r in series if r[f"fc_{key}"] is not None]
        entry: dict[str, Any] = {"unit": spec["unit"], "actual": _stats(act, nd), "forecast": _stats(fc, nd)}
        if act_rows:
            peak = max(act_rows, key=lambda r: r[f"act_{key}"])
            entry["actual"]["max_at_ist"] = peak["t_ist"].replace("T", " ")
        if key == "precip_mm_hr" and act:
            entry["actual"]["total_mm"] = _r(sum(act), 1)
        st = data["stats"][key]
        entry["forecast_error"] = {k: (_r(st[k], nd) if k != "n" else st[k]) for k in ("mae", "bias", "rmse", "n")}
        out[key] = entry
    days: dict[str, dict[str, list[float]]] = {}
    for r in series:
        d = days.setdefault(r["t_ist"][:10], {"t": [], "g": [], "w": [], "p": []})
        if r["act_temp_2m_c"] is not None:
            d["t"].append(r["act_temp_2m_c"])
        if r["act_ghi_wm2"] is not None:
            d["g"].append(r["act_ghi_wm2"])
        if r["act_wind_100m_ms"] is not None:
            d["w"].append(r["act_wind_100m_ms"])
        if r["act_precip_mm_hr"] is not None:
            d["p"].append(r["act_precip_mm_hr"])
    out["daily_actual_ist"] = [
        {
            "date": day,
            "temp_mean_c": _r(sum(v["t"]) / len(v["t"]), 2),
            "temp_max_c": _r(max(v["t"]), 2),
            "ghi_max_wm2": _r(max(v["g"]), 1) if v["g"] else None,
            "wind100_mean_ms": _r(sum(v["w"]) / len(v["w"]), 2) if v["w"] else None,
            "precip_total_mm": _r(sum(v["p"]), 2) if v["p"] else None,
        }
        for day, v in sorted(days.items())
        if v["t"] and day >= STUDY_START.isoformat() and day <= STUDY_END.isoformat()
    ]
    return out


def _weather_provenance(data: dict, win: tuple[str, str], note: str | None) -> dict:
    p = data["provenance"]
    runs = p["forecast_runs"]
    prov: dict[str, Any] = {
        "window": _window_label(win),
        "as_of_used": {"mode": data["as_of"]["mode"], "label": data["as_of"]["label"]},
        "source_id": p["source_id"],
        "actual_sources": [
            {"source_id": s["source_id"], "revision_rank": s["revision_rank"], "hours": s["hours"]}
            for s in p["actual_sources"]
        ],
        "revision_rank": p["revision_rank"],
        "forecast_source_id": p["forecast_source_id"],
        "forecast_runs": {
            "count": len(runs),
            "first": runs[0]["run_time_utc"] if runs else None,
            "last": runs[-1]["run_time_utc"] if runs else None,
            "late_arrivals": [r["run_time_utc"] for r in runs if r["late_arrival"]],
        },
        "lead_time_hours": p["lead_time_hours"],
        "trust_score": p["trust_score"],
    }
    if data.get("region"):
        reg = data["region"]
        prov["region"] = {"region_id": reg["region_id"], "name": reg["name"], "level": reg["level"],
                          "state": reg["state_name"]}
        prov["spatial"] = {"method": reg["aggregation_method"], "grid_cells_used": reg["grid_cells_used"],
                           "ocean_cells_masked": len(reg["masked_ocean_cells"])}
        prov["weighting_applied"] = data["weighting"]["applied"]
        prov["nearest_grid_km"] = None
    if data.get("point"):
        pt = data["point"]
        prov["point"] = {"lat": pt["lat"], "lon": pt["lon"], "in": pt["containing_region"]}
        prov["spatial"] = {"method": pt["method"], "land_mask_fallback": pt["land_mask_fallback"]}
        prov["nearest_grid_km"] = pt["nearest_grid_km"]
    if note:
        prov["window_note"] = note
    return prov


# ---------------------------------------------------------------------------------------------
# The four tools
# ---------------------------------------------------------------------------------------------
def get_region_weather(region_name: str, start: str | None = None, end: str | None = None,
                       as_of: str | None = None, weighting: str | None = None) -> dict:
    """Hourly-weather summary for a district or state: actual (ERA5) vs forecast (ECMWF) stats per variable."""
    region = resolve_region(region_name)
    if region is None:
        return _error("out_of_scope", f"'{region_name}' is not one of the curated regions ({SCOPE_TEXT}).")
    win, err, note = _window(start, end)
    if err:
        return err
    data = svc.weather_region(region.region_id, win[0], win[1], _as_of_arg(as_of),
                              "pop" if str(weighting).lower().startswith("pop") else "area")
    prov = _weather_provenance(data, win, note)
    if region.note:
        prov["resolved_from"] = f"{region.note} (resolved from \u201c{region.matched}\u201d)"
    return {"metrics": _weather_metrics(data), "provenance": prov, "dq_flags": _flags(data)}


def get_point_weather(lat: float, lon: float, start: str | None = None, end: str | None = None,
                      as_of: str | None = None) -> dict:
    """Weather summary at an arbitrary point (e.g. a solar park), interpolated from the grid."""
    try:
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError):
        return _error("no_point", "No coordinates given and no pin dropped on the map.")
    win, err, note = _window(start, end)
    if err:
        return err
    try:
        data = svc.weather_point(lat, lon, win[0], win[1], _as_of_arg(as_of))
    except svc.ServiceError as exc:
        return _error("out_of_scope", exc.detail)
    return {"metrics": _weather_metrics(data), "provenance": _weather_provenance(data, win, note),
            "dq_flags": _flags(data)}


def compare_forecast_vs_actual(region_name: str, variable: str | None = None, lead_time_hours: int | None = None,
                               start: str | None = None, end: str | None = None) -> dict:
    """ECMWF forecast skill vs ERA5 actuals for one variable, by forecast horizon (Day 0-3)."""
    region = resolve_region(region_name)
    if region is None:
        return _error("out_of_scope", f"'{region_name}' is not one of the curated regions ({SCOPE_TEXT}).")
    var = resolve_variable(variable)
    spec = VARIABLES[var]
    win, err, note = _window(start, end)
    if err:
        return err
    requested = None
    if lead_time_hours is not None and str(lead_time_hours).strip() != "":
        try:
            requested = min(max(int(float(lead_time_hours)), 0), 95) // 24 * 24
        except (TypeError, ValueError):
            requested = None
    by_lead, chosen = [], None
    for lead in (0, 24, 48, 72):
        data = svc.weather_region(region.region_id, win[0], win[1], svc.AsOf.min_lead(lead), "area")
        st = data["stats"][var]
        by_lead.append({
            "horizon": f"Day {lead // 24} (lead {lead}-{lead + 23} h)",
            "mae": _r(st["mae"], spec["nd"]), "bias": _r(st["bias"], spec["nd"]), "rmse": _r(st["rmse"], spec["nd"]),
            "hours": st["n"],
        })
        if lead == (requested if requested is not None else 24):
            chosen = data
    metrics = {"variable": var, "label": spec["label"], "unit": spec["unit"], "by_horizon": by_lead}
    if requested is not None:
        metrics["requested_horizon"] = by_lead[requested // 24]
    prov = _weather_provenance(chosen, win, note)
    prov["as_of_used"] = {
        "mode": "min_lead",
        "label": "As-Of snapshots at a fixed forecast horizon (newest run issued at least the lead time before "
                 "each hour), verified against Latest Known ERA5 actuals",
    }
    prov["verification"] = "ECMWF IFS 00 UTC runs vs ERA5 reanalysis, area-weighted"
    if region.note:
        prov["resolved_from"] = f"{region.note} (resolved from \u201c{region.matched}\u201d)"
    return {"metrics": metrics, "provenance": prov, "dq_flags": _flags(chosen, drop={"hindsight_actuals"})}


def get_mcp_forecast(start: str | None = None, end: str | None = None, as_of: str | None = None) -> dict:
    """IEX Day-Ahead Market clearing price (MCP): actual vs predicted vs persistence baseline, evening peak."""
    win, err, note = _window(start, end)
    if err:
        return err
    data = svc.mcp_forecast(win[0], win[1], _as_of_arg(as_of))
    s = data["summary"]
    if not s:
        return _error("no_data", "No MCP test hours in this window (evaluation covers 10 May 06:00 to 16 May 23:00 IST).")
    peak = [r for r in data["series"] if r["is_evening_peak"]]
    by_day: dict[str, list[dict]] = {}
    for r in peak:
        by_day.setdefault(r["t_ist"][:10], []).append(r)

    def mean(rows: list[dict], k: str) -> float | None:
        vals = [r[k] for r in rows if r[k] is not None]
        return _r(sum(vals) / len(vals), 1) if vals else None

    def model(m: dict) -> dict:
        return {"name": m["model"], "mae": m["mae"], "rmse": m["rmse"], "mape_pct": m["mape_pct"],
                "evening_peak_mae": m["evening_peak_mae"], "bias": m["bias"]}

    metrics = {
        "unit": "Rs/MWh",
        "hours": s["hours"],
        "price_cap_hours": s["price_cap_hours"],
        "model": model(s["model"]),
        "baseline": model(s["baseline"]),
        "evening_peak": {
            "hours": s["evening_peak_hours"],
            "mean_actual": mean(peak, "actual_mcp"),
            "mean_predicted": mean(peak, "predicted_mcp"),
            "mean_baseline": mean(peak, "baseline_mcp"),
            "by_day": [
                {"date": d, "actual": mean(rows, "actual_mcp"), "predicted": mean(rows, "predicted_mcp"),
                 "baseline": mean(rows, "baseline_mcp")}
                for d, rows in sorted(by_day.items())
            ],
        },
        "all_models": [{"model": m["model"], "mae": m["mae"], "rmse": m["rmse"],
                        "evening_peak_mae": m["evening_peak_mae"]} for m in data["models"]],
        "top_drivers": [{"feature": d["label"], "importance_pct": round(d["importance"] * 100, 1),
                         "is_weather": d["is_weather"]} for d in data["drivers"][:5]],
    }
    oracle = data["as_of"]["mode"] == "latest"
    prov = {
        "window": _window_label(win),
        "market": "IEX India Day-Ahead Market, all-India MCP (hourly mean of 15-min blocks)",
        "source_id": "IEX_DAM_MCP",
        "weather_source_id": "ERA5_FINAL" if oracle else "ECMWF_IFS_00Z",
        "as_of_used": {"mode": data["as_of"]["mode"], "label": data["as_of"]["label"]},
        "weather_regime": data["weather_regime"],
        "model": data["model"],
        "baseline": data["baseline"],
        "evening_peak_definition": "18:00-22:59 IST",
        "trained_on": f"{data['trained']['train_hours']} h, {data['trained']['train_window']}",
    }
    if note:
        prov["window_note"] = note
    flags = []
    if s["price_cap_hours"]:
        flags.append({"code": "price_cap", "severity": "info", "label": "Price cap",
                      "detail": f"{s['price_cap_hours']} h cleared at the Rs 10,000/MWh CERC cap; flat capped hours "
                                "favour the persistence baseline."})
    flags.append({"code": "national_price", "severity": "info", "label": "All-India price",
                  "detail": "One national MCP: weather for Vizag, Sikkim and Delhi is only a partial driver, and no "
                            "plant-outage or transmission-congestion data is used."})
    if oracle:
        flags.append({"code": "oracle_weather", "severity": "info", "label": "Hindsight weather",
                      "detail": "With Latest Known the model is fed ERA5 actual weather, which a bidder would not "
                                "have had; use the D-1 gate-closure as-of for the operational view."})
    return {"metrics": metrics, "provenance": prov, "dq_flags": flags}


TOOLS = {
    "get_region_weather": get_region_weather,
    "get_point_weather": get_point_weather,
    "compare_forecast_vs_actual": compare_forecast_vs_actual,
    "get_mcp_forecast": get_mcp_forecast,
}

_DATE_DESC = "IST calendar day, YYYY-MM-DD, within 2025-05-10..2025-05-16. Omit to use the map's date window."
_AS_OF_DESC = ("'latest' = Latest Known (everything in the warehouse now); 'gate_closure' = As-Of D-1 12:00 IST "
               "(what a day-ahead bidder knew). Omit to use the map's setting.")

TOOL_SPECS = [
    {"type": "function", "function": {
        "name": "get_region_weather",
        "description": "Summary of hourly weather for a district or state: ERA5 actuals vs the ECMWF forecast "
                       "(2 m temperature, solar GHI, 100 m wind, precipitation), daily actuals, provenance and "
                       "data-quality flags. Use for 'what was the weather / how hot / how windy' and for data "
                       "limitations of a region.",
        "parameters": {"type": "object", "properties": {
            "region_name": {"type": "string", "description": "District or state, informal names allowed: Vizag, "
                            "Visakhapatnam, AP, Andhra Pradesh, Sikkim, Gangtok, Delhi, New Delhi, ... Omit to "
                            "use the region selected on the map."},
            "start": {"type": "string", "description": _DATE_DESC},
            "end": {"type": "string", "description": _DATE_DESC},
            "as_of": {"type": "string", "enum": ["latest", "gate_closure"], "description": _AS_OF_DESC},
            "weighting": {"type": "string", "enum": ["area", "pop"],
                          "description": "States only: 'area' (supply/generation) or 'pop' (population, demand)."},
        }, "required": []},
    }},
    {"type": "function", "function": {
        "name": "get_point_weather",
        "description": "Weather summary at a latitude/longitude (e.g. a solar park or city), interpolated from the "
                       "grid, with the nearest grid distance and data-quality flags. Omit lat/lon to use the pin "
                       "dropped on the map.",
        "parameters": {"type": "object", "properties": {
            "lat": {"type": "number", "description": "Latitude, degrees north"},
            "lon": {"type": "number", "description": "Longitude, degrees east"},
            "start": {"type": "string", "description": _DATE_DESC},
            "end": {"type": "string", "description": _DATE_DESC},
            "as_of": {"type": "string", "enum": ["latest", "gate_closure"], "description": _AS_OF_DESC},
        }, "required": []},
    }},
    {"type": "function", "function": {
        "name": "compare_forecast_vs_actual",
        "description": "Forecast accuracy: ECMWF IFS 00 UTC forecast vs ERA5 actuals for one variable in a region, "
                       "as MAE / bias / RMSE at each horizon (Day 0 to Day 3). Use for 'how accurate / how good was "
                       "the forecast' questions.",
        "parameters": {"type": "object", "properties": {
            "region_name": {"type": "string", "description": "District or state (informal names allowed). Omit to "
                            "use the region selected on the map."},
            "variable": {"type": "string", "enum": list(VARIABLES), "description": "Weather variable"},
            "lead_time_hours": {"type": "integer", "description": "Forecast horizon of interest in hours (0-95), e.g. "
                                "24 for day-ahead. Optional."},
        }, "required": []},
    }},
    {"type": "function", "function": {
        "name": "get_mcp_forecast",
        "description": "All-India IEX Day-Ahead Market clearing price (MCP, Rs/MWh): actual vs model-predicted vs "
                       "persistence baseline, error metrics (incl. evening peak 18:00-22:59 IST), per-day evening "
                       "peak means and top drivers.",
        "parameters": {"type": "object", "properties": {
            "start": {"type": "string", "description": _DATE_DESC},
            "end": {"type": "string", "description": _DATE_DESC},
            "as_of": {"type": "string", "enum": ["latest", "gate_closure"],
                      "description": "'latest' = predictions made with ERA5 actual weather (oracle); "
                                     "'gate_closure' = with the D-1 ECMWF forecast (operational)."},
        }, "required": []},
    }},
]


def effective_args(name: str, args: dict | None, defaults: dict | None = None) -> dict:
    """The arguments a call really runs with: the model's own, else the UI state; unknown keys dropped."""
    fn = TOOLS.get(name)
    if fn is None:
        return dict(args or {})
    params = inspect.signature(fn).parameters
    call = {k: v for k, v in (defaults or {}).items() if k in params and v not in (None, "")}
    call.update({k: v for k, v in (args or {}).items() if k in params and v not in (None, "")})
    return call


def run_tool(name: str, args: dict | None, defaults: dict | None = None) -> dict:
    """Execute a tool by name. Missing arguments fall back to the UI state in `defaults`."""
    fn = TOOLS.get(name)
    if fn is None:
        return _error("unknown_tool", f"No tool named {name!r}; available: {', '.join(TOOLS)}")
    params = inspect.signature(fn).parameters
    call = effective_args(name, args, defaults)
    missing = [p for p, spec in params.items() if spec.default is inspect.Parameter.empty and p not in call]
    if missing:
        what = "no pin is dropped on the map and no coordinates were given" if "lat" in missing else \
            "no region was named and none is selected on the map"
        return _error("missing_argument", f"Cannot run {name}: {what}.")
    try:
        return fn(**call)
    except svc.ServiceError as exc:
        return _error("query_failed", exc.detail)


# ---------------------------------------------------------------------------------------------
# Plain-language trust notes (used by both agent modes)
# ---------------------------------------------------------------------------------------------
def explain_flag(flag: dict, is_point: bool = False) -> str | None:
    code, detail = flag["code"], flag.get("detail", "")
    nums = re.findall(r"\d[\d,]*(?:\.\d+)?", detail)
    if code == "coastal_fallback":
        if is_point:
            return ("Coastal pin: at least one surrounding grid node is over the sea, so the value is interpolated "
                    "from the nearest land nodes only (sea-surface temperature and marine winds are kept out).")
        n = nums[0] if nums else "Some"
        return (f"Coastal land-sea mask: {n} Bay of Bengal grid cell(s) were masked out and the average uses land "
                "cells only, so near-shore sea-breeze effects are smoothed.")
    if code == "complex_terrain_warning":
        span = f" (grid nodes span {nums[0]}-{nums[1]} m)" if len(nums) >= 2 else ""
        return (f"Complex terrain: each 0.25 deg (~27 km) grid cell averages steep valleys and ridges{span}, so "
                "temperatures in a valley town can differ from these values by several deg C.")
    if code == "sub_grid_warning":
        return ("Sub-grid district: it is smaller than one grid cell, so values are interpolated from the nearest "
                "grid nodes rather than measured inside the district.")
    if code == "coarse_grid":
        return "Coarse 0.50 deg (~55 km) grid: local variation, such as a single solar park, is smoothed."
    if code == "preliminary_actuals":
        return (f"Preliminary data: {nums[0] if nums else 'some'} h of actuals are ERA5T preliminary and may change "
                "when the final ERA5 release lands.")
    if code == "revised_actuals":
        return f"Revised data: {flag['label']}; Silver keeps the superseded release for audit."
    if code == "hindsight_actuals":
        return "Actuals were published after the as-of cut-off: shown for verification, not known at the time."
    if code == "late_arrival":
        return "A forecast run arrived late (out of order); runs are still selected by issue time, not arrival."
    if code == "stale_run":
        return "Some hours fall back to an older forecast run (longer lead), so errors there may be larger."
    if code == "forecast_gap":
        return "Some hours have no forecast available at the as-of cut-off."
    if code == "outside_scope":
        return "The pin is outside AP, Sikkim and Delhi; values come from the nearest boundary grid nodes."
    if code == "pop_weighting_na":
        return "Population weighting applies to states only; this district is area-weighted."
    if code == "dq_warn":
        return f"Automated DQ checks: {detail}"
    if code in ("price_cap", "national_price", "oracle_weather", "distant_cell"):
        return detail
    return None  # informational only (missing_actuals, lead0_accum_null)
