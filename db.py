from datetime import datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
import re
import threading
from typing import Any
import firebase_admin
from firebase_admin import firestore

APP_DIR = Path(__file__).parent
CONFIG_FILE = APP_DIR / "firebase-applet-config.json"
SEED_SNAPSHOT_FILE = APP_DIR / "seed_snapshot.json.gz"

TOP_N_PER_PLATFORM = 50
STALE_DAYS_BY_PLATFORM = {
    "youtube": 5,
    "shorts": 14,
    "bilibili": 5,
}
MIN_KEEP_PER_PLATFORM = 15
CACHE_TTL_SECONDS = 60

_CLIENT_LOCK = threading.Lock()
_SEED_LOCK = threading.Lock()
_CACHE_LOCK = threading.Lock()

_DB_CLIENT = None
_CACHE: dict[str, tuple[float, Any]] = {}


def load_firebase_config() -> dict[str, Any]:
    if CONFIG_FILE.exists():
        try:
            return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


_CFG = load_firebase_config()
PROJECT_ID = _CFG.get("projectId", "")
DATABASE_ID = _CFG.get("firestoreDatabaseId", "time-capsule-db")


def get_firebase_app():
    if not firebase_admin._apps:
        opts = {"projectId": PROJECT_ID} if PROJECT_ID else {}
        return firebase_admin.initialize_app(options=opts)
    return firebase_admin.get_app()


def get_db():
    global _DB_CLIENT
    if _DB_CLIENT is not None:
        return _DB_CLIENT
    with _CLIENT_LOCK:
        if _DB_CLIENT is None:
            app = get_firebase_app()
            _DB_CLIENT = firestore.client(app=app, database_id=DATABASE_ID)
    return _DB_CLIENT


def _cache_get(key: str):
    now = datetime.now(timezone.utc).timestamp()
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry and entry[0] > now:
            return entry[1]
    return None


def _cache_set(key: str, value: Any, ttl: int = CACHE_TTL_SECONDS) -> None:
    exp = datetime.now(timezone.utc).timestamp() + ttl
    with _CACHE_LOCK:
        if len(_CACHE) > 512:
            _CACHE.clear()
        _CACHE[key] = (exp, value)


def invalidate_cache(country_code: str | None = None) -> None:
    with _CACHE_LOCK:
        if country_code:
            _CACHE.pop(f"country:{country_code.upper()}", None)
            _CACHE.pop("leaderboard", None)
        else:
            _CACHE.clear()


def parse_duration_seconds(raw: str | None) -> int | None:
    if not raw:
        return None
    s = str(raw).strip()
    if s.isdigit():
        return int(s)
    m = re.match(r"^PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$", s, re.IGNORECASE)
    if m and any(m.groups()):
        h = int(m.group(1) or 0)
        mi = int(m.group(2) or 0)
        sec = int(m.group(3) or 0)
        return h * 3600 + mi * 60 + sec
    parts = s.split(":")
    if 2 <= len(parts) <= 3 and all(p.isdigit() for p in parts):
        if len(parts) == 2:
            return int(parts[0]) * 60 + int(parts[1])
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + int(parts[2])
    return None


def _recompute_country_stats(doc: dict[str, Any]) -> dict[str, Any]:
    yt = list(doc.get("youtube") or [])
    sh = list(doc.get("shorts") or [])
    bi = list(doc.get("bilibili") or [])
    all_v = yt + sh + bi
    direct_v = [v for v in all_v if not str(v.get("external_id", "")).startswith("proxy_")]
    return {
        "country_code": str(doc["country_code"]).upper(),
        "youtube": yt,
        "shorts": sh,
        "bilibili": bi,
        "video_count": len(all_v),
        "total_views": sum(int(v.get("views") or 0) for v in all_v),
        "top_views": max((int(v.get("views") or 0) for v in all_v), default=0),
        "direct_count": len(direct_v),
        "direct_views": sum(int(v.get("views") or 0) for v in direct_v),
        "is_proxy": len(direct_v) == 0,
        "updated_at": doc.get("updated_at") or datetime.now(timezone.utc).isoformat(),
    }


def _merge_platform_list(existing: list[dict], incoming: list[dict]) -> tuple[list[dict], int]:
    by_id: dict[str, dict] = {}
    for row in existing:
        eid = str(row.get("external_id") or "")
        if eid:
            by_id[eid] = dict(row)

    touched = 0
    for row in incoming:
        eid = str(row.get("external_id") or "")
        if not eid:
            continue
        prev = by_id.get(eid)
        if prev:
            merged = dict(prev)
            merged["title"] = row.get("title") or prev.get("title") or "Untitled"
            merged["channel"] = row.get("channel") or prev.get("channel") or "Unknown"
            merged["views"] = max(int(prev.get("views") or 0), int(row.get("views") or 0))
            if row.get("duration"):
                merged["duration"] = row["duration"]
            if row.get("thumbnail_url"):
                merged["thumbnail_url"] = row["thumbnail_url"]
            if row.get("embed_url"):
                merged["embed_url"] = row["embed_url"]
            merged["year"] = int(row.get("year") or prev.get("year") or 2026)
            merged["snapshot_date"] = row.get("snapshot_date") or prev.get("snapshot_date") or ""
            by_id[eid] = merged
        else:
            by_id[eid] = {
                "external_id": eid,
                "title": row.get("title") or "Untitled",
                "channel": row.get("channel") or "Unknown",
                "views": int(row.get("views") or 0),
                "duration": row.get("duration") or "",
                "thumbnail_url": row.get("thumbnail_url") or "",
                "embed_url": row.get("embed_url") or "",
                "year": int(row.get("year") or 2026),
                "snapshot_date": row.get("snapshot_date") or "",
            }
        touched += 1

    merged_list = sorted(
        by_id.values(),
        key=lambda x: (int(x.get("views") or 0), str(x.get("snapshot_date") or "")),
        reverse=True,
    )
    return merged_list, touched


def get_country_doc(country_code: str, use_cache: bool = True) -> dict[str, Any] | None:
    cc = country_code.upper()
    cache_key = f"country:{cc}"
    if use_cache:
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached

    snap = get_db().collection("countries").document(cc).get()
    if not snap.exists:
        return None
    data = snap.to_dict() or {}
    data.setdefault("country_code", cc)
    _cache_set(cache_key, data)
    return data


def upsert_country_videos(
    country_code: str,
    rows: list[dict],
    clear_proxy: bool = False,
    remove_ids_from_platform: dict[str, set[str]] | None = None,
) -> int:
    cc = country_code.upper()
    doc_ref = get_db().collection("countries").document(cc)
    snap = doc_ref.get()
    doc = snap.to_dict() if snap.exists else {"country_code": cc, "youtube": [], "shorts": [], "bilibili": []}

    for plat in ("youtube", "shorts", "bilibili"):
        items = list(doc.get(plat) or [])
        if clear_proxy:
            items = [x for x in items if not str(x.get("external_id", "")).startswith("proxy_")]
        if remove_ids_from_platform and plat in remove_ids_from_platform:
            rem = remove_ids_from_platform[plat]
            items = [x for x in items if str(x.get("external_id", "")) not in rem]
        doc[plat] = items

    by_plat: dict[str, list[dict]] = {"youtube": [], "shorts": [], "bilibili": []}
    for r in rows:
        plat = str(r.get("platform") or "youtube").lower()
        if plat in by_plat:
            by_plat[plat].append(r)

    total_touched = 0
    for plat, incoming in by_plat.items():
        if incoming:
            merged, count = _merge_platform_list(doc.get(plat) or [], incoming)
            doc[plat] = merged[:TOP_N_PER_PLATFORM]
            total_touched += count

    doc["updated_at"] = datetime.now(timezone.utc).isoformat()
    final_doc = _recompute_country_stats(doc)
    doc_ref.set(final_doc)
    invalidate_cache(cc)
    return total_touched


def replace_proxy_videos(target_code: str, source_code: str, rows: list[dict]) -> int:
    cc = target_code.upper()
    doc_ref = get_db().collection("countries").document(cc)
    snap = doc_ref.get()
    doc = snap.to_dict() if snap.exists else {"country_code": cc, "youtube": [], "shorts": [], "bilibili": []}

    all_cur = (doc.get("youtube") or []) + (doc.get("shorts") or []) + (doc.get("bilibili") or [])
    if any(not str(x.get("external_id", "")).startswith("proxy_") for x in all_cur):
        return 0

    for plat in ("youtube", "shorts", "bilibili"):
        doc[plat] = [x for x in (doc.get(plat) or []) if not str(x.get("external_id", "")).startswith("proxy_")]

    by_plat: dict[str, list[dict]] = {"youtube": [], "shorts": [], "bilibili": []}
    for r in rows:
        plat = str(r.get("platform") or "youtube").lower()
        if plat in by_plat:
            by_plat[plat].append(r)

    saved = 0
    for plat, incoming in by_plat.items():
        if incoming:
            merged, cnt = _merge_platform_list(doc.get(plat) or [], incoming)
            doc[plat] = merged[:TOP_N_PER_PLATFORM]
            saved += cnt

    doc["updated_at"] = datetime.now(timezone.utc).isoformat()
    doc_ref.set(_recompute_country_stats(doc))
    invalidate_cache(cc)
    return saved


def get_country_videos(country_code: str, platform: str = "all", limit: int = 50) -> list[dict]:
    doc = get_country_doc(country_code)
    if not doc:
        return []
    cc = country_code.upper()
    plat = platform.lower()

    results: list[dict] = []
    target_plats = [plat] if plat in ("youtube", "shorts", "bilibili") else ["youtube", "shorts", "bilibili"]
    for p in target_plats:
        for item in doc.get(p) or []:
            row = dict(item)
            row["country_code"] = cc
            row["platform"] = p
            results.append(row)

    results.sort(key=lambda r: (int(r.get("views") or 0), str(r.get("snapshot_date") or "")), reverse=True)
    return results[:limit]


def get_leaderboard_doc(use_cache: bool = True) -> dict[str, Any]:
    if use_cache:
        cached = _cache_get("leaderboard")
        if cached is not None:
            return cached

    snap = get_db().collection("leaderboard").document("global").get()
    if snap.exists:
        data = snap.to_dict() or {}
        _cache_set("leaderboard", data)
        return data
    return {"leaderboard": [], "total_videos": 0, "countries_count": 0, "by_platform": {}, "updated_at": ""}


def rebuild_leaderboard() -> dict[str, Any]:
    db_client = get_db()
    rows: list[dict[str, Any]] = []
    total_videos = 0
    by_platform = {"youtube": 0, "shorts": 0, "bilibili": 0}

    for snap in db_client.collection("countries").stream():
        d = snap.to_dict() or {}
        cc = str(d.get("country_code") or snap.id).upper()
        yt = d.get("youtube") or []
        sh = d.get("shorts") or []
        bi = d.get("bilibili") or []
        by_platform["youtube"] += len(yt)
        by_platform["shorts"] += len(sh)
        by_platform["bilibili"] += len(bi)
        vc = len(yt) + len(sh) + len(bi)
        total_videos += vc

        all_v = yt + sh + bi
        direct_v = [v for v in all_v if not str(v.get("external_id", "")).startswith("proxy_")]
        rows.append(
            {
                "country_code": cc,
                "video_count": vc,
                "total_views": sum(int(v.get("views") or 0) for v in all_v),
                "top_views": max((int(v.get("views") or 0) for v in all_v), default=0),
                "direct_count": len(direct_v),
                "direct_views": sum(int(v.get("views") or 0) for v in direct_v),
                "shorts_count": len([v for v in sh if not str(v.get("external_id", "")).startswith("proxy_")]),
                "is_proxy": len(direct_v) == 0,
            }
        )

    # Sort direct countries ahead of proxy mirrors by views, with ascending country_code tie-breaker
    rows.sort(
        key=lambda r: (
            -(1 if r["direct_count"] > 0 else 0),
            -r["direct_views"],
            -r["total_views"],
            r["country_code"],
        )
    )

    leaderboard = [
        {
            "rank": idx + 1,
            "country_code": r["country_code"],
            "video_count": r["video_count"],
            "total_views": r["total_views"],
            "top_views": r["top_views"],
            "is_proxy": r["is_proxy"],
            "direct_count": r["direct_count"],
            "shorts_count": r["shorts_count"],
        }
        for idx, r in enumerate(rows)
    ]
    payload = {
        "leaderboard": leaderboard,
        "total_videos": total_videos,
        "countries_count": len(leaderboard),
        "by_platform": {k: v for k, v in by_platform.items() if v > 0},
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    db_client.collection("leaderboard").document("global").set(payload)
    invalidate_cache()
    _cache_set("leaderboard", payload)
    return payload


def _get_sync_state_doc() -> dict[str, Any]:
    snap = get_db().collection("sync_internal").document("state").get()
    return snap.to_dict() if snap.exists else {}


def get_sync_meta(key: str) -> Any:
    return _get_sync_state_doc().get(key)


def set_sync_meta(key: str, value: Any) -> None:
    get_db().collection("sync_internal").document("state").set({key: value}, merge=True)


def get_shorts_sync_timestamps() -> dict[str, str]:
    raw = _get_sync_state_doc().get("shorts_sync_ts")
    return dict(raw) if isinstance(raw, dict) else {}


def set_shorts_sync_timestamp(country_code: str, iso_ts: str) -> None:
    get_db().collection("sync_internal").document("state").set(
        {"shorts_sync_ts": {country_code.upper(): iso_ts}},
        merge=True,
    )


def acquire_sync_lease(ttl_seconds: int = 3600) -> bool:
    """Atomic Firestore transaction lease preventing duplicate concurrent syncs."""
    db_client = get_db()
    state_ref = db_client.collection("sync_internal").document("state")
    now_ts = datetime.now(timezone.utc).timestamp()

    @firestore.transactional
    def _txn(transaction):
        snap = state_ref.get(transaction=transaction)
        data = snap.to_dict() if snap.exists else {}
        lock_until = float(data.get("sync_lock_until") or 0)
        if lock_until > now_ts:
            return False
        transaction.set(state_ref, {"sync_lock_until": now_ts + ttl_seconds}, merge=True)
        return True

    try:
        transaction = db_client.transaction()
        return bool(_txn(transaction))
    except Exception as exc:
        print(f"[db] acquire_sync_lease error: {exc}")
        return False


def release_sync_lease() -> None:
    try:
        get_db().collection("sync_internal").document("state").set({"sync_lock_until": 0}, merge=True)
    except Exception:
        pass


def cleanup_legacy_and_prune(
    doc: dict[str, Any],
    top_n: int = TOP_N_PER_PLATFORM,
    min_keep: int = MIN_KEEP_PER_PLATFORM,
    now_utc: datetime | None = None,
) -> tuple[dict[str, Any], int]:
    """Pure transform evicting legacy/stale items and pruning each platform to Top N."""
    ref_now = now_utc or datetime.now(timezone.utc)
    updated = {
        "country_code": str(doc["country_code"]).upper(),
        "youtube": [],
        "shorts": [],
        "bilibili": [],
    }
    deleted = 0

    shorts_seen: dict[str, dict] = {}
    for s in doc.get("shorts") or []:
        eid = str(s.get("external_id") or "")
        if not eid or s.get("channel") == "Community Submission":
            deleted += 1
            continue
        sd = str(s.get("snapshot_date") or "")
        yr = int(s.get("year") or 2026)
        if (sd and sd < "2026-01-01") or yr < 2026:
            deleted += 1
            continue
        shorts_seen[eid] = dict(s)

    for v in doc.get("youtube") or []:
        eid = str(v.get("external_id") or "")
        if not eid or v.get("channel") == "Community Submission":
            deleted += 1
            continue
        sd = str(v.get("snapshot_date") or "")
        yr = int(v.get("year") or 2026)
        if (sd and sd < "2026-01-01") or yr < 2026:
            deleted += 1
            continue
        secs = parse_duration_seconds(v.get("duration"))
        title_l = str(v.get("title") or "").lower()
        is_short = secs is not None and secs > 0 and (
            secs <= 60 or (secs <= 180 and ("#short" in title_l or "#ytshort" in title_l))
        )
        if is_short:
            if eid not in shorts_seen:
                vid_id = eid[9:] if eid.startswith("proxy_") and len(eid) > 9 else eid
                migrated = dict(v)
                migrated["embed_url"] = f"https://www.youtube.com/shorts/{vid_id}" if vid_id else v.get("embed_url", "")
                shorts_seen[eid] = migrated
            else:
                deleted += 1
            continue
        updated["youtube"].append(dict(v))

    updated["shorts"] = list(shorts_seen.values())
    for b in doc.get("bilibili") or []:
        sd = str(b.get("snapshot_date") or "")
        yr = int(b.get("year") or 2026)
        if (sd and sd < "2026-01-01") or yr < 2026 or b.get("channel") == "Community Submission":
            deleted += 1
            continue
        updated["bilibili"].append(dict(b))

    for plat in ("youtube", "shorts", "bilibili"):
        items = updated[plat]
        if not items:
            continue
        stale_days = STALE_DAYS_BY_PLATFORM.get(plat, 7)
        cutoff = (ref_now - timedelta(days=stale_days)).strftime("%Y-%m-%d")
        fresh = [x for x in items if str(x.get("snapshot_date") or "") >= cutoff]
        if len(fresh) >= min_keep:
            deleted += len(items) - len(fresh)
            items = fresh

        items.sort(
            key=lambda x: (int(x.get("views") or 0), str(x.get("snapshot_date") or "")),
            reverse=True,
        )
        if len(items) > top_n:
            deleted += len(items) - top_n
            items = items[:top_n]
        updated[plat] = items

    updated["updated_at"] = ref_now.isoformat()
    return _recompute_country_stats(updated), deleted


def prune_low_views(
    top_n: int = TOP_N_PER_PLATFORM,
    min_keep: int = MIN_KEEP_PER_PLATFORM,
    now_utc: datetime | None = None,
) -> int:
    db_client = get_db()
    total_deleted = 0
    batch = db_client.batch()
    pending = 0

    for snap in db_client.collection("countries").stream():
        doc = snap.to_dict() or {}
        doc.setdefault("country_code", snap.id)
        cleaned, deleted = cleanup_legacy_and_prune(doc, top_n=top_n, min_keep=min_keep, now_utc=now_utc)
        total_deleted += deleted
        if deleted > 0 or cleaned.get("video_count") != doc.get("video_count"):
            batch.set(snap.reference, cleaned)
            pending += 1
            if pending >= 100:
                batch.commit()
                batch = db_client.batch()
                pending = 0

    if pending > 0:
        batch.commit()
    if total_deleted > 0:
        invalidate_cache()
    return total_deleted


def ensure_seeded() -> bool:
    """Seed Firestore time-capsule-db once from compressed snapshot if empty."""
    with _SEED_LOCK:
        db_client = get_db()
        lb_ref = db_client.collection("leaderboard").document("global")
        if lb_ref.get().exists:
            return False
        if not SEED_SNAPSHOT_FILE.exists():
            return False

        with gzip.open(SEED_SNAPSHOT_FILE, "rb") as gz:
            payload = json.loads(gz.read().decode("utf-8"))
        countries = payload.get("countries") or {}
        if not countries:
            return False

        now_iso = datetime.now(timezone.utc).isoformat()
        latest_snap = ""
        batch = db_client.batch()
        pending = 0

        for cc, doc in countries.items():
            doc["updated_at"] = now_iso
            for plat in ("youtube", "shorts", "bilibili"):
                for item in doc.get(plat) or []:
                    sd = str(item.get("snapshot_date") or "")
                    if sd > latest_snap:
                        latest_snap = sd
            batch.set(db_client.collection("countries").document(cc.upper()), doc)
            pending += 1
            if pending >= 100:
                batch.commit()
                batch = db_client.batch()
                pending = 0

        if pending > 0:
            batch.commit()

        state_seed: dict[str, Any] = {"shorts_sync_ts": {}, "sync_lock_until": 0}
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if latest_snap == today:
            state_seed["last_auto_sync_at"] = now_iso
        db_client.collection("sync_internal").document("state").set(state_seed, merge=True)
        rebuild_leaderboard()
        return True
