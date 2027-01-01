from contextlib import contextmanager
from http.client import HTTPConnection
from threading import Thread
from urllib.parse import urlsplit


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
