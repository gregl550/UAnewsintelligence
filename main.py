#!/usr/bin/env python3
"""Universal Ads News Intelligence Agent — daily briefing runner."""

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv

load_dotenv(Path(__file__).parent / ".env")

_LOG_DIR = Path(__file__).parent / "logs"
_LOG_DIR.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(_LOG_DIR / "agent.log"),
    ],
)
logger = logging.getLogger(__name__)


def _check_env(dry_run: bool = False) -> None:
    # In dry-run mode Gmail credentials are not needed (email is never sent)
    required = ["ANTHROPIC_API_KEY"] if dry_run else ["ANTHROPIC_API_KEY", "GMAIL_ADDRESS", "GMAIL_APP_PASSWORD"]
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        logger.error(f"Missing required env vars: {', '.join(missing)}")
        logger.error("Copy .env.example to .env and fill in your credentials.")
        sys.exit(1)


def _load_prev_context() -> tuple[list[str], str]:
    """Load yesterday's top headlines and exec summary to keep the briefing feeling fresh."""
    archive_dir = Path(__file__).parent / "logs" / "archive"
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    fname = archive_dir / f"briefing_{yesterday}.json"
    if not fname.exists():
        logger.info("  No previous briefing found — no freshness context")
        return [], ""
    try:
        with open(fname) as f:
            data = json.load(f)
        briefing = data.get("briefing", {})
        prev_headlines = [s["title"] for s in briefing.get("top_stories", []) if s.get("title")]
        prev_exec_summary = briefing.get("executive_summary", "")
        logger.info(f"  Loaded previous briefing context: {len(prev_headlines)} top headlines")
        return prev_headlines, prev_exec_summary
    except Exception as exc:
        logger.warning(f"  Could not load previous briefing context: {exc}")
        return [], ""


def _save_backup(briefing: dict, article_count: int) -> None:
    archive_dir = Path(__file__).parent / "logs" / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    fname = archive_dir / f"briefing_{datetime.now().strftime('%Y-%m-%d')}.json"
    with open(fname, "w") as f:
        json.dump({"article_count": article_count, "briefing": briefing}, f, indent=2)
    logger.info(f"  Briefing saved to {fname}")


def _log_dedup_preview(articles: list[dict], seen_urls: set[str], seen_titles: set[str]) -> None:
    """Log which articles would be dropped by URL and title dedup (dry-run diagnostics)."""
    from story_history import normalize_title
    url_drops, title_drops = [], []
    for a in articles:
        url = a.get("url", "")
        ntitle = normalize_title(a.get("title", ""))
        if url in seen_urls:
            url_drops.append(a)
        elif ntitle and ntitle in seen_titles:
            title_drops.append(a)
    if url_drops:
        logger.info(f"  [DRY-RUN] URL dedup would drop {len(url_drops)} article(s):")
        for a in url_drops:
            logger.info(f"    - [{a['published']}] {a['title'][:80]}")
    else:
        logger.info("  [DRY-RUN] URL dedup: no drops")
    if title_drops:
        logger.info(f"  [DRY-RUN] Title dedup would drop {len(title_drops)} article(s):")
        for a in title_drops:
            logger.info(f"    - [{a['published']}] {a['title'][:80]}")
    else:
        logger.info("  [DRY-RUN] Title dedup: no drops")


def main() -> None:
    parser = argparse.ArgumentParser(description="Universal Ads News Intelligence Agent")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help=(
            "Scrape and analyze but skip email send and seen_stories.json write. "
            "Logs every article dropped by the age filter and URL/title dedup."
        ),
    )
    args = parser.parse_args()
    dry_run = args.dry_run

    logger.info("━" * 60)
    logger.info("Universal Ads News Intelligence Agent — starting")
    if dry_run:
        logger.info("  MODE: DRY-RUN — email and history write disabled")
    logger.info("━" * 60)

    _check_env(dry_run=dry_run)

    # Load 30-day story history for deduplication and follow-up detection
    logger.info("STEP 0 — Loading story history")
    import story_history
    history_entries = story_history.load()
    logger.info(f"  {len(history_entries)} entries in {story_history.DEDUP_DAYS}-day history")

    # Step 1: Scrape (72h on Mondays to cover the full weekend)
    is_monday = datetime.now().weekday() == 0
    hours = 72 if is_monday else 24
    logger.info(f"STEP 1 — Scraping RSS feeds (past {hours} h)")
    from scraper import scrape_news
    articles = scrape_news(hours=hours)
    logger.info(f"  Total articles in past {hours} h: {len(articles)}")

    if not articles:
        logger.warning("No articles found. Exiting without sending email.")
        return

    # Drop articles > 3 days old unless they look like follow-ups to recent history
    articles, age_dropped = story_history.age_filter(articles, history_entries)
    if age_dropped:
        logger.info(f"  Age filter: dropped {len(age_dropped)} stale article(s) (> {story_history.AGE_FILTER_DAYS} days old):")
        for a in age_dropped:
            logger.info(f"    - [{a['published']}] {a['title'][:80]}")
    else:
        logger.info(f"  Age filter: no drops — all {len(articles)} article(s) are within {story_history.AGE_FILTER_DAYS} days")
    logger.info(f"  Articles after age filter: {len(articles)}")

    if not articles:
        logger.warning("No articles remain after age filter. Exiting without sending email.")
        return

    # Step 2: Analyze
    logger.info("STEP 2 — Analyzing with Claude")
    from analyzer import analyze_articles
    import anthropic as _anthropic

    seen_urls, seen_titles = story_history.get_dedup_sets(history_entries)
    recent_ctx = story_history.recent_context(history_entries)
    prev_headlines, prev_exec_summary = _load_prev_context()
    logger.info(
        f"  Dedup: {len(seen_urls)} seen URLs, {len(seen_titles)} seen titles ({story_history.DEDUP_DAYS}-day window); "
        f"{len(recent_ctx)} context lines for Claude ({story_history.HEADLINE_CONTEXT_DAYS}-day window)"
    )

    # In dry-run mode, log which articles would be removed by dedup before Claude sees them
    if dry_run:
        _log_dedup_preview(articles, seen_urls, seen_titles)

    try:
        briefing = analyze_articles(
            articles,
            seen_urls=seen_urls,
            seen_titles=seen_titles,
            recent_story_context=recent_ctx,
            prev_headlines=prev_headlines,
            prev_exec_summary=prev_exec_summary,
        )
    except _anthropic.APITimeoutError:
        logger.error("Claude API timed out on all 3 attempts (120s each). Exiting without sending email.")
        sys.exit(1)
    except Exception as exc:
        logger.error(f"Claude analysis failed after all retries: {exc}. Exiting without sending email.")
        sys.exit(1)

    # Step 3: Save archive backup (skipped in dry-run to avoid polluting the archive)
    if dry_run:
        logger.info("STEP 3 — [DRY-RUN] Skipping archive save")
    else:
        logger.info("STEP 3 — Saving archive copy")
        _save_backup(briefing, len(articles))

    # Step 4: Send email
    if dry_run:
        top = briefing.get("top_stories", [])
        logger.info(f"STEP 4 — [DRY-RUN] Skipping email send ({len(top)} top stories would ship)")
        for i, s in enumerate(top, 1):
            logger.info(f"    {i}. [{s.get('relevance_score','?')}] {s.get('title','(no title)')[:80]}")
    else:
        logger.info("STEP 4 — Sending briefing email")
        from emailer import send_briefing
        send_briefing(briefing, article_count=len(articles))

    # Step 5: Update story history
    if dry_run:
        logger.info("STEP 5 — [DRY-RUN] Skipping seen_stories.json write")
    else:
        logger.info("STEP 5 — Updating story history")
        today = datetime.now().strftime("%Y-%m-%d")
        history_entries = story_history.record_briefing(history_entries, briefing, today)
        story_history.save(history_entries)

    logger.info("━" * 60)
    logger.info("Done. Have a great day!" if not dry_run else "Dry-run complete.")
    logger.info("━" * 60)


if __name__ == "__main__":
    main()
