import copy
import json
import logging
import re

from svtplay_dl.error import ServiceError
from svtplay_dl.fetcher.hls import hlsparse
from svtplay_dl.service import OpenGraphThumbMixin
from svtplay_dl.service import Service
from svtplay_dl.subtitle import subtitle
from svtplay_dl.subtitle import subtitle_probe


class Dr(Service, OpenGraphThumbMixin):
    supported_domains = ["dr.dk"]

    def get(self):
        data = self.get_urldata()

        match = re.search(r"__data = (.+?)</script>", data)
        if not match:
            match = re.search('source src="([^"]+)"', data)
            if not match:
                yield ServiceError("Cant find info for this video")
                return

            res = self.http.request("get", match.group(1))
            if res.status_code > 400:
                yield ServiceError("Can't play this because the video is geoblocked or not available.")
            else:
                yield from hlsparse(self.config, res, match.group(1), output=self.output)
            return
        janson = json.loads(match.group(1))
        page = janson["cache"]["page"][list(janson["cache"]["page"].keys())[0]]

        if page["key"] != "Watch":
            yield ServiceError("Wrong url, need to be video url")
            return
        item = page["entries"][0]["item"]

        self.output["id"] = item["id"]
        if "season" in item:
            self.output["title"] = item["season"]["title"]
            self.output["season"] = item["season"]["seasonNumber"]
            self.output["episode"] = item["episodeNumber"]
            if "contextualTitle" in item:
                self.output["episodename"] = item["contextualTitle"]
        elif "title" in item:
            self.output["title"] = item["title"]

        video = self._find_stream(item)
        if video is None:
            yield ServiceError("Can't find the video or its geoblocked")
            return

        entries = []
        res = self.http.request("get", video["Url"])
        if res.status_code > 400:
            yield ServiceError("Can't play this because the video is geoblocked or not available.")
            return
        entries.append(hlsparse(self.config, res, video["Url"], output=self.output))
        fields = {i["Key"]: i["Value"] for i in video.get("CustomFields", [])}
        for i in json.loads(fields.get("Subtitles", "[]")):
            name = i["subtitleLanguagesFulfilled"][0] if i.get("subtitleLanguagesFulfilled") else None
            entries.append(subtitle_probe(copy.copy(self.config), i["subtitleLink"], name=name, output=self.output))

        subs = []
        for entry in entries:
            for i in entry:
                if isinstance(i, subtitle):
                    subs.append(i)
                else:
                    yield i

        if subs:
            preferred = ["Dansk", "CombinedLanguageSubtitles", "DanishLanguageSubtitles", "Fremmedsprogstekster", "ForeignLanguageSubtitles"]
            for name in preferred:
                sub = next((i for i in subs if i.name == name), None)
                if sub is not None:
                    yield sub
                    break
            else:
                yield from subs

    def _find_stream(self, item):
        # The page embeds every available stream, prefer the standard (no audio description) HLS one.
        for media in item.get("extensions", {}).get("MediaFiles", []):
            if media.get("FileFormat") != "video/hls" or media.get("DeliveryType") != "Stream":
                continue
            for subfile in media.get("SubFiles", []):
                fields = {i["Key"]: i["Value"] for i in subfile.get("CustomFields", [])}
                if fields.get("AccessService") == "StandardVideo" and fields.get("IsTokenProtected") != "True":
                    return subfile
        return None

    def find_all_episodes(self, config):
        episodes = []
        seasons = []
        data = self.get_urldata()
        match = re.search(r"__data = (.+?)</script>", data)
        if not match:
            logging.error("Can't find video info.")
            return episodes

        janson = json.loads(match.group(1))

        if "/saeson/" in self.url:
            page = janson["cache"]["page"][list(janson["cache"]["page"].keys())[0]]
            for i in page["item"]["show"]["seasons"]["items"]:
                seasons.append(f'https://www.dr.dk/drtv{i["path"]}')

        page = janson["cache"]["page"][list(janson["cache"]["page"].keys())[0]]

        if (
            "item" in page["entries"][0]
            and "season" in page["entries"][0]["item"]
            and "show" in page["entries"][0]["item"]["season"]
            and "seasons" in page["entries"][0]["item"]["season"]["show"]
        ):
            for i in page["entries"][0]["item"]["season"]["show"]["seasons"]["items"]:
                seasons.append(f'https://www.dr.dk/drtv{i["path"]}')

        if seasons:
            for season in seasons:
                data = self.http.get(season).text
                match = re.search(r"__data = (.+?)</script>", data)
                janson = json.loads(match.group(1))
                page = janson["cache"]["page"][list(janson["cache"]["page"].keys())[0]]
                episodes.extend(self._get_episodes(page))
        else:
            episodes.extend(self._get_episodes(page))

        if config.get("all_last") != -1:
            episodes = episodes[: config.get("all_last")]
        else:
            episodes.reverse()

        return episodes

    def _get_episodes(self, page):
        episodes = []
        if "item" in page and "episodes" in page["item"]:
            entries = page["item"]["episodes"]["items"]
            for i in entries:
                episodes.append(f'https://www.dr.dk/drtv{i["watchPath"]}')

        return episodes
