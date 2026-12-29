"""Offline checks for video source identity. Inputs are synthetic."""

from urllib.parse import quote

import pytest

from zhivault.video_urls import identify, unwrap

YT = "https://www.youtube.com/watch?v=Test_a-B123"
BILI = "https://www.bilibili.com/video/"
REDIRECT = "https://link.zhihu.com/?target="


def wrapped(url):
    return REDIRECT + quote(url, safe="/")


@pytest.mark.parametrize(
    ("url", "platform", "vid", "canonical"),
    [
        (
            "http://zhihu.com/video/123/?utm_medium=ad",
            "zhihu",
            "123",
            "https://www.zhihu.com/video/123",
        ),
        ("https://www.zhihu.com/zvideo/987", "zhihu", "987", "https://www.zhihu.com/zvideo/987"),
        ("https://youtu.be/Test_a-B123?si=random", "youtube", "Test_a-B123", YT),
        ("https://m.youtube.com/shorts/Test_a-B123", "youtube", "Test_a-B123", YT),
        ("https://www.youtube-nocookie.com/embed/Test_a-B123", "youtube", "Test_a-B123", YT),
        (
            "https://m.bilibili.com/video/av123/?spm_id_from=test",
            "bilibili",
            "av123",
            BILI + "av123",
        ),
        ("https://player.bilibili.com/player.html?aid=123", "bilibili", "av123", BILI + "av123"),
    ],
)
def test_direct_and_wrapped_video_links(url, platform, vid, canonical):
    reference = {"platform": platform, "id": vid, "url": canonical}
    assert identify(url) == identify(wrapped(url)) == identify(canonical) == reference


@pytest.mark.parametrize("offset", ["&t=75s", "&t=1m15s", "&start=75", "#t=75"])
def test_youtube_keeps_offset_only(offset):
    assert identify(wrapped(YT + "&tracking=example" + offset)) == {
        "platform": "youtube",
        "id": "Test_a-B123",
        "start_seconds": 75,
        "url": YT + "&t=75s",
    }


def test_player_and_bilibili_link_preserve_part_and_time():
    key = "BV123456789A"
    url = BILI + key + "?p=3&t=62"
    player = f"https://player.bilibili.com/player.html?bvid={key}&page=3&start=62&autoplay=1"
    assert (
        identify(wrapped(player))
        == identify(url)
        == {
            "platform": "bilibili",
            "id": key,
            "part": 3,
            "start_seconds": 62,
            "url": url,
        }
    )
    assert identify(BILI + key + "?t=-3&p=2&p=3") == identify(BILI + key)


@pytest.mark.parametrize(
    "url",
    [
        "https://www.youtube.com.evil.test/watch?v=Test_a-B123",
        "https://www.zhihu.com/video/123/extra",
        "https://www.zhihu.com/video/12.3",
        "https://www.zhihu.com/zvideo/１",
        "https://www.zhihu.com/question/123",
        "https://youtu.be/Test_a-B123-more",
        YT + "&v=12345678901",
        YT + "&v=",
        "https://youtube.com/watch?v=too-short",
        BILI + "av-1",
        BILI + "BV123",
        "https://player.bilibili.com/player.html?bvid=av123",
        "https://example.org/video/123",
    ],
)
def test_unknown_provider_or_invalid_video_id(url):
    assert unwrap(wrapped(url)) == url
    assert identify(url) is None and identify(wrapped(url)) is None


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "/video/123",
        "//www.zhihu.com/video/123",
        "https://www.zhihu.com@evil.test/video/123",
        "https://user@www.zhihu.com/video/123",
        "https://www.zhihu.com:443/video/123",
        "https://www.zhihu.com:/video/123",
        "https://www.zhihu.com/video/1\n23",
        "https://www.zhihu.com/video/123?x=%0A",
        "https://www.zhihu.com/video/123?x=%GG",
        "https://www.zhihu.com\\@evil.test/video/123",
        "https://[",
        REDIRECT + "https://example.org/&target=" + YT,
        wrapped(wrapped(YT)),
    ],
)
def test_unsafe_or_ambiguous_urls(url):
    assert not unwrap(url)
    assert not unwrap(wrapped(url))
    assert identify(url) is None
