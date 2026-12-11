#!/usr/bin/env python3
"""One-time script: merge seen_stories_seed.json into seen_stories.json.

Idempotent: running it twice produces no changes.
"""
import json
from pathlib import Path

from story_history import HISTORY_FILE, _event_key, normalize_title

SEED_FILE = Path(__file__).parent / "seen_stories_seed.json"


def main() -> None:
    seed_entries = json.loads(SEED_FILE.read_text())["entries"]

    # Deduplicate seed itself: keep earliest date_sent per URL
    seed_by_url: dict[str, dict] = {}
    for e in seed_entries:
        url = e.get("url", "")
        if not url:
            continue
        if url not in seed_by_url or e["date_sent"] < seed_by_url[url]["date_sent"]:
            seed_by_url[url] = e

    existing_entries: list[dict] = []
    if HISTORY_FILE.exists():
        existing_entries = json.loads(HISTORY_FILE.read_text()).get("entries", [])

    existing_urls = {e["url"] for e in existing_entries if e.get("url")}

    added = 0
    for url, e in seed_by_url.items():
        if url in existing_urls:
            continue
        headline = e.get("headline", "")
        existing_entries.append({
            "date_sent": e["date_sent"],
            "url": url,
            "normalized_title": normalize_title(headline) if headline else "",
            "event_key": _event_key(headline) if headline else "",
            "headline": headline,
        })
        existing_urls.add(url)
        added += 1

    existing_entries.sort(key=lambda e: e.get("date_sent", ""))
    HISTORY_FILE.write_text(json.dumps({"entries": existing_entries}, indent=2))

    dates = [e["date_sent"] for e in existing_entries if e.get("date_sent")]
    print(f"Added {added} new entries (skipped {len(seed_by_url) - added} already-present)")
    print(f"Total entries: {len(existing_entries)}")
    print(f"Oldest date_sent: {min(dates) if dates else 'n/a'}")
    print(f"Newest date_sent: {max(dates) if dates else 'n/a'}")


if __name__ == "__main__":
    main()
