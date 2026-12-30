import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
import db

env_path = os.path.join(os.path.dirname(__file__), ".env")
if os.path.exists(env_path):
    with open(env_path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

API_KEY = os.getenv("YOUTUBE_API_KEY", "")
YOUTUBE_URL = "https://www.googleapis.com/youtube/v3/videos"
YOUTUBE_SEARCH_URL = "https://www.googleapis.com/youtube/v3/search"

PRIORITY_SHORTS_MARKETS = [
    "IN", "US", "BR", "GB", "JP", "KR", "DE", "FR", "ES", "IT", "CA", "AU", "MX",
    "SA", "AE", "EG", "NG", "ZA", "TR", "PK", "BD", "ID", "PH", "VN", "TH", "RU",
    "UA", "PL", "NL", "SE", "NO", "DK", "FI", "PT", "GR", "HK", "TW", "SG", "MY",
    "NZ", "KZ", "KE", "GH", "SN", "TZ", "UG", "ZW", "MA", "JO", "AL", "LK", "PG",
    "JM", "GT", "DO", "AR", "CO", "CL", "PE", "CH", "AT", "BE", "RO", "CZ", "HU",
    "IL", "IQ", "KW", "EC", "PA",
]

COUNTRY_LANGUAGE = {
    "US": "en", "GB": "en", "CA": "en", "AU": "en", "NZ": "en", "IE": "en", "SG": "en",
    "JM": "en", "ZA": "en", "NG": "en", "GH": "en", "KE": "en", "UG": "en", "ZW": "en",
    "IN": "hi", "PK": "ur", "BD": "bn", "LK": "si",
    "JP": "ja", "KR": "ko", "TW": "zh-Hant", "HK": "zh-Hant",
    "BR": "pt", "PT": "pt",
    "ES": "es", "MX": "es", "AR": "es", "CO": "es", "CL": "es", "PE": "es",
    "EC": "es", "VE": "es", "DO": "es", "GT": "es", "CR": "es", "NI": "es",
    "SV": "es", "HN": "es", "PA": "es", "PY": "es", "BO": "es", "UY": "es",
    "FR": "fr", "BE": "fr", "SN": "fr",
    "DE": "de", "AT": "de", "CH": "de",
    "IT": "it", "NL": "nl", "PL": "pl", "RO": "ro", "HU": "hu", "CZ": "cs",
    "SK": "sk", "SE": "sv", "NO": "no", "DK": "da", "FI": "fi", "GR": "el",
    "RU": "ru", "BY": "ru", "KZ": "ru", "UA": "uk",
    "TR": "tr", "IL": "iw",
    "SA": "ar", "EG": "ar", "AE": "ar", "MA": "ar", "DZ": "ar", "TN": "ar",
    "LY": "ar", "JO": "ar", "IQ": "ar", "KW": "ar", "BH": "ar", "QA": "ar",
    "OM": "ar", "YE": "ar", "LB": "ar",
    "ID": "id", "MY": "ms", "PH": "tl", "TH": "th", "VN": "vi",
}


def get_global_region_codes() -> list[str]:
    try:
        import pycountry

        codes = sorted({c.alpha_2 for c in pycountry.countries if getattr(c, "alpha_2", None)})
        if codes:
            return codes
    except Exception:
        pass

    return list(PRIORITY_SHORTS_MARKETS)


COUNTRIES = get_global_region_codes()


def _yt_get_json(base_url: str, params: dict) -> dict | None:
    query = urllib.parse.urlencode(params)
    req = urllib.request.Request(f"{base_url}?{query}", headers={"User-Agent": "TimeCapsule/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="ignore")[:220]
        except Exception:
            pass
        if exc.code in (401, 403, 429):
            raise RuntimeError(f"YouTube API HTTP {exc.code}: {body}")
        return None
    except Exception as exc:
        print(f"[youtube] Request error: {exc}")
        return None


def _has_short_signal(title: str, description: str, tags: list[str] | None) -> bool:
    text = f"{title} {description}".lower()
    if "#short" in text or "#shorts" in text or "#ytshorts" in text:
        return True
    tags_lower = {str(t).strip().lower().lstrip("#") for t in (tags or [])}
    return bool(tags_lower & {"short", "shorts", "ytshorts", "youtubeshorts"})


def classify_youtube_platform(title: str, description: str, tags: list[str], duration_raw: str) -> str:
    secs = db.parse_duration_seconds(duration_raw)
    if secs is None or secs <= 0:
        return "youtube"
    if secs <= 60:
        return "shorts"
    if secs <= 180 and _has_short_signal(title, description, tags):
        return "shorts"
    return "youtube"


def _is_confirmed_short(item: dict) -> bool:
    snippet = item.get("snippet", {})
    if snippet.get("liveBroadcastContent") in ("live", "upcoming"):
        return False
    duration = item.get("contentDetails", {}).get("duration", "")
    secs = db.parse_duration_seconds(duration)
    if secs is None or secs <= 0 or secs > 180:
        return False
    if secs <= 65:
        return True
    return _has_short_signal(
        snippet.get("title", ""),
        snippet.get("description", ""),
        snippet.get("tags", []) or [],
    )


def fetch_country(country_code: str, max_results: int = 50) -> int:
    api_key = API_KEY or os.getenv("YOUTUBE_API_KEY", "")
    if not api_key:
        return 0

    payload = _yt_get_json(
        YOUTUBE_URL,
        {
            "part": "snippet,statistics,contentDetails",
            "chart": "mostPopular",
            "regionCode": country_code,
            "maxResults": max_results,
            "key": api_key,
        },
    )
    items = (payload or {}).get("items", [])
    if not items:
        return 0

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    year = datetime.now(timezone.utc).year
    existing_doc = db.get_country_doc(country_code, use_cache=False) or {}
    existing_shorts = {str(s.get("external_id", "")) for s in (existing_doc.get("shorts") or [])}

    rows = []
    promote_short_ids: set[str] = set()
    for item in items:
        vid_id = item.get("id")
        if not vid_id:
            continue
        snippet = item.get("snippet", {})
        stats = item.get("statistics", {})
        duration = item.get("contentDetails", {}).get("duration", "")
        title = snippet.get("title", "Untitled")
        desc = snippet.get("description", "")
        tags = snippet.get("tags", []) or []
        channel = snippet.get("channelTitle", "Unknown")
        views = int(stats.get("viewCount", 0) or 0)
        thumbs = snippet.get("thumbnails", {})
        thumb_url = (thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")

        platform = classify_youtube_platform(title, desc, tags, duration)
        if vid_id in existing_shorts:
            platform = "shorts"
        if platform == "shorts":
            promote_short_ids.add(vid_id)

        embed_url = (
            f"https://www.youtube.com/shorts/{vid_id}"
            if platform == "shorts"
            else f"https://www.youtube.com/watch?v={vid_id}"
        )
        rows.append(
            {
                "country_code": country_code.upper(),
                "platform": platform,
                "external_id": vid_id,
                "title": title,
                "channel": channel,
                "views": views,
                "duration": duration,
                "thumbnail_url": thumb_url,
                "embed_url": embed_url,
                "year": year,
                "snapshot_date": today,
            }
        )

    return db.upsert_country_videos(
        country_code,
        rows,
        clear_proxy=True,
        remove_ids_from_platform={"youtube": promote_short_ids} if promote_short_ids else None,
    )


def fetch_country_shorts(country_code: str, max_results: int = 35, lookback_days: int = 14) -> int:
    api_key = API_KEY or os.getenv("YOUTUBE_API_KEY", "")
    if not api_key:
        return 0

    published_after = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    search_params = {
        "part": "id",
        "type": "video",
        "q": "#shorts",
        "videoDuration": "short",
        "order": "viewCount",
        "publishedAfter": published_after,
        "regionCode": country_code,
        "maxResults": max_results,
        "key": api_key,
    }
    lang = COUNTRY_LANGUAGE.get(country_code)
    if lang:
        search_params["relevanceLanguage"] = lang

    search_payload = _yt_get_json(YOUTUBE_SEARCH_URL, search_params)
    vid_ids = [
        item.get("id", {}).get("videoId")
        for item in (search_payload or {}).get("items", [])
        if item.get("id", {}).get("videoId")
    ]
    db.set_shorts_sync_timestamp(country_code, datetime.now(timezone.utc).isoformat())
    if not vid_ids:
        return 0

    details_payload = _yt_get_json(
        YOUTUBE_URL,
        {
            "part": "snippet,statistics,contentDetails",
            "id": ",".join(vid_ids[:50]),
            "key": api_key,
        },
    )
    items = (details_payload or {}).get("items", [])
    if not items:
        return 0

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    year = datetime.now(timezone.utc).year
    rows = []
    short_ids: set[str] = set()
    for item in items:
        vid_id = item.get("id")
        if not vid_id or not _is_confirmed_short(item):
            continue
        short_ids.add(vid_id)
        snippet = item.get("snippet", {})
        stats = item.get("statistics", {})
        duration = item.get("contentDetails", {}).get("duration", "")
        thumbs = snippet.get("thumbnails", {})
        thumb_url = (thumbs.get("high") or thumbs.get("medium") or thumbs.get("default") or {}).get("url", "")
        rows.append(
            {
                "country_code": country_code.upper(),
                "platform": "shorts",
                "external_id": vid_id,
                "title": snippet.get("title", "Untitled Short"),
                "channel": snippet.get("channelTitle", "Unknown"),
                "views": int(stats.get("viewCount", 0) or 0),
                "duration": duration,
                "thumbnail_url": thumb_url,
                "embed_url": f"https://www.youtube.com/shorts/{vid_id}",
                "year": year,
                "snapshot_date": today,
            }
        )

    if not rows:
        return 0
    return db.upsert_country_videos(
        country_code,
        rows,
        remove_ids_from_platform={"youtube": short_ids},
    )


def get_shorts_target_countries(max_countries: int = 20) -> list[str]:
    if max_countries <= 0:
        return []

    lb = db.get_leaderboard_doc(use_cache=False)
    sync_ts_map = db.get_shorts_sync_timestamps()
    direct_codes: list[str] = []
    shorts_count_map: dict[str, int] = {}

    for row in lb.get("leaderboard") or []:
        cc = row["country_code"]
        if (row.get("direct_count") or 0) > 0:
            direct_codes.append(cc)
            shorts_count_map[cc] = int(row.get("shorts_count") or 0)

    if not direct_codes:
        direct_codes = list(PRIORITY_SHORTS_MARKETS)

    priority_rank = {code: idx for idx, code in enumerate(PRIORITY_SHORTS_MARKETS)}

    def sort_key(code: str) -> tuple:
        sc = shorts_count_map.get(code, 0)
        ts = sync_ts_map.get(code, "")
        p_idx = priority_rank.get(code, 9999)
        if not ts:
            return (0 if sc < 5 else 1, "", p_idx, sc, code)
        return (2, ts, 0 if sc < 5 else 1, p_idx, code)

    return sorted(direct_codes, key=sort_key)[:max_countries]


def run_shorts(max_countries: int = 20, max_results: int = 35) -> int:
    if max_countries <= 0 or not (API_KEY or os.getenv("YOUTUBE_API_KEY", "")):
        return 0

    targets = get_shorts_target_countries(max_countries=max_countries)
    total = 0
    for code in targets:
        try:
            total += fetch_country_shorts(code, max_results=max_results)
        except RuntimeError as exc:
            print(f"[shorts:{code}] Stopping Shorts sync early: {exc}")
            break
        time.sleep(0.05)
    return total


def run_all(max_results: int = 50) -> int:
    if not (API_KEY or os.getenv("YOUTUBE_API_KEY", "")):
        return 0

    total = 0
    for code in COUNTRIES:
        try:
            total += fetch_country(code, max_results=max_results)
        except RuntimeError as exc:
            print(f"[{code}] Stopping YouTube sync early: {exc}")
            break
        time.sleep(0.05)
    return total
