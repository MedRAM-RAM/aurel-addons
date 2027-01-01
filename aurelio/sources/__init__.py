"""Stremio input for Aurelio. Optionally use an existing Aurel server for its full sync engine."""

import re
from urllib.parse import quote

from common import Media, NotFound, get_json, local_base, resource_path
from .streams import Jellyfin
from .subtitles import Subtitles

AUREL_VIDEO = re.compile(r"jf/video/[a-zA-Z0-9_-]{1,64}/[a-zA-Z0-9_-]{1,64}")
AUREL_SUB = re.compile(r"(?:sub/t/[0-9a-f]{16}\.srt|jf/sub/[a-zA-Z0-9_-]{1,64}/[a-zA-Z0-9_-]{1,64}/[0-9]+\.(?:srt|vtt|ass))")


class Sources:
    def __init__(self, config):
        self.aurel = local_base(config["aurel_manifest"]) if config.get("aurel_manifest") else None
        self.jellyfin = Jellyfin(config["jellyfin"]) if config.get("jellyfin") and config.get("stream", True) else None
        self.subs = Subtitles(config) if not self.aurel and config.get("subtitles", True) else None
        self.resources = []
        if self.jellyfin or (self.aurel and config.get("stream", True)):
            self.resources.append("stream")
        if self.subs or (self.aurel and config.get("subtitles", True)):
            self.resources.append("subtitles")
        if not self.resources:
            raise ValueError("Enable subtitles or configure a stream source.")

    def resource(self, kind, media_type, item, extra, public):
        pattern = r"tt[0-9]{1,12}" + (r":[0-9]{1,5}:[0-9]{1,5}" if media_type == "series" else "")
        if kind not in self.resources or not re.fullmatch(pattern, item):
            raise NotFound
        imdb, *numbers = item.split(":")
        season, episode = map(int, numbers) if numbers else (None, None)
        if kind == "stream" and self.jellyfin:
            return self.jellyfin.streams(public, imdb, season, episode)
        hints = {k: extra[k] for k in ("filename", "videoSize", "videoHash") if k in extra}
        if self.aurel:
            return self.from_aurel(public, kind, media_type, item, hints)
        return self.subs.search(public, media_type, item, hints, imdb, season, episode)

    def from_aurel(self, public, kind, media_type, item, hints):
        data = get_json(self.aurel + resource_path(kind, media_type, item, hints),
                        timeout=18 if kind == "stream" else 11)
        name = "streams" if kind == "stream" else "subtitles"
        allowed = AUREL_VIDEO if kind == "stream" else AUREL_SUB
        entries = []
        for entry in data[name]:
            url = entry.get("url", "")
            path = url.removeprefix(self.aurel + "/")
            if path == url or not allowed.fullmatch(path):
                continue
            # Aurelio requests subtitles separately. Do not expose the old addon's nested URLs.
            fields = ("name", "title", "behaviorHints") if kind == "stream" else ("id", "lang", "title")
            result = {key: entry[key] for key in fields if key in entry}
            result["url"] = public + "/" + path
            if kind == "stream":
                # Downloader.freeName falls back to the last path segment. The old
                # bridge ends its link with a media-source ID, without an extension.
                filename = entry.get("behaviorHints", {}).get("filename")
                if filename:
                    result["url"] += "/" + quote(filename, safe="")
            entries.append(result)
        return {name: entries}

    def media(self, parts):
        path = "/".join(parts)
        if self.aurel:
            video = "/".join(parts[:4])
            if ("stream" in self.resources and not self.jellyfin and len(parts) in (4, 5)
                    and AUREL_VIDEO.fullmatch(video)):
                return Media(self.aurel + "/" + video)
            if "subtitles" in self.resources and AUREL_SUB.fullmatch(path):
                return Media(self.aurel + "/" + path)
        if self.jellyfin and parts[0] == "video":
            return self.jellyfin.media(parts)
        if self.subs and len(parts) == 2 and parts[0] == "subtitle":
            return self.subs.download(parts[1])
        raise NotFound
