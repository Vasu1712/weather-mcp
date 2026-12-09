"""Dual-mode Q&A agent over the curated warehouse (POST /api/agent/chat).

Mode A, tool-calling LLM: a local Ollama server (preferred) or GEMINI_API_KEY / OPENAI_API_KEY, driving the
four read-only tools in agent_tools.py (max 3 tool calls per question).
Mode B, offline fallback: used automatically when no LLM is configured or a call fails. Regex/keyword intent
extraction calls the same tools and answers from fixed templates.

Both modes share the guardrails that make answers trustworthy:
  * out-of-scope places are refused before any model call; out-of-window dates get an explicit boundary note
  * the "Provenance & trust" bullet list is generated from tool results (source_id, snapshot, DQ flags), not
    written by the model, so it is always present and correct
  * every number in an LLM answer must appear in a tool result; otherwise the model gets one rewrite attempt,
    then its prose is replaced by the template answer

Configuration (environment):
  AGENT_PROVIDER   auto (default) | ollama | gemini | openai | offline
  OLLAMA_HOST      default http://localhost:11434;  OLLAMA_MODEL  default: first installed of qwen3.5:9b,
                   qwen3, qwen2.5, llama3.1, ... (any installed model otherwise)
  GEMINI_API_KEY   GEMINI_MODEL default gemini-2.5-flash (OpenAI-compatible endpoint)
  OPENAI_API_KEY   OPENAI_MODEL default gpt-4.1-mini;  OPENAI_BASE_URL default https://api.openai.com/v1
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass
from typing import Any

import requests

import agent_tools as tools
import weather_service as svc

MAX_TOOL_CALLS = 3
LLM_TIMEOUT_S = 90
TURN_DEADLINE_S = 150
DETECT_TTL_S = 15
HISTORY_TURNS = 6

SYSTEM_PROMPT = """You are the data assistant for the India Weather & IEX MCP platform, a curated weather and
electricity-price warehouse. Your job is to answer questions AND to say how far the data can be trusted.

What exists (nothing else):
- Regions: Andhra Pradesh (13 districts + Yanam; Visakhapatnam is "Vizag"), Sikkim (4 districts), NCT of Delhi
  (11 districts).
- Time: 10-16 May 2025 (IST). Hourly ERA5 reanalysis actuals (source_id ERA5_FINAL, or ERA5T_PRELIM while
  preliminary) and ten daily ECMWF IFS 00 UTC forecast runs (source_id ECMWF_IFS_00Z, issued 7-16 May, 96 h ahead).
  Variables: 2 m temperature, solar GHI, 100 m wind speed, precipitation. There is no GFS data.
- Market: the all-India IEX Day-Ahead Market clearing price (MCP, Rs/MWh), hourly, with model predictions.

Rules:
1. Zero invented numbers: every figure you state must appear in a tool result from this conversation. Do not
   estimate, convert, add up or extrapolate. If a question is about another place or another date, say plainly
   that the warehouse does not cover it.
2. Provenance: name the source_id behind your numbers and whether they are Latest Known or an As-Of snapshot.
3. Limitations: if a tool result has dq_flags, explain the most important one in plain words (for example Sikkim:
   0.25 deg grid cells average steep valleys and ridges; Vizag: ocean grid cells were masked out).
4. Format: 2-4 short sentences of plain prose. No lists, headings or bold text: the system appends a provenance
   list built from the tool results.

Use the tools (at most 3 per question; usually one is enough). Region names may be informal (Vizag, AP, Gangtok).
Arguments you omit default to the user's current map state."""


# ---------------------------------------------------------------------------------------------
# LLM backends (all spoken through a small adapter; no SDK dependency)
# ---------------------------------------------------------------------------------------------
class LLMError(Exception):
    pass


@dataclass(frozen=True)
class Backend:
    provider: str  # ollama | gemini | openai
    model: str
    base_url: str
    api_key: str | None = None

    def complete(self, messages: list[dict], tool_specs: list[dict] | None) -> dict:
        """-> {"content": str, "tool_calls": [{"id", "name", "arguments": dict}]}"""
        try:
            if self.provider == "ollama":
                return self._ollama(messages, tool_specs)
            return self._openai(messages, tool_specs)
        except requests.RequestException as exc:
            raise LLMError(f"{self.provider} request failed: {exc.__class__.__name__}") from exc
        except (KeyError, IndexError, ValueError) as exc:
            raise LLMError(f"{self.provider} returned an unexpected response ({exc})") from exc

    def _ollama(self, messages: list[dict], tool_specs: list[dict] | None) -> dict:
        wire = []
        for m in messages:
            if m["role"] == "assistant" and m.get("tool_calls"):
                wire.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": [
                    {"function": {"name": tc["name"], "arguments": tc["arguments"]}} for tc in m["tool_calls"]]})
            elif m["role"] == "tool":
                wire.append({"role": "tool", "content": m["content"], "tool_name": m["name"], "name": m["name"]})
            else:
                wire.append({"role": m["role"], "content": m["content"]})
        payload: dict[str, Any] = {"model": self.model, "messages": wire, "stream": False,
                                   "options": {"temperature": 0, "num_ctx": 8192}}
        if tool_specs:
            payload["tools"] = tool_specs
        r = requests.post(f"{self.base_url}/api/chat", json=payload, timeout=LLM_TIMEOUT_S)
        if r.status_code != 200:
            raise LLMError(f"ollama HTTP {r.status_code}: {r.text[:200]}")
        msg = r.json()["message"]
        calls = [{"id": f"call_{i}", "name": tc["function"]["name"], "arguments": _parse_args(tc["function"].get("arguments"))}
                 for i, tc in enumerate(msg.get("tool_calls") or [])]
        return {"content": _strip_think(msg.get("content") or ""), "tool_calls": calls}

    def _openai(self, messages: list[dict], tool_specs: list[dict] | None) -> dict:
        wire = []
        for m in messages:
            if m["role"] == "assistant" and m.get("tool_calls"):
                wire.append({"role": "assistant", "content": m.get("content") or "", "tool_calls": [
                    {"id": tc["id"], "type": "function",
                     "function": {"name": tc["name"], "arguments": json.dumps(tc["arguments"])}}
                    for tc in m["tool_calls"]]})
            elif m["role"] == "tool":
                wire.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
            else:
                wire.append({"role": m["role"], "content": m["content"]})
        payload: dict[str, Any] = {"model": self.model, "messages": wire, "temperature": 0}
        if tool_specs:
            payload["tools"] = tool_specs
            payload["tool_choice"] = "auto"
        r = requests.post(f"{self.base_url}/chat/completions", json=payload, timeout=LLM_TIMEOUT_S,
                          headers={"Authorization": f"Bearer {self.api_key}"})
        if r.status_code != 200:
            raise LLMError(f"{self.provider} HTTP {r.status_code}: {r.text[:200]}")
        msg = r.json()["choices"][0]["message"]
        calls = [{"id": tc.get("id") or f"call_{i}", "name": tc["function"]["name"],
                  "arguments": _parse_args(tc["function"].get("arguments"))}
                 for i, tc in enumerate(msg.get("tool_calls") or [])]
        return {"content": _strip_think(msg.get("content") or ""), "tool_calls": calls}


def _parse_args(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _strip_think(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


def _prose_only(text: str) -> str:
    """Rule 4 is plain prose, but small models still emit lists and headings: fold them into sentences."""
    out: list[str] = []
    group: list[str] | None = None
    for raw in text.splitlines():
        line = re.sub(r"\*\*|__|`", "", raw).strip()
        if not line or re.match(r"^#+\s", line):
            continue
        bullet = re.match(r"^(?:[-*\u2022]|\d+[.)])\s+(.*)$", line)
        if bullet and group is not None:
            group.append(bullet.group(1).rstrip(".;"))
            continue
        if group is not None:
            out[-1] += " " + "; ".join(group) + "."
            group = None
        line = bullet.group(1) if bullet else line
        if line.endswith(":"):
            out.append(line)
            group = []
        else:
            out.append(line if re.search(r"[.!?)]$", line) else line + ".")
    if group is not None and out:
        out[-1] += " " + "; ".join(group) + "."
    # Rule 4: at most 4 sentences (split only where a new sentence starts, not inside "27.04")
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z\"\u201c(\[])", " ".join(out).strip())
    return " ".join(sentences[:4]).strip()


_OLLAMA_PREFERENCE = ["qwen3.5:9b", "qwen3.5", "qwen3", "qwen2.5", "llama3.1", "llama3.2", "mistral-nemo",
                      "mistral", "gemma3"]
_detect_cache: dict[str, Any] = {"at": -1e9, "backend": None, "reason": ""}


def detect_backend(refresh: bool = False) -> tuple[Backend | None, str]:
    """Pick the LLM backend from the environment; cached briefly so a stopped server is noticed quickly."""
    if not refresh and time.monotonic() - _detect_cache["at"] < DETECT_TTL_S:
        return _detect_cache["backend"], _detect_cache["reason"]
    provider = os.environ.get("AGENT_PROVIDER", "auto").strip().lower()
    backend, reasons = None, []
    if provider == "offline":
        reasons.append("AGENT_PROVIDER=offline")
    if provider in ("auto", "ollama"):
        host = os.environ.get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
        if not host.startswith("http"):
            host = f"http://{host}"
        try:
            names = [m["name"] for m in requests.get(f"{host}/api/tags", timeout=0.8).json().get("models", [])]
            wanted = os.environ.get("OLLAMA_MODEL", "").strip()
            pick = None
            for pref in ([wanted] if wanted else []) + _OLLAMA_PREFERENCE:
                pick = next((n for n in names if n == pref or n.startswith(pref)), None)
                if pick:
                    break
            pick = pick or (names[0] if names and not wanted else None)
            if pick:
                backend = Backend("ollama", pick, host)
            else:
                reasons.append(f"Ollama at {host} has no usable model" + (f" ({wanted} not pulled)" if wanted else ""))
        except (requests.RequestException, ValueError):
            reasons.append(f"no Ollama server at {host}")
    if backend is None and provider in ("auto", "gemini"):
        if os.environ.get("GEMINI_API_KEY"):
            backend = Backend("gemini", os.environ.get("GEMINI_MODEL", "gemini-2.5-flash"),
                              "https://generativelanguage.googleapis.com/v1beta/openai", os.environ["GEMINI_API_KEY"])
        elif provider == "gemini":
            reasons.append("GEMINI_API_KEY not set")
    if backend is None and provider in ("auto", "openai"):
        if os.environ.get("OPENAI_API_KEY"):
            backend = Backend("openai", os.environ.get("OPENAI_MODEL", "gpt-4.1-mini"),
                              os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
                              os.environ["OPENAI_API_KEY"])
        elif provider == "openai":
            reasons.append("OPENAI_API_KEY not set")
    if backend is None and provider == "auto":
        reasons.append("no GEMINI_API_KEY / OPENAI_API_KEY")
    reason = "; ".join(reasons)
    _detect_cache.update(at=time.monotonic(), backend=backend, reason=reason)
    return backend, reason


def status() -> dict:
    backend, reason = detect_backend()
    return {
        "mode": "llm" if backend else "offline_fallback",
        "provider": backend.provider if backend else None,
        "model": backend.model if backend else None,
        "reason": None if backend else reason,
    }


# ---------------------------------------------------------------------------------------------
# Context, scope and boundary handling (shared by both modes)
# ---------------------------------------------------------------------------------------------
_RELATIVE_DATES = re.compile(
    r"\b(today|yesterday|tomorrow|tonight|right now|currently|this (?:week|month|year|morning|evening)|"
    r"last (?:week|month|year|night)|next (?:week|month))\b", re.I)
_DATE_TOKENS = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
    r"(?:\s+\d{4})?|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?"
    r"(?:,?\s+\d{4})?", re.I)


@dataclass
class Context:
    region: tools.ResolvedRegion | None
    lat: float | None
    lon: float | None
    pin_district: str | None
    start: str | None
    end: str | None
    as_of: str
    weighting: str

    def defaults(self) -> dict:
        return {"region_name": self.region.region_id if self.region else None, "lat": self.lat, "lon": self.lon,
                "start": self.start, "end": self.end, "as_of": self.as_of, "weighting": self.weighting}

    def describe(self) -> str:
        region = (f"{self.region.name} ({self.region.region_id}, {self.region.level} of {self.region.state_name})"
                  if self.region else "none")
        pin = (f"{self.lat:.4f} N, {self.lon:.4f} E" + (f" (in {self.pin_district} district)" if self.pin_district else "")
               if self.lat is not None and self.lon is not None else "none")
        snap = "Latest Known" if self.as_of == "latest" else "As-Of D-1 12:00 IST (gate closure)"
        return ("Current map state (hidden from the user; use it for 'here', 'this region', 'my pin'):\n"
                f"- selected_region: {region}\n- dropped_pin: {pin}\n"
                f"- date_window: {self.start or '2025-05-10'} to {self.end or '2025-05-16'} IST\n"
                f"- as_of: {self.as_of} ({snap})\n- weighting: {self.weighting}")


def _context(ui: dict | None) -> Context:
    ui = ui or {}
    region = tools.resolve_region(ui.get("region_id")) if ui.get("region_id") else None
    lat, lon = ui.get("lat"), ui.get("lon")
    lat = float(lat) if lat is not None else None
    lon = float(lon) if lon is not None else None
    pin_district = None
    if lat is not None and lon is not None:
        where = svc._locate(svc._geo(), lat, lon)
        pin_district = where["district_name"] if where else None
    as_of = "gate_closure" if str(ui.get("as_of") or "").lower().startswith("gate") else "latest"
    weighting = "pop" if str(ui.get("weighting") or "").lower().startswith("pop") else "area"
    return Context(region, lat, lon, pin_district, ui.get("start"), ui.get("end"), as_of, weighting)


def _message_window(message: str) -> dict:
    """In-window dates written in the question ("on 15 May") -> {"start", "end"}; they override the model's choice."""
    days = sorted({d for m in _DATE_TOKENS.finditer(message) if (d := tools.parse_day(m.group(0)))
                   and tools.STUDY_START <= d <= tools.STUDY_END})
    return {"start": days[0].isoformat(), "end": days[-1].isoformat()} if days else {}


def _boundary_notes(message: str) -> list[str]:
    notes = []
    rel = _RELATIVE_DATES.findall(message)
    outside = [m.group(0) for m in _DATE_TOKENS.finditer(message)
               if (d := tools.parse_day(m.group(0))) and not (tools.STUDY_START <= d <= tools.STUDY_END)]
    if rel or outside:
        said = ", ".join(f"“{w}”" for w in rel + outside)
        notes.append(f"Boundary: the warehouse only covers 10-16 May 2025 (IST), so {said} is outside it; the "
                     "figures below are for that sample window.")
    if re.search(r"\bgfs\b", message, re.I):
        notes.append("Note: the platform stores ECMWF IFS 00 UTC forecasts (ECMWF_IFS_00Z), not GFS, so the "
                     "forecast figures below are ECMWF.")
    return notes


def _scope_refusal(message: str, ctx: Context) -> str | None:
    """Clean refusal for places outside the warehouse (decided before any model call)."""
    outside = tools.out_of_scope_places(message)
    if not outside or tools.find_regions_in_text(message):
        return None
    places = ", ".join(p.title() for p in outside)
    when = ""
    if _RELATIVE_DATES.search(message):
        when = (f", and “{_RELATIVE_DATES.search(message).group(0)}” is outside the 10-16 May 2025 "
                "sample window")
    return (f"I can't answer that from this platform: {places} is outside its coverage ({tools.SCOPE_TEXT}){when}. "
            "I have no data there, so I won't estimate a value. You could ask, for example, "
            "“What was the temperature in Delhi on 14 May?”")


# ---------------------------------------------------------------------------------------------
# Provenance block and number grounding (deterministic, from tool results)
# ---------------------------------------------------------------------------------------------
_METHOD_LABEL = {
    "land_area_weighted_intersection": "equal-area land intersection",
    "small_district_idw_4nn": "4-nearest land-node IDW (sub-grid district)",
    "population_weighted_districts": "population-weighted districts",
    "bilinear_0.25deg": "bilinear interpolation on the 0.25 deg grid",
    "bilinear_0.50deg": "bilinear interpolation on the 0.50 deg grid",
    "land_idw_4nn": "land-only IDW from the 4 nearest land nodes",
}


def _snapshot(as_of_used: dict) -> str:
    mode = as_of_used.get("mode")
    if mode == "latest":
        return "Latest Known"
    if mode == "gate_closure":
        return "As-Of D-1 12:00 IST (gate closure, per delivery day)"
    if mode == "min_lead":
        return "As-Of snapshots at fixed forecast horizons, verified against Latest Known ERA5"
    return f"As-Of {as_of_used.get('label', '')}"


def _subject(env: dict) -> str:
    p = env.get("provenance", {})
    if "region" in p:
        r = p["region"]
        if r["level"] == "state":
            return r["name"]
        suffix = "" if r["name"].lower().endswith("district") else " district"
        return f"{r['name']}{suffix} ({r['state']})"
    if "point" in p:
        pt = p["point"]
        where = pt.get("in") or {}
        loc = f" in {where['district_name']} district" if where.get("district_name") else ""
        return f"the pin at {pt['lat']:.3f} N, {pt['lon']:.3f} E{loc}"
    return "the market"


def trust_notes(results: list[tuple[str, dict, dict]]) -> list[str]:
    bullets: list[str] = []
    for name, _args, env in results:
        if "error" in env:
            continue
        p = env["provenance"]
        if name == "get_mcp_forecast":
            bullets.append(f"**Source:** {p['source_id']} ({p['market']}); weather input {p['weather_source_id']}; "
                           f"model {p['model']} vs {p['baseline']}.")
            bullets.append(f"**Snapshot:** {_snapshot(p['as_of_used'])}.")
        else:
            actual = ", ".join(f"{s['source_id']} v{s['revision_rank']} ({s['hours']} h)"
                               for s in p["actual_sources"]) or "no reanalysis in this window"
            runs = p["forecast_runs"]
            lead = p.get("lead_time_hours") or {}
            fc = (f"{p['forecast_source_id']} ({runs['count']} runs, lead {lead.get('min')}-{lead.get('max')} h)"
                  if runs["count"] else "no forecast run available")
            bullets.append(f"**Source ({_subject(env)}):** actuals {actual}; forecasts {fc}.")
            bullets.append(f"**Snapshot:** {_snapshot(p['as_of_used'])}.")
            sp = p["spatial"]
            if "point" in p:
                bullets.append(f"**Spatial:** {_METHOD_LABEL.get(sp['method'], sp['method'])}, nearest grid node "
                               f"{p['nearest_grid_km']} km away.")
            else:
                masked = f", {sp['ocean_cells_masked']} ocean cells masked" if sp["ocean_cells_masked"] else ""
                bullets.append(f"**Spatial:** {_METHOD_LABEL.get(sp['method'], sp['method'])}, "
                               f"{sp['grid_cells_used']} grid cells{masked}.")
            ts = p["trust_score"]
            bullets.append(f"**Trust score:** actual {ts['actual']}, forecast {ts['forecast']}.")
        for flag in env["dq_flags"]:
            text = tools.explain_flag(flag, is_point="point" in p)
            if text:
                mark = "⚠️" if flag["severity"] in ("warn", "critical") else "ℹ️"
                bullets.append(f"{mark} {text}")
        for key in ("window_note", "resolved_from"):
            if p.get(key):
                bullets.append(f"ℹ️ {p[key]}")
    seen, out = set(), []
    for b in bullets:
        if b not in seen:
            seen.add(b)
            out.append(b)
    return out


_NUM = re.compile(r"(?<![\w.])[-+−]?\d[\d,]*(?:\.\d+)?(?![\w])")
_STRIP = [
    _DATE_TOKENS,
    re.compile(r"\b\d{1,2}:\d{2}\b"),                  # clock times
    re.compile(r"\bday[\s-]*\d\b", re.I),               # Day 0..3
    re.compile(r"\b\d{1,2}\s*-\s*\d{1,2}\s+may\b", re.I),  # 10-16 May
]


def _numbers(text: str) -> list[tuple[str, float, int]]:
    for rx in _STRIP:
        text = rx.sub(" ", text)
    out = []
    for m in _NUM.finditer(text):
        tok = m.group(0)
        clean = tok.replace(",", "").replace("−", "-").lstrip("+")
        try:
            val = float(clean)
        except ValueError:
            continue
        dec = len(clean.split(".")[1]) if "." in clean else 0
        out.append((tok, val, dec))
    return out


def grounding_check(prose: str, results: list[tuple[str, dict, dict]], allowed_text: str) -> dict:
    """Every figure in the prose must match a number in a tool result (or the question / scope text)."""
    known = [v for _, v, _ in _numbers(json.dumps([env for _, _, env in results]))]
    known += [v for _, v, _ in _numbers(allowed_text)]
    unverified = []
    cited = _numbers(prose)
    for tok, v, dec in cited:
        if dec == 0 and 0 <= abs(v) <= 10:  # small counts ("2 m", "3 cells") are not checked
            continue
        if 2000 <= v <= 2100 and dec == 0:  # years
            continue
        tol = 0.5 * 10 ** (-dec) + 1e-9
        if not any(abs(abs(k) - abs(v)) <= tol or abs(abs(k) * 100 - abs(v)) <= tol for k in known):
            unverified.append(tok)
    return {"checked": len(cited), "unverified": unverified}


# ---------------------------------------------------------------------------------------------
# Mode B: deterministic intent extraction + templates
# ---------------------------------------------------------------------------------------------
_MCP_WORDS = ("mcp", "market clearing", "clearing price", "iex", "day-ahead market", "dam price", "price")
_ERROR_WORDS = ("accura", "error", "mae", "rmse", "bias", "skill", "how good", "how well", "verif",
                "vs actual", "versus actual", "forecast vs", "off by")
_LIMIT_WORDS = ("limitation", "trust", "reliab", "caveat", "quality", "uncertain", "why", "issue", "problem",
                "flag", "confidence", "caution", "careful")
_PIN_WORDS = ("pin", "my location", "this location", "this point", "this spot")
_VAR_WORDS = {
    "temp_2m_c": ("temperature", "temp", "hot", "heat", "cooling", "warm", "cold"),
    "ghi_wm2": ("solar", "ghi", "irradiance", "radiation", "sunshine", "pv"),
    "wind_100m_ms": ("wind",),
    "precip_mm_hr": ("rain", "precip", "shower"),
}
_COORDS = re.compile(r"(-?\d{1,2}\.\d+)\s*°?\s*[nN]?\s*[,/ ]\s*(-?\d{1,3}\.\d+)\s*°?\s*[eE]?")


@dataclass
class Plan:
    intent: str                      # actuals | limitations | forecast_error | point | mcp | help
    variable: str | None
    calls: list[tuple[str, dict]]
    message: str | None = None       # direct answer when no tool applies


def plan_offline(message: str, ctx: Context) -> Plan:
    text = f" {message.lower()} "
    variable = next((v for v, words in _VAR_WORDS.items() if any(w in text for w in words)), None)
    days = sorted({d for m in _DATE_TOKENS.finditer(message) if (d := tools.parse_day(m.group(0)))
                   and tools.STUDY_START <= d <= tools.STUDY_END})
    window = {"start": days[0].isoformat(), "end": days[-1].isoformat()} if days else {}
    if re.search(r"\b(gate|as[- ]of|d-1|bid(?:ding)? time|day-ahead view)\b", text):
        window["as_of"] = "gate_closure"
    elif re.search(r"\blatest\b", text):
        window["as_of"] = "latest"
    if "population" in text or "pop-weighted" in text or "demand-weighted" in text:
        window["weighting"] = "pop"

    if any(w in text for w in _MCP_WORDS):
        return Plan("mcp", variable, [("get_mcp_forecast", window)])

    coords = _COORDS.search(message)
    regions = tools.find_regions_in_text(message)[:MAX_TOOL_CALLS]
    # "pin"/"my location" always mean the pin; "here" means the pin only when no region is selected
    point_words = any(w in text for w in _PIN_WORDS) or (" here" in text and ctx.lat is not None and not ctx.region)
    if any(w in text for w in _ERROR_WORDS) or ("compare" in text and "forecast" in text):
        lead = None
        if m := re.search(r"(\d{1,2})\s*(?:h|hr|hrs|hour|hours)\b", text):
            lead = int(m.group(1))
        elif m := re.search(r"\bday[\s-]*([0-3])\b", text):
            lead = int(m.group(1)) * 24
        elif re.search(r"day-ahead|d-1|next day", text):
            lead = 24
        targets = [r.matched for r in regions] or ([ctx.region.region_id] if ctx.region else [])
        if not targets and (coords or (point_words and ctx.lat is not None)):
            lat, lon = (float(coords[1]), float(coords[2])) if coords else (ctx.lat, ctx.lon)
            return Plan("forecast_error", variable, [("get_point_weather", {"lat": lat, "lon": lon, **window})])
        if not targets:
            return Plan("help", variable, [], "Which region should I check? Name one (e.g. Vizag, Sikkim, Delhi) or "
                                              "select a district or state on the map.")
        return Plan("forecast_error", variable, [
            ("compare_forecast_vs_actual", {"region_name": rid, "variable": variable or "temp_2m_c",
                                            "lead_time_hours": lead}) for rid in targets])

    intent = "limitations" if any(w in text for w in _LIMIT_WORDS) else "actuals"
    if coords:
        return Plan("point", variable, [("get_point_weather",
                                         {"lat": float(coords[1]), "lon": float(coords[2]), **window})])
    if regions:
        return Plan(intent, variable, [("get_region_weather", {"region_name": r.matched, **window}) for r in regions])
    if point_words:
        if ctx.lat is None:
            return Plan("help", variable, [], "No pin is dropped on the map yet. Switch the map to Drop pin, click a "
                                              "location (e.g. a solar park), then ask again; or give coordinates "
                                              "such as 14.03, 78.43.")
        return Plan("point", variable, [("get_point_weather", {"lat": ctx.lat, "lon": ctx.lon, **window})])
    if ctx.region:
        return Plan(intent, variable, [("get_region_weather", {"region_name": ctx.region.region_id, **window})])
    if ctx.lat is not None:
        return Plan("point", variable, [("get_point_weather", {"lat": ctx.lat, "lon": ctx.lon, **window})])
    return Plan("help", variable, [], "I can answer questions about hourly weather, forecast accuracy, data "
                                      f"limitations and the IEX day-ahead price for {tools.SCOPE_TEXT}. Name a "
                                      "region (e.g. Vizag, Sikkim, Delhi), select one on the map, or drop a pin.")


def _f(x: Any) -> str:
    if x is None:
        return "n/a"
    if isinstance(x, float):
        return f"{x:,.2f}".rstrip("0").rstrip(".") if abs(x) < 1000 else f"{x:,.1f}".rstrip("0").rstrip(".")
    return f"{x:,}"


def _signed(x: Any) -> str:
    return "n/a" if x is None else (f"+{_f(x)}" if x > 0 else _f(x))


def compose_prose(intent: str, variable: str | None, results: list[tuple[str, dict, dict]]) -> str:
    sentences: list[str] = []
    for name, _args, env in results:
        if "error" in env:
            sentences.append(f"I could not get that data: {env['error']['message']}")
            continue
        m, p = env["metrics"], env["provenance"]
        if name == "get_mcp_forecast":
            ep, mod, base = m["evening_peak"], m["model"], m["baseline"]
            sentences.append(
                f"During the evening peak (18:00-22:59 IST, {ep['hours']} h over {p['window']}) the actual MCP averaged "
                f"Rs {_f(ep['mean_actual'])}/MWh against Rs {_f(ep['mean_predicted'])}/MWh predicted by {mod['name']} "
                f"and Rs {_f(ep['mean_baseline'])}/MWh for the persistence baseline.")
            sentences.append(
                f"Evening-peak MAE was Rs {_f(mod['evening_peak_mae'])}/MWh for the model vs Rs "
                f"{_f(base['evening_peak_mae'])}/MWh for persistence; over all {m['hours']} h the MAE was Rs "
                f"{_f(mod['mae'])} vs Rs {_f(base['mae'])}.")
            if m["price_cap_hours"]:
                sentences.append(f"{m['price_cap_hours']} h cleared at the Rs 10,000/MWh price cap.")
            continue
        subject = _subject(env)
        if name == "compare_forecast_vs_actual":
            rows = m["by_horizon"]
            req = m.get("requested_horizon") or rows[1]
            sentences.append(
                f"ECMWF IFS 00 UTC {m['label']} forecasts for {subject} had an MAE of {_f(req['mae'])} {m['unit']} "
                f"(bias {_signed(req['bias'])} {m['unit']}) at {req['horizon']}, over {req['hours']} hours of {p['window']}.")
            sentences.append("By horizon the MAE was " + ", ".join(
                f"{r['horizon'].split(' (')[0]} {_f(r['mae'])}" for r in rows) + f" {m['unit']}"
                + (", growing with lead time." if all(rows[i]["mae"] <= rows[i + 1]["mae"] for i in range(3)) else "."))
            continue
        # get_region_weather / get_point_weather
        warn = [f for f in env["dq_flags"] if f["severity"] in ("warn", "critical")]
        if intent == "limitations":
            if warn:
                sentences.append(f"For {subject} the main data limitations are: "
                                 + "; ".join(f["label"].lower() for f in warn) + " (explained below).")
            else:
                sentences.append(f"For {subject} there are no warning-level data-quality flags for {p['window']}.")
            var = variable or "temp_2m_c"
            fe, unit = m[var]["forecast_error"], m[var]["unit"]
            sentences.append(
                f"The values themselves come from {p['source_id']} (actual trust {_f(p['trust_score']['actual'])}); "
                f"the {_snapshot(p['as_of_used'])} {tools.VARIABLES[var]['label']} forecast was within MAE "
                f"{_f(fe['mae'])} {unit} over {fe['n']} paired hours.")
            continue
        focus = [variable] if variable else ["temp_2m_c", "ghi_wm2", "wind_100m_ms"]
        lead_in = f"For {subject} over {p['window']} ({_snapshot(p['as_of_used'])})"
        parts = []
        for var in focus:
            e = m[var]
            a = e["actual"]
            if not a:
                continue
            if var == "temp_2m_c":
                parts.append(f"2 m temperature averaged {_f(a['mean'])} °C, ranging {_f(a['min'])}-{_f(a['max'])} °C "
                             f"(peak {a['max_at_ist']} IST)")
            elif var == "ghi_wm2":
                parts.append(f"solar GHI peaked at {_f(a['max'])} W/m² (mean {_f(a['mean'])} W/m² including nights)")
            elif var == "wind_100m_ms":
                parts.append(f"100 m wind averaged {_f(a['mean'])} m/s (max {_f(a['max'])} m/s)")
            elif var == "precip_mm_hr":
                parts.append(f"rainfall totalled {_f(a.get('total_mm'))} mm (max {_f(a['max'])} mm/h)")
        if parts:
            sentences.append(f"{lead_in}, " + "; ".join(parts) + ".")
        var = variable or "temp_2m_c"
        fe = m[var]["forecast_error"]
        if fe["n"]:
            label = tools.VARIABLES[var]["label"]
            sentences.append(f"The {label} forecast differed from the actuals by MAE {_f(fe['mae'])} {m[var]['unit']} "
                             f"(bias {_signed(fe['bias'])}) over {fe['n']} paired hours.")
        if warn:
            sentences.append("Main limitation: " + warn[0]["label"].lower() + " (see the notes below).")
    return " ".join(sentences)


# ---------------------------------------------------------------------------------------------
# Mode A: tool-calling loop
# ---------------------------------------------------------------------------------------------
def _run_llm(backend: Backend, message: str, ctx: Context, history: list[dict]) -> tuple[str, list, dict]:
    deadline = time.monotonic() + TURN_DEADLINE_S
    forced = _message_window(message)
    system = f"{SYSTEM_PROMPT}\n\n{ctx.describe()}"
    if forced:
        system += (f"\nThe question is about {forced['start']}" + (f" to {forced['end']}" if forced["end"] != forced["start"]
                   else "") + f": call tools with start={forced['start']} and end={forced['end']}.")
    msgs: list[dict] = [{"role": "system", "content": system}]
    for turn in history[-HISTORY_TURNS:]:
        if turn.get("role") in ("user", "assistant") and turn.get("content"):
            msgs.append({"role": turn["role"], "content": str(turn["content"])[:800]})
    msgs.append({"role": "user", "content": message})
    results: list[tuple[str, dict, dict]] = []
    nudged = False
    final = ""
    for _ in range(MAX_TOOL_CALLS + 3):
        if time.monotonic() > deadline:
            raise LLMError("turn deadline exceeded")
        allow = len(results) < MAX_TOOL_CALLS
        out = backend.complete(msgs, tools.TOOL_SPECS if allow else None)
        calls = out["tool_calls"] if allow else []
        if not calls:
            final = out["content"]
            if not results and not nudged and plan_offline(message, ctx).calls:
                nudged = True  # the question needs data: insist on a tool call once
                msgs.append({"role": "assistant", "content": final})
                msgs.append({"role": "user", "content": "Call the appropriate tool and answer only from its result."})
                continue
            break
        msgs.append({"role": "assistant", "content": out["content"], "tool_calls": calls})
        for tc in calls:
            if len(results) >= MAX_TOOL_CALLS:
                env = {"error": {"type": "budget", "message": "Tool budget (3 per question) used up; answer now."}}
            else:
                call_args = {**tc["arguments"], **forced}  # dates written in the question win
                args = tools.effective_args(tc["name"], call_args, ctx.defaults())
                env = tools.run_tool(tc["name"], call_args, ctx.defaults())
                results.append((tc["name"], args, env))
            msgs.append({"role": "tool", "name": tc["name"], "tool_call_id": tc["id"],
                         "content": json.dumps(env, ensure_ascii=False)})
    final = _prose_only(final)
    allowed = f"{SYSTEM_PROMPT}\n{json.dumps(tools.TOOL_SPECS)}\n{message}\n{ctx.describe()}"
    grounding = grounding_check(final, results, allowed)
    grounding["action"] = "ok"
    if grounding["unverified"] and time.monotonic() < deadline:
        msgs.append({"role": "assistant", "content": final})
        msgs.append({"role": "user", "content": (
            "These figures in your answer do not appear in any tool result: " + ", ".join(grounding["unverified"])
            + ". Rewrite the answer in 2-4 sentences using only figures copied from the tool results.")})
        final = _prose_only(backend.complete(msgs, None)["content"])
        retry = grounding_check(final, results, allowed)
        grounding = {**retry, "action": "rewritten" if not retry["unverified"] else "replaced"}
    if grounding["unverified"] or (not final.strip() and results):
        plan = plan_offline(message, ctx)
        final = compose_prose(plan.intent, plan.variable, results) if results else \
            "I couldn't answer that reliably from the warehouse data."
        grounding["action"] = "replaced" if grounding["unverified"] else "filled"
    return final.strip(), results, grounding


# ---------------------------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------------------------
def _dq_summary(results: list[tuple[str, dict, dict]]) -> list[dict]:
    seen: dict[str, dict] = {}
    for _name, _args, env in results:
        for f in env.get("dq_flags", []):
            if f["code"] in ("missing_actuals", "lead0_accum_null"):
                continue
            seen.setdefault(f["code"], {"code": f["code"], "severity": f["severity"], "label": f["label"]})
    order = {"critical": 0, "warn": 1, "info": 2, "ok": 3}
    return sorted(seen.values(), key=lambda f: order.get(f["severity"], 9))


def chat(message: str, ui_context: dict | None = None, history: list[dict] | None = None) -> dict:
    t0 = time.monotonic()
    message = (message or "").strip()
    ctx = _context(ui_context)
    backend, reason = detect_backend()
    notes: list[str] = []
    mode = "llm" if backend else "offline_fallback"
    answered_by = "llm"
    results: list[tuple[str, dict, dict]] = []
    grounding: dict = {"checked": 0, "unverified": [], "action": "n/a"}

    refusal = _scope_refusal(message, ctx)
    if refusal:
        prose, answered_by = refusal, "guardrail"
    else:
        prose = ""
        if backend:
            try:
                prose, results, grounding = _run_llm(backend, message, ctx, history or [])
                if grounding.get("action") == "replaced":
                    notes.append("The model's wording cited figures not found in the tool results, so the template "
                                 "answer is shown instead.")
            except LLMError as exc:
                detect_backend(refresh=True)
                mode, results = "offline_fallback", []
                notes.append(f"LLM unavailable ({exc}); answered by the offline fallback.")
        else:
            notes.append(f"No LLM configured ({reason}); answered by the offline fallback.")
        if mode == "offline_fallback":
            answered_by = "offline_template"
            plan = plan_offline(message, ctx)
            if plan.message:
                prose = plan.message
            else:
                for name, args in plan.calls[:MAX_TOOL_CALLS]:
                    results.append((name, tools.effective_args(name, args, ctx.defaults()),
                                    tools.run_tool(name, args, ctx.defaults())))
                prose = compose_prose(plan.intent, plan.variable, results)

    head = _boundary_notes(message) if answered_by != "guardrail" else []
    skipped = tools.out_of_scope_places(message) if answered_by != "guardrail" else []
    if skipped:
        head.append(f"Boundary: {', '.join(p.title() for p in skipped)} is outside the warehouse "
                    f"({tools.SCOPE_TEXT}), so only the in-scope places are answered.")
    bullets = trust_notes(results)
    answer = "\n\n".join([*(f"*{n}*" for n in head), prose])
    if bullets:
        answer += "\n\n**Provenance & trust**\n" + "\n".join(f"- {b}" for b in bullets)

    return {
        "answer": answer,
        "mode": mode,
        "answered_by": answered_by,
        "provider": backend.provider if backend and mode == "llm" else None,
        "model": backend.model if backend and mode == "llm" else None,
        "tools_used": [
            {"name": name, "arguments": args, "ok": "error" not in env,
             "source_id": env.get("provenance", {}).get("source_id"),
             "as_of": env.get("provenance", {}).get("as_of_used", {}).get("mode"),
             "error": env.get("error", {}).get("message")}
            for name, args, env in results
        ],
        "dq_flags": _dq_summary(results),
        "grounding": grounding,
        "notes": notes,
        "elapsed_ms": int((time.monotonic() - t0) * 1000),
    }
