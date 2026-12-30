# Time Capsule — Live Global Trending Globe

An interactive 3D WebGL world globe that tracks and ranks live trending **YouTube videos** and **YouTube Shorts** across **249 countries and territories**, updated automatically every 6 hours.

**Live App:** [timecapsule-live.cloud.run](https://timecapsule-live.cloud.run/)

---

## Features

- **Interactive 3D Globe:** Textured continents and oceans with normal-mapped relief shading, 15° lat/lon graticule grid, atmospheric rim glow, single-draw-call country borders, and glowing elevated highlights for the selected territory.
- **Mobile & Desktop Optimized:** Local bundled & gzipped static assets (`/assets/`), adaptive pixel-ratio caps, unified single-pointer touch tap + coastal proximity lookup, collapsible compact leaderboard on mobile screens, and WebGL fallback support.
- **Live Country Leaderboard & Feeds:** Filter each country's trending feed by **All**, **YouTube**, **Shorts**, or personal **Saved** bookmarks (`top 50` videos and `top 50` Shorts ranked strictly by public views).
- **Automated 6-Hour Sync & Pruning:** Background scheduler refreshes YouTube trending charts, batches YouTube Shorts discovery across global markets, updates Bilibili popular charts for China (`CN`), prunes stale off-chart items automatically, and rebuilds the global leaderboard.
- **User Accounts & Compliance Pages:** Optional Google Sign-In for saving favorite trends and submitting sponsor/contact inquiries, plus built-in `/about`, `/privacy`, `/contact`, `/ads.txt`, `/robots.txt`, and `/sitemap.xml` routes.

---

## Project Structure

```text
time-capsule/
├── main.py                     # FastAPI server, static asset caching/gzip, API routes & 6h scheduler
├── db.py                       # Cloud Firestore persistence, seeding & leaderboard aggregation
├── fetcher.py                  # YouTube Data API v3 video & quota-safe Shorts batch fetcher
├── fallbacks.py                # Regional proxies & Bilibili chart support
├── sync_live.py                # Full sync orchestration (CLI + scheduled cycles)
├── frontend/
│   ├── index.html              # 3D globe UI, mobile touch controls & trending drawer
│   └── assets/                 # Bundled globe.gl, topojson-client, countries-50m.json & baked textures
├── firestore.rules             # Firestore security rules for user watchlists & inquiries
├── firebase-blueprint.json     # Data model schema
├── firebase-applet-config.json # Public Firebase Web app configuration
├── seed_snapshot.json.gz       # Initial pre-seeded global dataset
├── requirements.txt            # Python dependencies
└── Procfile                    # Production web process entrypoint
```

---

## Running Locally

### 1. Prerequisites
- Python 3.12+ (or Python 3.13)
- A Google Cloud / Firebase project with Firestore enabled (or local Google Application Default Credentials)
- A YouTube Data API v3 key (optional for read-only exploration using seed data)

### 2. Install Dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure Environment Variables

Create a `.env` file (excluded from git via `.gitignore`):

```env
YOUTUBE_API_KEY=your_youtube_data_api_v3_key
ADMIN_TOKEN=your_strong_admin_token
AUTO_SYNC_HOURS=6
SHORTS_BATCH_SIZE=20
ALLOWED_ORIGINS=*
SPONSOR_EMAIL=your_contact_email@example.com
```

Optional monetization / support settings:
- `SUPPORT_URL` and `SUPPORT_LABEL` (e.g., Ko-fi / Buy Me a Coffee link)
- `ADSENSE_CLIENT_ID` and `ADSENSE_SLOT_DRAWER`
- `CREATOR_TOOLS_JSON` (JSON array of `{"label": "...", "url": "..."}`)

### 4. Start the Server

```bash
python3 main.py
```

Open `http://localhost:8000` in your browser.

---

## API Endpoints

| Endpoint | Method | Description |
| --- | --- | --- |
| `/` | `GET` | Serves the 3D Globe web UI |
| `/api/leaderboard` | `GET` | Global territory rankings by total trending views |
| `/api/videos` | `GET` | Ranked trending videos/Shorts (`?country=IN&platform=all&limit=50`) |
| `/api/countries` | `GET` | Covered territory list & video counts |
| `/api/insights` | `GET` | Summary metrics and top markets |
| `/api/config` | `GET` | Public client configuration & monetization settings |
| `/api/status` | `GET` | Health & 6-hour scheduler sync timing |
| `/api/archive/run` | `POST` | Trigger manual sync (protected by `ADMIN_TOKEN` or admin auth) |
| `/health` | `GET` | Liveness check |
| `/about`, `/privacy`, `/contact` | `GET` | Standalone info, YouTube Terms/Privacy, and sponsor pages |
| `/ads.txt`, `/robots.txt`, `/sitemap.xml` | `GET` | Search indexing and ad verification routes |

---

## Tech Stack

- **Backend:** FastAPI, Uvicorn, Python, Cloud Firestore, Firebase Admin SDK
- **Frontend:** HTML5, Vanilla JS, Globe.gl / Three.js, TopoJSON Client, Firebase Web SDK
- **Hosting:** Google Cloud Run (`asia-southeast1`)
