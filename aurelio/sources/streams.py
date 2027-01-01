"""Jellyfin direct play. Only the configured user's matching items produce media links."""

import hashlib
import hmac
import re
from urllib.parse import quote, urlencode

from common import Media, NotFound, get_json, local_base

SAFE_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")


class Jellyfin:
    def __init__(self, config):
        self.base = local_base(config["url"])
        token = config["token"]
        self.user = config["user"]
        if not SAFE_ID.fullmatch(self.user) or not SAFE_ID.fullmatch(token):
            raise ValueError("Check the Jellyfin user ID and token.")
        self.headers = {
            "X-Emby-Token": token,
            "Authorization": f'MediaBrowser Client="Aurelio Stream", Device="Home", '
                             f'DeviceId="aurelio-stream", Version="1.0.0", Token="{token}"',
        }
        self.secret = token.encode()

    def items(self, path, **query):
        url = self.base + path + "?" + urlencode(query)
        return get_json(url, headers=self.headers)["Items"]

    def find(self, imdb, season, episode):
        kind = "Movie" if season is None else "Series"
        titles = self.items(f"/Users/{self.user}/Items", Recursive="true", IncludeItemTypes=kind,
                            AnyProviderIdEquals="imdb." + imdb, Fields="ProviderIds,MediaSources")
        for title in titles:
            ids = title.get("ProviderIds") or {}
            if (ids.get("Imdb") or ids.get("IMDb")) != imdb or not SAFE_ID.fullmatch(title["Id"]):
                continue
            if season is None:
                yield title
                continue
            episodes = self.items(f"/Shows/{title['Id']}/Episodes", userId=self.user, season=season,
                                  Fields="MediaSources")
            for ep in episodes:
                first = ep.get("IndexNumber")
                if (ep.get("ParentIndexNumber") == season and first is not None
                        and first <= episode <= (ep.get("IndexNumberEnd") or first)):
                    yield ep

    def signature(self, item, source):
        # A download may resume after a restart, but callers cannot choose arbitrary Jellyfin IDs.
        return hmac.new(self.secret, f"{self.user}/{item}/{source}".encode(), hashlib.sha256).hexdigest()[:32]

    def streams(self, public, imdb, season, episode):
        result = []
        for item in self.find(imdb, season, episode):
            if not SAFE_ID.fullmatch(item["Id"]):
                continue
            if not item.get("MediaSources"):
                item = get_json(f"{self.base}/Users/{self.user}/Items/{item['Id']}", headers=self.headers)
            for source in item.get("MediaSources") or []:
                sid = source.get("Id") or item["Id"]
                if not SAFE_ID.fullmatch(sid) or not SAFE_ID.fullmatch(item["Id"]):
                    continue
                filename = re.split(r"[/\\]", source.get("Path") or "")[-1]
                if not filename:
                    filename = item["Name"] + "." + (source.get("Container") or "mkv")
                hints = {"filename": filename, "notWebReady": True, "bingeGroup": "aurelio-jellyfin"}
                if source.get("Size"):
                    hints["videoSize"] = source["Size"]
                sig = self.signature(item["Id"], sid)
                result.append({"name": "Jellyfin", "title": filename, "behaviorHints": hints,
                               "url": f"{public}/video/{item['Id']}/{sid}/{sig}/{quote(filename, safe='')}"})
        return {"streams": result}

    def media(self, parts):
        if len(parts) != 5 or parts[0] != "video":
            raise NotFound
        _, item, sid, sig, _ = parts
        if (not SAFE_ID.fullmatch(item) or not SAFE_ID.fullmatch(sid)
                or not hmac.compare_digest(self.signature(item, sid).encode(), sig.encode())):
            raise NotFound
        return Media(f"{self.base}/Videos/{item}/stream?static=true&MediaSourceId={sid}", self.headers)
