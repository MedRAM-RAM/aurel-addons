"""Parallel subtitle lookup, release matching and bounded downloads for Aurelio."""

import gzip
import io
import math
import re
import secrets
import threading
import time
import zipfile
from collections import Counter, OrderedDict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from common import NotFound, read_limited, request
from .providers import Providers, language

MAX_FILE = 3 << 20
POOL = ThreadPoolExecutor(max_workers=12)
CHARSETS = {
    lang: encoding for encoding, langs in (
        ("cp1256", "ara per urd kur"), ("cp1255", "heb"), ("cp1251", "rus ukr bul srp"),
        ("cp1254", "tur"), ("cp1253", "ell"), ("gbk", "chi"), ("shift_jis", "jpn"),
        ("euc_kr", "kor"), ("cp1250", "pol cze hun rum hrv"), ("cp874", "tha"), ("cp1258", "vie")
    ) for lang in langs.split()
}


def matches_episode(name, season, episode):
    file = name.rsplit("/", 1)[-1]
    match = re.search(r"(?i)(?:^|[^a-z0-9])s(\d+)[ ._-]?e(\d+)(?:[ ._-]?e(\d+))?", file)
    if match:
        first = int(match[2])
        return int(match[1]) == season and first <= episode <= int(match[3] or first)
    match = re.search(r"(?i)(?:^|\D)(\d+)x(\d+)(?!\d)", file)
    if match:
        return (int(match[1]), int(match[2])) == (season, episode)
    folder = re.search(r"(?i)(?:season[ ._-]*|\bs)(\d+)\b", name)
    return (not folder or int(folder[1]) == season) and bool(
        re.search(rf"(?i)(?:^|[ ._\-\[(])(?:ep?|episode[ ._-]?)?0*{episode}(?!\d)", file))


def unpack(raw, season, episode):
    if raw.startswith(b"PK"):
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            files = [f for f in archive.infolist() if f.filename.lower().endswith(".srt")
                     and not f.is_dir() and 0 < f.file_size <= MAX_FILE]
            if season is not None:
                matches = [f for f in files if matches_episode(f.filename, season, episode)]
                if matches or len(files) != 1 or re.search(r"(?i)s\d+[ ._-]?e\d+|\d+x\d+", files[0].filename):
                    files = matches
            else:
                files = [f for f in files if not re.search("forced|commentary", f.filename, re.I)] or files
            if not files:
                raise NotFound
            with archive.open(max(files, key=lambda f: f.file_size)) as entry:
                raw = entry.read(MAX_FILE + 1)
    elif raw.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            raw = stream.read(MAX_FILE + 1)
    if len(raw) > MAX_FILE:
        raise NotFound
    return raw


def subtitle(raw, lang, season, episode):
    try:
        data = unpack(raw, season, episode)
    except (zipfile.BadZipFile, EOFError, RuntimeError, OSError) as exc:
        raise NotFound from exc
    try:
        text = data.decode("utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode(CHARSETS.get(lang, "cp1252"), errors="replace")
    head = text[:4096].lstrip()
    if head.startswith("WEBVTT"):
        mime = "text/vtt"
    elif head.lower().startswith("[script info]"):
        mime = "text/x-ssa"
    elif re.search(r"\d:\d{2}[,.]\d+\s*-->", head):
        mime = "application/x-subrip"
    else:
        raise NotFound
    # A mislabeled result must fail so Organizer.fetchSubtitles can try the next one.
    if lang in ("ara", "per", "urd", "kur", "eng", "fre", "spa", "ger", "ita"):
        plain = re.sub(r"<[^>]*>|\{[^}]*\}|^.*-->.*$", "", text[:80000], flags=re.MULTILINE)
        letters = [c for c in plain if c.isalpha()]
        script = (r"[\u0600-\u06ff\u0750-\u077f\ufb50-\ufdff\ufe70-\ufeff]"
                  if lang in ("ara", "per", "urd", "kur") else r"[A-Za-z\u00c0-\u024f]")
        if len(letters) >= 120 and len(re.findall(script, "".join(letters))) * 2 < len(letters):
            raise NotFound
    result = text.encode()
    if len(result) > MAX_FILE:
        raise NotFound
    return result, mime + "; charset=utf-8"


def similarity(release, filename):
    def words(s):
        return [w for w in re.findall("[a-z0-9]{2,}", s.lower()) if w not in ("srt", "mkv", "mp4")]
    a, b = words(release), words(filename)
    same_group = a and b and a[-1] == b[-1] and len(a[-1]) >= 3
    return len(set(a) & set(b)) + (3 if same_group else 0)


def rank(results, languages, filename, maximum, hi):
    ranked = sorted((r for r in results if r.lang and not (hi == "exclude" and r.hi)),
                    key=lambda r: (r.exact, similarity(r.release, filename), hi == "prefer" and r.hi),
                    reverse=True)
    seen = set()
    for lang in languages or dict.fromkeys(r.lang for r in ranked):
        group = [r for r in ranked if r.lang == lang]
        cap = max(2, math.ceil(maximum / max(1, len({r.provider for r in group}))) + 1)
        used, keep, overflow = Counter(), [], []
        for r in group:
            if r.url in seen:
                continue
            seen.add(r.url)
            (keep if used[r.provider] < cap else overflow).append(r)
            used[r.provider] += 1
        yield from (keep + overflow)[:maximum]


class Subtitles:
    def __init__(self, config):
        self.languages = list(dict.fromkeys(language(v) for v in config.get("sub_langs", ["ara", "eng"])))
        self.maximum = config.get("sub_max", 12)
        self.hi = config.get("sub_hi", "any")
        self.budget = config.get("sub_budget", 9)
        if (None in self.languages or not 1 <= self.maximum <= 40 or self.hi not in ("any", "exclude", "prefer")
                or not 1 <= self.budget <= 10):
            raise ValueError("Check subtitle languages, limits and hearing-impaired preference.")
        self.providers = Providers(config, self.languages)
        self.links = OrderedDict()
        self.lock = threading.Lock()

    def search(self, public, media_type, item, hints, imdb, season, episode):
        jobs = self.providers.jobs(media_type, item, hints, imdb, season, episode)
        pending = {POOL.submit(list, func(*args)) for func, args in jobs}
        successful = 0
        deadline = time.monotonic() + self.budget
        results = []
        # Aurel's one-second grace period after the first useful provider. Leave time
        # for the HTTP response inside Aurelio's 12-second deadline.
        while pending and time.monotonic() < deadline:
            done, pending = wait(pending, timeout=max(0, deadline - time.monotonic()), return_when=FIRST_COMPLETED)
            for future in done:
                if future.exception() is not None:
                    continue
                successful += 1
                found = [r for r in future.result() if r.lang and isinstance(r.release, str)
                         and (not self.languages or r.lang in self.languages)
                         and not (self.hi == "exclude" and r.hi)]
                if found and not results:
                    deadline = min(deadline, time.monotonic() + 1)
                results.extend(found)
        for future in pending:
            future.cancel()
        if not successful:
            # Distinguish an outage from a valid empty list so Aurelio retries missing
            # subtitles without using up the title's search attempts.
            raise OSError("Subtitle services unavailable")
        selected = rank(results, self.languages, hints.get("filename", ""), self.maximum, self.hi)
        out = []
        with self.lock:
            for r in selected:
                token = secrets.token_hex(16)
                self.links[token] = (r, season, episode)
                if len(self.links) > 4096:
                    self.links.popitem(last=False)
                out.append({"id": token, "lang": r.lang, "title": f"{r.provider} {r.release}".strip(),
                            "url": f"{public}/subtitle/{token}.srt"})
        return {"subtitles": out}

    def download(self, name):
        with self.lock:
            entry = self.links.get(name.removesuffix(".srt"))
        if not entry:
            raise NotFound
        candidate, season, episode = entry
        url, headers = self.providers.download_request(candidate)
        with request(url, headers=headers, public_only=True, timeout=15) as response:
            data = read_limited(response, 10 << 20)
        return subtitle(data, candidate.lang, season, episode)
