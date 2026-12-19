import json
import unittest

from svtplay_dl.error import ServiceError
from svtplay_dl.service.svt import _all_videos
from svtplay_dl.service.svt import _urql_page
from svtplay_dl.service.svt import Svt
from svtplay_dl.service.svtplay import timestamp
from svtplay_dl.utils.parser import setup_defaults

URL = "https://www.svt.se/nyheter/lokalt/gavleborg/appar-tar-over-barnens-fritid"

ARTICLE = {"__typename": "NewsArticle", "topMedia": {"__typename": "Video", "svtId": "eZx7Y99"}}
NO_VIDEO = {"__typename": "NewsArticle"}

# A full article, everything _set_metadata reads.
FULL = {
    "__typename": "NewsArticle",
    "title": "Appar tar over barnens fritid",
    "published": "2026-08-28T05:30:05+02:00",
    "section": {"__typename": "LocalNewsSection", "name": "Gavleborg"},
    "topMedia": {
        "__typename": "Video",
        "svtId": "eZx7Y99",
        "metadataTitle": "Barnens kompisar ersatts av appar",
        "description": "Instagram, TikTok och Snapchat.",
        "poster": {"metaImage": "https://www.svtstatic.se/image-news/1280/16:9/x/y/z"},
    },
}

# Shaped like the vattenfall-okar-vinsten-tack-vare-hoga-elpriser article: topMedia
# plus a clip in the body.
TWO = {
    "__typename": "NewsArticle",
    "topMedia": {"__typename": "Video", "svtId": "e2dgE2w"},
    "body": [
        {"__typename": "Paragraph", "text": "Vattenfall okar vinsten."},
        {"__typename": "VideoElement", "video": {"__typename": "Video", "svtId": "KR52n3B"}},
    ],
}

# topMedia, a clip in the body, one on a live report post and topMedia repeated in the body.
MANY = {
    "__typename": "BreakingArticle",
    "body": [
        {"video": {"svtId": "KxgaW2Z"}},
        {"video": {"svtId": "eZx7Y99"}},
    ],
    "liveStream": {"posts": [{"attachment": {"svtId": "jR5GJ4y"}}]},
    "topMedia": {"svtId": "eZx7Y99"},
}


def page_data(page):
    # The graphql response is a json string inside the json cache, like the real pages.
    cache = {"-11123104934": {"hasNext": False, "data": json.dumps({"_": True, "page": page, "vmas": []})}}
    return f'<html><body><script id="_R_">window.__URQL_DATA__ = {json.dumps(cache)};</script></body></html>'


class urqlPageTest(unittest.TestCase):
    def test_page(self):
        page = _urql_page(page_data(FULL))
        assert page["topMedia"]["svtId"] == "eZx7Y99"
        assert page["section"]["name"] == "Gavleborg"

    def test_no_video(self):
        assert _urql_page(page_data(NO_VIDEO)) == NO_VIDEO

    def test_no_payload(self):
        assert _urql_page("<html><body>nothing here</body></html>") is None

    def test_broken(self):
        assert _urql_page('<script id="_R_">window.__URQL_DATA__ = {"x": {"data": "{nope"}};</script>') is None
        assert _urql_page('<script id="_R_">window.__URQL_DATA__ = {nope};</script>') is None

    def test_no_page(self):
        # Other queries can be in the cache too, skip the ones without a page.
        cache = {
            "1": {"hasNext": False, "data": json.dumps({"vmas": []})},
            "2": {"hasNext": False, "data": json.dumps({"page": ARTICLE})},
        }
        data = f'<script id="_R_">window.__URQL_DATA__ = {json.dumps(cache)};</script>'
        assert _urql_page(data) == ARTICLE


class svtTest(unittest.TestCase):
    def service(self, data):
        svt = Svt(setup_defaults(), URL)
        svt._urldata = data
        return svt

    def test_no_payload(self):
        error = list(self.service("<html></html>").get())
        assert isinstance(error[0], ServiceError)
        assert str(error[0]) == "Can't find video info."

    def test_no_video(self):
        error = list(self.service(page_data(NO_VIDEO)).get())
        assert isinstance(error[0], ServiceError)
        assert str(error[0]) == "Can't find any videos"


class metadataTest(unittest.TestCase):
    def output(self, page):
        svt = Svt(setup_defaults(), URL)
        page = _urql_page(page_data(page))
        svt._set_metadata(page, page["topMedia"])
        return svt.output

    def test_full(self):
        output = self.output(FULL)
        assert output["title"] == "Gavleborg"
        assert output["title_nice"] == "Gavleborg"
        assert output["episodename"] == "Barnens kompisar ersatts av appar"
        assert output["id"] == "eZx7Y99"
        assert output["episodedescription"] == "Instagram, TikTok och Snapchat."
        assert output["episodethumbnailurl"] == "https://www.svtstatic.se/image-news/1280/16:9/x/y/z"
        assert output["publishing_datetime"] == timestamp("2026-08-28T05:30:05+02:00")
        assert output["tvshow"] is False

    def test_minimal(self):
        # No section, no poster, no description: fall back to the article title.
        output = self.output(ARTICLE)
        assert output["title"] is None
        assert output["episodename"] is None
        assert output["id"] == "eZx7Y99"
        assert output["episodethumbnailurl"] is None
        assert output["publishing_datetime"] is None


class allVideosTest(unittest.TestCase):
    def videos(self, page):
        return _all_videos(_urql_page(page_data(page)))

    def test_two(self):
        assert self.videos(TWO) == ["e2dgE2w", "KR52n3B"]

    def test_many(self):
        # The main video first even if the page has it last, then the rest in page order, once each.
        assert self.videos(MANY) == ["eZx7Y99", "KxgaW2Z", "jR5GJ4y"]

    def test_one(self):
        assert self.videos(ARTICLE) == ["eZx7Y99"]

    def test_none(self):
        assert self.videos(NO_VIDEO) == []


class findAllEpisodesTest(unittest.TestCase):
    def episodes(self, data, **config):
        svt = Svt(setup_defaults(), URL)
        svt._urldata = data
        for key, value in config.items():
            svt.config.set(key, value)
        return svt.find_all_episodes(svt.config)

    def test_two(self):
        assert self.episodes(page_data(TWO)) == [
            "https://www.svtplay.se/video/KR52n3B",
            "https://www.svtplay.se/video/e2dgE2w",
        ]

    def test_reverse(self):
        assert self.episodes(page_data(TWO), reverse_list=True) == [
            "https://www.svtplay.se/video/e2dgE2w",
            "https://www.svtplay.se/video/KR52n3B",
        ]

    def test_all_last(self):
        assert self.episodes(page_data(MANY), all_last=1) == ["https://www.svtplay.se/video/jR5GJ4y"]

    def test_no_video(self):
        assert self.episodes(page_data(NO_VIDEO)) == []

    def test_no_payload(self):
        assert self.episodes("<html></html>") == []
