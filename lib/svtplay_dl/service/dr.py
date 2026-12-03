import base64
import copy
import hashlib
import json
import logging
import re
import secrets
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from urllib.parse import parse_qs
from urllib.parse import urljoin
from urllib.parse import urlparse

from svtplay_dl.error import ServiceError
from svtplay_dl.fetcher.hls import hlsparse
from svtplay_dl.service import OpenGraphThumbMixin
from svtplay_dl.service import Service
from svtplay_dl.subtitle import subtitle
from svtplay_dl.subtitle import subtitle_probe


LOGIN_URL = "https://login.dr.dk"
OIDC_CLIENT_ID = "283ba39a2cf31d3b81e922b8"
OIDC_REDIRECT = "https://www.dr.dk/drtv/callback"
API_URL = "https://api.drtv-platform.dr.dk/api"
LOGIN_FRAGMENT = (
    "fragment Transaction on Transaction { __typename "
    "... on AuthenticatedAuthenticationTransaction { id href } "
    "... on UnauthenticatedAuthenticationTransaction { id } "
    "... on UnidentifiedAuthenticationTransaction { id } "
    "... on UnverifiedAuthenticationTransaction { id } "
    "... on UnrecognizedAuthenticationTransaction { id } }"
)


class Dr(Service, OpenGraphThumbMixin):
    supported_domains = ["dr.dk"]
    # Every episode gets its own Dr instance, keep the login token for the whole run.
    _tokens = {}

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

        entries = []
        video = self._find_stream(item)
        if video is not None:
            url = video["Url"]
            fields = {i["Key"]: i["Value"] for i in video.get("CustomFields", [])}
            subtitles = [
                (i["subtitleLink"], i["subtitleLanguagesFulfilled"][0] if i.get("subtitleLanguagesFulfilled") else None)
                for i in json.loads(fields.get("Subtitles", "[]"))
            ]
        else:
            # The page no longer embeds the streams, they have to be fetched from the api with a logged in user.
            if not self.config.get("username") or not self.config.get("password"):
                yield ServiceError("You need to login to watch this video. Use --username and --password.")
                return
            apimatch = re.search(r"CLIENT_SERVICE_URL='([^']+)'", data)
            api = apimatch.group(1) if apimatch else API_URL
            token, error = self._get_token(api)
            if token is None:
                yield ServiceError(error)
                return
            video, error = self._api_stream(api, token, item["id"])
            if video is None:
                yield ServiceError(error)
                return
            url = video["url"]
            subtitles = [(i["link"], i.get("language")) for i in video.get("subtitles", [])]

        res = self.http.request("get", url)
        if res.status_code > 400:
            yield ServiceError("Can't play this because the video is geoblocked or not available.")
            return
        entries.append(hlsparse(self.config, res, url, output=self.output))
        for link, name in subtitles:
            entries.append(subtitle_probe(copy.copy(self.config), link, name=name, output=self.output))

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

    def _get_token(self, api):
        key = (self.config.get("username"), api)
        cached = Dr._tokens.get(key)
        if cached and cached[1] - timedelta(minutes=5) > datetime.now(timezone.utc):
            return cached[0], None
        token, expires, error = self._login(api)
        if token is not None:
            Dr._tokens[key] = (token, expires)
        return token, error

    def _login(self, api):
        # login.dr.dk is an OIDC provider (authorization code + PKCE), the login form talks graphql.
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        res = self.http.request(
            "get",
            f"{LOGIN_URL}/oidc/authorize",
            params={
                "client_id": OIDC_CLIENT_ID,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "redirect_uri": OIDC_REDIRECT,
                "state": json.dumps({"logonRedirectPath": "/", "optout": True}),
                "response_type": "code",
                "scope": "openid profile tracking roles",
            },
        )
        if "/transactions/" not in res.url:
            return None, None, "Can't start the login at login.dr.dk"
        transaction = urlparse(res.url).path.split("/")[-1]

        result = self._login_graphql("identify", "IdentificationInput", {"transaction": transaction, "email": self.config.get("username")})
        if result is None or result.get("__typename") == "Error":
            return None, None, "Wrong username or password"
        result = self._login_graphql("authenticate", "AuthenticationInput", {"transaction": transaction, "password": self.config.get("password")})
        if result is None or result.get("__typename") != "AuthenticatedAuthenticationTransaction":
            return None, None, "Wrong username or password"

        # Follow the redirects until we get sent back to drtv with the authorization code.
        location = result["href"]
        for _ in range(10):
            res = self.http.request("get", urljoin(LOGIN_URL, location), allow_redirects=False)
            location = res.headers.get("location")
            if not location or location.startswith(OIDC_REDIRECT):
                break
        code = parse_qs(urlparse(location or "").query).get("code")
        if not code:
            return None, None, "Can't get the authorization code from login.dr.dk"

        res = self.http.request(
            "post",
            f"{LOGIN_URL}/oidc/token",
            data={
                "grant_type": "authorization_code",
                "code": code[0],
                "code_verifier": verifier,
                "client_id": OIDC_CLIENT_ID,
                "redirect_uri": OIDC_REDIRECT,
            },
        )
        if res.status_code != 200:
            return None, None, "Can't get the login token from login.dr.dk"
        oidc = res.json()

        res = self.http.request(
            "post",
            f"{api}/authorization/exchange",
            params={"ff": "idp,ldp,rpt", "lang": "da"},
            json={
                "accessToken": oidc["access_token"],
                "identityToken": oidc["id_token"],
                "optout": True,
                "scopes": ["Catalog"],
                "device": "web_browser",
            },
        )
        if res.status_code != 200:
            return None, None, "Can't exchange the login token with drtv"
        account = next((i for i in res.json() if i.get("TokenType") == "UserAccount"), None)
        if account is None:
            return None, None, "Can't find the account token from drtv"
        expires = datetime.fromisoformat(account["Expires"].replace("Z", "+00:00"))
        return account["Token"], expires, None

    def _login_graphql(self, field, input_type, variables):
        query = f"mutation($input: {input_type}!) {{ {field}(input: $input) {{ ... on Error {{ code message }} ...Transaction }} }} {LOGIN_FRAGMENT}"
        res = self.http.request("post", f"{LOGIN_URL}/graphql", json={"query": query, "variables": {"input": variables}})
        if res.status_code != 200:
            return None
        result = res.json().get("data", {}).get(field)
        if result and result.get("__typename") == "Error":
            logging.debug("DR login: %s %s", result.get("code"), result.get("message"))
        return result

    def _api_stream(self, api, token, vid):
        res = self.http.request(
            "get",
            f"{api}/account/items/{vid}/videos",
            params={
                "delivery": "stream",
                "device": "web_browser",
                "ff": "idp,ldp,rpt",
                "lang": "da",
                "resolution": "HD-1080",
                "sub": "Registered",
                "geoLocation": "dk",
            },
            headers={"x-authorization": f"Bearer {token}"},
        )
        # Our http class keeps the headers on the session, dont send the token to the cdn.
        self.http.headers.pop("x-authorization", None)
        if res.status_code != 200:
            return None, "Can't find the video or its geoblocked"
        for video in res.json():
            if video.get("format") == "video/hls" and video.get("accessService") == "StandardVideo":
                return video, None
        return None, "Can't find the video or its geoblocked"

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
