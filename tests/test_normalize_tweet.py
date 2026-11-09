"""
Tests for backend_services.twitter_api_io_v2.client._normalize_tweet.

These pin down the popup-display fields that go directly into the
TweetPopup React component:
  - author.name (display name, distinct from @handle)
  - author.profile_image_url (avatar)
  - text (HTML-entity decoded)

Without these, the popup falls back to placeholder avatars, the @handle
shows where the display name should be, and tweets containing &amp; / &lt;
render literally. Regressing any of these silently degrades the UI.
"""
from backend_services.twitter_api_io_v2.client import _normalize_tweet


class TestNormalizeTweetAuthorFields:
    """Author display name + avatar must be extracted from common payload shapes."""

    def test_extracts_name_and_profile_picture_camel_case(self):
        """twitterapi.io style: camelCase keys with profilePicture + name."""
        raw = {
            "id": "1",
            "text": "hello",
            "author": {
                "id": "u1",
                "userName": "storm_chaser",
                "name": "Storm Chaser",
                "profilePicture": "https://pbs.twimg.com/profile_images/123/abc.jpg",
                "isVerified": True,
            },
        }

        result = _normalize_tweet(raw)

        assert result["author"]["name"] == "Storm Chaser"
        assert result["author"]["profile_image_url"] == \
            "https://pbs.twimg.com/profile_images/123/abc.jpg"
        assert result["author"]["username"] == "storm_chaser"
        assert result["author"]["verified"] is True

    def test_extracts_name_and_profile_picture_snake_case(self):
        """Standard Twitter v2 style: snake_case + profile_image_url_https."""
        raw = {
            "id": "2",
            "text": "hello",
            "author": {
                "id": "u2",
                "username": "wx_watcher",
                "name": "Weather Watcher",
                "profile_image_url_https": "https://pbs.twimg.com/profile_images/456/xyz.jpg",
                "verified": False,
            },
        }

        result = _normalize_tweet(raw)

        assert result["author"]["name"] == "Weather Watcher"
        assert result["author"]["profile_image_url"] == \
            "https://pbs.twimg.com/profile_images/456/xyz.jpg"

    def test_falls_back_to_user_key_when_author_missing(self):
        """Some payloads put the user object under 'user' instead of 'author'."""
        raw = {
            "id": "3",
            "text": "hi",
            "user": {
                "screen_name": "local_news",
                "name": "Local News",
                "profile_image_url": "https://example.com/avatar.jpg",
            },
        }

        result = _normalize_tweet(raw)

        assert result["author"]["username"] == "local_news"
        assert result["author"]["name"] == "Local News"
        assert result["author"]["profile_image_url"] == "https://example.com/avatar.jpg"

    def test_missing_name_and_avatar_yield_none(self):
        """When the payload has no display name or avatar, fields are None
        (so the frontend falls back to the placeholder letter circle)."""
        raw = {
            "id": "4",
            "text": "hi",
            "author": {"username": "anon"},
        }

        result = _normalize_tweet(raw)

        assert result["author"]["username"] == "anon"
        assert result["author"]["name"] is None
        assert result["author"]["profile_image_url"] is None

    def test_blue_verified_payload_marked_as_verified(self):
        """is_blue_verified should also flip the verified flag — twitterapi.io
        sometimes only sets the blue-verified field."""
        raw = {
            "id": "5",
            "text": "hi",
            "author": {"username": "x", "is_blue_verified": True},
        }

        assert _normalize_tweet(raw)["author"]["verified"] is True

    def test_non_dict_author_does_not_crash(self):
        """Defensive: a malformed author field shouldn't blow up normalization."""
        raw = {"id": "6", "text": "hi", "author": "not-a-dict"}

        result = _normalize_tweet(raw)

        assert result["author"]["username"] is None
        assert result["author"]["name"] is None
        assert result["author"]["profile_image_url"] is None
        assert result["author"]["verified"] is False


class TestNormalizeTweetTextEntities:
    """Tweet text must be HTML-entity decoded before being persisted."""

    def test_decodes_ampersand(self):
        raw = {"id": "1", "text": "Severe storms in OK &amp; TX"}
        assert _normalize_tweet(raw)["text"] == "Severe storms in OK & TX"

    def test_decodes_lt_gt(self):
        raw = {"id": "2", "text": "Wind &gt; 60mph &lt; 80mph"}
        assert _normalize_tweet(raw)["text"] == "Wind > 60mph < 80mph"

    def test_plain_text_passes_through_unchanged(self):
        raw = {"id": "3", "text": "Tornado spotted near Norman"}
        assert _normalize_tweet(raw)["text"] == "Tornado spotted near Norman"

    def test_empty_text_yields_empty_string(self):
        raw = {"id": "4"}
        assert _normalize_tweet(raw)["text"] == ""

    def test_decodes_numeric_entity(self):
        """Numeric character references should also be decoded."""
        raw = {"id": "5", "text": "5&#176; tilt"}
        assert _normalize_tweet(raw)["text"] == "5° tilt"


class TestNormalizeTweetMedia:
    """Media must reach the popup with a genuinely playable URL or fallback."""

    def test_video_prefers_highest_bitrate_mp4_over_poster_url(self):
        raw = {
            "id": "video-1",
            "media": [{
                "type": "video",
                "url": "https://twitter.com/example/status/1",
                "media_url_https": "https://pbs.twimg.com/video_thumb/1.jpg",
                "video_info": {"variants": [
                    {"content_type": "application/x-mpegURL", "url": "https://video.twimg.com/1.m3u8"},
                    {"content_type": "video/mp4", "bitrate": 256000, "url": "https://video.twimg.com/low.mp4?tag=1"},
                    {"content_type": "video/mp4", "bitrate": 2176000, "url": "https://video.twimg.com/high.mp4?tag=1"},
                ]},
            }],
        }

        media = _normalize_tweet(raw)["media"][0]
        assert media["url"] == "https://video.twimg.com/high.mp4?tag=1"
        assert media["preview_image_url"] == "https://pbs.twimg.com/video_thumb/1.jpg"

    def test_video_without_mp4_uses_thumbnail_fallback_not_image_as_video(self):
        raw = {
            "id": "video-2",
            "media": [{
                "type": "video",
                "media_url_https": "https://pbs.twimg.com/video_thumb/2.jpg",
            }],
        }

        media = _normalize_tweet(raw)["media"][0]
        assert media["type"] == "video"
        assert media["url"] is None
        assert media["preview_image_url"].endswith("2.jpg")

    def test_reads_extended_entities_media(self):
        raw = {
            "id": "photo-1",
            "extendedEntities": {
                "media": [{"type": "photo", "media_url_https": "https://pbs.twimg.com/p.jpg"}],
            },
        }

        assert _normalize_tweet(raw)["media"] == [{
            "type": "photo",
            "url": "https://pbs.twimg.com/p.jpg",
            "preview_image_url": "https://pbs.twimg.com/p.jpg",
            "width": None,
            "height": None,
            "duration_ms": None,
            "alt_text": None,
        }]


class TestNormalizeTweetCoordinates:
    def test_malformed_and_out_of_range_coordinates_do_not_crash_or_persist(self):
        for coordinates in (("not-a-number", 35), (999, 35), (float("nan"), 35)):
            result = _normalize_tweet({
                "id": "bad-coordinate",
                "text": "storm report",
                "geo": {"coordinates": {"type": "Point", "coordinates": coordinates}},
            })
            assert "coordinates" not in result["geo"]
