import argparse
from datetime import datetime, timezone
import os
import db
import fallbacks
import fetcher

DEFAULT_SHORTS_BATCH = int(os.getenv("SHORTS_BATCH_SIZE", "20"))


def run_full_sync(
    include_bilibili: bool = True,
    shorts_limit: int = DEFAULT_SHORTS_BATCH,
    skip_youtube: bool = False,
) -> dict[str, int]:
    db.ensure_seeded()
    has_yt_key = bool(fetcher.API_KEY or os.getenv("YOUTUBE_API_KEY", ""))
    new_youtube = 0 if (skip_youtube or not has_yt_key) else fetcher.run_all()
    new_shorts = fetcher.run_shorts(max_countries=shorts_limit) if (shorts_limit > 0 and has_yt_key) else 0
    fallback_rows = fallbacks.run_fallbacks(
        include_bilibili=include_bilibili,
        refresh_proxies=bool(new_youtube or new_shorts),
    )
    pruned = db.prune_low_views()
    db.rebuild_leaderboard()
    db.set_sync_meta("last_auto_sync_at", datetime.now(timezone.utc).isoformat())
    return {
        "youtube_synced": new_youtube,
        "shorts_synced": new_shorts,
        "fallbacks_synced": fallback_rows,
        "pruned_videos": pruned,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sync global trending videos, Shorts, and regional fallbacks")
    parser.add_argument("--shorts-limit", type=int, default=DEFAULT_SHORTS_BATCH)
    parser.add_argument("--skip-youtube", action="store_true")
    args = parser.parse_args()
    summary = run_full_sync(shorts_limit=args.shorts_limit, skip_youtube=args.skip_youtube)
    print(f"Sync complete: {summary}")
