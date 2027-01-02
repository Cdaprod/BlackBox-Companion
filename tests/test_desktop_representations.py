"""Isolated desktop range transport and durable fallback qualification."""
import hashlib
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi import HTTPException

from bridge.desktop_representations import DesktopStore, DesktopRepresentation, resolve_desktop
from bridge.durable_representations import identity
from test_durable_representations import native, pilot, movie, publish


@pytest.fixture
def desktop(monkeypatch):
    objects, partial = {}, {}
    ident = "test-desktop-store"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, body, headers=None):
            self.send_response(status)
            for k, v in (headers or {}).items():
                self.send_header(k, str(v))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def auth(self, token):
            if self.headers.get("Authorization") != "Bearer " + token:
                self.reply(401, b"")
                return False
            return True

        def do_GET(self):
            digest = self.path.rsplit("/", 1)[-1]
            if "/uploads/" in self.path:
                if not self.auth("writer"): return
                size = len(objects.get(digest, partial.get(digest, b"")))
                self.reply(200, json.dumps({"store_id": ident, "offset": size,
                                           "complete": digest in objects}).encode())
            elif self.path.endswith("/capacity"):
                if not self.auth("reader"): return
                self.reply(200, json.dumps({"store_id": ident, "used_bytes": sum(map(len, objects.values()))}).encode())
            elif "/objects/" in self.path:
                if not self.auth("reader"): return
                data = objects.get(digest)
                if data is None:
                    self.reply(404, b"")
                    return
                m = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range", ""))
                if not m:
                    self.reply(416, b"")
                    return
                a, b = map(int, m.groups())
                self.reply(206, data[a:b+1], {"Content-Range": f"bytes {a}-{b}/{len(data)}",
                    "ETag": '"' + digest + '"', "X-BlackBox-Store-ID": ident})
            else:
                self.reply(404, b"")

        def do_PUT(self):
            if not self.auth("writer"): return
            digest = self.path.rsplit("/", 1)[-1]
            offset = int(self.headers["Upload-Offset"])
            total = int(self.headers["Upload-Length"])
            old = partial.get(digest, b"")
            if len(old) != offset:
                self.reply(409, b"")
                return
            data = old + self.rfile.read(int(self.headers["Content-Length"]))
            partial[digest] = data
            if len(data) == total:
                assert hashlib.sha256(data).hexdigest() == digest
                objects[digest] = data
            self.reply(200, json.dumps({"store_id": ident, "offset": len(data),
                                       "complete": digest in objects}).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    monkeypatch.setenv("BLACKBOX_DESKTOP_ORIGIN", origin)
    monkeypatch.setenv("BLACKBOX_DESKTOP_STORE_ID", ident)
    monkeypatch.setenv("BLACKBOX_DESKTOP_READ_TOKEN", "reader")
    monkeypatch.setenv("BLACKBOX_DESKTOP_WRITE_TOKEN", "writer")
    try:
        yield DesktopStore.configured(), objects
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_scoped_transport_and_gateway(desktop, tmp_path):
    store, objects = desktop
    path = tmp_path / "movie"
    data = b"0123456789" * 500
    path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    assert store.publish(path, digest, len(data))["size"] == len(data)
    assert store.publish(path, digest, len(data))["size"] == len(data)
    remote = DesktopRepresentation(store, digest, len(data))
    assert remote.read(10, 7) == data[10:17]
    with remote.encoder_gateway() as url:
        import urllib.request
        request = urllib.request.Request(url, headers={"Range": "bytes=10-19"})
        with urllib.request.urlopen(request) as response:
            assert response.status == 206 and response.read() == data[10:20]
    with pytest.raises(ValueError):
        DesktopStore("http://192.0.2.1:8787", "test-desktop-store", "reader")
    with pytest.raises(HTTPException):
        store.open_range(digest, len(data), len(data), 1)


def test_remote_fallback_and_window_from_durable(native, pilot, movie, desktop, monkeypatch):
    store, agent, asset, root = pilot
    publish(store, agent, asset, movie)
    folder = root / identity(asset, "r1")
    meta = json.loads((folder / "manifest.json").read_bytes())
    remote, _ = desktop
    record = remote.publish(folder / "video.mp4", meta["digest"], meta["size"])
    (folder / "desktop.json").write_text(json.dumps(record))
    # Only the disposable fixture is moved; never remove the last valid copy.
    (folder / "video.mp4").rename(folder / "local-fixture.mp4")
    assert isinstance(store.lookup(asset, "r1")[0], DesktopRepresentation)
    assert resolve_desktop(folder, {**meta, "digest": "0"*64}) is None
    native.retrieval.set_scope(asset, "personal")
    monkeypatch.setattr(native.r, "native", native, raising=False)
    from bridge.browser_previews import BrowserPreviews, OpenPreview
    import time
    broker = BrowserPreviews(native.r, native)
    broker.durable = store
    try:
        result = broker.open(OpenPreview(asset_id=asset, revision="r1", start=0., profile="standard"),
                             interactive=True)
        key = result["session_id"]
        state = broker.get(key)
        assert state.full_durable and broker.read(state, 0, 32)[0] == movie[:32]
        broker.remove(key)
        result = broker.open(OpenPreview(asset_id=asset, revision="r1", start=2., end=4.,
                                         profile="standard"), interactive=True, durable_window=True)
        key = result["session_id"]
        for _ in range(300):
            state = broker.get(key)
            if state.state != "preparing_proxy":
                break
            time.sleep(.05)
        assert state.state == "ready", state.failure_reason
        assert broker.read(state, 0, 32)[0]
        broker.remove(key)
    finally:
        broker.cache.close()


def test_canonical_startup_remux_and_non_keyframe_fallback(tmp_path):
    import os
    import subprocess
    import threading
    from bridge.media_representations import ProxyEncoder

    source = tmp_path / "main.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi",
                    "-i", "testsrc2=size=320x240:rate=24", "-t", "4",
                    "-c:v", "libx264", "-threads", "2", "-preset", "veryfast",
                    "-profile:v", "main", "-level:v", "3.1", "-pix_fmt", "yuv420p",
                    "-movflags", "+faststart", str(source)], check=True)
    encoder = ProxyEncoder()
    fd = os.open(source, os.O_RDONLY)
    try:
        timings = {}
        data = encoder.encode(fd, "standard", 0, 2, threading.Event(),
                              timings.__setitem__, fragmented=True, canonical=True)
        assert data and "canonical_remux_ms" in timings
        timings.clear()
        data = encoder.encode(fd, "standard", 1, 2, threading.Event(),
                              timings.__setitem__, fragmented=True, canonical=True)
        assert data and "proxy_encoding_ms" in timings
        assert "canonical_remux_ms" not in timings
    finally:
        os.close(fd)

def test_private_ca_pin_and_hostname_validation(tmp_path, monkeypatch):
    import ssl
    import subprocess

    key, cert = tmp_path / "key.pem", tmp_path / "ca.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                    "-keyout", str(key), "-out", str(cert), "-days", "1",
                    "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost"],
                   check=True, capture_output=True)
    pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text().strip())).hexdigest()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = b'{"store_id":"test-desktop-store","used_bytes":0}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        origin = f"https://localhost:{server.server_port}"
        store = DesktopStore(origin, "test-desktop-store", "reader", ca_file=cert, ca_sha256=pin)
        assert store.capacity()["used_bytes"] == 0
        with pytest.raises(ValueError):
            DesktopStore(origin, "test-desktop-store", "reader", ca_file=cert, ca_sha256="0"*64)
        wrong_host = DesktopStore(f"https://127.0.0.1:{server.server_port}", "test-desktop-store",
                                  "reader", ca_file=cert, ca_sha256=pin)
        with pytest.raises(HTTPException):
            wrong_host.capacity()
        monkeypatch.setenv("BLACKBOX_DESKTOP_ORIGIN", origin)
        monkeypatch.setenv("BLACKBOX_DESKTOP_STORE_ID", "test-desktop-store")
        monkeypatch.setenv("BLACKBOX_DESKTOP_READ_TOKEN", "reader")
        monkeypatch.setenv("BLACKBOX_DESKTOP_CA_FILE", str(cert))
        monkeypatch.setenv("BLACKBOX_DESKTOP_CA_SHA256", "0"*64)
        assert DesktopStore.configured() is None
    finally:
        server.shutdown()
        server.server_close()
        thread.join()

def test_preferred_desktop_uses_verified_local_replica_on_transport_failure(native, pilot, movie, desktop, monkeypatch):
    from bridge.desktop_representations import DesktopUnavailable
    store, agent, asset, root = pilot
    publish(store, agent, asset, movie)
    folder = root / identity(asset, "r1")
    meta = json.loads((folder / "manifest.json").read_bytes())
    remote, _ = desktop
    marker = remote.publish(folder / "video.mp4", meta["digest"], meta["size"])
    (folder / "desktop.json").write_text(json.dumps(marker))
    assert not isinstance(store.lookup(asset, "r1")[0], DesktopRepresentation)
    monkeypatch.setenv("BLACKBOX_DESKTOP_PREFER", "1")
    selected, _ = store.lookup(asset, "r1")
    assert isinstance(selected, DesktopRepresentation)
    assert selected.read(5, 12) == movie[5:17]

    def unavailable(*args):
        raise DesktopUnavailable(503, "Desktop storage unavailable")
    monkeypatch.setattr(DesktopStore, "open_range", unavailable)
    assert selected.read(5, 12) == movie[5:17]

    import asyncio
    from types import SimpleNamespace
    response = selected.response(SimpleNamespace(headers={"range": "bytes=5-16"}, method="GET"))
    async def collect():
        return b"".join([chunk async for chunk in response.body_iterator])
    assert response.status_code == 206
    assert asyncio.run(collect()) == movie[5:17]

    # Simulate the origin becoming reachable again before testing rejection.
    DesktopStore._playback_failures.clear()
    def rejected(*args):
        raise HTTPException(503, "Desktop storage request rejected")
    monkeypatch.setattr(DesktopStore, "open_range", rejected)
    with pytest.raises(HTTPException):
        selected.read(5, 12)

def test_publication_sweep_is_bounded_resumable_and_rechecks_scope(pilot, native, movie, desktop, tmp_path, monkeypatch):
    from tools import publish_desktop_representation as pub
    store, agent, asset, root = pilot
    publish(store, agent, asset, movie)
    remote, objects = desktop
    private = tmp_path / "credentials"
    private.mkdir(mode=0o700)
    for name, data in (("credentials.json", '{"store_id":"s","read_token":"r","write_token":"w"}'),
                       ("ca.pem", "fixture")):
        path = private / name
        path.write_text(data)
        path.chmod(0o600)
    monkeypatch.setattr(pub, "DesktopStore", lambda *args: remote)
    monkeypatch.setattr(pub, "current_authorized", lambda *args: False)
    assert pub.sweep(root, private, "https://example.invalid", "pin", 1, "bridge") == 0
    assert not objects
    monkeypatch.setattr(pub, "current_authorized", lambda *args: True)
    assert pub.sweep(root, private, "https://example.invalid", "pin", 1, "bridge") == 1
    assert pub.sweep(root, private, "https://example.invalid", "pin", 1, "bridge") == 0
    assert len(objects) == 1
    folder = root / identity(asset, "r1")
    assert (folder / "video.mp4").is_file() and (folder / "desktop.json").is_file()
    with pytest.raises(ValueError):
        pub.sweep(root, private, "https://example.invalid", "pin", 17, "bridge")


def test_new_publication_retries_and_preserves_source_identity(pilot, native, movie, desktop, monkeypatch):
    store, agent, asset, root = pilot
    monkeypatch.setenv("BLACKBOX_DESKTOP_PREFER", "1")
    monkeypatch.setattr(DesktopStore, "capacity", lambda self: {"used_bytes": 0, "available_bytes": 10**9})
    publish(store, agent, asset, movie)
    folder = root / identity(asset, "r1")
    meta = json.loads((folder / "manifest.json").read_bytes())
    assert meta["source_pointer"]["asset_id"] == asset
    assert meta["source_pointer"]["revision"] == "r1"
    original = DesktopStore.publish
    def interrupted(*args):
        raise OSError("interrupted")
    monkeypatch.setattr(DesktopStore, "publish", interrupted)
    def due():
        with native.r.db() as db:
            db.execute("UPDATE desktop_publications SET due=0")
    due()
    store.publish_one()
    with native.r.db() as db:
        assert db.execute("SELECT state FROM desktop_publications").fetchone()[0] == "pending"
    assert (folder / "video.mp4").is_file() and not (folder / "desktop.json").exists()
    monkeypatch.setattr(DesktopStore, "publish", original)
    due()
    store.publish_one()
    with native.r.db() as db:
        assert db.execute("SELECT state FROM desktop_publications").fetchone()[0] == "verified"
        assert db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0] == 0
    assert not (folder / "video.mp4").exists()
    selected, _ = store.lookup(asset, "r1")
    assert isinstance(selected, DesktopRepresentation)
    assert selected.read(5, 12) == movie[5:17]


def test_desktop_only_representation_survives_missing_local_replica(
        native, pilot, movie, desktop, monkeypatch):
    """A verified desktop object can serve without a local media replica."""
    from bridge.desktop_representations import DesktopUnavailable

    store, agent, asset, root = pilot
    publish(store, agent, asset, movie)
    folder = root / identity(asset, "r1")
    meta = json.loads((folder / "manifest.json").read_bytes())
    remote, _ = desktop
    marker = remote.publish(folder / "video.mp4", meta["digest"], meta["size"])
    (folder / "desktop.json").write_text(json.dumps(marker))
    # Remove only the test fixture's temporary replica, never production media.
    (folder / "video.mp4").unlink()
    monkeypatch.setenv("BLACKBOX_DESKTOP_PREFER", "1")
    selected, _ = store.lookup(asset, "r1")
    assert isinstance(selected, DesktopRepresentation)
    assert selected.local_path is None
    assert selected.read(5, 12) == movie[5:17]

    def unavailable(*args):
        raise DesktopUnavailable(503, "Desktop storage unavailable")

    monkeypatch.setattr(DesktopStore, "open_range", unavailable)
    with pytest.raises(DesktopUnavailable):
        selected.read(5, 12)

def test_publisher_failure_is_durable_and_retries(pilot, movie, desktop, tmp_path, monkeypatch):
    import sqlite3
    import time
    from tools import publish_desktop_representation as pub
    store, agent, asset, root = pilot
    publish(store, agent, asset, movie)
    remote, objects = desktop
    private = tmp_path / "credentials"
    private.mkdir(mode=0o700)
    for name, data in (("credentials.json", '{"store_id":"s","read_token":"r","write_token":"w"}'),
                       ("ca.pem", "fixture")):
        path = private / name
        path.write_text(data)
        path.chmod(0o600)
    monkeypatch.setattr(pub, "DesktopStore", lambda *args: remote)
    monkeypatch.setattr(pub, "current_authorized", lambda *args: True)
    original = pub.publish_one
    def interrupted(*args, **kwargs):
        raise OSError("interrupted")
    monkeypatch.setattr(pub, "publish_one", interrupted)
    assert pub.sweep(root, private, "https://example.invalid", "pin", 1, "bridge") == 0
    with sqlite3.connect(private / "publication.sqlite3") as db:
        failures, retry_at = db.execute("SELECT failures,retry_at FROM retries").fetchone()
        assert failures == 1 and retry_at > time.time()
        db.execute("UPDATE retries SET retry_at=0")
    monkeypatch.setattr(pub, "publish_one", original)
    assert pub.sweep(root, private, "https://example.invalid", "pin", 1, "bridge") == 1
    assert len(objects) == 1

def test_background_prefix_reuses_authenticated_desktop_media(
        native, pilot, movie, desktop, monkeypatch):
    import time
    from bridge import browser_previews as previews
    store, agent, asset, root = pilot
    publish(store, agent, asset, movie)
    folder = root / identity(asset, "r1")
    meta = json.loads((folder / "manifest.json").read_bytes())
    remote, _ = desktop
    marker = remote.publish(folder / "video.mp4", meta["digest"], meta["size"])
    (folder / "desktop.json").write_text(json.dumps(marker))
    monkeypatch.setenv("BLACKBOX_DESKTOP_PREFER", "1")
    monkeypatch.setattr(previews, "PROXY_WINDOW", 1)
    monkeypatch.setattr(native.r, "native", native, raising=False)
    native.retrieval.set_scope(asset, "personal")
    broker = previews.BrowserPreviews(native.r, native)
    native.browser_previews = broker
    broker.durable = store
    calls = []
    def encode(source, profile, start, duration, cancel, timing, **kwargs):
        calls.append(kwargs)
        return movie
    monkeypatch.setattr(broker.encoder, "encode", encode)
    try:
        assert broker.schedule_durable_prefix(asset, "r1")
        key = previews.representation_key(asset, "r1", 0, 1, "standard")
        for _ in range(200):
            hit = broker.cache.acquire(key)
            if hit:
                break
            time.sleep(.01)
        assert hit
        broker.cache.release(key)
        assert len(calls) == 1 and calls[0]["background"]
        assert calls[0]["canonical"] and calls[0]["remote_url"].startswith("http://127.0.0.1:")
        with native.r.db() as db:
            assert db.execute("SELECT count(*) FROM acquisition_leases").fetchone()[0] == 0
    finally:
        broker.cache.close()


def test_playback_origin_outage_is_bounded_without_caching_auth_errors(monkeypatch):
    from bridge.desktop_representations import DesktopUnavailable
    store = DesktopStore.__new__(DesktopStore)
    store.base, store.identity = "https://test.invalid", "test-store"
    monkeypatch.setattr(DesktopStore, "_playback_failures", {})
    calls = []

    def unavailable(*args):
        calls.append(args)
        raise DesktopUnavailable(503, "Desktop storage unavailable")

    monkeypatch.setattr(store, "open_range", unavailable)
    for _ in range(2):
        with pytest.raises(DesktopUnavailable):
            store.playback_range("a" * 64, 100, 0, 1)
    assert len(calls) == 1 and calls[0][-1] == 3
    store._playback_failures.clear()

    def rejected(*args):
        calls.append(args)
        raise HTTPException(503, "Desktop storage request rejected")

    monkeypatch.setattr(store, "open_range", rejected)
    for _ in range(2):
        with pytest.raises(HTTPException):
            store.playback_range("a" * 64, 100, 0, 1)
    assert len(calls) == 3 and not store._playback_failures
