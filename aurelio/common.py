"""Shared Stremio transport. Configuration is local, never supplied in a request."""

import http.client
import ipaddress
import json
import re
import secrets
import shutil
import socket
import ssl
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit
from urllib.request import getproxies, proxy_bypass


class NotFound(Exception):
    pass


HOME = tuple(map(ipaddress.ip_network, ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def home(ip):
    return any(ipaddress.ip_address(ip) in network for network in HOME)


def local_base(url):
    parsed = urlsplit(url)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname or
            not home(parsed.hostname) or parsed.username is not None or parsed.query or parsed.fragment):
        raise ValueError("Expected a local HTTP(S) address with a numeric home IP.")
    return url.rstrip("/").removesuffix("/manifest.json").rstrip("/")


def resource_path(kind, media_type, item, extra):
    suffix = "/" + urlencode(extra, quote_via=quote) if extra else ""
    return f"/{kind}/{media_type}/{quote(item, safe='')}{suffix}.json"


@dataclass
class Media:
    url: str
    headers: dict | None = None


@contextmanager
def request(url, method="GET", headers=None, body=None, timeout=10, public_only=False):
    """Never follows redirects by itself and sends no ambient credentials, including when an upstream sends Location."""
    target = urlsplit(url)
    if target.scheme not in ("http", "https") or not target.hostname or target.username is not None:
        raise ValueError("Invalid upstream")
    secure = target.scheme == "https"
    # Keep LAN traffic local. A configured HTTP proxy can tunnel external HTTPS
    # provider calls, including on hosts where direct outbound access is disabled.
    proxy = urlsplit(getproxies().get("https", ""))
    tunnel = (secure and proxy.scheme == "http" and proxy.hostname and not proxy_bypass(target.hostname)
              and not re.fullmatch(r"[0-9.]+", target.hostname))
    if tunnel:
        conn = http.client.HTTPSConnection(proxy.hostname, proxy.port or 80, timeout=timeout)
        conn.set_tunnel(target.hostname, target.port or 443)
    else:
        connection = http.client.HTTPSConnection if secure else http.client.HTTPConnection
        conn = connection(target.hostname, target.port, timeout=timeout)
    try:
        if public_only:
            # Third-party subtitle URLs must not read the phone or LAN. Pin the checked
            # address on this connection and authenticate TLS against the original name.
            if target.scheme != "https" or target.port not in (None, 443):
                raise ValueError("Expected a public HTTPS download")
            records = socket.getaddrinfo(target.hostname, 443, type=socket.SOCK_STREAM)
            for _, _, _, _, address in records:
                ip = ipaddress.ip_address(address[0])
                if not ip.is_global or ip.is_multicast:
                    raise ValueError("Local download refused")
        if public_only and not tunnel:
            tls = ssl.create_default_context()
            for _, _, _, _, address in records:
                try:
                    with socket.create_connection((address[0], 443), timeout) as sock:
                        conn.sock = tls.wrap_socket(sock, server_hostname=target.hostname)
                    break
                except OSError:
                    continue
            else:
                raise OSError("Subtitle host unavailable")
        path = target.path or "/"
        if target.query:
            path += "?" + target.query
        conn.request(method, path, body=body, headers=headers or {})
        with conn.getresponse() as response:
            yield response
    finally:
        conn.close()


@contextmanager
def download(url, headers, timeout=10):
    """A public HTTPS download, following up to three redirects. Every hop is checked like the first, and a
    provider's key never follows to another host."""
    for _ in range(4):
        with request(url, headers=headers, public_only=True, timeout=timeout) as response:
            location = response.getheader("Location") if response.status in (301, 302, 303, 307, 308) else None
            if not location:
                yield response
                return
        target = urljoin(url, location)
        if urlsplit(target).netloc != urlsplit(url).netloc:
            headers = {k: v for k, v in headers.items() if k.lower() in ("user-agent", "accept")}
        url = target
    raise OSError("Too many redirects")


def read_limited(response, limit):
    if response.status != 200:
        raise OSError("Upstream unavailable")
    data = response.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Response too large")
    return data


def get_json(url, **options):
    with request(url, **options) as response:
        return json.loads(read_limited(response, 4 << 20))


class Server(ThreadingHTTPServer):
    def __init__(self, address, addon, key, manifest):
        if not home(address[0]):
            raise ValueError("Bind to loopback or one specific home network address.")
        if not re.fullmatch(r"[a-zA-Z0-9_-]{24,128}", key):
            raise ValueError("Generate a private addon key with --init.")
        self.addon = addon
        self.key = key
        self.manifest = manifest
        self.resources = {r if isinstance(r, str) else r["name"] for r in manifest["resources"]}
        super().__init__(address, Handler)
        ip, port = self.server_address
        # Host headers from clients must never determine where a key is sent.
        self.public = f"http://{ip}:{port}/{key}"

    def verify_request(self, request, client_address):
        return home(client_address[0])

    def handle_error(self, request, client_address):
        # The default traceback can include private URLs.
        print("Addon request failed", flush=True)


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *args):
        pass  # The request path contains the install key.

    def end_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.send_header("Access-Control-Allow-Private-Network", "true")
        self.send_header("Access-Control-Expose-Headers", "Content-Length, Content-Range, Accept-Ranges")
        self.send_header("Cache-Control", "private, no-store")
        self.end_sent = True
        super().end_headers()

    def reply(self, status, data=b"", mime="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_OPTIONS(self):
        self.reply(204)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        self.end_sent = False
        try:
            parts = urlsplit(self.path).path.split("/")
            if len(parts) < 3 or not secrets.compare_digest(parts[1].encode(), self.server.key.encode()):
                raise NotFound
            route = parts[2:]
            if route == ["manifest.json"]:
                data = self.server.manifest
            elif route[0] in self.server.resources:
                if len(route) not in (3, 4) or route[1] not in ("movie", "series") or not route[-1].endswith(".json"):
                    raise NotFound
                route[-1] = route[-1][:-5]
                extra = dict(parse_qsl(route[3], max_num_fields=24)) if len(route) == 4 else {}
                data = self.server.addon.resource(route[0], route[1], unquote(route[2]), extra, self.server.public)
            else:
                content = self.server.addon.media([unquote(s) for s in route])
                if isinstance(content, Media):
                    self.relay(content)
                else:
                    self.reply(200, *content)
                return
            self.reply(200, json.dumps(data, ensure_ascii=False).encode())
        except NotFound:
            self.reply(404)
        except (ValueError, OSError, http.client.HTTPException, LookupError, TypeError, AttributeError):
            if not self.end_sent:
                self.reply(502)

    def relay(self, media):
        headers = dict(media.headers or {})
        byte_range = self.headers.get("Range")
        if byte_range:
            if not re.fullmatch(r"bytes=(?:[0-9]{1,18}-[0-9]{0,18}|-[0-9]{1,18})", byte_range):
                self.reply(416)
                return
            headers["Range"] = byte_range
        with request(media.url, self.command, headers, timeout=30) as upstream:
            if upstream.status not in (200, 206, 416):
                self.reply(404 if upstream.status == 404 else 502)
                return
            self.send_response(upstream.status)
            for name in ("Content-Type", "Content-Length", "Content-Range", "Accept-Ranges", "ETag", "Last-Modified"):
                if upstream.getheader(name) is not None:
                    self.send_header(name, upstream.getheader(name))
            self.end_headers()
            if self.command != "HEAD":
                shutil.copyfileobj(upstream, self.wfile, 128 * 1024)
