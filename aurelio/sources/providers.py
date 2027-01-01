"""Aurel subtitle sources, adapted from StremioBridge. Secrets stay on the server."""

import json
import re
from dataclasses import dataclass
from urllib.parse import urlencode, urlsplit

from common import get_json, resource_path

# ISO 639-2, 639-1, SubSource name. The old bridge uses the bibliographic spellings.
LANGUAGES = """
ara ar arabic
eng en english
fre fr french
spa es spanish
ger de german
ita it italian
por pt portuguese
pob pt-br brazilian
tur tr turkish
rus ru russian
per fa persian
heb he hebrew
hin hi hindi
ind id indonesian
chi zh chinese
jpn ja japanese
kor ko korean
dut nl dutch
pol pl polish
swe sv swedish
ell el greek
rum ro romanian
hun hu hungarian
cze cs czech
ukr uk ukrainian
vie vi vietnamese
tha th thai
ben bn bengali
urd ur urdu
bul bg bulgarian
srp sr serbian
hrv hr croatian
nor no norwegian
dan da danish
fin fi finnish
kur ku kurdish
"""
CODES = {code: (short, name) for code, short, name in (line.split() for line in LANGUAGES.strip().splitlines())}
ALIASES = {alias: code for code, pair in CODES.items() for alias in (code, *pair)}
ALIASES.update(fra="fre", deu="ger", fas="per", zho="chi", nld="dut", gre="ell", ron="rum",
               ces="cze", pb="pob", ptbr="pob")
ALIASES.update({"br-pt": "pob", "brazilian portuguese": "pob", "العربية": "ara"})


def language(raw):
    key = (raw or "").strip().lower().replace("_", "-")
    return ALIASES.get(key, key if re.fullmatch("[a-z]{3}", key) else None)


@dataclass(frozen=True)
class Candidate:
    provider: str
    lang: str
    release: str
    url: str
    hi: bool = False
    exact: bool = False


OSCOM = "https://api.opensubtitles.com/api/v1"
SUBSOURCE = "https://api.subsource.net/api/v1"
WYZIE = "https://sub.wyzie.io"
SUBDL = "https://api.subdl.com/api/v1/subtitles"
UA = "Aurelio v1.0.0"


class Providers:
    def __init__(self, config, languages):
        self.keys = {name: config.get(name + "_key", "").strip()
                     for name in ("subdl", "wyzie", "subsource", "oscom")}
        self.codes = [CODES[lang][0] for lang in languages if lang in CODES]
        self.names = [CODES[lang][1] for lang in languages if lang in CODES]
        self.addons = []
        if config.get("sub_osv3", True):
            self.addons.append("https://opensubtitles-v3.strem.io")
        extra = config.get("sub_addons", [])
        if not isinstance(extra, list) or len(extra) > 5:
            raise ValueError("Provide up to five extra subtitle manifests.")
        for url in extra:
            base = url.rstrip("/").removesuffix("/manifest.json").rstrip("/")
            u = urlsplit(base)
            if u.scheme != "https" or not u.hostname or u.username is not None or u.query or u.fragment:
                raise ValueError("Use an HTTPS subtitle manifest.")
            if base not in self.addons:
                self.addons.append(base)

    def jobs(self, media_type, item, hints, imdb, season, episode):
        for base in self.addons:
            yield self.addon, (base, media_type, item, hints)
        for name, key in self.keys.items():
            if key:
                yield getattr(self, name), (imdb, season, episode, hints.get("videoHash", ""))

    def addon(self, base, media_type, item, hints):
        body = get_json(base + resource_path("subtitles", media_type, item, hints))
        for sub in body.get("subtitles", []):
            url = sub.get("url", "")
            if url.startswith("https://"):
                name = sub.get("subtitleFileName") or sub.get("movieReleaseName") or sub.get("title")
                yield Candidate(urlsplit(base).hostname, language(sub.get("lang")), name or "", url)

    def subdl(self, imdb, season, episode, video_hash):
        params = dict(api_key=self.keys["subdl"], imdb_id=imdb, subs_per_page=30,
                      type="movie" if season is None else "tv")
        if self.codes:
            params["languages"] = ",".join("BR_PT" if c == "pt-br" else c.upper() for c in self.codes)
        if season is not None:
            params.update(season_number=season, episode_number=episode)
        body = get_json(SUBDL + "?" + urlencode(params))
        if not body.get("status"):
            return
        for sub in body.get("subtitles", []):
            path = sub.get("url", "").partition("?")[0]
            if re.fullmatch(r"/subtitle/[0-9]{1,12}-[0-9]{1,12}\.zip", path):
                yield Candidate("SubDL", language(sub.get("language") or sub.get("lang")),
                                sub.get("release_name") or sub.get("name") or "",
                                "https://dl.subdl.com" + path, bool(sub.get("hi")))

    def wyzie(self, imdb, season, episode, video_hash):
        params = dict(id=imdb, format="srt", key=self.keys["wyzie"])
        if self.codes:
            params["language"] = ",".join(self.codes)
        if season is not None:
            params.update(season=season, episode=episode)
        for sub in get_json(WYZIE + "/search?" + urlencode(params))[:40]:
            url = sub.get("url", "")
            if url.startswith(WYZIE + "/") and not (sub.get("machine") or sub.get("ai")):
                yield Candidate("Wyzie", language(sub.get("language")),
                                sub.get("release") or sub.get("fileName") or "", url,
                                bool(sub.get("isHearingImpaired")))

    def subsource(self, imdb, season, episode, video_hash):
        headers = {"X-API-Key": self.keys["subsource"]}
        params = dict(searchType="imdb", imdb=imdb)
        if season is not None:
            params["season"] = season
        movies = get_json(SUBSOURCE + "/movies/search?" + urlencode(params), headers=headers)["data"]
        movie = next((m for m in movies if season is None or m.get("season") in (None, season)), None)
        if not movie:
            return
        for name in self.names or [""]:
            params = {"movieId": movie["movieId"], "limit": 30}
            if name:
                params["language"] = name
            result = get_json(SUBSOURCE + "/subtitles?" + urlencode(params), headers=headers)
            for sub in result.get("data", []):
                sid = str(sub.get("subtitleId"))
                if sub.get("foreignParts") or not sid.isdigit():
                    continue
                release = " ".join((sub.get("releaseInfo") or [])[:4])
                yield Candidate("SubSource", language(sub.get("language") or name), release,
                                f"{SUBSOURCE}/subtitles/{sid}/download", bool(sub.get("hearingImpaired")))

    def os_headers(self):
        return {"Api-Key": self.keys["oscom"], "User-Agent": UA, "Content-Type": "application/json"}

    def oscom(self, imdb, season, episode, video_hash):
        if season is None:
            params = dict(imdb_id=imdb[2:], type="movie")
        else:
            params = dict(parent_imdb_id=imdb[2:], type="episode", season_number=season, episode_number=episode)
        if self.codes:
            params["languages"] = ",".join(self.codes)
        if re.fullmatch(r"[a-fA-F0-9]{16}", video_hash):
            params["moviehash"] = video_hash.lower()
        query = urlencode(sorted(params.items()), safe=",")
        body = get_json(OSCOM + "/subtitles?" + query, headers=self.os_headers())
        for row in body.get("data", []):
            sub = row["attributes"]
            if any(sub.get(k) for k in ("machine_translated", "ai_translated", "foreign_parts_only")):
                continue
            files = sub.get("files")
            if files and str(files[0].get("file_id")).isdigit():
                yield Candidate("OpenSubtitles.com", language(sub.get("language")), sub.get("release") or "",
                                str(files[0]["file_id"]), bool(sub.get("hearing_impaired")),
                                bool(sub.get("moviehash_match")))

    def download_request(self, candidate):
        # Resolve paid download links only on selection, so searches don't consume the daily quota.
        url = candidate.url
        headers = {"User-Agent": UA}
        if candidate.provider == "OpenSubtitles.com":
            data = get_json(OSCOM + "/download", method="POST", headers=self.os_headers(),
                            body=json.dumps({"file_id": int(url)}).encode())
            url = data["link"]
            host = urlsplit(url).hostname or ""
            if host != "opensubtitles.com" and not host.endswith(".opensubtitles.com"):
                raise ValueError("Unexpected download host")
        if candidate.provider == "SubSource":
            headers["X-API-Key"] = self.keys["subsource"]
        return url, headers
