"""Exact realtime boundaries for ISO and legacy Twitter timestamps."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime


def parse_tweet_time(value):
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        stamp = datetime.fromisoformat(value.strip().replace('Z', '+00:00'))
    except ValueError:
        try:
            stamp = parsedate_to_datetime(value.strip())
        except (TypeError, ValueError, OverflowError):
            return None
    try:
        return stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def tweet_in_time_window(tweet, start=None, end=None):
    """Keep [start,end); preserve missing/unparseable dates for compatibility."""
    stamp = parse_tweet_time(tweet.get('created_at'))
    if stamp is None:
        return True
    return (start is None or stamp >= start) and (end is None or stamp < end)
