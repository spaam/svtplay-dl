import json
import logging
import re

from svtplay_dl.error import ServiceError
from svtplay_dl.service.svtplay import Svtplay
from svtplay_dl.service.svtplay import timestamp


class Svt(Svtplay):
    supported_domains = ["svt.se", "www.svt.se"]

    def get(self):
        page = _urql_page(self.get_urldata())
        if page is None:
            yield ServiceError("Can't find video info.")
            return

        video = _main_video(page)
        if not video:
            yield ServiceError("Can't find any videos")
            return

        self._set_metadata(page, video)

        res = self.http.get(f"https://api.svt.se/video/{video['svtId']}")

        yield from self._get_video(res.json())

    def _set_metadata(self, page, video):
        section = page.get("section") or {}
        poster = video.get("poster") or {}

        self.output["title"] = section.get("name") or page.get("title")
        self.output["title_nice"] = self.output["title"]
        self.output["episodename"] = video.get("metadataTitle") or video.get("title") or page.get("title")
        self.output["id"] = video["svtId"]
        self.output["episodedescription"] = video.get("description")
        self.output["episodethumbnailurl"] = poster.get("metaImage")
        self.output["tvshow"] = False

        if page.get("published"):
            self.output["publishing_datetime"] = timestamp(page["published"])

    def find_all_episodes(self, config):
        page = _urql_page(self.get_urldata())
        if page is None:
            logging.error("Can't find video info.")
            return []

        videos = [f"https://www.svtplay.se/video/{svt_id}" for svt_id in _all_videos(page)]
        if not videos:
            logging.error("Can't find any videos.")
            return videos

        if not self.config.get("reverse_list"):
            videos = videos[::-1]

        if config.get("all_last") > 0:
            return videos[: config.get("all_last")]
        return videos


def _urql_page(data):
    """svt.se ships the graphql responses it rendered the page with as an urql cache."""
    match = re.search(r"window\.__URQL_DATA__\s*=\s*(\{.*?\});?\s*</script>", data, re.S)
    if not match:
        return None

    try:
        cache = json.loads(match.group(1))
    except json.decoder.JSONDecodeError:
        return None
    if not isinstance(cache, dict):
        return None

    for result in cache.values():
        if not isinstance(result, dict) or not isinstance(result.get("data"), str):
            continue
        try:
            response = json.loads(result["data"])
        except json.decoder.JSONDecodeError:
            continue
        if isinstance(response, dict) and isinstance(response.get("page"), dict):
            return response["page"]
    return None


def _main_video(page):
    """The video the page url is about, as opposed to anything else it embeds."""
    for key in ["topMedia", "media", "video"]:
        data = page.get(key)
        if isinstance(data, dict) and data.get("svtId"):
            return data
    return None


def _all_videos(page):
    """Every video on the page, the main one first.

    They turn up in a lot of places: topMedia on articles, body on longer ones,
    liveStream posts on live reports and tagFeed on topic pages.
    """
    ids = []

    def find(data):
        if isinstance(data, dict):
            svt_id = data.get("svtId")
            if svt_id and svt_id not in ids:
                ids.append(svt_id)
            for value in data.values():
                find(value)
        elif isinstance(data, list):
            for value in data:
                find(value)

    find(_main_video(page))
    find(page)
    return ids
