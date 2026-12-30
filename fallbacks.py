from datetime import datetime, timezone
import json
import urllib.request
import db

REGION_FALLBACKS = {
    "CN": ("bilibili", None),
    "IR": ("proxy", "AE"),
    "KP": ("proxy", "KR"),
    "SD": ("proxy", "EG"),
    "SS": ("proxy", "KE"),
    "TM": ("proxy", "TR"),
    "UZ": ("proxy", "KZ"),
    "ER": ("proxy", "EG"),
    "TJ": ("proxy", "KZ"),
    "ET": ("proxy", "KE"),
    "AD": ("proxy", "ES"),
    "AF": ("proxy", "PK"),
    "AG": ("proxy", "JM"),
    "AI": ("proxy", "JM"),
    "AO": ("proxy", "PT"),
    "AQ": ("proxy", "NZ"),
    "AS": ("proxy", "US"),
    "AW": ("proxy", "NL"),
    "AX": ("proxy", "FI"),
    "BB": ("proxy", "JM"),
    "BF": ("proxy", "SN"),
    "BI": ("proxy", "UG"),
    "BJ": ("proxy", "NG"),
    "BL": ("proxy", "FR"),
    "BM": ("proxy", "US"),
    "BN": ("proxy", "MY"),
    "BQ": ("proxy", "NL"),
    "BS": ("proxy", "US"),
    "BT": ("proxy", "IN"),
    "BV": ("proxy", "NO"),
    "BW": ("proxy", "ZA"),
    "BZ": ("proxy", "GT"),
    "CC": ("proxy", "AU"),
    "CD": ("proxy", "KE"),
    "CF": ("proxy", "SN"),
    "CG": ("proxy", "SN"),
    "CI": ("proxy", "SN"),
    "CK": ("proxy", "NZ"),
    "CM": ("proxy", "NG"),
    "CU": ("proxy", "MX"),
    "CV": ("proxy", "PT"),
    "CW": ("proxy", "NL"),
    "CX": ("proxy", "AU"),
    "DJ": ("proxy", "KE"),
    "DM": ("proxy", "JM"),
    "EH": ("proxy", "MA"),
    "FJ": ("proxy", "AU"),
    "FK": ("proxy", "GB"),
    "FM": ("proxy", "PH"),
    "FO": ("proxy", "DK"),
    "GA": ("proxy", "SN"),
    "GD": ("proxy", "JM"),
    "GF": ("proxy", "FR"),
    "GG": ("proxy", "GB"),
    "GL": ("proxy", "DK"),
    "GM": ("proxy", "SN"),
    "GN": ("proxy", "SN"),
    "GP": ("proxy", "FR"),
    "GQ": ("proxy", "ES"),
    "GS": ("proxy", "GB"),
    "GU": ("proxy", "US"),
    "GW": ("proxy", "PT"),
    "GY": ("proxy", "JM"),
    "HM": ("proxy", "AU"),
    "HT": ("proxy", "DO"),
    "IM": ("proxy", "GB"),
    "IO": ("proxy", "GB"),
    "JE": ("proxy", "GB"),
    "KG": ("proxy", "KZ"),
    "KI": ("proxy", "AU"),
    "KM": ("proxy", "TZ"),
    "KN": ("proxy", "JM"),
    "KY": ("proxy", "JM"),
    "LC": ("proxy", "JM"),
    "LR": ("proxy", "GH"),
    "LS": ("proxy", "ZA"),
    "MC": ("proxy", "FR"),
    "MF": ("proxy", "FR"),
    "MG": ("proxy", "TZ"),
    "MH": ("proxy", "US"),
    "ML": ("proxy", "SN"),
    "MM": ("proxy", "TH"),
    "MO": ("proxy", "HK"),
    "MP": ("proxy", "US"),
    "MQ": ("proxy", "FR"),
    "MR": ("proxy", "MA"),
    "MS": ("proxy", "GB"),
    "MU": ("proxy", "ZA"),
    "MV": ("proxy", "LK"),
    "MW": ("proxy", "TZ"),
    "MZ": ("proxy", "ZA"),
    "NA": ("proxy", "ZA"),
    "NC": ("proxy", "FR"),
    "NE": ("proxy", "NG"),
    "NF": ("proxy", "AU"),
    "NR": ("proxy", "AU"),
    "NU": ("proxy", "NZ"),
    "PF": ("proxy", "FR"),
    "PM": ("proxy", "FR"),
    "PN": ("proxy", "NZ"),
    "PS": ("proxy", "JO"),
    "PW": ("proxy", "PH"),
    "RE": ("proxy", "FR"),
    "RW": ("proxy", "UG"),
    "SB": ("proxy", "PG"),
    "SC": ("proxy", "KE"),
    "SH": ("proxy", "GB"),
    "SJ": ("proxy", "NO"),
    "SL": ("proxy", "GH"),
    "SM": ("proxy", "IT"),
    "SO": ("proxy", "KE"),
    "SR": ("proxy", "NL"),
    "ST": ("proxy", "PT"),
    "SX": ("proxy", "NL"),
    "SY": ("proxy", "JO"),
    "SZ": ("proxy", "ZA"),
    "TC": ("proxy", "GB"),
    "TD": ("proxy", "NG"),
    "TF": ("proxy", "FR"),
    "TG": ("proxy", "GH"),
    "TK": ("proxy", "NZ"),
    "TL": ("proxy", "ID"),
    "TO": ("proxy", "NZ"),
    "TT": ("proxy", "JM"),
    "TV": ("proxy", "AU"),
    "UM": ("proxy", "US"),
    "VA": ("proxy", "IT"),
    "VC": ("proxy", "JM"),
    "VG": ("proxy", "GB"),
    "VI": ("proxy", "US"),
    "VU": ("proxy", "AU"),
    "WF": ("proxy", "FR"),
    "WS": ("proxy", "NZ"),
    "XK": ("proxy", "AL"),
    "YT": ("proxy", "FR"),
    "ZM": ("proxy", "ZW"),
}

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def fetch_bilibili_cn(limit: int = 50) -> int:
    url = f"https://api.bilibili.com/x/web-interface/popular?ps={limit}&pn=1"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": "https://www.bilibili.com/",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        print(f"[fallback:CN] Bilibili fetch failed: {exc}")
        return 0

    items = (payload.get("data") or {}).get("list") or []
    if not items:
        return 0

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    year = datetime.now(timezone.utc).year
    rows = []
    for item in items[:limit]:
        bvid = item.get("bvid") or str(item.get("aid", ""))
        if not bvid:
            continue
        stat = item.get("stat") or {}
        owner = item.get("owner") or {}
        thumb = item.get("pic") or ""
        if thumb.startswith("//"):
            thumb = "https:" + thumb
        rows.append(
            {
                "country_code": "CN",
                "platform": "bilibili",
                "external_id": bvid,
                "title": item.get("title") or "Bilibili Trending",
                "channel": owner.get("name") or "Bilibili",
                "views": int(stat.get("view") or 0),
                "duration": str(item.get("duration") or ""),
                "thumbnail_url": thumb,
                "embed_url": f"https://www.bilibili.com/video/{bvid}",
                "year": year,
                "snapshot_date": today,
            }
        )

    return db.upsert_country_videos("CN", rows)


def run_fallbacks(include_bilibili: bool = True, refresh_proxies: bool = False) -> int:
    total = 0
    if include_bilibili:
        total += fetch_bilibili_cn()

    if refresh_proxies:
        source_cache: dict[str, dict | None] = {}
        for code, (mode, proxy_from) in REGION_FALLBACKS.items():
            if mode != "proxy" or not proxy_from:
                continue
            if proxy_from not in source_cache:
                source_cache[proxy_from] = db.get_country_doc(proxy_from, use_cache=False)
            src_doc = source_cache[proxy_from]
            if not src_doc:
                continue

            rows = []
            for plat in ("youtube", "shorts"):
                for r in (src_doc.get(plat) or [])[:50]:
                    if str(r.get("external_id", "")).startswith("proxy_"):
                        continue
                    rows.append(
                        {
                            "platform": plat,
                            "external_id": f"proxy_{proxy_from}_{r['external_id']}",
                            "title": f"[{proxy_from} Proxy] {r['title']}",
                            "channel": r.get("channel") or "Unknown",
                            "views": int(r.get("views") or 0),
                            "duration": r.get("duration") or "",
                            "thumbnail_url": r.get("thumbnail_url") or "",
                            "embed_url": r.get("embed_url") or "",
                            "year": int(r.get("year") or 2026),
                            "snapshot_date": r.get("snapshot_date") or "",
                        }
                    )
            if rows:
                total += db.replace_proxy_videos(code, proxy_from, rows)

    return total
