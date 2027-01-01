"""Expose Aurelio's LibraryAddon under a separate, revocable Stremio key."""

import re
from urllib.parse import quote, unquote, urlsplit

from common import Media, NotFound, get_json, local_base, resource_path


class Library:
    def __init__(self, config):
        self.base = local_base(config["aurelio_manifest"])
        if not re.fullmatch(r"/[A-Za-z0-9_-]+", urlsplit(self.base).path):
            raise ValueError("Use the keyed Stremio manifest shown by Aurelio.")

    def resource(self, kind, media_type, item, extra, public):
        if kind == "catalog":
            if item != "aurel-" + media_type:
                raise NotFound
            skip = extra.get("skip", "0")
            if not re.fullmatch(r"[0-9]{1,9}", skip):
                raise NotFound
            query = {k: extra[k] for k in ("search", "skip") if k in extra}
        else:
            # LibraryIndex uses IMDb IDs where available and aurel:m/s:<hash> otherwise.
            prefix = "s" if media_type == "series" else "m"
            pattern = rf"(?:tt[0-9]+|aurel:{prefix}:[a-zA-Z0-9_-]+)"
            if media_type == "series" and kind != "meta":
                pattern += r":[0-9]+:[0-9]+"
            if kind not in ("stream", "subtitles", "meta") or not re.fullmatch(pattern, item):
                raise NotFound
            query = {}

        data = get_json(self.base + resource_path(kind, media_type, item, query))
        if kind == "catalog":
            return {"metas": data["metas"]}
        if kind == "meta":
            return {"meta": data["meta"]}

        name = "streams" if kind == "stream" else "subtitles"
        result = []
        for entry in data[name]:
            # Never hand out the server's key or follow a host supplied by a stream.
            url = entry.get("url", "")
            if not url.startswith(self.base + "/"):
                continue
            parts = [unquote(part) for part in url[len(self.base) + 1:].split("/")]
            if (not valid_file(parts) or parts[1] != item or
                    parts[0] != ("file" if kind == "stream" else "sub")):
                continue
            fields = ("title", "name", "behaviorHints") if kind == "stream" else ("lang", "id")
            local = {k: entry[k] for k in fields if k in entry}
            local["url"] = public + "/" + "/".join(quote(part, safe="") for part in parts)
            result.append(local)
        return {name: result}

    def media(self, parts):
        if not valid_file(parts):
            raise NotFound
        return Media(self.base + "/" + "/".join(quote(part, safe="") for part in parts))


def valid_file(parts):
    if not ((len(parts) == 3 and parts[0] == "file") or
            (len(parts) == 4 and parts[0] == "sub" and re.fullmatch(r"[0-9]{1,6}", parts[2]))):
        return False
    return (re.fullmatch(r"(?:tt[0-9]+|aurel:[ms]:[a-zA-Z0-9_-]+)(?::[0-9]+:[0-9]+)?", parts[1])
            and parts[-1] not in ("", ".", "..") and not re.search(r"[/\\\x00-\x1f]", parts[-1]))
