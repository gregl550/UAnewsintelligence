"""Persistent 30-day story history for deduplication and follow-up detection."""

import json
import logging
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

HISTORY_FILE = Path(__file__).parent / "seen_stories.json"
DEDUP_DAYS = 365
AGE_FILTER_DAYS = 3
HEADLINE_CONTEXT_DAYS = 14

_STOP = {
    "about", "after", "also", "back", "been", "even", "first", "from",
    "have", "here", "into", "just", "more", "over", "said", "says",
    "some", "than", "that", "them", "then", "there", "they", "this",
    "what", "when", "which", "will", "with", "your",
}


def normalize_title(title: str) -> str:
    t = re.sub(r"[^\w\s]", " ", title.lower())
    return re.sub(r"\s+", "-", t.strip()).strip("-")


def _event_key(title: str) -> str:
    words = [w for w in re.findall(r"\b[a-z]{3,}\b", title.lower()) if w not in _STOP]
    return "-".join(words[:5]) if words else normalize_title(title)[:60]


def _parse_published(pub_str: str) -> datetime | None:
    try:
        return datetime.strptime(pub_str, "%Y-%m-%d %H:%M UTC").replace(tzinfo=timezone.utc)
    except Exception:
        return None


def load() -> list[dict]:
    """Load history from seen_stories.json. Returns empty list if file is missing."""
    if not HISTORY_FILE.exists():
        return []
    try:
        with open(HISTORY_FILE) as f:
            return json.load(f).get("entries", [])
    except Exception as exc:
        logger.warning(f"  story_history: could not read {HISTORY_FILE}: {exc}")
        return []


def save(entries: list[dict]) -> None:
    """Prune entries older than DEDUP_DAYS and write to seen_stories.json."""
    cutoff = (date.today() - timedelta(days=DEDUP_DAYS)).isoformat()
    pruned = [e for e in entries if e.get("date_sent", "") >= cutoff]
    removed = len(entries) - len(pruned)
    if removed:
        logger.info(f"  story_history: pruned {removed} entries older than {DEDUP_DAYS} days")
    with open(HISTORY_FILE, "w") as f:
        json.dump({"entries": pruned}, f, indent=2)
    logger.info(f"  story_history: saved {len(pruned)} entries to {HISTORY_FILE.name}")


def record_briefing(entries: list[dict], briefing: dict, date_sent: str) -> list[dict]:
    """Append all shipped story URLs from briefing into entries. Returns updated list."""
    existing_urls: set[str] = {e["url"] for e in entries if e.get("url")}

    def _add(url: str, title: str, is_top_story: bool = False) -> None:
        if url and url not in existing_urls:
            entries.append({
                "date_sent": date_sent,
                "url": url,
                "normalized_title": normalize_title(title),
                "event_key": _event_key(title),
                # Store full headline only for top_stories — clearest signal for Claude context
                "headline": title[:200] if is_top_story else "",
            })
            existing_urls.add(url)

    for story in briefing.get("top_stories", []):
        _add(story.get("url", ""), story.get("title", ""), is_top_story=True)

    ci = briefing.get("competitive_intel", {})
    for items in ci.values():
        if isinstance(items, list):
            for item in items:
                _add(item.get("url", ""), item.get("insight", "")[:100])

    for section in [
        "ua_partners", "partner_signals", "advertiser_trends",
        "social_media", "uk_market", "policy_regulation",
        "market_signals", "deals_signals",
    ]:
        for item in briefing.get(section, []):
            title = (
                item.get("headline")
                or item.get("insight")
                or item.get("summary")
                or item.get("parties")
                or ""
            )[:100]
            _add(item.get("url", ""), title)

    return entries


def get_dedup_sets(entries: list[dict]) -> tuple[set[str], set[str]]:
    """Return (seen_urls, seen_normalized_titles) from entries within last 30 days."""
    cutoff = (date.today() - timedelta(days=DEDUP_DAYS)).isoformat()
    recent = [e for e in entries if e.get("date_sent", "") >= cutoff]
    return (
        {e["url"] for e in recent if e.get("url")},
        {e["normalized_title"] for e in recent if e.get("normalized_title")},
    )


def _is_followup(article: dict, entries: list[dict]) -> bool:
    """True if article title shares ≥2 significant words with any history entry."""
    title_words = (
        set(re.findall(r"\b[a-z]{3,}\b", article.get("title", "").lower())) - _STOP
    )
    if len(title_words) < 2:
        return False
    cutoff = (date.today() - timedelta(days=DEDUP_DAYS)).isoformat()
    for e in entries:
        if e.get("date_sent", "") < cutoff:
            continue
        entry_words = (
            set(re.findall(
                r"\b[a-z]{3,}\b",
                (e.get("event_key", "") + " " + e.get("normalized_title", "")).lower(),
            ))
            - _STOP
        )
        if len(title_words & entry_words) >= 2:
            return True
    return False


def age_filter(articles: list[dict], entries: list[dict]) -> tuple[list[dict], list[dict]]:
    """Drop articles published > 3 days ago unless they look like follow-ups to history.

    Returns (kept, dropped) where dropped is the full list of excluded article dicts.
    """
    threshold = datetime.now(timezone.utc) - timedelta(days=AGE_FILTER_DAYS)
    kept: list[dict] = []
    dropped: list[dict] = []
    for a in articles:
        pub = _parse_published(a.get("published", ""))
        if pub is None or pub >= threshold:
            kept.append(a)
        elif _is_followup(a, entries):
            kept.append(a)
        else:
            dropped.append(a)
    return kept, dropped


def recent_context(entries: list[dict], days: int = HEADLINE_CONTEXT_DAYS) -> list[str]:
    """Return context lines for shipped stories in the last N days, for Claude's prompt."""
    cutoff = (date.today() - timedelta(days=days)).isoformat()
    recent = sorted(
        [e for e in entries if e.get("date_sent", "") >= cutoff],
        key=lambda e: e.get("date_sent", ""),
    )
    seen_keys: set[str] = set()
    lines = []
    for e in recent:
        # Prefer full headline; fall back to event_key
        display = e.get("headline") or e.get("event_key") or e.get("normalized_title", "")
        key = e.get("event_key") or e.get("normalized_title", "")
        if display and key not in seen_keys:
            lines.append(f"{e['date_sent']}: {display}")
            seen_keys.add(key)
    return lines
