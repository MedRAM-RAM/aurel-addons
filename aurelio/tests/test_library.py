"""Wire contract of Aurelio 1.1.6 LibraryAddon and LibraryIndex."""

import json
import unittest
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import unquote, urlsplit

from common import Server
from library import Library


@contextmanager
def serve(server):
    with server:
        worker = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        try:
            yield server
        finally:
            server.shutdown()
            worker.join()


def ask(url, method="GET", **headers):
    target = urlsplit(url)
    conn = HTTPConnection(target.hostname, target.port, timeout=4)
    try:
        conn.request(method, target.path, headers=headers)
        with conn.getresponse() as res:
            return res.status, dict(res.headers), res.read()
    finally:
        conn.close()


class Aurelio(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        base = f"http://{self.headers['Host']}/phone-secret"
        self.server.last = self.path
        path = unquote(self.path)
        if path == "/phone-secret/catalog/movie/aurel-movie/search=Arrival + More&skip=100.json":
            data = {"metas": [{"id": "tt2543164", "type": "movie", "name": "Arrival + More"}]}
        elif path == "/phone-secret/meta/series/aurel:s:abc.json":
            data = {"meta": {"id": "aurel:s:abc", "videos": [{"id": "aurel:s:abc:1:3"}]}}
        elif path == "/phone-secret/stream/series/aurel:s:abc:1:3.json":
            data = {"streams": [
                {"url": base + "/file/aurel%3As%3Aabc%3A1%3A3/100%25%20%2B.mkv",
                 "behaviorHints": {"filename": "100% +.mkv", "videoSize": 10, "notWebReady": True}},
                {"url": "http://example.org/phone-secret/file/aurel:s:abc:1:3/a.mkv"},
            ]}
        elif path == "/phone-secret/subtitles/series/tt3230854:2:5.json":
            data = {"subtitles": [{"id": "aurel-0", "lang": "ara",
                                   "url": base + "/sub/tt3230854%3A2%3A5/0/show.ar.srt"}]}
        elif path == "/phone-secret/sub/tt3230854:2:5/0/show.ar.srt":
            return self.write_file("ترجمة".encode(), "application/x-subrip")
        elif path == "/phone-secret/file/aurel:s:abc:1:3/100% +.mkv":
            return self.write_file(b"0123456789", "video/x-matroska")
        elif path == "/phone-secret/stream/movie/tt123.json":
            data = {"streams": []}
        else:
            self.send_error(404)
            return
        self.write_file(json.dumps(data).encode(), "application/json")

    def write_file(self, data, content_type):
        if self.headers.get("Range") == "bytes=4-6":
            self.send_response(206)
            self.send_header("Content-Range", "bytes 4-6/10")
            data = data[4:7]
        elif self.headers.get("Range"):
            self.send_response(416)
            self.send_header("Content-Range", "bytes */10")
            data = b""
        else:
            self.send_response(200)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Content-Type", content_type)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)


class LibraryTest(unittest.TestCase):
    def setUp(self):
        self.phone = self.enterContext(serve(ThreadingHTTPServer(("127.0.0.1", 0), Aurelio)))
        url = f"http://127.0.0.1:{self.phone.server_port}/phone-secret/manifest.json"
        addon = Library({"aurelio_manifest": url})
        manifest = json.loads((Path(__file__).parents[1] / "library/manifest.json").read_text())
        self.server = self.enterContext(serve(Server(("127.0.0.1", 0), addon, "a" * 24, manifest)))
        self.base = self.server.public

    def get(self, path):
        status, _, raw = ask(self.base + "/" + path, Host="example.org")
        self.assertEqual(status, 200)
        self.assertNotIn(b"phone-secret", raw)
        self.assertNotIn(b"example.org", raw)
        return json.loads(raw)

    def test_catalog_and_local_meta(self):
        self.assertEqual(len(self.get("manifest.json")["catalogs"]), 2)
        found = self.get("catalog/movie/aurel-movie/search=Arrival%20%2B%20More&skip=100.json")
        self.assertEqual(found["metas"][0]["id"], "tt2543164")
        meta = self.get("meta/series/aurel%3As%3Aabc.json")["meta"]
        self.assertEqual(meta["videos"][0]["id"], "aurel:s:abc:1:3")
        self.assertEqual(self.get("stream/movie/tt123.json")["streams"], [])

    def test_play_and_seek(self):
        streams = self.get("stream/series/aurel%3As%3Aabc%3A1%3A3.json")["streams"]
        self.assertEqual(len(streams), 1)
        url = streams[0]["url"]
        self.assertTrue(url.startswith(self.base + "/file/"))
        self.assertEqual(ask(url, "HEAD")[1]["Content-Length"], "10")
        status, headers, data = ask(url, Range="bytes=4-6")
        self.assertEqual((status, data, headers["Content-Range"]), (206, b"456", "bytes 4-6/10"))
        self.assertEqual(ask(url, Range="bytes=99-")[0], 416)
        self.assertEqual(ask(url)[2], b"0123456789")

    def test_sidecar(self):
        entry = self.get("subtitles/series/tt3230854:2:5/filename=X.mkv.json")["subtitles"][0]
        self.assertEqual(entry["lang"], "ara")
        self.assertEqual(ask(entry["url"])[2].decode(), "ترجمة")

    def test_private_routes(self):
        for url in (self.base[:-1] + "/manifest.json", self.base + "/file/%2E%2E/f",
                    self.base + "/catalog/movie/aurel-movie/skip=-1.json",
                    self.base + "/stream/movie/tt01%2Ftest.json", self.base + "/config.json"):
            status, headers, _ = ask(url)
            self.assertEqual(status, 404)
            self.assertEqual(headers["Access-Control-Allow-Origin"], "*")
        self.assertEqual(ask(self.base + "/manifest.json", "OPTIONS")[0], 204)
        with self.assertRaises(ValueError):
            Library({"aurelio_manifest": "http://8.8.8.8:7070/key/manifest.json"})
        with self.assertRaises(ValueError):
            Server(("0.0.0.0", 0), None, "a" * 24, {})
