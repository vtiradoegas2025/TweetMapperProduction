"""
Regression tests for the advanced_search time-window fix.

twitterapi.io's advanced_search ignores start_time / end_time / limit query
params; date filtering must be expressed inside the query string as
since_time:<unix> / until_time:<unix>, with result ordering via queryType.
These tests pin that outbound request shape so it can't silently regress to
the old behavior (where the selected time window had no effect).
"""
from datetime import datetime, timezone

import pytest

from backend_services.twitter_api_io_v2.client import TwitterApiIOClient, _unix_ts


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("TWITTERAPIIO_KEY", "test-key-123")
    return TwitterApiIOClient()


def _capture_request(captured):
    """Return a fake _request that records params and stops pagination."""
    def _fake(method, path, params=None):
        captured.append({"method": method, "path": path, "params": params})
        # No items + no cursor => the loop terminates after one request.
        return {"data": [], "meta": {}}
    return _fake


def test_time_window_is_embedded_in_query(client, monkeypatch):
    captured = []
    monkeypatch.setattr(client, "_request", _capture_request(captured))

    start = datetime(2025, 11, 21, 12, 0, 0, tzinfo=timezone.utc)
    end = datetime(2025, 11, 21, 18, 0, 0, tzinfo=timezone.utc)
    client.search_tweets(query="tornado", time_range=(start, end), max_results=50)

    assert len(captured) == 1
    params = captured[0]["params"]
    # Date filtering lives inside the query string, not as separate params.
    assert f"since_time:{int(start.timestamp())}" in params["query"]
    assert f"until_time:{int(end.timestamp())}" in params["query"]
    assert params["query"].startswith("(tornado)")
    # queryType drives ordering; default is Latest (most-recent-first).
    assert params["queryType"] == "Latest"
    # The ignored params must NOT be sent anymore.
    assert "start_time" not in params
    assert "end_time" not in params
    assert "limit" not in params


def test_query_type_override(client, monkeypatch):
    captured = []
    monkeypatch.setattr(client, "_request", _capture_request(captured))
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    end = datetime(2025, 1, 2, tzinfo=timezone.utc)
    client.search_tweets(query="flood", time_range=(start, end), query_type="Top")
    assert captured[0]["params"]["queryType"] == "Top"


def test_iso_string_time_range_is_converted(client, monkeypatch):
    captured = []
    monkeypatch.setattr(client, "_request", _capture_request(captured))
    client.search_tweets(
        query="hail",
        time_range=("2025-11-21T12:00:00Z", "2025-11-21T18:00:00Z"),
    )
    q = captured[0]["params"]["query"]
    assert "since_time:" in q and "until_time:" in q


def test_search_stops_when_cancelled(client, monkeypatch):
    """search_tweets must stop paginating as soon as cancel_check() is true,
    instead of running to max_results — this is what makes a cancelled archive
    job (and the polling loop) stop promptly."""
    calls = []

    def _fake(method, path, params=None):
        calls.append(params)
        # Always advertise another page so, without cancellation, the loop would
        # run all the way to max_results.
        return {"data": [{"id": str(len(calls))}], "meta": {"next_token": "more"}}

    monkeypatch.setattr(client, "_request", _fake)

    state = {"n": 0}

    def _cancel():
        state["n"] += 1
        return state["n"] > 1  # cancel on the 2nd check (top of 2nd iteration)

    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    end = datetime(2025, 1, 2, tzinfo=timezone.utc)
    out = client.search_tweets(
        query="x", time_range=(start, end), max_results=1000, cancel_check=_cancel
    )

    # One page fetched, then cancellation halted pagination far short of 1000.
    assert len(calls) == 1
    assert len(out) == 1


def test_unix_ts_helper():
    dt = datetime(2025, 11, 21, 12, 0, 0, tzinfo=timezone.utc)
    assert _unix_ts(dt) == int(dt.timestamp())
    # A naive datetime is interpreted as UTC.
    naive = datetime(2025, 11, 21, 12, 0, 0)
    assert _unix_ts(naive) == int(dt.timestamp())
    # ISO-8601 string with Z suffix.
    assert _unix_ts("2025-11-21T12:00:00Z") == int(dt.timestamp())
    # Missing / unparseable values yield None so the operator is omitted.
    assert _unix_ts("") is None
    assert _unix_ts("not-a-date") is None
    assert _unix_ts(None) is None
