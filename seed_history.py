#!/usr/bin/env python3
"""One-time script: seed seen_stories.json from archive briefings in the last 30 days.

Run once after deploying the deduplication feature so the history starts warm.
Safe to re-run — existing entries are never duplicated.
"""

import json
import logging
import sys
from datetime import date, timedelta
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger(__name__)

ARCHIVE_DIR = Path(__file__).parent / "logs" / "archive"
WINDOW_DAYS = 30


def main() -> None:
    import story_history

    cutoff = date.today() - timedelta(days=WINDOW_DAYS)
    logger.info(f"Seeding history from briefings on or after {cutoff} ({WINDOW_DAYS}-day window)")

    all_files = sorted(ARCHIVE_DIR.glob("briefing_*.json"))
    logger.info(f"Total archive files found: {len(all_files)}")

    in_window = [
        f for f in all_files
        if f.stem.replace("briefing_", "") >= str(cutoff)
    ]
    logger.info(f"Files within last {WINDOW_DAYS} days: {len(in_window)}")

    if not in_window:
        logger.info("No archive files in window — seen_stories.json remains as-is")
        logger.info(f"  (most recent archive: {all_files[-1].name if all_files else 'none'})")
        return

    entries = story_history.load()
    before = len(entries)
    logger.info(f"Existing history entries before seeding: {before}")

    for fpath in in_window:
        date_sent = fpath.stem.replace("briefing_", "")
        try:
            with open(fpath) as f:
                data = json.load(f)
            briefing = data.get("briefing", {})
            entries = story_history.record_briefing(entries, briefing, date_sent)
            logger.info(f"  Processed {fpath.name} (date_sent={date_sent})")
        except Exception as exc:
            logger.warning(f"  Skipped {fpath.name}: {exc}")

    added = len(entries) - before
    logger.info(f"Seeding complete: added {added} new entries from {len(in_window)} files")
    story_history.save(entries)


if __name__ == "__main__":
    main()
