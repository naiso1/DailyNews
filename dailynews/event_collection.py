"""Bounded event discovery; candidate review never guarantees publication."""
from dailynews.event_tags import derive

SEARCH_START = "2026-09-15"
SEARCH_END = "2026-10-23"  # Include reporting for one week after the show.
REVIEW_SLOTS = 3
QUERIES = (
    "CEATEC 2026",
    '2026 (JMS OR "Japan Mobility Show" OR "ジャパンモビリティショー")',
)
EVENT_SEARCHES = {
    "日本": (SEARCH_START, SEARCH_END, "CEATEC×JMS2026", QUERIES),
    "中国": ("2026-11-27", "2026-12-13", "広州モーターショー2026",
           ('"广州车展" (座舱 OR 内饰 OR 外观 OR 车灯)', '"Guangzhou Auto Show" OR "Auto Guangzhou"')),
}


def search_keywords(country, target_dates):
    event = EVENT_SEARCHES.get(country)
    if event and any(event[0] <= str(day) <= event[1] for day in target_dates or []):
        return list(event[3])
    return []


def review_candidates(items, limit=REVIEW_SLOTS):
    """Reserve a few existing review slots, preserving input ranking."""
    if limit <= 0:
        return []
    result = []
    for item in items:
        event = EVENT_SEARCHES.get(item.get("国"))
        if not event or not event[0] <= str(item.get("日付", "")) <= event[1]:
            continue
        if event[2] in derive({"title": item.get("タイトル"), "originalDesc": item.get("内容"),
                               "date": item.get("日付"), "url": item.get("URL")}):
            result.append(item)
            if len(result) >= limit:
                break
    return result
