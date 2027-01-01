"""Subtitle search for Aurelio, optionally using Aurel's timing and language settings."""

import re

from common import Media, NotFound, get_json, local_base, resource_path
from .subtitles import Subtitles

AUREL_SUB = re.compile(r"(?:sub/t/[0-9a-f]{16}\.srt|jf/sub/[a-zA-Z0-9_-]{1,64}/[a-zA-Z0-9_-]{1,64}/[0-9]+\.(?:srt|vtt|ass))")


class Sources:
    def __init__(self, config):
        self.aurel = local_base(config["aurel_manifest"]) if config.get("aurel_manifest") else None
        self.subs = None if self.aurel else Subtitles(config)

    def resource(self, kind, media_type, item, extra, public):
        pattern = r"tt[0-9]{1,12}" + (r":[0-9]{1,5}:[0-9]{1,5}" if media_type == "series" else "")
        if kind != "subtitles" or not re.fullmatch(pattern, item):
            raise NotFound
        hints = {k: extra[k] for k in ("filename", "videoSize", "videoHash") if k in extra}
        if self.aurel:
            return self.from_aurel(public, media_type, item, hints)
        imdb, *numbers = item.split(":")
        season, episode = map(int, numbers) if numbers else (None, None)
        return self.subs.search(public, media_type, item, hints, imdb, season, episode)

    def from_aurel(self, public, media_type, item, hints):
        data = get_json(self.aurel + resource_path("subtitles", media_type, item, hints), timeout=11)
        entries = []
        for entry in data["subtitles"]:
            url = entry.get("url", "")
            path = url.removeprefix(self.aurel + "/")
            if path == url or not AUREL_SUB.fullmatch(path):
                continue
            result = {key: entry[key] for key in ("id", "lang", "title") if key in entry}
            result["url"] = public + "/" + path
            entries.append(result)
        return {"subtitles": entries}

    def media(self, parts):
        path = "/".join(parts)
        if self.aurel and AUREL_SUB.fullmatch(path):
            return Media(self.aurel + "/" + path)
        if self.subs and len(parts) == 2 and parts[0] == "subtitle":
            return self.subs.download(parts[1])
        raise NotFound
