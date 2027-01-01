import gzip
import io
import json
import unittest
import zipfile
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from common import NotFound, Server, request
from run import defaults, load_addon
from sources.providers import Candidate, Providers
from sources.subtitles import rank, subtitle
from test_library import ask, serve

SRT = "1\n00:00:01,000 --> 00:00:02,500\nأهلا بالعالم\n"


class HomeServer(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path, _, query = self.path.partition("?")
        self.server.requests.append((self.path, self.headers))
        base = f"http://{self.headers['Host']}/original"
        if path == "/original/stream/movie/tt42.json":
            data = {"streams": [{"name": "Aurel", "url": base + "/jf/video/a/b",
                                 "behaviorHints": {"filename": "Film + One.mkv"},
                                 "subtitles": [{"url": base + "/jf/sub/a/b/0.srt"}]}]}
        elif path == "/original/subtitles/movie/tt42/filename=A%20%26%20B.mkv&videoSize=42.json":
            data = {"subtitles": [{"id": "os-1", "lang": "ara", "url": base + "/sub/t/0123456789abcdef.srt"}]}
        elif path in ("/original/jf/video/a/b", "/Videos/episode/stream"):
            return self.write_data(b"video")
        elif path == "/original/sub/t/0123456789abcdef.srt":
            return self.write_data(SRT.encode())
        elif path == "/Users/viewer/Items":
            data = {"Items": [{"Id": "show", "ProviderIds": {"Imdb": "tt123"},
                               "MediaSources": [{"Path": "/home/Film.mkv", "Id": "film", "Size": 3000}]},
                              {"Id": "different", "ProviderIds": {"Imdb": "tt999"}}]}
        elif path == "/Shows/show/Episodes":
            data = {"Items": [{"Id": "episode", "IndexNumber": 4, "IndexNumberEnd": 5,
                               "ParentIndexNumber": 2, "MediaSources": [{"Id": "file", "Size": 5,
                                   "Path": "C:\\Shows\\Name.S02E04E05.1080p.mkv"}]}]}
        else:
            self.send_error(404)
            return
        self.write_data(json.dumps(data).encode())

    def write_data(self, data):
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class SourceTest(unittest.TestCase):
    def start(self, **settings):
        self.origin = self.enterContext(serve(ThreadingHTTPServer(("127.0.0.1", 0), HomeServer)))
        self.origin.requests = []
        url = f"http://127.0.0.1:{self.origin.server_port}"
        if settings.pop("old", False):
            settings["aurel_manifest"] = url + "/original/manifest.json"
        if settings.pop("direct", False):
            settings["jellyfin"] = {"url": url, "user": "viewer", "token": "jf-private"}
        self.addon, manifest = load_addon("sources", defaults("sources") | settings)
        self.server = self.enterContext(serve(Server(("127.0.0.1", 0), self.addon, "s" * 24, manifest)))
        self.base = self.server.public

    def get(self, path):
        code, _, raw = ask(self.base + "/" + path)
        self.assertEqual(code, 200)
        for private in (b"jf-private", b"original", b"provider-secret", b"hidden-value"):
            self.assertNotIn(private, raw)
        return json.loads(raw)

    def test_jellyfin(self):
        self.start(direct=True)
        self.assertEqual(self.get("manifest.json")["resources"], ["stream", "subtitles"])
        streams = self.get("stream/series/tt123%3A2%3A5.json")["streams"]
        self.assertEqual(len(streams), 1)
        hints = streams[0]["behaviorHints"]
        self.assertEqual((hints["filename"], hints["videoSize"]), ("Name.S02E04E05.1080p.mkv", 5))
        url = streams[0]["url"]
        self.assertEqual(ask(url)[2], b"video")
        self.assertEqual(ask(url.replace("/episode/", "/different/"))[0], 404)
        self.assertEqual(self.origin.requests[-1][0], "/Videos/episode/stream?static=true&MediaSourceId=file")
        self.assertEqual(self.get("stream/series/tt123:2:6.json")["streams"], [])
        movie = self.get("stream/movie/tt123.json")["streams"][0]
        self.assertEqual(movie["behaviorHints"]["filename"], "Film.mkv")
        for path, headers in self.origin.requests:
            self.assertNotIn("jf-private", path)
            self.assertEqual(headers["X-Emby-Token"], "jf-private")
            self.assertIn('Token="jf-private"', headers["Authorization"])

    def test_old_aurel_passes_hints_and_keeps_its_key(self):
        self.start(old=True)
        link = self.get("stream/movie/tt42.json")["streams"][0]["url"]
        self.assertTrue(link.endswith("/Film%20%2B%20One.mkv"))
        self.assertEqual(ask(link)[2], b"video")
        entry = self.get("subtitles/movie/tt42/filename=A%20%26%20B.mkv&videoSize=42.json")["subtitles"][0]
        self.assertTrue(self.origin.requests[-1][0].endswith("filename=A%20%26%20B.mkv&videoSize=42.json"))
        self.assertEqual(ask(entry["url"])[2].decode(), SRT)
        self.assertEqual(ask(self.base + "/jf/img/abc/Primary")[0], 404)

    def test_stream_only(self):
        self.start(old=True, subtitles=False)
        self.assertEqual(self.get("manifest.json")["resources"], ["stream"])
        self.assertEqual(ask(self.base + "/subtitles/movie/tt42.json")[0], 404)
        self.assertEqual(ask(self.base + "/sub/t/0123456789abcdef.srt")[0], 404)

    def test_offline_is_not_a_cached_miss(self):
        self.start()
        url = self.base + "/subtitles/movie/tt42.json"
        with patch("sources.providers.get_json", side_effect=TimeoutError):
            self.assertEqual(ask(url)[0], 502)
        with patch("sources.providers.get_json", return_value={"subtitles": []}):
            self.assertEqual(json.loads(ask(url)[2]), {"subtitles": []})

    def test_native_search(self):
        self.start(subdl_key="provider-secret", sub_addons=["https://extra.example/manifest.json"])
        self.assertEqual(self.get("manifest.json")["resources"], ["subtitles"])
        calls = []

        def provider(url, **kwargs):
            calls.append(url)
            if "extra.example" in url:
                raise TimeoutError
            if "api.subdl.com" in url:
                return {"status": True, "subtitles": [{"language": "AR", "release_name": "My.Name.S01E03",
                         "url": "/subtitle/123-456.zip?key=provider-secret"}]}
            return {"subtitles": [
                {"url": "https://test.example/1?key=hidden-value", "lang": "Arabic", "title": "Other"},
                {"url": "https://test.example/1?key=hidden-value", "lang": "ara"},
                {"url": "https://test.example/2", "lang": "it"},
                {"url": "http://127.0.0.1/3", "lang": "eng"}]}

        with patch("sources.providers.get_json", provider):
            rows = self.get("subtitles/series/tt42%3A1%3A3/filename=My.Name.S01E03.mkv&videoSize=99.json")["subtitles"]
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["lang"] for r in rows], ["ara", "ara"])
        self.assertTrue(rows[0]["title"].startswith("SubDL"))
        self.assertEqual(len(calls), 3)
        subdl = parse_qs(urlsplit(next(u for u in calls if "api.subdl" in u)).query)
        self.assertEqual((subdl["season_number"], subdl["episode_number"]), (["1"], ["3"]))
        self.assertIn("filename=My.Name.S01E03.mkv&videoSize=99.json", next(u for u in calls if "opensubtitles" in u))

        @contextmanager
        def download(url, **options):
            self.assertEqual(url, "https://dl.subdl.com/subtitle/123-456.zip")
            self.assertTrue(options["public_only"])
            stream = io.BytesIO(zipped())
            stream.status = 200
            yield stream

        with patch("sources.subtitles.request", download):
            self.assertEqual(ask(rows[0]["url"])[2].decode(), SRT)
        self.assertEqual(ask(self.base + "/subtitle/missing.srt")[0], 404)
        self.assertEqual(ask(self.base + "/stream/movie/tt42.json")[0], 404)


def zipped():
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("Show.S01E02.srt", b"wrong episode")
        archive.writestr("Show.S01E03.srt", SRT.encode("cp1256"))
    return data.getvalue()


class SubtitleTest(unittest.TestCase):
    def test_providers_filter_and_keep_downloads_private(self):
        providers = Providers({"oscom_key": "os", "wyzie_key": "wy", "subsource_key": "ss"}, ["ara"])
        calls = []

        def get(url, **options):
            calls.append((url, options))
            if "/movies/search?" in url:
                return {"data": [{"movieId": 11, "season": 1}, {"movieId": 12, "season": 2}]}
            if "/search?" in url:
                return [{"machine": True, "url": "https://sub.wyzie.io/1"},
                        {"language": "ar", "url": "https://sub.wyzie.io/2"}]
            if "subsource" in url:
                return {"data": [{"subtitleId": 3, "foreignParts": True}, {"subtitleId": 4}]}
            if url.endswith("/download"):
                return {"link": "https://dl.opensubtitles.com/file"}
            return {"data": [{"attributes": {"files": [{"file_id": 4}], "ai_translated": True}},
                             {"attributes": {"files": [{"file_id": 5}], "moviehash_match": True, "language": "ar"}}]}

        with patch("sources.providers.get_json", get):
            args = ("tt123", 2, 3, "0123456789ABCDEF")
            wy, = providers.wyzie(*args)
            sub, = providers.subsource(*args)
            os, = providers.oscom(*args)
            self.assertEqual([wy.lang, sub.lang, os.lang], ["ara"] * 3)
            self.assertIn("movieId=12", calls[2][0])
            self.assertIn("moviehash=0123456789abcdef", calls[3][0])
            self.assertEqual(len(calls), 4)
            self.assertTrue(os.exact)
            self.assertEqual(providers.download_request(os)[0], "https://dl.opensubtitles.com/file")
            self.assertNotIn("Api-Key", providers.download_request(sub)[1])
            self.assertEqual(calls[-1][1]["headers"]["Api-Key"], "os")

    def test_language_and_episode(self):
        self.assertEqual(subtitle(gzip.compress(SRT.encode()), "ara", None, None)[0], SRT.encode())
        self.assertEqual(subtitle(zipped(), "ara", 1, 3)[0], SRT.encode())
        with self.assertRaises(NotFound):
            subtitle(zipped(), "ara", 1, 4)
        with self.assertRaises(NotFound):
            subtitle((SRT + "English " * 50).encode(), "ara", None, None)
        with self.assertRaises(NotFound):
            subtitle(b"<html>error</html>", "eng", None, None)

    def test_ranking(self):
        a = Candidate("A", "ara", "Show.1080p.Group", "a")
        b = Candidate("B", "ara", "Other", "b", exact=True)
        c = Candidate("C", "ara", "Other", "c", hi=True)
        self.assertEqual(list(rank([c, a, b, b], ["ara"], "Show.1080p.Group.mkv", 2, "exclude")), [b, a])

    def test_private_downloads_blocked(self):
        for url in ("https://127.0.0.1/file", "http://127.0.0.1/file", "https://192.168.0.2/file"):
            with self.assertRaises(ValueError):
                with request(url, public_only=True):
                    self.fail("Blocked address opened")
