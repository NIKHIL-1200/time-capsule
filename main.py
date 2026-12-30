from contextlib import asynccontextmanager
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import threading
import urllib.request
from urllib.parse import urlparse
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from firebase_admin import auth as fb_auth
from starlette.middleware.gzip import GZipMiddleware
import db
import sync_live

FRONTEND_FILE = Path(__file__).parent / "frontend" / "index.html"
ASSETS_DIR = (FRONTEND_FILE.parent / "assets").resolve()
ADMIN_EMAIL = "nikhilkumbana12@gmail.com"
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "")
AUTO_SYNC_HOURS = float(os.getenv("AUTO_SYNC_HOURS", "6"))
SHORTS_BATCH_SIZE = int(os.getenv("SHORTS_BATCH_SIZE", "20"))
_RAW_ORIGINS = os.getenv("ALLOWED_ORIGINS", "*").strip()
ALLOWED_ORIGINS = ["*"] if _RAW_ORIGINS == "*" else [o.strip() for o in _RAW_ORIGINS.split(",") if o.strip()]

ALLOWED_THUMB_HOSTS = {
    "i0.hdslb.com",
    "i1.hdslb.com",
    "i2.hdslb.com",
    "archive.ph",
}
_THUMB_CACHE: dict[str, tuple[bytes, str]] = {}
_THUMB_CACHE_MAX = 256
_MAX_THUMB_BYTES = 5 * 1024 * 1024

_COUNTRY_NAMES_FALLBACK = {
    "IN": "India", "US": "United States", "BR": "Brazil", "GB": "United Kingdom",
    "JP": "Japan", "KR": "South Korea", "DE": "Germany", "FR": "France",
    "CN": "China", "CA": "Canada", "AU": "Australia", "MX": "Mexico",
    "ID": "Indonesia", "SA": "Saudi Arabia", "TR": "Turkey", "MT": "Malta",
}


def _public_monetization_config() -> dict:
    tools = []
    raw_tools = os.getenv("CREATOR_TOOLS_JSON", "").strip()
    if raw_tools:
        try:
            parsed = json.loads(raw_tools)
            if isinstance(parsed, list):
                tools = [t for t in parsed if isinstance(t, dict) and t.get("label") and t.get("url")]
        except Exception:
            tools = []
    return {
        "adsense_client": os.getenv("ADSENSE_CLIENT_ID", "").strip(),
        "adsense_slot_drawer": os.getenv("ADSENSE_SLOT_DRAWER", "").strip(),
        "support_url": os.getenv("SUPPORT_URL", "").strip(),
        "support_label": os.getenv("SUPPORT_LABEL", "Support Time Capsule").strip() or "Support Time Capsule",
        "sponsor_email": os.getenv("SPONSOR_EMAIL", ADMIN_EMAIL).strip() or ADMIN_EMAIL,
        "creator_tools": tools,
    }


def _seconds_until_next_sync(interval_hours: float = AUTO_SYNC_HOURS) -> int | None:
    if interval_hours <= 0:
        return None
    raw = db.get_sync_meta("last_auto_sync_at")
    if not raw:
        return 0
    try:
        last_dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        elapsed = (datetime.now(timezone.utc) - last_dt).total_seconds()
        return max(0, int(interval_hours * 3600 - elapsed))
    except ValueError:
        return 0


def _run_scheduled_cycle(shorts_limit: int = SHORTS_BATCH_SIZE) -> dict | None:
    if not db.acquire_sync_lease(ttl_seconds=3600):
        return None
    try:
        return sync_live.run_full_sync(shorts_limit=shorts_limit)
    except Exception as exc:
        print(f"[scheduler] Sync cycle error: {exc}")
        return None
    finally:
        db.release_sync_lease()


def _maybe_trigger_stale_sync_async() -> None:
    if AUTO_SYNC_HOURS <= 0:
        return
    due = _seconds_until_next_sync(AUTO_SYNC_HOURS)
    if due is not None and due <= 0:
        t = threading.Thread(target=_run_scheduled_cycle, args=(SHORTS_BATCH_SIZE,), daemon=True)
        t.start()


def _scheduler_worker(stop_event: threading.Event) -> None:
    if stop_event.wait(5):
        return
    try:
        db.ensure_seeded()
    except Exception as exc:
        print(f"[startup] Seed check skipped/deferred: {exc}")
    while not stop_event.is_set():
        if AUTO_SYNC_HOURS > 0:
            due = _seconds_until_next_sync(AUTO_SYNC_HOURS)
            if due is not None and due <= 0:
                print("[scheduler] Starting automatic 6-hour sync cycle...")
                summary = _run_scheduled_cycle(shorts_limit=SHORTS_BATCH_SIZE)
                if summary is not None:
                    print(f"[scheduler] Cycle finished: {summary}")
        if stop_event.wait(60):
            break


@asynccontextmanager
async def lifespan(_app: FastAPI):
    try:
        db.get_firebase_app()
    except Exception as exc:
        print(f"[startup] Initialization note: {exc}")
    stop_event = threading.Event()
    worker = None
    if AUTO_SYNC_HOURS > 0:
        worker = threading.Thread(target=_scheduler_worker, args=(stop_event,), daemon=True, name="tc-auto-sync")
        worker.start()
    try:
        yield
    finally:
        stop_event.set()
        if worker and worker.is_alive():
            worker.join(timeout=2)


class ApiCacheMiddleware:
    def __init__(self, asgi_app):
        self.asgi_app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") != "GET":
            await self.asgi_app(scope, receive, send)
            return
        path = scope.get("path", "")
        if path == "/api/config":
            cache_val = b"public, max-age=300"
        elif path in ("/api/leaderboard", "/api/countries", "/api/insights"):
            cache_val = b"public, max-age=60, stale-while-revalidate=300"
        elif path == "/api/videos":
            cache_val = b"public, max-age=45, stale-while-revalidate=180"
        else:
            await self.asgi_app(scope, receive, send)
            return

        async def send_wrapper(message):
            if message["type"] == "http.response.start" and message.get("status") == 200:
                headers = list(message.get("headers", []))
                if not any(k.lower() == b"cache-control" for k, _ in headers):
                    headers.append((b"cache-control", cache_val))
                    message = {**message, "headers": headers}
            await send(message)

        await self.asgi_app(scope, receive, send_wrapper)


app = FastAPI(title="Time Capsule API", lifespan=lifespan)
app.add_middleware(ApiCacheMiddleware)
app.add_middleware(GZipMiddleware, minimum_size=500)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


def _render_info_page(title: str, description: str, body_html: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{html.escape(title)} — Time Capsule</title>
  <meta name="description" content="{html.escape(description)}" />
  <meta name="robots" content="index, follow" />
  <style>
    body {{
      margin: 0; font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
      background: radial-gradient(circle at 50% 0%, #152b45 0%, #08121e 65%);
      color: #eef4fb; line-height: 1.65;
    }}
    main {{ max-width: 780px; margin: 0 auto; padding: 48px 20px 72px; }}
    .nav {{ display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 32px; }}
    .nav a {{
      color: #93c5fd; text-decoration: none; font-size: 14px; font-weight: 600;
      padding: 7px 14px; border-radius: 999px; border: 1px solid rgba(148,163,184,0.22);
      background: rgba(24,36,52,0.75);
    }}
    .nav a:hover {{ border-color: #60b8f7; color: #fff; }}
    article {{
      background: rgba(21,32,48,0.88); border: 1px solid rgba(165,192,222,0.16);
      border-radius: 20px; padding: 28px 26px; box-shadow: 0 20px 50px rgba(0,0,0,0.45);
    }}
    h1 {{ margin-top: 0; font-size: 28px; }}
    h2 {{ margin-top: 24px; font-size: 18px; color: #93c5fd; }}
    a {{ color: #60b8f7; }}
    p, li {{ color: #cbd5e1; }}
  </style>
</head>
<body>
  <main>
    <nav class="nav" aria-label="Site navigation">
      <a href="/">← Back to 3D Globe</a>
      <a href="/about">About &amp; Methodology</a>
      <a href="/privacy">Privacy Policy</a>
      <a href="/contact">Contact &amp; Sponsor</a>
    </nav>
    <article>{body_html}</article>
  </main>
</body>
</html>"""


@app.get("/")
def serve_ui():
    return FileResponse(
        FRONTEND_FILE,
        headers={"Cache-Control": "public, max-age=120"},
    )


@app.get("/assets/{asset_name:path}")
def serve_asset(asset_name: str):
    if not asset_name or "\\" in asset_name:
        raise HTTPException(status_code=404, detail="Asset not found")
    target = (ASSETS_DIR / asset_name).resolve()
    try:
        target.relative_to(ASSETS_DIR)
    except ValueError:
        raise HTTPException(status_code=404, detail="Asset not found")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Asset not found")
    return FileResponse(
        target,
        headers={"Cache-Control": "public, max-age=604800, immutable"},
    )


@app.get("/about", response_class=HTMLResponse)
def page_about():
    lb = db.get_leaderboard_doc()
    total = int(lb.get("total_videos") or 0)
    countries = int(lb.get("countries_count") or 0)
    top5 = ", ".join(_COUNTRY_NAMES_FALLBACK.get(r["country_code"], r["country_code"]) for r in (lb.get("leaderboard") or [])[:5])
    return _render_info_page(
        "About & Methodology",
        "How Time Capsule tracks global trending YouTube videos and Shorts across 249 territories every 6 hours.",
        f"""
        <h1>About Time Capsule</h1>
        <p><strong>Time Capsule</strong> is an interactive 3D global trend explorer tracking live viral YouTube videos, localized YouTube Shorts, and regional trending charts across <strong>{countries or 249} territories</strong> (currently monitoring <strong>{total:,} trending entries</strong>).</p>
        <h2>How Rankings &amp; Refresh Work</h2>
        <ul>
          <li><strong>Country View Ranking:</strong> Each country lists up to 50 top YouTube videos and 50 YouTube Shorts ranked strictly by public view count.</li>
          <li><strong>Automatic 6-Hour Updates:</strong> Feeds rotate across countries every 6 hours to surface fresh regional trends and prune stale entries (videos unseen after 5 days and Shorts unseen after 14 days are rotated out while preserving at least 15 active items per feed).</li>
          <li><strong>Regional Fallbacks:</strong> For territories where regional charts are unavailable via YouTube, Time Capsule displays China's public Bilibili popular chart or transparent neighbor charts clearly labeled as regional proxies.</li>
        </ul>
        {"<p><strong>Current Leading Territories:</strong> " + html.escape(top5) + ".</p>" if top5 else ""}
        <h2>Attribution</h2>
        <p>YouTube video titles, channels, view counts, durations, and thumbnails are retrieved via <strong>YouTube API Services</strong> and link directly to the creators' original watch and Shorts pages on YouTube.</p>
        """,
    )


@app.get("/privacy", response_class=HTMLResponse)
def page_privacy():
    email = html.escape(_public_monetization_config()["sponsor_email"])
    return _render_info_page(
        "Privacy Policy & Terms",
        "Time Capsule Privacy Policy, YouTube API Services disclosure, cookies, and Google AdSense notice.",
        f"""
        <h1>Privacy Policy</h1>
        <p><em>Last updated: {datetime.now(timezone.utc).strftime("%B %d, %Y")}</em></p>
        <p>Time Capsule operates as a global trending video discovery website. We respect visitor privacy and limit data collection strictly to features you explicitly use.</p>
        <h2>YouTube API Services Disclosure</h2>
        <p>Time Capsule uses <strong>YouTube API Services</strong> to display public trending video metadata (titles, channels, thumbnails, view counts, and durations). By using Time Capsule, you acknowledge and agree to be bound by the <a href="https://www.youtube.com/t/terms" target="_blank" rel="noopener noreferrer">YouTube Terms of Service</a> and the <a href="https://policies.google.com/privacy" target="_blank" rel="noopener noreferrer">Google Privacy Policy</a>.</p>
        <h2>Data We Collect &amp; Storage</h2>
        <ul>
          <li><strong>Public Browsing:</strong> Spinning the 3D globe and viewing trending charts requires no account or login.</li>
          <li><strong>Optional Google Sign-In Watchlist &amp; Contact Forms:</strong> If you choose to sign in with Google to bookmark trending videos or submit a sponsor/contact message, we store your account identifier and the items or message you submit so you can view or delete your saved items at any time.</li>
          <li><strong>Metadata Refresh:</strong> Public video snapshots are automatically refreshed or evicted within 5 to 14 days.</li>
        </ul>
        <h2>Cookies &amp; Third-Party Advertising</h2>
        <p>Third-party vendors, including Google, may use cookies or similar technologies to serve ads based on your prior visits to this website or other websites when advertising is enabled. You may opt out of personalized advertising by visiting <a href="https://myadcenter.google.com/" target="_blank" rel="noopener noreferrer">Google Ads Settings</a>.</p>
        <h2>Contact &amp; Data Deletion</h2>
        <p>For privacy questions, content removal, or account deletion requests, email <a href="mailto:{email}">{email}</a>.</p>
        """,
    )


@app.get("/contact", response_class=HTMLResponse)
def page_contact():
    mon = _public_monetization_config()
    email = html.escape(mon["sponsor_email"])
    support_html = (
        f'<p><a href="{html.escape(mon["support_url"])}" target="_blank" rel="noopener noreferrer">{html.escape(mon["support_label"])}</a></p>'
        if mon["support_url"]
        else ""
    )
    return _render_info_page(
        "Contact & Sponsorships",
        "Reach Time Capsule for sponsorships, creator partnerships, or support.",
        f"""
        <h1>Contact &amp; Partnerships</h1>
        <p>Want to sponsor Time Capsule, feature a creator tool, report an issue, or ask a question?</p>
        <h2>Direct Email</h2>
        <p>Email: <a href="mailto:{email}">{email}</a></p>
        {support_html}
        <h2>Interactive Sponsor Inquiry</h2>
        <p>You can also send a message directly inside the <strong>Contact &amp; Sponsor</strong> panel on the <a href="/">main Time Capsule globe</a>.</p>
        """,
    )


@app.get("/ads.txt", response_class=PlainTextResponse)
def ads_txt():
    line = os.getenv("ADS_TXT_LINE", "").strip()
    if line:
        return f"{line}\n"
    return "# Google AdSense publisher entry can be configured via ADS_TXT_LINE.\n"


@app.get("/health")
def health_check():
    return {"status": "ok"}


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots_txt(request: Request):
    base = str(request.base_url).rstrip("/")
    return f"User-agent: *\nAllow: /\nDisallow: /api/archive/\nSitemap: {base}/sitemap.xml\n"


@app.get("/sitemap.xml")
def sitemap_xml(request: Request):
    base = str(request.base_url).rstrip("/")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    urls = [
        ("/", "hourly", "1.0"),
        ("/about", "daily", "0.8"),
        ("/privacy", "monthly", "0.6"),
        ("/contact", "monthly", "0.6"),
    ]
    items = "\n".join(
        f"  <url>\n    <loc>{base}{path}</loc>\n    <lastmod>{today}</lastmod>\n    <changefreq>{freq}</changefreq>\n    <priority>{prio}</priority>\n  </url>"
        for path, freq, prio in urls
    )
    xml = f'<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n{items}\n</urlset>\n'
    return Response(content=xml, media_type="application/xml")


@app.get("/api/config")
def get_public_config():
    cfg = db.load_firebase_config()
    firebase_public = {
        k: cfg[k]
        for k in ("apiKey", "appId", "authDomain", "messagingSenderId", "projectId", "storageBucket", "firestoreDatabaseId")
        if k in cfg
    }
    return {
        "firebase": firebase_public,
        "monetization": _public_monetization_config(),
    }


@app.get("/api/insights")
def get_insights():
    db.ensure_seeded()
    lb_doc = db.get_leaderboard_doc()
    board = lb_doc.get("leaderboard") or []
    top_countries = [
        {
            "rank": r["rank"],
            "country_code": r["country_code"],
            "total_views": r["total_views"],
            "video_count": r["video_count"],
        }
        for r in board[:8]
    ]
    return {
        "total_videos": lb_doc.get("total_videos", 0),
        "countries": lb_doc.get("countries_count", len(board)),
        "by_platform": lb_doc.get("by_platform", {}),
        "updated_at": lb_doc.get("updated_at", ""),
        "top_countries": top_countries,
    }


@app.get("/api/status")
def get_status():
    db.ensure_seeded()
    lb_doc = db.get_leaderboard_doc()
    lock_until = float(db.get_sync_meta("sync_lock_until") or 0)
    sync_in_progress = lock_until > datetime.now(timezone.utc).timestamp()

    return {
        "status": "ok",
        "total_videos": lb_doc.get("total_videos", 0),
        "countries": lb_doc.get("countries_count", 0),
        "by_platform": lb_doc.get("by_platform", {}),
        "sync_interval_hours": AUTO_SYNC_HOURS,
        "shorts_batch_size": SHORTS_BATCH_SIZE,
        "last_auto_sync_at": db.get_sync_meta("last_auto_sync_at"),
        "next_sync_in_seconds": _seconds_until_next_sync(AUTO_SYNC_HOURS),
        "sync_in_progress": sync_in_progress,
    }


@app.get("/api/thumb")
def proxy_thumb(url: str):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in ALLOWED_THUMB_HOSTS:
        return Response(status_code=400)

    cached = _THUMB_CACHE.get(url)
    if cached is not None:
        data, ctype = cached
        return Response(content=data, media_type=ctype, headers={"Cache-Control": "public, max-age=86400"})

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Referer": "https://www.bilibili.com/",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            ctype = (resp.headers.get("Content-Type") or "image/jpeg").split(";")[0].strip().lower()
            if not ctype.startswith("image/"):
                return Response(status_code=415)
            data = resp.read(_MAX_THUMB_BYTES + 1)
            if len(data) > _MAX_THUMB_BYTES:
                return Response(status_code=413)
        if len(_THUMB_CACHE) >= _THUMB_CACHE_MAX:
            _THUMB_CACHE.clear()
        _THUMB_CACHE[url] = (data, ctype)
        return Response(content=data, media_type=ctype, headers={"Cache-Control": "public, max-age=86400"})
    except Exception:
        return Response(status_code=502)


@app.get("/api/videos")
def get_videos(
    country: str = Query(..., min_length=2, max_length=2),
    platform: str = "all",
    limit: int = Query(50, ge=1, le=200),
):
    db.ensure_seeded()
    _maybe_trigger_stale_sync_async()
    rows = db.get_country_videos(country, platform=platform, limit=limit)
    return {"country": country.upper(), "count": len(rows), "videos": rows}


@app.get("/api/countries")
def get_countries():
    db.ensure_seeded()
    lb_doc = db.get_leaderboard_doc()
    return {"countries": lb_doc.get("leaderboard") or []}


@app.get("/api/leaderboard")
def get_leaderboard():
    db.ensure_seeded()
    _maybe_trigger_stale_sync_async()
    lb_doc = db.get_leaderboard_doc()
    board = lb_doc.get("leaderboard") or []
    return {"count": len(board), "leaderboard": board}


def _authorize_admin(authorization: str | None, x_admin_token: str | None) -> None:
    if ADMIN_TOKEN and x_admin_token == ADMIN_TOKEN:
        return
    if authorization and authorization.startswith("Bearer "):
        token = authorization.split(" ", 1)[1].strip()
        try:
            decoded = fb_auth.verify_id_token(token, app=db.get_firebase_app())
            if decoded.get("email") == ADMIN_EMAIL and decoded.get("email_verified") is True:
                return
        except Exception:
            pass
    raise HTTPException(status_code=403, detail="Admin authorization required")


@app.post("/api/archive/run")
def run_archive(
    shorts_limit: int = Query(SHORTS_BATCH_SIZE, ge=0, le=120),
    authorization: str | None = Header(default=None),
    x_admin_token: str | None = Header(default=None),
):
    _authorize_admin(authorization, x_admin_token)
    if not db.acquire_sync_lease(ttl_seconds=3600):
        return {"status": "busy", "message": "Sync already in progress"}
    try:
        summary = sync_live.run_full_sync(shorts_limit=shorts_limit)
        return {"status": "ok", **summary}
    finally:
        db.release_sync_lease()


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8080"))
    host = "0.0.0.0" if os.getenv("K_SERVICE") else "127.0.0.1"
    print(f"Time Capsule listening on http://localhost:{port}")
    uvicorn.run(app, host=host, port=port)
