from __future__ import annotations
from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Any, Callable, Dict, Literal, Optional
from pydantic import BaseModel, Field
import os
import re
import requests

#tool contract
class ToolCall(BaseModel):
    name: Literal["get_time", "echo", "get_weather", "web_search", "calendar_events", "calendar_create", "calendar_delete", "calendar_confirm", "sports_scores", "launch_schedule", "alarm_set", "alarm_list", "alarm_cancel", "alarm_snooze", "alarm_dismiss", "thursday_setting", "mission_start", "mission_status", "mission_abort", "list_add", "list_show", "list_remove", "note_save", "note_find", "note_delete", "watch_start", "watch_list", "watch_stop", "approval_list", "approval_decide", "send_to_phone", "routine_start", "routine_list", "routine_stop", "improve_start", "improve_status", "self_review_now", "code_review_start", "code_ask", "project_list", "system_status", "engineer_pass_now", "music_play", "music_control", "music_now", "music_recommend", "music_output", "voice_setting", "light_set", "light_status", "call_place", "call_confirm", "health_check", "reminder_set", "reminder_list", "reminder_cancel", "promise_done", "followup_done", "email_inbox", "email_search", "email_read", "email_draft", "email_send", "email_confirm", "email_threads", "email_thread_stop", "email_thread_steer", "ask_answer", "night_mode", "lift_log", "lift_undo", "lift_history", "food_log", "food_today", "food_undo", "weight_log", "meal_plan", "meal_ate", "coach_today", "phone_call", "phone_message", "phone_music", "phone_directions", "phone_timer", "training_today", "training_plan", "timer_set", "timer_list", "timer_add", "timer_cancel", "cook_start", "cook_step", "cook_stop", "recipe_find", "cook_servings", "cook_adjust", "recipes_saved", "dj"]
    args: Dict[str, Any] = Field(default_factory=dict)

#tool contract results
class ToolResult(BaseModel):
    ok: bool
    tool_name: str
    data: Dict[str, Any] = Field(default_factory=dict)
    error: Optional[str] = None

#Tool Result Function to Get Time
def get_time(args: Dict[str, Any]) -> ToolResult:
    """
    Args
        - tz: Optional IANA timezone string (e.g. "America/New_York", "Europe/Berlin", Asia/Tokyo).
        - If tz is omitted, use the machine's local timezone (ONLY CORRECT if THURSDAY runs on a user's machine).
        - If user prompts their location, then return MyLocation as the value for tz.
    Returns
        - uts-iso: ISO Timestamp in UTC
        - local-iso: ISO Timestamp in requested tz (or machine local)
        - tz: timezone used
        - offset_seconds: UTC offset in seconds for that tz at that moment (DST-safe).
    """
    tz_name = (args.get("timezone") or args.get("tz") or "")
    tz_name = str(tz_name).strip() or None
    #print("TZ_NAME: ", tz_name)
    now_utc = datetime.now(timezone.utc)
    try:
        if tz_name is not None:
            tz = ZoneInfo(tz_name)
            now_local = now_utc.astimezone(tz)
            used_tz = tz_name
        #creating elif and else statement (NEEDED) to allow graceful erroring if location does not exist or if user ask about own location
        else:
            #now_local = now_utc.astimezone()
            return ToolResult(ok=False, tool_name="get_time", error="missing_location")
            #used_tz = str(now_local.tzinfo) if now_local.tzinfo else "local"

        offset = now_local.utcoffset()
        offset_seconds = int(offset.total_seconds()) if offset else 0

        return ToolResult(
            ok=True,
            tool_name="get_time",
            data={
                "utc_iso": now_utc.isoformat().replace("+00:00", "Z"),
                "local_iso": now_local.isoformat(),
                "tz": used_tz,
                "offset_seconds": offset_seconds,
            },
        )
    except ZoneInfoNotFoundError:
        return ToolResult(
           ok=False,
            tool_name="get_time",
            error="unknown_timezone",
            data={"tz": tz_name or ""},  
        )

def weather_score_candidate(r: dict, expected_admin1: str, maybe_state_or_country: str, maybe_state: str, city: str) -> int:
    score = 0
    if maybe_state:
        if r.get("country_code") == "US":
            score += 50
        if expected_admin1 and r.get("admin1") == expected_admin1:
            score += 80 
    if maybe_state_or_country and not maybe_state:
        if str(r.get("country", "")).lower() == maybe_state_or_country.lower():
                score += 80
    if str(r.get("name","")).lower() == city.lower():
        score += 5
    return score
    
def get_weather(args: Dict[str, Any]) -> ToolResult:
    US_STATES = {
    "AL": "Alabama",
    "AK": "Alaska",
    "AZ": "Arizona",
    "AR": "Arkansas",
    "CA": "California",
    "CO": "Colorado",
    "CT": "Connecticut",
    "DE": "Delaware",
    "FL": "Florida",
    "GA": "Georgia",
    "HI": "Hawaii",
    "ID": "Idaho",
    "IL": "Illinois",
    "IN": "Indiana",
    "IA": "Iowa",
    "KS": "Kansas",
    "KY": "Kentucky",
    "LA": "Louisiana",
    "ME": "Maine",
    "MD": "Maryland",
    "MA": "Massachusetts",
    "MI": "Michigan",
    "MN": "Minnesota",
    "MS": "Mississippi",
    "MO": "Missouri",
    "MT": "Montana",
    "NE": "Nebraska",
    "NV": "Nevada",
    "NH": "New Hampshire",
    "NJ": "New Jersey",
    "NM": "New Mexico",
    "NY": "New York",
    "NC": "North Carolina",
    "ND": "North Dakota",
    "OH": "Ohio",
    "OK": "Oklahoma",
    "OR": "Oregon",
    "PA": "Pennsylvania",
    "RI": "Rhode Island",
    "SC": "South Carolina",
    "SD": "South Dakota",
    "TN": "Tennessee",
    "TX": "Texas",
    "UT": "Utah",
    "VT": "Vermont",
    "VA": "Virginia",
    "WA": "Washington",
    "WV": "West Virginia",
    "WI": "Wisconsin",
    "WY": "Wyoming",
    }
    """
    Args
        - location: str (required)
        - units: Literal["imperial","metric"] = "imperial"
        - days: int
    """ 
    location = str(args.get("location", "") or "").strip()
    units = str(args.get("units", "imperial")).lower().strip()
    if not location:
        return ToolResult(ok=False, tool_name="get_weather", error="missing_location")
    if units not in ("imperial", "metric"):
        units = "imperial"
    parts = [p.strip() for p in location.split(",")]
    city = parts[0]
    maybe_state_or_country = parts[1] if len(parts) > 1 else ""
    maybe_state_or_country = maybe_state_or_country.strip()
    days_raw = args.get("days", 2)
    try:
        days = int(days_raw)
    except (TypeError, ValueError):
        days = 2
    # Clamp forecast length to a safe range
    days = max(1, min(days, 7))

    maybe_state = ""
    # Accept either 2-letter state codes ("OH") or full state names ("Ohio") after the comma.
    if maybe_state_or_country:
        token = maybe_state_or_country.strip()
        if len(token) == 2 and token.isalpha():
            maybe_state = token.upper()
        else:
            # Try to map full state name -> abbreviation
            token_norm = token.lower()
            for abbr, full in US_STATES.items():
                if full.lower() == token_norm:
                    maybe_state = abbr
                    break

    expected_admin1 = US_STATES.get(maybe_state, "")
    GEOCODE_URL = os.getenv("OPEN_METEO_GEOCODE_URL", "https://geocoding-api.open-meteo.com/v1/search")
    #LOCATION is being resolved by City, State and not just City when searching the USA
    resp = requests.get(
        GEOCODE_URL,
        params={
            # Prefer the full user-provided location for geocoding so state/country hints influence ranking.
            "name": city,
            "count": 10,
            "language": "en",
            "format": "json",
        },
        timeout=10,
    )
    resp.raise_for_status() 
    geo = resp.json()

    results = geo.get("results") or []
    if maybe_state:
        # Open-Meteo `admin1` is typically the full state name (e.g., "Florida"), not the 2-letter code.
        candidates = [
            r for r in results
            if (r.get("country_code") == "US") or (r.get("admin1") == expected_admin1)
        ]
        if candidates:
            results = candidates
    if not results:
        return ToolResult(
        ok=False,
        tool_name="get_weather",
        error="geocode_no_results",
        data={"input_location": location}
        )
    #Gotta figure out results so that for US states, it is linked to state abbreviations!
    best = max(
        results,
        key=lambda r: weather_score_candidate(r, expected_admin1, maybe_state_or_country, maybe_state, city),
    )
    lat = best["latitude"]
    lon = best["longitude"]


    FORECAST_URL = os.getenv("OPEN_METEO_FORECAST_URL", "https://api.open-meteo.com/v1/forecast")
    resp = requests.get(
        FORECAST_URL,
        params={
        "latitude": lat,
        "longitude": lon,
        "current_weather": "true",
        "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum",
        "timezone": "auto",
        "forecast_days": days,
        # Units
        "temperature_unit": "fahrenheit" if units == "imperial" else "celsius",
        "wind_speed_unit": "mph" if units == "imperial" else "kmh",
        "precipitation_unit": "inch" if units == "imperial" else "mm",
        },
        timeout=10
    )
    resp.raise_for_status()
    wx = resp.json()
    current = wx.get("current_weather") or {}
    daily = wx.get("daily") or {}

    return ToolResult(ok=True, tool_name="get_weather", data={
    "input_location": location,
    "resolved_location": ", ".join(
        [x for x in [best.get("name"), best.get("admin1"), best.get("country")] if x]
    ),
    "latitude": lat,
    "longitude": lon,
    "timezone": wx.get("timezone"),
    "units": units,
    "current": current,
    "today": {
        "date": (daily.get("time") or [None])[0],
        "temp_max": (daily.get("temperature_2m_max") or [None])[0],
        "temp_min": (daily.get("temperature_2m_min") or [None])[0],
        "precip_sum": (daily.get("precipitation_sum") or [None])[0],
    },
    # Every requested day (today first), so "tomorrow" (days=2) is answerable.
    "forecast": [
        {"date": d, "temp_max": hi, "temp_min": lo, "precip_sum": p}
        for d, hi, lo, p in zip(
            daily.get("time") or [],
            daily.get("temperature_2m_max") or [],
            daily.get("temperature_2m_min") or [],
            daily.get("precipitation_sum") or [],
        )
    ],
})

# --- web_search (SearXNG) ---------------------------------------------------
_NEWS_HINTS = ("news", "latest", "breaking", "headline", "today", "this week", "update")
_SEARXNG_HEADERS = {
    "Accept": "application/json",
    "User-Agent": "THURSDAY/1.0",
    # SearXNG's bot detection logs an error (and the limiter may block) when no
    # client IP header is present. THURSDAY calls it directly over the Docker
    # network, so identify ourselves as a local client.
    "X-Forwarded-For": "127.0.0.1",
    "X-Real-IP": "127.0.0.1",
}


# Words that say *what kind* of search it is, not *what* it's about.
_QUERY_STOPWORDS = {
    "the", "and", "for", "with", "from", "about", "what", "whats", "who", "when", "where",
    "why", "how", "are", "was", "were", "is", "this", "that", "latest", "news", "today",
    "current", "currently", "update", "updates", "breaking", "recent", "new", "week",
    "headlines", "top", "right", "now", "tell", "me", "any",
}


def _query_terms(query: str) -> set[str]:
    words = re.findall(r"[a-z0-9]+", query.lower())
    return {w for w in words if len(w) > 2 and w not in _QUERY_STOPWORDS}


def _is_relevant(title: str, snippet: str, url: str, terms: set[str]) -> bool:
    """Drop results that don't mention the query's subject at all
    (e.g. Bing returning NuGet pages, Reuters returning unrelated headlines)."""
    if not terms:
        return True
    text = f"{title} {snippet} {url}".lower()
    hits = sum(1 for t in terms if t in text)
    return hits >= (1 if len(terms) <= 2 else 2)


def _normalize_results(raw_results: list, limit: int, terms: set[str] | None = None) -> list[dict]:
    results: list[dict] = []
    seen: set[str] = set()
    for r in raw_results or []:
        url = str(r.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        snippet = " ".join(str(r.get("content") or "").split())
        if terms and not _is_relevant(str(r.get("title") or ""), snippet, url, terms):
            continue
        results.append(
            {
                "title": str(r.get("title") or "").strip(),
                "url": url,
                "snippet": snippet[:400],
                "engine": r.get("engine", ""),
                "published_date": r.get("publishedDate") or r.get("published_date"),
            }
        )
        if len(results) >= limit:
            break
    return results


# Snippets are two lines, often stale or off-topic. Reading the top pages (in
# parallel, under a hard deadline) lets her answer from the article itself.
READ_PAGES = 3
READ_DEADLINE_S = 3.0
EXCERPT_CHARS = 900
_PAGE_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15"}


def _read_page(url: str, terms: set[str]) -> dict | None:
    import json as _json
    import trafilatura
    resp = requests.get(url, headers=_PAGE_HEADERS, timeout=READ_DEADLINE_S)
    if not resp.ok or "html" not in resp.headers.get("content-type", ""):
        return None
    doc = trafilatura.extract(resp.text, url=url, output_format="json", with_metadata=True, favor_precision=True)
    if not doc:
        return None
    doc = _json.loads(doc)
    paragraphs = [p.strip() for p in (doc.get("text") or "").split("\n") if len(p.strip()) > 40]
    # The paragraphs that mention the subject, in page order, up to the budget.
    ranked = sorted(range(len(paragraphs)), key=lambda i: -sum(t in paragraphs[i].lower() for t in terms))
    keep, used = set(), 0
    for i in ranked:
        if used >= EXCERPT_CHARS:
            break
        keep.add(i)
        used += len(paragraphs[i])
    excerpt = " ".join(paragraphs[i] for i in sorted(keep))[:EXCERPT_CHARS]
    return {"excerpt": excerpt, "date": doc.get("date")} if excerpt else None


def _read_pages(results: list[dict], terms: set[str]) -> None:
    from concurrent.futures import ThreadPoolExecutor, wait
    pool = ThreadPoolExecutor(max_workers=READ_PAGES)
    futures = {pool.submit(_read_page, r["url"], terms): r for r in results[:READ_PAGES]}
    done, _ = wait(futures, timeout=READ_DEADLINE_S)
    pool.shutdown(wait=False, cancel_futures=True)  # slow pages are skipped, never waited on
    for f in done:
        try:
            page = f.result()
        except Exception:
            continue
        if page:
            r = futures[f]
            r["page_excerpt"] = page["excerpt"]
            r["published_date"] = r.get("published_date") or page["date"]


BRAVE_URL = "https://api.search.brave.com/res/v1"
_TAGS = re.compile(r"<[^>]+>")
# Brave gives $5 of credit a month (~1,000 searches) and bills past it with no cap of its
# own, so this is the cap: past it, search falls back to SearXNG until the next month.
BRAVE_MONTHLY_CAP = int(os.getenv("BRAVE_MONTHLY_CAP", "900"))
BRAVE_USAGE_FILE = "./brain/brave_usage.json"
_brave_lock = __import__("threading").Lock()


def _brave_allowance() -> bool:
    """Count one Brave search against this month's cap; False once it's spent."""
    import json as _json
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    with _brave_lock:
        try:
            with open(BRAVE_USAGE_FILE) as f:
                usage = _json.load(f)
        except (OSError, ValueError):
            usage = {}
        if usage.get("month") != month:
            usage = {"month": month, "count": 0}
        if usage["count"] >= BRAVE_MONTHLY_CAP:
            return False
        usage["count"] += 1
        with open(BRAVE_USAGE_FILE, "w") as f:
            _json.dump(usage, f)
    return True


def _brave_search(query: str, limit: int, news: bool) -> list[dict] | None:
    """Brave's Search API, when BRAVE_SEARCH_API_KEY is set: a real index instead of scraping
    engines that block a home IP (all of them did, 2026-10-31). None on any failure, so
    web_search falls back to SearXNG."""
    key = os.getenv("BRAVE_SEARCH_API_KEY", "")
    if not key:
        return None
    if not _brave_allowance():
        print(f"[web_search] brave monthly cap ({BRAVE_MONTHLY_CAP}) reached; using SearXNG")
        return None
    params = {"q": query, "count": min(limit * 2, 20), "search_lang": "en", "safesearch": "off"}
    if news:
        params["freshness"] = "pm"
    try:
        resp = requests.get(f"{BRAVE_URL}/{'news' if news else 'web'}/search", params=params, timeout=8,
                            headers={"Accept": "application/json", "X-Subscription-Token": key})
        resp.raise_for_status()
        data = resp.json()
    except (requests.RequestException, ValueError) as exc:
        print(f"[web_search] brave failed for {query!r}: {type(exc).__name__}")
        return None
    raw = data.get("results") if news else (data.get("web") or {}).get("results")
    return [{"title": _TAGS.sub("", r.get("title") or ""), "url": r.get("url"), "engine": "brave",
             "content": _TAGS.sub("", r.get("description") or ""), "publishedDate": r.get("page_age") or r.get("age")}
            for r in raw or []]


def web_search(args: Dict[str, Any]) -> ToolResult:
    """
    Args
        - query: the query to search the web for (required).
        - max_results: optional int, 1-10 (default 5).
        - read_pages: False skips the page excerpts (recipes.py reads the pages itself).
    Returns
        - results: list of {title, url, snippet, engine, published_date}
        - ok=False with error/unresponsive_engines when SearXNG returns nothing,
          so the model reports the failure instead of inventing an answer.
    """
    query = str(args.get("query") or args.get("q") or "").strip()
    if not query:
        return ToolResult(ok=False, tool_name="web_search", error="missing_query")

    try:
        limit = max(1, min(int(args.get("max_results", 5)), 10))
    except (TypeError, ValueError):
        limit = 5

    base_url = os.getenv("SEARXNG_BASE_URL", "http://localhost:55000").rstrip("/")
    search_url = f"{base_url}/search"
    timeout = float(os.getenv("SEARXNG_TIMEOUT", "15"))

    # News-style questions try the news category first (recent results),
    # then everything falls back to the general web category.
    # News-style questions try recent news first; everything else tries the
    # general web first. Either way the other category is the fallback, because
    # general-web engines are often blocked/junk for this instance.
    news = {"categories": "news", "time_range": "month"}
    general = {"categories": "general"}
    attempts = [news, general] if any(h in query.lower() for h in _NEWS_HINTS) else [general, news]

    brave = _brave_search(query, limit, attempts[0] is news)
    results = _normalize_results(brave, limit, _query_terms(query)) if brave else []
    if results:
        if args.get("read_pages") is not False:
            _read_pages(results, _query_terms(query))
        return ToolResult(ok=True, tool_name="web_search", data={
            "query": query, "category": attempts[0]["categories"], "result_count": len(results), "results": results,
            "note": "Answer in your own words from the excerpts; never read an article out."})

    unresponsive: dict[str, str] = {}
    for extra in attempts:
        params = {
            "q": query,
            "format": "json",
            "language": "en",
            "safesearch": "0",
            "pageno": 1,
            **extra,
        }
        try:
            resp = requests.get(search_url, params=params, headers=_SEARXNG_HEADERS, timeout=timeout)
        except requests.RequestException as exc:
            return ToolResult(
                ok=False,
                tool_name="web_search",
                error=f"searxng_unreachable: {exc}",
                data={"query": query, "search_url": search_url},
            )

        if resp.status_code == 403:
            return ToolResult(
                ok=False,
                tool_name="web_search",
                error="searxng_json_disabled",
                data={"query": query, "hint": "Add 'json' to search.formats in searxng/settings.yml"},
            )
        if resp.status_code == 429:
            return ToolResult(
                ok=False,
                tool_name="web_search",
                error="searxng_rate_limited",
                data={"query": query, "hint": "Set server.limiter: false in searxng/settings.yml"},
            )
        if not resp.ok:
            return ToolResult(
                ok=False,
                tool_name="web_search",
                error=f"searxng_http_{resp.status_code}",
                data={"query": query, "response_preview": resp.text[:300]},
            )

        try:
            data = resp.json()
        except ValueError:
            return ToolResult(
                ok=False,
                tool_name="web_search",
                error="invalid_json_response",
                data={"query": query, "response_preview": resp.text[:300]},
            )

        for item in data.get("unresponsive_engines") or []:
            if isinstance(item, (list, tuple)) and item:
                unresponsive[str(item[0])] = str(item[1]) if len(item) > 1 else ""

        results = _normalize_results(data.get("results"), limit, _query_terms(query))
        if results:
            if args.get("read_pages") is not False:
                _read_pages(results, _query_terms(query))
            return ToolResult(
                ok=True,
                tool_name="web_search",
                data={
                    "query": query,
                    "category": extra["categories"],
                    "result_count": len(results),
                    "results": results,
                    "note": "Answer in your own words from the excerpts; never read an article out.",
                },
            )

    if unresponsive:
        print(f"[web_search] no results for {query!r}; unresponsive engines: {unresponsive}")
    return ToolResult(
        ok=False,
        tool_name="web_search",
        error="no_results",
        data={
            "query": query,
            "unresponsive_engines": unresponsive,
            "hint": "Search engines returned nothing (often blocked or rate-limited). Tell the user the search failed.",
        },
    )

#Tool Result to echo text
def echo(args: Dict[str, Any]) -> ToolResult:
    text = str(args.get("text", ""))
    return ToolResult(ok=True, tool_name="echo", data={"text": text})

#Tool Result to list iCloud calendar events (imported lazily: calendar_tool imports ToolResult from here)
def calendar_events(args: Dict[str, Any]) -> ToolResult:
    from calendar_tool import calendar_events as _calendar_events
    return _calendar_events(args)

def calendar_create(args: Dict[str, Any]) -> ToolResult:
    from calendar_tool import calendar_create as _calendar_create
    return _calendar_create(args)

def calendar_delete(args: Dict[str, Any]) -> ToolResult:
    from calendar_tool import calendar_delete as _calendar_delete
    return _calendar_delete(args)

def calendar_confirm(args: Dict[str, Any]) -> ToolResult:
    from calendar_tool import calendar_confirm as _calendar_confirm
    return _calendar_confirm(args)

def sports_scores(args: Dict[str, Any]) -> ToolResult:
    from live_data import sports_scores as _sports_scores
    return _sports_scores(args)

def launch_schedule(args: Dict[str, Any]) -> ToolResult:
    from live_data import launch_schedule as _launch_schedule
    return _launch_schedule(args)

def voice_setting(args: Dict[str, Any]) -> ToolResult:
    import mind  # imported on first use: mind imports this module
    return mind.voice_setting(args)

def thursday_setting(args: Dict[str, Any]) -> ToolResult:
    import mind  # imported on first use: mind imports this module
    return mind.thursday_setting(args)

def _alarm(name: str) -> Callable[[Dict[str, Any]], ToolResult]:
    # Imported on first use: alarm_tools imports calendar_tool, which imports this module.
    def run(args: Dict[str, Any]) -> ToolResult:
        import alarm_tools
        return getattr(alarm_tools, name)(args)
    return run

def _mission(name: str) -> Callable[[Dict[str, Any]], ToolResult]:
    # Imported on first use: missions imports this module.
    def run(args: Dict[str, Any]) -> ToolResult:
        import missions
        return getattr(missions, name)(args)
    return run

def _approval(name: str) -> Callable[[Dict[str, Any]], ToolResult]:
    # Imported on first use: approvals imports this module.
    def run(args: Dict[str, Any]) -> ToolResult:
        import approvals
        return getattr(approvals, name)(args)
    return run

def _lights(name: str) -> Callable[[Dict[str, Any]], ToolResult]:
    # Imported on first use: lights imports this module.
    def run(args: Dict[str, Any]) -> ToolResult:
        import lights
        return getattr(lights, name)(args)
    return run

def _music(name: str) -> Callable[[Dict[str, Any]], ToolResult]:
    # Imported on first use: music imports this module.
    def run(args: Dict[str, Any]) -> ToolResult:
        import music
        return getattr(music, name)(args)
    return run

def _diagnostics(args: Dict[str, Any]) -> ToolResult:
    import diagnostics  # imported on first use: it imports voice_ws, which imports this module
    return diagnostics.system_status(args)


def _improvement(name: str) -> Callable[[Dict[str, Any]], ToolResult]:
    # Imported on first use: improvements imports this module.
    def run(args: Dict[str, Any]) -> ToolResult:
        import improvements
        return getattr(improvements, name)(args)
    return run

def _notes(name: str) -> Callable[[Dict[str, Any]], ToolResult]:
    # Imported on first use: notes imports this module.
    def run(args: Dict[str, Any]) -> ToolResult:
        import notes
        return getattr(notes, name)(args)
    return run

def _phone(name: str) -> Callable[[Dict[str, Any]], ToolResult]:
    # Imported on first use: telephony imports this module.
    def run(args: Dict[str, Any]) -> ToolResult:
        import telephony
        return getattr(telephony, name)(args)
    return run

#Registry (Central Allowlist for Thursday)
TOOLS: Dict[str, Callable[[Dict[str, Any]], ToolResult]] = {
    "get_time": get_time,
    "echo": echo,
    "get_weather": get_weather,
    "web_search": web_search,
    "calendar_events": calendar_events,
    "calendar_create": calendar_create,
    "calendar_delete": calendar_delete,
    "calendar_confirm": calendar_confirm,
    "sports_scores": sports_scores,
    "launch_schedule": launch_schedule,
    "alarm_set": _alarm("alarm_set"),
    "alarm_list": _alarm("alarm_list"),
    "alarm_cancel": _alarm("alarm_cancel"),
    "alarm_snooze": _alarm("alarm_snooze"),
    "alarm_dismiss": _alarm("alarm_dismiss"),
    "thursday_setting": thursday_setting,
    "voice_setting": voice_setting,
    "mission_start": _mission("mission_start"),
    "mission_status": _mission("mission_status"),
    "mission_abort": _mission("mission_abort"),
    "watch_start": _mission("watch_start"),
    "watch_list": _mission("watch_list"),
    "watch_stop": _mission("watch_stop"),
    "approval_list": _approval("approval_list"),
    "approval_decide": _approval("approval_decide"),
    "send_to_phone": _approval("send_to_phone"),
    **{name: _improvement(name) for name in ("improve_start", "improve_status", "self_review_now", "code_review_start", "code_ask", "project_list", "engineer_pass_now")},
    "system_status": _diagnostics,
    **{name: _music(name) for name in ("music_play", "music_control", "music_now", "music_recommend", "music_output")},
    "routine_start": _mission("routine_start"),
    "routine_list": _mission("routine_list"),
    "routine_stop": _mission("routine_stop"),
    **{name: _notes(name) for name in ("list_add", "list_show", "list_remove", "note_save", "note_find", "note_delete")},
    "light_set": _lights("light_set"),
    "light_status": _lights("light_status"),
    **{name: _phone(name) for name in ("call_place", "call_confirm")},
    "health_check": lambda args: __import__("health").health_check(args),
    **{name: (lambda n: lambda args: getattr(__import__("reminders"), n)(args))(name)
       for name in ("reminder_set", "reminder_list", "reminder_cancel", "promise_done", "followup_done")},
    **{name: (lambda n: lambda args: getattr(__import__("timers"), n)(args))(name)
       for name in ("timer_set", "timer_list", "timer_add", "timer_cancel")},
    **{name: (lambda n: lambda args: getattr(__import__("cook"), n)(args))(name)
       for name in ("cook_start", "cook_step", "cook_stop", "recipe_find", "cook_servings", "cook_adjust", "recipes_saved")},
    **{name: (lambda n: lambda args: getattr(__import__("gmail_tool"), n)(args))(name)
       for name in ("email_inbox", "email_search", "email_read", "email_draft", "email_send", "email_confirm")},
    **{name: (lambda n: lambda args: getattr(__import__("email_threads"), n)(args))(name)
       for name in ("email_threads", "email_thread_stop", "email_thread_steer")},
    "ask_answer": lambda args: __import__("asks").ask_answer(args),
    "dj": lambda args: __import__("dj").dj_tool(args),
    "night_mode": lambda args: __import__("night").night_mode(args),
    **{name: (lambda n: lambda args: getattr(__import__("lifts"), n)(args))(name)
       for name in ("lift_log", "lift_undo", "lift_history")},
    **{name: (lambda n: lambda args: getattr(__import__("food"), n)(args))(name)
       for name in ("food_log", "food_today", "food_undo", "weight_log")},
    **{name: (lambda n: lambda args: getattr(__import__("mealplan"), n)(args))(name) for name in ("meal_plan", "meal_ate")},
    "coach_today": lambda args: __import__("coach").coach_today(args),
    **{name: (lambda n: lambda args: getattr(__import__("phone"), n)(args))(name)
       for name in ("phone_call", "phone_message", "phone_music", "phone_directions", "phone_timer")},
    **{name: (lambda n: lambda args: getattr(__import__("trainer"), n)(args))(name)
       for name in ("training_today", "training_plan")},
}

def execute_tool(call: ToolCall) -> ToolResult:
    fn = TOOLS.get(call.name)
    if fn is None:
        return ToolResult(ok=False, tool_name=call.name, error="unknown_tool")
    try:
        return fn(call.args)
    except Exception as e:
        return ToolResult(ok=False, tool_name=call.name, error=f"tool_exception: {e}")
    
